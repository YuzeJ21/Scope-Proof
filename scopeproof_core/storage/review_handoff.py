"""Bounded local review handoffs. Returned summaries are comparison inputs only."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scopeproof_core.reviews.inbox import SavedSignals, follow_up_reason
from scopeproof_core.reviews.junit_audit import ActiveJUnitResult
from scopeproof_core.reviews.lifecycle import FinalAcceptanceBlocker, final_acceptance_blockers
from scopeproof_core.reviews.resolution_history import (
    acceptance_order_warning,
    current_recheck_warnings,
)
from scopeproof_core.schemas.models import (
    CheckState,
    EvidenceLevel,
    HumanDecision,
    LocalReviewId,
    ReviewInputOrigin,
    ReviewState,
)
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.storage.discovery import (
    DISCOVERY_PAGE_SIZE,
    MAX_DISCOVERY_RECORD_BYTES,
    SavedReviewMetadata,
    saved_review_metadata,
)
from scopeproof_core.storage.json_store import JsonReviewStore

MAX_HANDOFF_BYTES = 1024 * 1024
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_CriterionId = Annotated[str, Field(pattern=r"^AC-\d{2,}$")]
_Count = Annotated[int, Field(ge=0)]
_SCOPE = (
    "Selected local records only. Each head stands alone. Check live changes and temporary "
    "CI evidence separately. Recorded decisions do not establish current release readiness."
)


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class ReportIssue(_Row):
    import_id: LocalReviewId
    artifact_sha256: _Digest
    failures: _Count
    errors: _Count
    skipped: _Count
    counts_differ: bool
    check_assertions: bool


class HandoffCriterion(_Row):
    criterion_id: _CriterionId
    required_level: EvidenceLevel
    decision: HumanDecision | None
    follow_up: tuple[str, ...]
    report_issues: tuple[ReportIssue, ...]


class HandoffRecord(SavedReviewMetadata):
    input_origin: ReviewInputOrigin
    criteria_revision_sha256: _Digest
    recorded_final_acceptance: bool
    saved_check_state: CheckState
    prerequisites: tuple[FinalAcceptanceBlocker, ...]
    cautions: tuple[str, ...]
    unassigned_reports: tuple[ReportIssue, ...]
    criteria: tuple[HandoffCriterion, ...]

    @model_validator(mode="after")
    def unique_checks(self):
        if len({c.criterion_id for c in self.criteria}) != len(self.criteria):
            raise ValueError("Repeated requirement in handoff")
        return self


class ReviewHandoff(_Row):
    format: Literal["scopeproof-review-handoff-v1"]
    scope: Literal[_SCOPE]
    records: tuple[HandoffRecord, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)

    @model_validator(mode="after")
    def unique_records(self):
        if len({r.review_id for r in self.records}) != len(self.records):
            raise ValueError("Repeated saved record in handoff")
        return self

    def export(self) -> str:
        text = self.model_dump_json(indent=2) + "\n"
        if len(text.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("Handoff exceeds 1 MiB. Choose fewer saved reviews.")
        return text

    @staticmethod
    def read(payload: bytes) -> "ReviewHandoff":
        if len(payload) > MAX_HANDOFF_BYTES:
            raise ValueError("Handoff exceeds 1 MiB.")
        try:
            require_unique_json_fields(payload, artifact="Review handoff")
            return ReviewHandoff.model_validate_json(payload, strict=True)
        except ValueError:
            raise ValueError("Invalid review handoff. Use the original JSON download.") from None

    def compare(self, payload: bytes) -> "HandoffComparison":
        previous = self.read(payload)
        old = {r.review_id: r for r in previous.records}
        if old.keys() != {r.review_id for r in self.records}:
            raise ValueError("Choose the same saved review IDs as the previous handoff.")
        return HandoffComparison(
            comparisons=tuple(_compare(old[r.review_id], r) for r in self.records),
        )

    def reconcile(self, payload: bytes) -> "HandoffDifferences":
        """Group by PR and origin only. The supplied IDs never select a local record."""
        prior = self.read(payload)
        before = {r.review_id: r for r in prior.records}
        current = {r.review_id: r for r in self.records}
        retained = tuple(
            _compare(before[key], record) for key, record in current.items() if key in before
        )
        added = tuple(r for key, r in current.items() if key not in before)
        omitted = tuple(r for key, r in before.items() if key not in current)
        decisions = {}
        for change in retained:
            if change.changed_checks:
                decisions[change.review_id] = {
                    item.criterion_id: item.decision for item in current[change.review_id].criteria
                    if item.criterion_id in change.changed_checks
                }
        possible = {}
        for earlier in before.values():
            matches = tuple(
                new.review_id for new in added
                if new.repository.casefold() == earlier.repository.casefold()
                and new.pr_number == earlier.pr_number and new.input_origin == earlier.input_origin
            )
            if matches:
                possible[earlier.review_id] = matches
        return HandoffDifferences(
            previous_sha256=sha256(payload).hexdigest(),
            current_sha256=sha256(self.export().encode()).hexdigest(),
            retained=retained, local_decisions=decisions,
            added=tuple(BuildReference.of(r) for r in added),
            omitted=tuple(BuildReference.of(r) for r in omitted), possible_builds=possible,
        )


class RecordComparison(_Row):
    review_id: LocalReviewId
    status: Literal["matches_saved_record", "scope_changed", "record_changed"]
    changed_checks: tuple[_CriterionId, ...] = ()
    recorded_acceptance_differs: bool = False


class HandoffComparison(_Row):
    scope: Literal[
        "Differences from supplied summaries only. Reopen local records for evidence."
    ] = "Differences from supplied summaries only. Reopen local records for evidence."
    comparisons: tuple[RecordComparison, ...]


class BuildReference(_Row):
    review_id: LocalReviewId
    repository: str
    pr_number: int
    input_origin: ReviewInputOrigin
    head_sha: str
    revision: int

    @classmethod
    def of(cls, row: HandoffRecord) -> "BuildReference":
        return cls(
            review_id=row.review_id, repository=row.repository, pr_number=row.pr_number,
            input_origin=row.input_origin, head_sha=row.head_sha,
            revision=row.criteria_revision_number,
        )


class HandoffDifferences(_Row):
    format: Literal["scopeproof-handoff-differences-v1"] = "scopeproof-handoff-differences-v1"
    previous_sha256: _Digest
    current_sha256: _Digest
    retained: tuple[RecordComparison, ...]
    local_decisions: dict[LocalReviewId, dict[_CriterionId, HumanDecision | None]]
    added: tuple[BuildReference, ...]
    omitted: tuple[BuildReference, ...]
    possible_builds: dict[LocalReviewId, tuple[LocalReviewId, ...]]
    guidance: str = (
        "Earlier summaries are unverified. Added and omitted describe selection changes only. "
        "Possible builds share the repository, PR and input origin. This establishes neither "
        "chronology nor equivalent requirements. Omission cannot revoke acceptance. Select "
        "both local records before comparing evidence. Decisions stay on their original build."
    )

    def export(self) -> str:
        raw = self.model_dump_json(indent=2) + "\n"
        if len(raw.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("Handoff differences exceed 1 MiB. Choose fewer reviews.")
        return raw


def scope_changes(a: HandoffRecord, b: HandoffRecord) -> tuple[str, ...]:
    """The same check ID is meaningful only inside the same saved scope."""
    fields = (
        "repository", "pr_number", "head_sha", "input_origin",
        "criteria_revision_sha256", "criteria_revision_number",
    )
    return tuple(name for name in fields if getattr(a, name) != getattr(b, name))


def _compare(old: HandoffRecord, saved: HandoffRecord) -> RecordComparison:
    if old.state_fingerprint == saved.state_fingerprint:
        if old != saved:
            raise ValueError("The handoff disagrees with the saved record it identifies.")
        return RecordComparison(review_id=saved.review_id, status="matches_saved_record")
    acceptance_differs = old.recorded_final_acceptance != saved.recorded_final_acceptance
    if scope_changes(old, saved):
        return RecordComparison(
            review_id=saved.review_id, status="scope_changed",
            recorded_acceptance_differs=acceptance_differs,
        )
    before = {row.criterion_id: row for row in old.criteria}
    now = {row.criterion_id: row for row in saved.criteria}
    return RecordComparison(
        review_id=saved.review_id, status="record_changed",
        changed_checks=tuple(sorted(k for k in before.keys() | now if before.get(k) != now.get(k))),
        recorded_acceptance_differs=acceptance_differs,
    )


def _issues(groups: Sequence[ActiveJUnitResult]) -> tuple[ReportIssue, ...]:
    return tuple(ReportIssue(
        import_id=g.import_id, artifact_sha256=g.artifact_sha256, failures=g.failures,
        errors=g.errors, skipped=g.skipped, counts_differ=g.counts_differ,
        check_assertions=bool(g.zero_assertion_cases or g.unknown_zero_case),
    ) for g in groups)


def _record(state: ReviewState, review_id: str, expected: str | None) -> HandoffRecord:
    metadata = saved_review_metadata(state, review_id)
    if expected is not None and expected != metadata.state_fingerprint:
        raise ValueError("Selected review changed. Reload saved review details.")
    bundle = state.bundle
    rows = []
    unassigned = ()
    if bundle and metadata.criteria_confirmed:
        signals = SavedSignals.from_bundle(bundle)
        unassigned = _issues(signals.imports.get(None, ()))
        decisions = {r.criterion_id: r for r in bundle.resolutions}
        blockers = set(bundle.gate.blocking_criteria)
        for criterion in bundle.criteria:
            cid = criterion.criterion_id
            decision = decisions.get(cid)
            reasons = signals.concerns(cid)
            if cid in blockers:
                reasons.append("Blocking requirement")
            if not decision:
                reasons.append("Awaiting a human decision")
            elif decision.decision == HumanDecision.ACCEPTED_EXCEPTION:
                reasons.append("Inspect recorded exception")
            elif reason := follow_up_reason(decision, below_required=cid in signals.below):
                reasons.append(reason)
            rows.append(HandoffCriterion(
                criterion_id=cid, required_level=criterion.required_evidence_level,
                decision=decision.decision if decision else None, follow_up=tuple(reasons),
                report_issues=_issues(signals.imports.get(cid, ())),
            ))
    warnings = (acceptance_order_warning(state), *current_recheck_warnings(state))
    return HandoffRecord(
        **metadata.model_dump(), input_origin=state.review.input_origin,
        criteria_revision_sha256=sha256(state.criteria_revision.model_dump_json().encode()).hexdigest(),
        recorded_final_acceptance=state.review.final_acceptance,
        saved_check_state=state.review.check_state,
        prerequisites=() if state.review.final_acceptance else final_acceptance_blockers(state),
        cautions=tuple(w for w in warnings if w),
        unassigned_reports=unassigned, criteria=tuple(rows),
    )


def handoff_from_sources(
    sources: Mapping[str, ReviewState], expected: Mapping[str, str] | None = None,
) -> ReviewHandoff:
    """Regenerate the selection from validated local records, including for plan recovery."""
    if expected is not None and sources.keys() != expected.keys():
        raise ValueError("Select the saved records again.")
    records = tuple(_record(
        state, key, expected[key] if expected is not None else None,
    ) for key, state in sources.items())
    return ReviewHandoff(format="scopeproof-review-handoff-v1", scope=_SCOPE, records=records)


@contextmanager
def locked_handoff_sources(
    store: JsonReviewStore, review_ids: Sequence[str], *, expected: Mapping[str, str] | None = None,
) -> Iterator[tuple[ReviewHandoff, dict[str, ReviewState]]]:
    """Load only explicitly selected IDs. Refuse partial or stale exports as a unit."""
    ids = tuple(review_ids)
    if not 1 <= len(ids) <= DISCOVERY_PAGE_SIZE or len(set(ids)) != len(ids):
        raise ValueError(f"Choose 1 to {DISCOVERY_PAGE_SIZE} distinct saved reviews.")
    if expected is not None and set(ids) != expected.keys():
        raise ValueError("Select the saved records again.")
    with store.locked_review_ids(ids):
        try:
            sources = {
                key: store.load(key, max_bytes=MAX_DISCOVERY_RECORD_BYTES) for key in ids
            }
            packet = handoff_from_sources(sources, expected)
        except (ValueError, OSError):
            raise ValueError(
                "A selected record changed or is unavailable within the 1 MiB preview limit. "
                "Reload saved review details and select again."
            ) from None
        yield packet, sources


@contextmanager
def locked_review_handoff(
    store: JsonReviewStore, review_ids: Sequence[str], *, expected: Mapping[str, str] | None = None,
) -> Iterator[ReviewHandoff]:
    """Export only the summary, never the local inputs used to plan checks."""
    with locked_handoff_sources(store, review_ids, expected=expected) as (packet, _):
        yield packet
