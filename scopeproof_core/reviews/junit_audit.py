"""Append-only withdrawal of external JUnit context, independent of UI or execution."""

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.importers.junit import junit_warning_codes
from scopeproof_core.reviews.ci_note import note_without_urls
from scopeproof_core.schemas.models import (
    JUnitCaseResult,
    JUnitCaseStatus,
    JUnitCriterionMapping,
    JUnitEvidenceImport,
    JUnitImportEvent,
    JUnitImportWithdrawalEvent,
    JUnitMappingCorrectionEvent,
    LocalReviewId,
    ReviewBundle,
    ReviewState,
    normalized_criteria_sha256,
)
from scopeproof_core.storage.json_store import JsonReviewStore


@dataclass(frozen=True)
class ActiveJUnitResult:
    """One report's outcomes for a draft or current assignment, or unassigned cases."""

    import_id: str
    artifact_sha256: str
    criterion_id: str | None
    passed: int
    failures: int
    errors: int
    skipped: int
    first_issue: str
    counts_differ: bool
    zero_assertion_cases: tuple[str, ...]
    unknown_zero_case: bool

    @property
    def report_check(self) -> str:
        checks = []
        if self.counts_differ:
            checks.append(
                f"Check JUnit report totals · {self.import_id} · Declared counts differ from case "
                "rows. Check the original report for missing cases before relying on a pass."
            )
        if self.zero_assertion_cases:
            checks.append(
                f"Check reported pass · {self.import_id} · {self.zero_assertion_cases[0]} · "
                f"Group passes reporting zero assertions · {len(self.zero_assertion_cases)}. "
                "Inspect the test and how the runner counts assertions."
            )
        elif self.unknown_zero_case:
            checks.append(
                f"Check JUnit report · {self.import_id} · Report includes a zero-assertion pass · "
                "Case unknown. Inspect the original report before relying on a pass."
            )
        return " ".join(checks)


def mixed_junit_labels(
    cases: Iterable[JUnitCaseResult],
) -> tuple[tuple[JUnitCaseResult, ...], ...]:
    """Find differing outcomes under one displayed label within one sanitized report.

    These may represent different configurations or redacted names. Never collapse
    occurrences or infer a retry, execution order or shared requirement.
    """
    labels: dict[tuple[str, str | None, str], list[JUnitCaseResult]] = defaultdict(list)
    for case in cases:
        labels[case.suite_name, case.class_name, case.test_name].append(case)
    return tuple(
        tuple(group) for group in labels.values() if len({case.status for case in group}) > 1
    )


@dataclass(frozen=True)
class JUnitCaseReference:
    """One case within its own artifact, without copying a test name into a handoff."""

    import_id: str
    case_id: str
    criterion_id: str | None
    status: JUnitCaseStatus
    zero_assertions_reported: bool = False


class SavedJUnitCase(BaseModel, frozen=True, extra="forbid"):
    """A saved outcome and its last assignment within one import."""

    import_id: LocalReviewId
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: JUnitCaseStatus
    criterion_id: str | None
    active: bool
    counts_differ: bool
    assertion_warning: Literal["case", "report"] | None = None

    @property
    def report_check(self) -> str:
        checks = ["Declared totals differ"] if self.counts_differ else []
        if self.assertion_warning == "case":
            checks.append("Reported zero assertions")
        elif self.assertion_warning == "report":
            checks.append("Report includes a zero-assertion pass · Case unknown")
        return " · ".join(checks)


def junit_case_mentions(note: str) -> tuple[str, ...]:
    """Match complete generated case IDs in first mention order."""
    return tuple(dict.fromkeys(re.findall(
        r"(?<![\w-])suite-[0-9]{4}-case-[0-9]{4}(?![\w-])", note_without_urls(note),
    )))


def _unknown_zero_case(report: JUnitEvidenceImport, warnings: tuple[str, ...]) -> bool:
    return "pass_without_assertions" in warnings and not any(
        case.zero_assertions_reported for case in report.test_cases
    )


def locate_junit_cases(
    bundle: ReviewBundle, case_ids: tuple[str, ...],
) -> dict[str, list[SavedJUnitCase]]:
    """Look up IDs in one confirmed revision without inferring which import was cited."""
    if not case_ids or not bundle.review.can_analyze:
        return {}
    found: dict[str, list[SavedJUnitCase]] = {key: [] for key in case_ids}
    active = set(bundle.active_junit_import_ids)
    mappings = bundle.effective_junit_mappings
    for report in bundle.junit_evidence_imports:
        owners = {
            key: mapping.criterion_id for mapping in mappings[report.import_id]
            for key in mapping.test_case_ids if key in found
        }
        warnings = junit_warning_codes(report.parser_warnings)
        unknown_case = _unknown_zero_case(report, warnings)
        for case in report.test_cases:
            if case.test_case_id in found:
                found[case.test_case_id].append(SavedJUnitCase(
                    import_id=report.import_id, artifact_sha256=report.artifact_sha256,
                    status=case.status, criterion_id=owners.get(case.test_case_id),
                    active=report.import_id in active,
                    counts_differ="declared_counts_differ" in warnings,
                    assertion_warning=(
                        "case" if case.zero_assertions_reported else
                        "report" if unknown_case and case.status is JUnitCaseStatus.PASSED else None
                    ),
                ))
    return found


def cross_import_outcomes(
    bundle: ReviewBundle, *, proposed: JUnitEvidenceImport | None = None,
) -> tuple[tuple[JUnitCaseReference, ...], ...]:
    """Compare active reports or show only overlaps with a draft built for this review."""
    active = set(bundle.active_junit_import_ids)
    if not active or (len(active) == 1 and proposed is None):
        return ()
    reports = [item for item in bundle.junit_evidence_imports if item.import_id in active]
    mappings = bundle.effective_junit_mappings
    if proposed is not None:
        if (
            proposed.import_id in mappings
            or proposed.repository != bundle.review.repository
            or proposed.pr_number != bundle.review.pr_number
            or proposed.head_sha != bundle.review.head_sha
            or proposed.criteria_revision_number != bundle.criteria_revision_number
            or proposed.confirmed_criteria_sha256 != normalized_criteria_sha256(bundle.criteria)
            or proposed.criteria_source_provenance != bundle.review.criteria_source_provenance
        ):
            raise ValueError("Proposed JUnit import must belong to this review")
        reports.append(proposed)
        mappings[proposed.import_id] = proposed.criterion_mappings
    labels: dict[tuple[str, str | None, str], list[JUnitCaseReference]] = defaultdict(list)
    for report in reports:
        owners = {
            key: m.criterion_id for m in mappings[report.import_id] for key in m.test_case_ids
        }
        for case in report.test_cases:
            # Parser-generated positions and placeholders are local to one XML file.
            if (
                case.suite_name.startswith(("Redacted suite name ", "Unnamed suite "))
                or case.class_name == "Redacted class name"
                or case.test_name.startswith("Redacted test name ")
            ):
                continue
            labels[case.suite_name, case.class_name, case.test_name].append(JUnitCaseReference(
                report.import_id, case.test_case_id, owners.get(case.test_case_id), case.status,
                case.zero_assertions_reported,
            ))
    return tuple(
        tuple(group) for group in labels.values()
        if len({item.import_id for item in group}) > 1
        and len({item.status for item in group}) > 1
        and (proposed is None or any(item.import_id == proposed.import_id for item in group))
    )


def repeated_label_passes(bundle: ReviewBundle) -> dict[str, tuple[JUnitCaseReference, ...]]:
    """Flag only explicit passing links. Other outcomes keep their original assignments."""
    active = set(bundle.active_junit_import_ids)
    mappings = bundle.effective_junit_mappings
    found: dict[str, list[JUnitCaseReference]] = defaultdict(list)
    for report in bundle.junit_evidence_imports:
        if report.import_id not in active or not (mixed := mixed_junit_labels(report.test_cases)):
            continue
        owners = {
            key: m.criterion_id for m in mappings[report.import_id] for key in m.test_case_ids
        }
        for group in mixed:
            for case in group:
                cid = owners.get(case.test_case_id)
                if cid and case.status == JUnitCaseStatus.PASSED:
                    found[cid].append(JUnitCaseReference(
                        report.import_id, case.test_case_id, cid, case.status,
                        case.zero_assertions_reported,
                    ))
    for group in cross_import_outcomes(bundle):
        for item in group:
            if item.criterion_id and item.status == JUnitCaseStatus.PASSED:
                found[item.criterion_id].append(item)
    return {cid: tuple(dict.fromkeys(rows)) for cid, rows in found.items()}


def unassigned_junit_cases(
    report: JUnitEvidenceImport, mappings: list[JUnitCriterionMapping],
) -> list[JUnitCaseResult]:
    """Case IDs are local to one artifact and its effective assignments."""
    assigned = {case for mapping in mappings for case in mapping.test_case_ids}
    return [case for case in report.test_cases if case.test_case_id not in assigned]


def junit_result_groups(
    report: JUnitEvidenceImport, mappings: list[JUnitCriterionMapping],
) -> tuple[ActiveJUnitResult, ...]:
    """Use the same counts before import and after any explicit reassignment."""
    rows = []
    warnings = junit_warning_codes(report.parser_warnings)
    counts_differ = "declared_counts_differ" in warnings
    unknown_case = _unknown_zero_case(report, warnings)
    marked = {case.test_case_id for case in report.test_cases if case.zero_assertions_reported}
    statuses = {case.test_case_id: case.status for case in report.test_cases}
    groups: dict[str | None, list[str]] = {
        m.criterion_id: m.test_case_ids for m in mappings
    }
    unassigned = unassigned_junit_cases(report, mappings)
    if unassigned:
        groups[None] = [case.test_case_id for case in unassigned]
    for cid, cases in groups.items():
        counts = Counter(statuses[key] for key in cases)
        first = next((
            f"{key} · {statuses[key].value}" for key in cases
            if statuses[key] != JUnitCaseStatus.PASSED
        ), "")
        rows.append(ActiveJUnitResult(
            report.import_id, report.artifact_sha256, cid, counts[JUnitCaseStatus.PASSED],
            counts[JUnitCaseStatus.FAILURE], counts[JUnitCaseStatus.ERROR],
            counts[JUnitCaseStatus.SKIPPED], first, counts_differ,
            zero_assertion_cases=tuple(key for key in cases if key in marked),
            unknown_zero_case=unknown_case and counts[JUnitCaseStatus.PASSED] > 0,
        ))
    return tuple(rows)


def active_junit_results(bundle: ReviewBundle) -> tuple[ActiveJUnitResult, ...]:
    """Group sanitized cases once per active import, using only effective mappings."""
    active = set(bundle.active_junit_import_ids)
    mappings = bundle.effective_junit_mappings
    rows = []
    for report in bundle.junit_evidence_imports:
        if report.import_id not in active:
            continue
        rows.extend(junit_result_groups(report, mappings[report.import_id]))
    return tuple(rows)


def junit_import_withdrawal_event(
    bundle: ReviewBundle,
    import_id: str,
) -> JUnitImportWithdrawalEvent | None:
    """Project one terminal event from a validated owning bundle."""
    if import_id not in {item.import_id for item in bundle.junit_evidence_imports}:
        raise ValueError("unknown retained JUnit import")
    return next(
        (event for event in bundle.junit_import_events
         if event.import_id == import_id and event.action == "withdrawn"),
        None,
    )


def junit_import_status(bundle: ReviewBundle, import_id: str) -> Literal["active", "withdrawn"]:
    return "withdrawn" if junit_import_withdrawal_event(bundle, import_id) else "active"


def effective_junit_mappings(bundle: ReviewBundle, import_id: str) -> list[JUnitCriterionMapping]:
    try:
        return bundle.effective_junit_mappings[import_id]
    except KeyError as error:
        raise ValueError("unknown retained JUnit import") from error


def junit_mapping_correction_events(
    bundle: ReviewBundle, import_id: str,
) -> list[JUnitMappingCorrectionEvent]:
    effective_junit_mappings(bundle, import_id)
    return [event.model_copy(deep=True) for event in bundle.junit_import_events
            if event.import_id == import_id and event.action == "mapping_corrected"]


def junit_mapping_criterion_ids(bundle: ReviewBundle, import_id: str) -> set[str]:
    """All original/intermediate/current associations, including retired groups."""
    current = effective_junit_mappings(bundle, import_id)
    original = next(x for x in bundle.junit_evidence_imports if x.import_id == import_id)
    return {mapping.criterion_id for mapping in (
        *original.criterion_mappings, *current,
        *(mapping for event in junit_mapping_correction_events(bundle, import_id)
          for mapping in event.criterion_mappings),
    )}


def _junit_event_fields(
    event: JUnitImportEvent, prefix: str, verb: str,
) -> list[tuple[str, str]]:
    provenance = event.criteria_source_provenance
    return [
        (f"{prefix} event ID", event.event_id),
        (f"{prefix} schema", event.schema_version),
        (f"{prefix} action", event.action),
        (f"{verb} import ID", event.import_id),
        (f"{prefix} artifact SHA-256", event.artifact_sha256),
        ("Owning review ID", event.review_id),
        ("Bound repository", event.repository),
        ("Bound PR", str(event.pr_number)),
        ("Bound head", event.head_sha),
        ("Criteria revision", str(event.criteria_revision_number)),
        ("Confirmed criteria SHA-256", event.confirmed_criteria_sha256),
        ("Criteria source URI", provenance.source_uri),
        ("Criteria source revision", provenance.source_revision or "Not recorded"),
        ("Criteria source text SHA-256", provenance.source_text_sha256),
        ("Criteria source normalized SHA-256", provenance.normalized_criteria_sha256),
        ("Criteria confirmer", provenance.confirmed_by),
        ("Criteria confirmed at (UTC)", provenance.confirmed_at.isoformat()),
        (f"{prefix} reviewer", event.reviewer),
        (f"{prefix} reason", event.reason),
        (f"{verb} at (UTC)", event.occurred_at.isoformat()),
        (f"{prefix} evidence boundary", event.evidence_boundary.model_dump_json()),
    ]


def junit_withdrawal_fields(event: JUnitImportWithdrawalEvent) -> list[tuple[str, str]]:
    """Plain recorded audit fields shared by UI and readable reports."""
    return _junit_event_fields(event, "Withdrawal", "Withdrawn")


def junit_correction_fields(event: JUnitMappingCorrectionEvent) -> list[tuple[str, str]]:
    return [
        *_junit_event_fields(event, "Correction", "Corrected"),
        ("Previous mapping SHA-256", event.previous_mapping_sha256),
        ("Previous correction event ID", event.previous_correction_event_id or "None (original)"),
        ("Corrected mappings", json.dumps(
            [x.model_dump(mode="json") for x in event.criterion_mappings], sort_keys=True,
        )),
    ]


def _without_audit(state: ReviewState) -> dict:
    data = state.model_dump(mode="python")
    if data["bundle"] is not None:
        data["bundle"].pop("junit_import_events", None)
        data["bundle"].pop("active_junit_import_ids", None)
        data["bundle"].pop("effective_junit_mappings", None)
    return data


def withdraw_junit_evidence_import(
    state: ReviewState,
    *,
    import_id: str,
    reviewer: str,
    reason: str,
    expected_state_fingerprint: str,
    occurred_at: datetime | None = None,
) -> ReviewState:
    """Retire a complete saved import while preserving all non-audit review truth."""
    state = validated_review_state(state)
    if JsonReviewStore.state_fingerprint(state) != expected_state_fingerprint:
        raise ValueError("JUnit withdrawal request is stale; reopen the saved review")
    if state.bundle is None or not state.criteria_revision.confirmed:
        raise ValueError("JUnit withdrawal requires a confirmed active analysis")
    target = next(
        (item for item in state.bundle.junit_evidence_imports if item.import_id == import_id), None
    )
    if target is None or import_id not in state.bundle.active_junit_import_ids:
        raise ValueError("JUnit withdrawal target must be an active retained import")
    data = dict(
        import_id=target.import_id,
        artifact_sha256=target.artifact_sha256,
        review_id=state.review.review_id,
        repository=target.repository,
        pr_number=target.pr_number,
        head_sha=target.head_sha,
        criteria_revision_number=target.criteria_revision_number,
        confirmed_criteria_sha256=target.confirmed_criteria_sha256,
        criteria_source_provenance=target.criteria_source_provenance.model_copy(deep=True),
        reviewer=reviewer,
        reason=reason,
    )
    if occurred_at is not None:
        data["occurred_at"] = occurred_at
    event = JUnitImportWithdrawalEvent(**data)
    updated = state.model_copy(deep=True)
    updated.bundle.junit_import_events.append(event)
    updated = validated_review_state(updated)
    if _without_audit(updated) != _without_audit(state):
        raise ValueError("JUnit withdrawal must not alter deterministic or reviewer truth")
    return updated
