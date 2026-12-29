"""Find recorded decisions affected by another explicitly selected saved snapshot."""

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.schemas.models import LocalReviewId, ReviewState
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.review_handoff import (
    MAX_HANDOFF_BYTES,
    HandoffRecord,
    ReportIssue,
    ReviewHandoff,
)
from scopeproof_core.verification.reassessment import RecheckRow, WordingLead, compare_for_rechecks


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class DecisionPair(_Row):
    baseline: LocalReviewId
    target: LocalReviewId
    baseline_accepted: bool
    target_accepted: bool
    scope: Literal["analysis", "requirements_only", "unavailable"]
    guidance: str
    affected: tuple[RecheckRow, ...] = ()
    open_checks: tuple[str, ...] = ()
    target_reports: dict[str, tuple[ReportIssue, ...]]
    wording_leads: tuple[WordingLead, ...] = Field(default=(), exclude_if=lambda v: not v)


class DecisionQueue(_Row):
    format: Literal["scopeproof-reassessment-v1"] = "scopeproof-reassessment-v1"
    guidance: str = (
        "Selected saved records only. Each direction starts from a recorded decision. "
        "Order does not establish chronology. A missing decision does not revoke an earlier "
        "one. Inspect live changes and temporary CI reports separately."
    )
    records: tuple[HandoffRecord, ...]
    comparisons: tuple[DecisionPair, ...]
    unpaired: dict[LocalReviewId, str]

    def export(self) -> str:
        raw = self.model_dump_json(indent=2)
        if len(raw.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("Reassessment exceeds 1 MiB. Choose fewer saved reviews.")
        return raw


def _compare(
    baseline: HandoffRecord, target: HandoffRecord, sources: Mapping[str, ReviewState],
) -> DecisionPair:
    before = sources[baseline.review_id].bundle
    after = sources[target.review_id].bundle
    try:
        if before is None or after is None or baseline.input_origin != target.input_origin:
            raise ValueError
        brief = compare_for_rechecks(before, after)
    except ValueError:
        return DecisionPair(
            baseline=baseline.review_id, target=target.review_id,
            baseline_accepted=baseline.recorded_final_acceptance,
            target_accepted=target.recorded_final_acceptance,
            scope="unavailable", guidance="Cannot compare. Inspect both records separately.",
            target_reports={},
        )
    affected = tuple(row for row in brief.changes if row.previous_decision is not None)
    ids = {row.criterion_id for row in affected}
    reports = {
        row.criterion_id: row.report_issues for row in target.criteria
        if brief.scope == "analysis" and row.criterion_id in ids and row.report_issues
    }
    return DecisionPair(
        baseline=baseline.review_id, target=target.review_id,
        baseline_accepted=baseline.recorded_final_acceptance,
        target_accepted=target.recorded_final_acceptance,
        scope=brief.scope, guidance=brief.guidance, affected=affected,
        open_checks=() if target.recorded_final_acceptance else brief.open_checks,
        target_reports=reports, wording_leads=brief.wording_leads,
    )


def decision_queue(packet: ReviewHandoff, sources: Mapping[str, ReviewState]) -> DecisionQueue:
    """Compare confirmed snapshots within each PR, including changed reports on one commit."""
    records = sorted(
        packet.records, key=lambda r: (r.repository.casefold(), r.pr_number, r.review_id),
    )
    if set(sources) != {r.review_id for r in records} or any(
        JsonReviewStore.state_fingerprint(sources[r.review_id]) != r.state_fingerprint
        for r in records
    ):
        raise ValueError("Saved selection changed. Reload the reviews.")
    pairs = []
    unpaired = {}
    for record in records:
        if not record.criteria_confirmed or not record.has_active_analysis:
            unpaired[record.review_id] = "No active confirmed analysis."
            continue
        others = [
            r for r in records if r.review_id != record.review_id
            and r.repository.casefold() == record.repository.casefold()
            and r.pr_number == record.pr_number and r.criteria_confirmed and r.has_active_analysis
        ]
        if not others:
            unpaired[record.review_id] = "Select another confirmed analysis of this PR."
        elif any(row.decision for row in record.criteria):
            pairs.extend(_compare(record, other, sources) for other in others)
        elif not any(row.decision for other in others for row in other.criteria):
            unpaired[record.review_id] = "No selected confirmed baseline with a recorded decision."
    return DecisionQueue(records=tuple(records), comparisons=tuple(pairs), unpaired=unpaired)
