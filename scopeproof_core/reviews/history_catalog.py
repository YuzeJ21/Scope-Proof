"""Descriptive retained-history metadata for explicit, stale-safe handoff."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from scopeproof_core.build_identity import CoreSourceIdentity
from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.reviews.historical_analysis import (
    Fingerprint,
    historical_analysis_fingerprint,
)
from scopeproof_core.reviews.lifecycle import ResolutionEventStatus
from scopeproof_core.reviews.resolution_history import (
    LEGACY_RUNTIME_LINK,
    resolution_history_checks,
)
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    HumanDecision,
    LocalReviewId,
    ReviewState,
)
from scopeproof_core.storage.json_store import JsonReviewStore

HISTORY_CATALOG_BOUNDARY = (
    "Descriptive saved history, not current-head verification or acceptance. Positions refer "
    "only to this saved-state fingerprint. Recorded producer and actor context is asserted, "
    "not authenticated; no export eligibility or new verdict is established."
)


DECISION_BOUNDARY = (
    "Event numbers refer to this saved-state fingerprint. Current means the last recorded "
    "decision for its target in the active revision. Historical heads are unknown. "
    "Recorded decisions and comparisons cannot establish execution or current readiness."
)


class DecisionHistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    event_number: Annotated[StrictInt, Field(gt=0)]
    history_position: Annotated[StrictInt, Field(gt=0)] | None
    criteria_revision_number: Annotated[StrictInt, Field(ge=0)]
    status: ResolutionEventStatus
    recorded_at: datetime
    criterion_id: str | None
    decision: HumanDecision | None
    final_acceptance: StrictBool | None
    checks: dict[str, str]

    @model_validator(mode="after")
    def _target(self) -> DecisionHistoryEntry:
        criterion = self.criterion_id is not None
        if (
            criterion != (self.decision is not None)
            or criterion != (self.final_acceptance is None)
        ):
            raise ValueError("decision outcome must match the recorded target")
        return self


class DecisionHistoryCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    report_kind: Literal["scopeproof_decision_history"]
    schema_version: Literal[1]
    boundary: Literal[DECISION_BOUNDARY]
    review_id: LocalReviewId
    state_fingerprint: Fingerprint
    current_criteria_revision_number: Annotated[StrictInt, Field(gt=0)]
    current_criteria_confirmed: StrictBool
    total_events: Annotated[StrictInt, Field(ge=0)]
    entries: tuple[DecisionHistoryEntry, ...]

    @model_validator(mode="after")
    def _stored_order(self) -> DecisionHistoryCatalog:
        previous = 0
        for entry in self.entries:
            if not previous < entry.event_number <= self.total_events:
                raise ValueError("decision history must preserve saved event order")
            previous = entry.event_number
        return self


def build_decision_history(
    state: ReviewState, *, criterion_id: str | None = None, final_only: bool = False,
    decision_event: int | None = None, expected_state_fingerprint: str | None = None,
) -> DecisionHistoryCatalog:
    """Filter only after deriving comparisons against the complete validated history."""
    state = validated_review_state(state)
    stamp = JsonReviewStore.state_fingerprint(state)
    if expected_state_fingerprint is not None and stamp != expected_state_fingerprint:
        raise ValueError("Saved review changed. Inspect decision history again.")
    if decision_event is not None:
        if expected_state_fingerprint is None:
            raise ValueError("--decision-event requires --expected-state-fingerprint")
        if not 1 <= decision_event <= len(state.resolution_events):
            raise ValueError("No such decision event in this saved review.")
    retained = {
        bundle.criteria_revision_number: index
        for index, bundle in enumerate(state.analysis_history, 1)
        if bundle.criteria_revision_number != "unknown" and bundle.review.can_analyze
    }
    entries = []
    for position, event, status, comparisons in resolution_history_checks(state):
        if decision_event is not None and position != decision_event:
            continue
        if criterion_id is not None and event.criterion_id != criterion_id:
            continue
        criterion = event.criterion_id is not None
        if final_only and criterion:
            continue
        checks = dict(comparisons)
        if (
            criterion and event.decision is HumanDecision.MANUALLY_VERIFIED
            and event.runtime_evidence_id is None
        ):
            checks["Runtime evidence link"] = LEGACY_RUNTIME_LINK
        entries.append(DecisionHistoryEntry(
            event_number=position, history_position=retained.get(event.criteria_revision_number),
            criteria_revision_number=event.criteria_revision_number,
            status=status, recorded_at=event.timestamp, criterion_id=event.criterion_id,
            decision=event.decision if criterion else None,
            final_acceptance=None if criterion else event.final_acceptance, checks=checks,
        ))
    if criterion_id is not None and not entries:
        raise ValueError("No recorded decisions for this criterion.")
    return DecisionHistoryCatalog(
        report_kind="scopeproof_decision_history", schema_version=1, boundary=DECISION_BOUNDARY,
        review_id=state.review.review_id, state_fingerprint=stamp,
        current_criteria_revision_number=state.criteria_revision.number,
        current_criteria_confirmed=state.criteria_revision.confirmed,
        total_events=len(state.resolution_events), entries=tuple(entries),
    )


class HistoricalExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    review_id: LocalReviewId
    history_position: Annotated[StrictInt, Field(gt=0)]
    expected_state_fingerprint: Fingerprint


class RetainedAnalysisEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    history_position: Annotated[StrictInt, Field(gt=0)]
    head_sha: str
    criteria_revision_number: Annotated[StrictInt, Field(gt=0)] | Literal["unknown"]
    criteria_confirmed: StrictBool
    analysis_fingerprint: Fingerprint
    tool_version: str
    ruleset_version: str
    analysis_source_identity: CoreSourceIdentity | None


class RetainedAnalysisCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    report_kind: Literal["scopeproof_retained_analysis_catalog"]
    schema_version: Literal[1]
    boundary: Literal[HISTORY_CATALOG_BOUNDARY]
    review_id: LocalReviewId
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    pr_number: Annotated[StrictInt, Field(gt=0)]
    state_fingerprint: Fingerprint
    current_head_sha: str
    current_criteria_revision_number: Annotated[StrictInt, Field(gt=0)]
    current_criteria_confirmed: StrictBool
    has_active_analysis: StrictBool
    entries: tuple[RetainedAnalysisEntry, ...]

    @model_validator(mode="after")
    def _stored_order(self) -> RetainedAnalysisCatalog:
        if [entry.history_position for entry in self.entries] != list(
            range(1, len(self.entries) + 1)
        ):
            raise ValueError("history catalog positions must be complete and in stored order")
        return self


def build_history_catalog(state: ReviewState) -> RetainedAnalysisCatalog:
    """Describe a validated saved snapshot without computing verdicts or selecting an entry."""
    state = validated_review_state(state)
    return RetainedAnalysisCatalog(
        report_kind="scopeproof_retained_analysis_catalog", schema_version=1,
        boundary=HISTORY_CATALOG_BOUNDARY, review_id=state.review.review_id,
        repository=state.review.repository, pr_number=state.review.pr_number,
        state_fingerprint=JsonReviewStore.state_fingerprint(state),
        current_head_sha=state.review.head_sha,
        current_criteria_revision_number=state.criteria_revision.number,
        current_criteria_confirmed=state.criteria_revision.confirmed,
        has_active_analysis=state.bundle is not None,
        entries=tuple(RetainedAnalysisEntry(
            history_position=position, head_sha=bundle.review.head_sha,
            criteria_revision_number=bundle.criteria_revision_number,
            criteria_confirmed=bundle.review.criteria_confirmed,
            analysis_fingerprint=historical_analysis_fingerprint(bundle),
            tool_version=bundle.review.tool_version, ruleset_version=bundle.review.ruleset_version,
            analysis_source_identity=bundle.review.analysis_source_identity,
        ) for position, bundle in enumerate(state.analysis_history, 1)),
    )
