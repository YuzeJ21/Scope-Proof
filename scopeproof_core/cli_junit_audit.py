"""Typed, explicit CLI catalog and locked withdrawal of retained JUnit context."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scopeproof_core.importers.junit import MAX_JUNIT_CASES, JUnitWarningCode, junit_warning_codes
from scopeproof_core.reviews.junit_audit import (
    cross_import_outcomes,
    effective_junit_mappings,
    junit_import_status,
    junit_import_withdrawal_event,
    junit_mapping_correction_events,
    mixed_junit_labels,
    withdraw_junit_evidence_import,
)
from scopeproof_core.reviews.junit_correction import correct_junit_mappings
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    MAX_JUNIT_IMPORTS_PER_REVIEW,
    GateVerdict,
    JUnitCaseStatus,
    JUnitCriterionMapping,
    JUnitImportWithdrawalEvent,
    JUnitMappingCorrectionEvent,
    JUnitResultTotals,
    LocalReviewId,
    ReviewState,
)
from scopeproof_core.storage.json_store import JsonReviewStore


class JUnitImportCatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    import_id: LocalReviewId
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mapped_criterion_ids: list[str] = Field(min_length=1)
    status: Literal["active", "withdrawn"]
    withdrawal_event: JUnitImportWithdrawalEvent | None
    original_mappings: list[JUnitCriterionMapping] = Field(min_length=1)
    effective_mappings: list[JUnitCriterionMapping] = Field(min_length=1)
    mapping_correction_events: list[JUnitMappingCorrectionEvent] = Field(max_length=20)


class JUnitImportCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    review_id: LocalReviewId
    state_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    active_analysis_available: bool
    imports: list[JUnitImportCatalogEntry] = Field(max_length=MAX_JUNIT_IMPORTS_PER_REVIEW)
    evidence_boundary: Literal["externally_supplied_non_gating"] = "externally_supplied_non_gating"


class JUnitCaseOutcome(BaseModel, extra="forbid", frozen=True, strict=True):
    case_id: str = Field(pattern=r"^suite-\d{4}-case-\d{4}$")
    criterion_id: str | None
    status: JUnitCaseStatus
    repeated_label_group: int | None = Field(ge=1)
    cross_import_group: int | None = Field(ge=1)
    zero_assertions_reported: bool = Field(default=False, exclude_if=lambda value: value is False)

    @model_validator(mode="after")
    def _check_assertion_marker(self) -> JUnitCaseOutcome:
        if self.zero_assertions_reported and self.status is not JUnitCaseStatus.PASSED:
            raise ValueError("An assertion warning requires a passing case")
        return self


class JUnitReportOutcomes(BaseModel, extra="forbid", frozen=True, strict=True):
    import_id: LocalReviewId
    head_sha: str = Field(pattern=EXACT_HEAD_PATTERN)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    criteria_revision_number: int = Field(ge=1)
    confirmed_criteria_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    totals: JUnitResultTotals
    warning_codes: tuple[JUnitWarningCode, ...] | None = Field(default=None, max_length=5)
    cases: tuple[JUnitCaseOutcome, ...] = Field(min_length=1, max_length=MAX_JUNIT_CASES)

    @model_validator(mode="after")
    def _check_projection(self) -> JUnitReportOutcomes:
        if "pass_without_assertions" not in (self.warning_codes or ()) and any(
            row.zero_assertions_reported for row in self.cases
        ):
            raise ValueError("A marked pass requires the report assertion warning")
        statuses = [row.status for row in self.cases]
        if (
            len({row.case_id for row in self.cases}) != len(statuses)
            or self.totals.passed != statuses.count(JUnitCaseStatus.PASSED)
            or self.totals.failures != statuses.count(JUnitCaseStatus.FAILURE)
            or self.totals.errors != statuses.count(JUnitCaseStatus.ERROR)
            or self.totals.skipped != statuses.count(JUnitCaseStatus.SKIPPED)
        ):
            raise ValueError("Case IDs and results must account for the entire import")
        return self


class JUnitResultView(BaseModel, extra="forbid", frozen=True, strict=True):
    schema_version: Literal["junit-results-v1"] = "junit-results-v1"
    review_id: LocalReviewId
    state_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    active_analysis_available: bool
    imports: tuple[JUnitReportOutcomes, ...] = Field(max_length=MAX_JUNIT_IMPORTS_PER_REVIEW)
    evidence_boundary: Literal["externally_supplied_non_gating"] = "externally_supplied_non_gating"


def _active_results(state: ReviewState) -> JUnitResultView:
    """Only the current locked record supplies assignments. Never emit names or audit text."""
    bundle = state.bundle
    reports = []
    if bundle is not None:
        across = {
            (ref.import_id, ref.case_id): number
            for number, group in enumerate(cross_import_outcomes(bundle), 1) for ref in group
        }
        mappings = bundle.effective_junit_mappings
        active = set(bundle.active_junit_import_ids)
        for item in bundle.junit_evidence_imports:
            if item.import_id not in active:
                continue
            owners = {
                key: m.criterion_id for m in mappings[item.import_id] for key in m.test_case_ids
            }
            repeated = {
                case.test_case_id: number
                for number, group in enumerate(mixed_junit_labels(item.test_cases), 1)
                for case in group
            }
            reports.append(JUnitReportOutcomes(
                import_id=item.import_id, head_sha=item.head_sha, totals=item.totals,
                artifact_sha256=item.artifact_sha256,
                warning_codes=junit_warning_codes(item.parser_warnings),
                criteria_revision_number=item.criteria_revision_number,
                confirmed_criteria_sha256=item.confirmed_criteria_sha256,
                cases=tuple(JUnitCaseOutcome(
                    case_id=case.test_case_id, criterion_id=owners.get(case.test_case_id),
                    status=case.status, repeated_label_group=repeated.get(case.test_case_id),
                    zero_assertions_reported=case.zero_assertions_reported,
                    cross_import_group=across.get((item.import_id, case.test_case_id)),
                ) for case in item.test_cases),
            ))
    return JUnitResultView(
        review_id=state.review.review_id,
        state_fingerprint=JsonReviewStore.state_fingerprint(state),
        active_analysis_available=bundle is not None, imports=tuple(reports),
    )


class JUnitWithdrawalMutationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    review_id: LocalReviewId
    record: str
    state_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    event: JUnitImportWithdrawalEvent
    verdict: GateVerdict
    final_acceptance: bool
    evidence_boundary: Literal["externally_supplied_non_gating"] = "externally_supplied_non_gating"


class JUnitCorrectionMutationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    review_id: LocalReviewId
    record: str
    state_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    event: JUnitMappingCorrectionEvent
    verdict: GateVerdict
    final_acceptance: bool
    evidence_boundary: Literal["externally_supplied_non_gating"] = "externally_supplied_non_gating"


def _junit_imports(args: argparse.Namespace) -> int:
    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load(args.review_id) as state:
        if state.review.review_id != args.review_id:
            raise ValueError("saved filename and JUnit audit owner differ")
        if args.results:
            print(_active_results(state).model_dump_json())
            return 0
        bundle = state.bundle
        catalog = JUnitImportCatalog(
            review_id=state.review.review_id,
            state_fingerprint=store.state_fingerprint(state),
            active_analysis_available=bundle is not None,
            imports=[
                JUnitImportCatalogEntry(
                    import_id=item.import_id,
                    artifact_sha256=item.artifact_sha256,
                    mapped_criterion_ids=[
                        mapping.criterion_id
                        for mapping in effective_junit_mappings(bundle, item.import_id)
                    ],
                    original_mappings=[x.model_copy(deep=True) for x in item.criterion_mappings],
                    effective_mappings=effective_junit_mappings(bundle, item.import_id),
                    mapping_correction_events=junit_mapping_correction_events(
                        bundle, item.import_id,
                    ),
                    status=junit_import_status(bundle, item.import_id),
                    withdrawal_event=junit_import_withdrawal_event(bundle, item.import_id),
                )
                for item in bundle.junit_evidence_imports
            ]
            if bundle is not None
            else [],
        )
        print(catalog.model_dump_json())
    return 0


def _withdraw_junit(args: argparse.Namespace) -> int:
    store = JsonReviewStore(Path(args.storage_dir))

    def transition(state):
        if state.review.review_id != args.review_id:
            raise ValueError("saved filename and JUnit audit owner differ")
        return withdraw_junit_evidence_import(
            state,
            import_id=args.import_id,
            reviewer=args.reviewer,
            reason=args.reason,
            expected_state_fingerprint=args.expected_state_fingerprint,
        )

    state, path = store.mutate(args.review_id, transition)
    assert state.bundle is not None
    result = JUnitWithdrawalMutationMetadata(
        review_id=state.review.review_id,
        record=str(path),
        state_fingerprint=store.state_fingerprint(state),
        event=state.bundle.junit_import_events[-1],
        verdict=state.bundle.gate.verdict,
        final_acceptance=state.review.final_acceptance,
    )
    print(result.model_dump_json())
    return 0


def _correct_junit(args: argparse.Namespace) -> int:
    store = JsonReviewStore(Path(args.storage_dir))
    grouped: dict[str, list[str]] = {}
    for selection in args.map:
        if selection.count("=") != 1:
            raise ValueError("JUnit correction --map must be CRITERION=CASE")
        criterion, case_id = [part.strip() for part in selection.split("=", 1)]
        grouped.setdefault(criterion, []).append(case_id)
    mappings = [JUnitCriterionMapping(criterion_id=criterion, test_case_ids=sorted(cases))
                for criterion, cases in sorted(grouped.items())]

    def transition(state):
        if state.review.review_id != args.review_id:
            raise ValueError("saved filename and JUnit correction owner differ")
        return correct_junit_mappings(
            state, import_id=args.import_id, criterion_mappings=mappings,
            reviewer=args.reviewer, reason=args.reason,
            expected_state_fingerprint=args.expected_state_fingerprint,
            confirm_whole_import=args.confirm_whole_import,
        )

    state, path = store.mutate(args.review_id, transition)
    result = JUnitCorrectionMutationMetadata(
        review_id=state.review.review_id, record=str(path),
        state_fingerprint=store.state_fingerprint(state),
        event=state.bundle.junit_import_events[-1], verdict=state.bundle.gate.verdict,
        final_acceptance=state.review.final_acceptance,
    )
    print(result.model_dump_json())
    return 0


def register_junit_audit_commands(commands: argparse._SubParsersAction) -> None:
    catalog = commands.add_parser(
        "junit-imports", help="Describe retained active-analysis JUnit imports"
    )
    catalog.add_argument("review_id")
    catalog.add_argument("--storage-dir", default=".scopeproof/reviews")
    catalog.add_argument(
        "--results", action="store_true",
        help="Show active case outcomes and current links without test names or audit text. "
        "Label groups flag differing results and cannot establish retries.",
    )
    catalog.set_defaults(handler=_junit_imports)
    withdraw = commands.add_parser(
        "withdraw-junit", help="Audit withdrawal of one whole saved import"
    )
    withdraw.add_argument("review_id")
    withdraw.add_argument("--storage-dir", default=".scopeproof/reviews")
    withdraw.add_argument("--import-id", required=True)
    withdraw.add_argument("--reviewer", required=True)
    withdraw.add_argument("--reason", required=True)
    withdraw.add_argument("--expected-state-fingerprint", required=True)
    withdraw.set_defaults(handler=_withdraw_junit)
    correction = commands.add_parser(
        "correct-junit-mappings", help="Audit replacement mappings of one saved active import"
    )
    correction.add_argument("review_id")
    correction.add_argument("--storage-dir", default=".scopeproof/reviews")
    correction.add_argument("--import-id", required=True)
    correction.add_argument("--map", action="append", required=True, metavar="CRITERION=CASE")
    correction.add_argument("--reviewer", required=True)
    correction.add_argument("--reason", required=True)
    correction.add_argument("--expected-state-fingerprint", required=True)
    correction.add_argument("--confirm-whole-import", action="store_true")
    correction.set_defaults(handler=_correct_junit)
