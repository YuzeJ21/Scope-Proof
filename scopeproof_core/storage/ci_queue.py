"""Prioritize reinspection across independently supplied CI inputs and saved PRs."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, Field

from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES, read_ci_artifact_member
from scopeproof_core.reporting.ci_comparison import (
    RequirementReview,
    manifest_requirement_reviews,
    requirement_reviews,
)
from scopeproof_core.reporting.ci_snapshot import (
    CIStatusSnapshot,
    build_ci_status_snapshot,
    reported_skips,
)
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_note import check_decision_note
from scopeproof_core.reviews.ci_preparation import append_blocker, manifest_append_blocker
from scopeproof_core.reviews.ci_shared_sources import ReportSet, SharedCISource, shared_sources
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CriterionCIStatus,
    load_ci_status_manifest,
)
from scopeproof_core.reviews.inbox import SavedSignals
from scopeproof_core.schemas.models import HumanDecision, LocalReviewId, ReviewState
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.plan import verification_plans
from scopeproof_core.verification.report_candidates import (
    CheckHits,
    RecoveryLead,
    ReportArchive,
    ReportScan,
    recovery_leads,
    scan_parsed,
)

_Action = Literal[
    "Revisit acceptance", "Recheck decision", "Investigate CI", "Review requirement",
]
_ORDER = ("Revisit acceptance", "Recheck decision", "Investigate CI", "Review requirement")


class _Entry(BaseModel, frozen=True, strict=True, extra="forbid", hide_input_in_errors=True):
    pass


class CIReview(_Entry):
    review_id: LocalReviewId
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    inputs: tuple[str, ...] = Field(min_length=1, max_length=2)
    final_acceptance: bool
    note_inputs: Literal["match", "different", "unavailable"]
    checked: int = Field(ge=0)


class CIFollowUp(_Entry):
    review_id: LocalReviewId
    criterion_id: str
    action: _Action
    decision: HumanDecision | None
    reported: Literal["passed", "failed", "skipped", "stale", "unknown"]
    reasons: tuple[str, ...] = Field(min_length=1)
    test_positions: tuple[int, ...]
    lost_report_rows: tuple[int, ...]
    worksheet_eligible: bool


class MemberRecovery(RecoveryLead):
    member: int = Field(ge=1, le=32)


class SelectedRecovery(_Entry):
    """Only the requested report can enter preparation. Never serialize uploaded bytes."""

    member: int = Field(ge=1, le=32)
    lead: MemberRecovery | None
    baseline_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    archive_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    archive_size: int = Field(gt=0, le=MAX_CI_ARTIFACT_BYTES)
    report_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    payload: bytes = Field(min_length=1, max_length=MAX_CI_STATUS_BYTES, exclude=True, repr=False)


class ReviewSearch(_Entry):
    review_id: LocalReviewId
    scan: ReportScan
    recovery: tuple[MemberRecovery, ...] = Field(max_length=32)
    unbound_junit: tuple[int, ...] = Field(default=(), max_length=32, exclude_if=lambda v: not v)

    def notice(self, check: CheckHits) -> str:
        """A positional reminder only. Never carry the ZIP or candidate identities forward."""
        parts = []
        for role, hits in (("current", check.current), ("previous", check.previous)):
            if not hits or not hits.members:
                continue
            detail = f"{role} mapping · members " + ", ".join(map(str, hits.members))
            for label, positions in (
                ("reports disagree", hits.opposes_original), ("ZIP conflicts", hits.conflicts),
                ("reported failures", hits.failures), ("skip only", hits.skipped_only),
            ):
                if positions:
                    detail += f" · {label} at test positions " + ", ".join(map(str, positions[:8]))
                    if len(positions) > 8:
                        detail += f" and {len(positions) - 8} more"
            parts.append(detail)
        if not parts:
            return ""
        return (
            f"Candidate ZIP {self.scan.archive_sha256[:12]} · {check.criterion_id} · "
            + ". ".join(parts)
            + ". Unverified leads from the original inbox search. Check the job, checkout and "
            "mapping separately. The search alone imports nothing."
        )


class QueueArchive(_Entry):
    archive_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviews: tuple[ReviewSearch, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)
    multiple_reviews: tuple[int, ...]
    guidance: str = (
        "These are local leads for reviews with supplied CI, including decided checks. "
        "A member can match several reviews. JUnit cannot establish a commit. Each Actions "
        "lead is checked separately against the current input. Confirm the original job, "
        "attempt, checkout and mapping. No report was imported or decision changed."
    )


class CIQueue(_Entry):
    candidate: QueueArchive | None = Field(default=None, exclude_if=lambda v: v is None)
    format: Literal["scopeproof-ci-queue-v1"] = "scopeproof-ci-queue-v1"
    guidance: str = (
        "Follow up supplied reports against the saved decisions. For pairs, fingerprints are "
        "previous then current. Test positions refer to current mappings. Lost rows refer to "
        "the previous input. A matching note compares references only. No item or absence of "
        "items establishes execution, completeness or acceptance."
    )
    reviews: tuple[CIReview, ...]
    without_reports: tuple[LocalReviewId, ...]
    items: tuple[CIFollowUp, ...]
    shared_sources: tuple[SharedCISource, ...] = Field(default=(), exclude_if=lambda v: not v)

    def choose_member(
        self, rid: str, cid: str, member: int, archive: ReportArchive, payload: bytes,
        *, junit: bool = False,
    ) -> SelectedRecovery:
        error = "Choose a current recovery lead from this review and its original ZIP."
        if (
            not self.candidate or self.candidate.archive_sha256 != archive.digest
            or sha256(payload).hexdigest() != archive.digest
            or type(member) is not int or not 1 <= member <= len(archive.parsed)
        ):
            raise ValueError(error)
        review = next((r for r in self.reviews if r.review_id == rid), None)
        match = next((r for r in self.candidate.reviews if r.review_id == rid), None)
        if not review or not match or not any(
            c.criterion_id == cid and member in c.current.members for c in match.scan.checks
        ):
            raise ValueError(error)
        lead = next((item for item in match.recovery if item.member == member), None)
        name, parsed = archive.parsed[member - 1]
        if junit:
            if lead or member not in match.unbound_junit or not parsed or parsed.format != "junit":
                raise ValueError(error)
        elif not lead or not parsed or parsed.format != "manifest":
            raise ValueError(error)
        raw = read_ci_artifact_member(payload, name)
        if sha256(raw).hexdigest() != parsed.artifact_sha256:
            raise ValueError(error)
        return SelectedRecovery(
            member=member, lead=lead, baseline_sha256=review.inputs[-1],
            archive_sha256=archive.digest,
            archive_size=len(payload), report_sha256=parsed.artifact_sha256, payload=raw,
        )

    def worksheet_options(self) -> dict[str, list[str]]:
        """Keep the priority order and exclude decisions requiring inspection only."""
        options: dict[str, list[str]] = {}
        for item in self.items:
            if item.worksheet_eligible:
                options.setdefault(item.review_id, []).append(item.criterion_id)
        return options


def _reasons(
    row: RequirementReview, current: CriterionCIStatus, disputed: bool, saved: SavedSignals,
) -> tuple[str, ...]:
    reasons = []
    if not current.tests:
        reasons.append("No mapped tests")
    if disputed or any(t.status == "unknown" and t.run_ids for t in current.tests):
        reasons.append("Conflicting reports")
    labels = {
        "failed": "Failed", "skipped": "Skipped", "stale": "Other commit",
        "unknown": "Missing result",
    }
    observed = {t.status for t in current.tests if t.status != "unknown" or not t.run_ids}
    reasons.extend(label for status, label in labels.items() if status in observed)
    for flag, reason in (
        (row.mapping_removed, "Mapping removed"),
        (row.changed_job_result, "Job result changed"),
        (row.lost_report_rows, "Earlier observations missing"),
        (row.incomplete_history, "Incomplete attempt history"),
        (row.previous_source_warning or row.reused_source, "Check report sources"),
        (row.reused_report, "Repeated report"),
        (row.archive_check, "Check archive provenance"),
        (row.zero_assertions, "Zero assertions reported"),
    ):
        if flag:
            reasons.append(reason)
    reasons.extend(saved.concerns(row.criterion_id))
    if row.outstanding_verification:
        reasons.append(f"Verify at {row.outstanding_verification.value}")
    if row.recheck and not reasons:
        reasons.append("Recheck verification and earlier results")
    return tuple(reasons)


@dataclass(frozen=True, repr=False)
class _Inspection:
    review: CIReview
    current: CIStatusSnapshot
    previous: CIStatusManifest | None
    rows: tuple[RequirementReview, ...]
    conflicts: set[str]
    can_extend: bool


def _inspect(state: ReviewState, files: Sequence[bytes]) -> _Inspection:
    bundle = state.bundle
    if not (
        bundle and state.criteria_revision.confirmed and bundle.review.can_analyze
        and bundle.review.criteria_source_provenance and 1 <= len(files) <= 2
    ):
        raise ValueError
    conflicts = set()
    previous = None
    if len(files) == 2:
        comparison = compare_ci_status(bundle, files[0], files[1])
        previous = comparison.previous_manifest
        current = comparison.current_snapshot
        inputs = (comparison.previous_sha256, comparison.current_sha256)
        if inputs[0] == inputs[1]:
            raise ValueError
        can_extend = not append_blocker(comparison)
        rows = requirement_reviews(comparison)
        conflicts = {
            cid for item in comparison.conflicting_observations() for cid in item.criterion_ids
        }
    else:
        current = build_ci_status_snapshot(
            bundle, load_ci_status_manifest(files[0]),
            manifest_payload=files[0], source="local-file",
        )
        inputs = (current.manifest_sha256,)
        can_extend = not manifest_append_blocker(bundle, current.manifest)
        rows = manifest_requirement_reviews(
            bundle, current.manifest, current.criteria, manifest_sha256=current.manifest_sha256,
        )
    note = check_decision_note(state, inputs, covers_commit=True)
    accepted = bundle.review.final_acceptance
    review = CIReview(
        review_id=state.review.review_id, head_sha=state.review.head_sha,
        fingerprint=JsonReviewStore.state_fingerprint(state), inputs=inputs,
        final_acceptance=accepted, note_inputs=note.status, checked=len(rows),
    )
    return _Inspection(review, current, previous, rows, conflicts, can_extend)


def _items(
    state: ReviewState, scan: _Inspection, warnings: Mapping[tuple[str, str], set[str]],
) -> list[CIFollowUp]:
    bundle = state.bundle
    current, review = scan.current, scan.review
    saved = SavedSignals.from_bundle(bundle)
    open_checks = verification_plans(bundle)
    decisions = {r.criterion_id: r.decision for r in bundle.resolutions}
    skips = reported_skips(current.manifest, state.review.head_sha)
    statuses = {item.criterion_id: item for item in current.criteria}
    items = []
    for row in scan.rows:
        cid = row.criterion_id
        status = statuses[cid]
        decision = decisions.get(cid)
        reasons = _reasons(row, status, cid in scan.conflicts, saved)
        reasons += tuple(sorted(warnings.get((review.review_id, cid), ())))
        if any(t.test_id in skips and t.status != "skipped" for t in status.tests):
            reasons += ("Skipped in another report",)
        if decision is HumanDecision.CHANGE_REQUIRED:
            reasons += ("Unresolved change request",)
        if not reasons and decision is not None:
            continue
        if not reasons:
            action = "Review requirement"
            reasons = ("Awaiting a human decision",)
        elif review.final_acceptance:
            action = "Revisit acceptance"
        elif decision is not None:
            action = "Recheck decision"
        else:
            action = "Investigate CI"
        items.append(CIFollowUp(
            review_id=review.review_id, criterion_id=cid, action=action, decision=decision,
            reported=status.status, reasons=reasons, lost_report_rows=row.lost_report_rows,
            worksheet_eligible=cid in open_checks and action != "Review requirement",
            test_positions=tuple(
                i for i, t in enumerate(status.tests, 1)
                if t.status != "passed" or t.test_id in skips
            ),
        ))
    return items


def _search_archive(inspections: Sequence[_Inspection], archive: ReportArchive) -> QueueArchive:
    reviews = []
    seen, shared = set(), set()
    for inspection in inspections:
        current, previous = inspection.current.manifest, inspection.previous
        head = inspection.review.head_sha
        # Include removed links and decided requirements even if ordinary triage is empty.
        ids = set(current.expected_tests)
        if previous:
            ids.update(previous.expected_tests)
        scan = scan_parsed(archive, tuple(sorted(ids)), head, current, previous)
        members, incompatible, earlier = set(), set(), set()
        for check in scan.checks:
            members.update(check.current.members)
            incompatible.update(check.current.different_mapping_members)
            if check.previous:
                earlier.update(check.previous.members)
        shared.update(seen & (members | earlier))
        seen.update(members | earlier)
        leads = (
            recovery_leads(archive, current, head, members - incompatible)
            if inspection.can_extend else {}
        )
        # Keep only the summaries. Inspect the selected mapping on demand in the workbench.
        reviews.append(ReviewSearch(
            review_id=inspection.review.review_id, scan=scan.model_copy(update={"details": {}}),
            recovery=tuple(
                MemberRecovery(member=n, **lead.model_dump()) for n, lead in leads.items()
            ),
            unbound_junit=tuple(
                row.member for row in scan.members
                if inspection.can_extend and row.context == "Unverified JUnit"
                and row.member in members
            ),
        ))
    return QueueArchive(
        archive_sha256=archive.digest, reviews=tuple(reviews),
        multiple_reviews=tuple(sorted(shared)),
    )


def ci_queue(
    sources: Mapping[str, ReviewState], reports: Mapping[str, Sequence[bytes]], *,
    archive: ReportArchive | None = None,
) -> CIQueue:
    """Use the same criterion-level comparison as the individual report. Never export test names."""
    if not 1 <= len(sources) <= DISCOVERY_PAGE_SIZE or not reports or reports.keys() - sources:
        raise ValueError("Supply CI manifests for one or more selected reviews.")
    inspections, items, missing = [], [], []
    for key, state in sources.items():
        if key != state.review.review_id:
            raise ValueError("Reload the selected reviews.")
        if key not in reports:
            missing.append(key)
            continue
        try:
            inspections.append(_inspect(state, reports[key]))
        except ValueError:
            raise ValueError(
                f"Choose one or two distinct manifests for {key}. Check the PR, reviewed "
                "commit and confirmed requirements."
            ) from None
    shared = shared_sources([
        ReportSet(
            key=s.review.review_id, head=s.review.head_sha,
            origin=sources[s.review.review_id].review.input_origin,
            current=s.current.manifest, previous=s.previous,
        ) for s in inspections
    ])
    warnings = defaultdict(set)
    for group in shared:
        for use in group.uses:
            if group.across_builds:
                for cid in use.criterion_ids:
                    labels = warnings[use.review_id, cid]
                    labels.add("Shared CI source across builds")
                    if group.different_heads:
                        labels.add("Different commits cited")
            for cid in use.same_build_opposed_criteria:
                warnings[use.review_id, cid].add("Opposing results on the same build")
            for cid in use.opposed_criteria:
                warnings[use.review_id, cid].add("Opposing results across builds")
    for scan in inspections:
        items.extend(_items(sources[scan.review.review_id], scan, warnings))
    items.sort(key=lambda r: (_ORDER.index(r.action), not any(
        reason in r.reasons
        for reason in (
            "Failed", "Conflicting reports", "Mapping removed", "Opposing results across builds",
            "Opposing results on the same build",
        )
    )))
    return CIQueue(
        reviews=tuple(s.review for s in inspections), items=tuple(items),
        without_reports=tuple(missing), shared_sources=shared,
        candidate=_search_archive(inspections, archive) if archive else None,
    )
