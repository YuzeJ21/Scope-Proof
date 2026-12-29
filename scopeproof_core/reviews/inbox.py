"""Compact follow-up signals from validated local records, independent of live CI."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from scopeproof_core.presentation import FINAL_ACCEPTANCE_BLOCKER_GUIDANCE
from scopeproof_core.reviews.junit_audit import (
    ActiveJUnitResult,
    JUnitCaseReference,
    active_junit_results,
    repeated_label_passes,
)
from scopeproof_core.reviews.lifecycle import (
    below_required_manual_verification_ids,
    final_acceptance_blockers,
)
from scopeproof_core.schemas.models import HumanDecision, HumanResolution, ReviewBundle, ReviewState


class InboxAction(StrEnum):
    REVISIT = "Revisit acceptance"
    RECHECK = "Recheck evidence"
    BLOCKED = "Resolve blockers"
    DECIDE = "Review requirements"
    CONFIRM = "Confirm criteria"
    ANALYZE = "Run analysis"
    FINAL = "Review final decision"
    RECORDED = "Acceptance recorded"


class SavedWork(BaseModel):
    """Navigation hints only. Exclude requirement text, actors, notes and evidence bodies."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    action: InboxAction
    reason: str = Field(min_length=1)
    criterion_id: str | None = Field(default=None, pattern=r"^AC-\d{2,}$")
    awaiting: StrictInt = Field(default=0, ge=0)
    rechecks: StrictInt = Field(default=0, ge=0)


def follow_up_reason(record: HumanResolution, *, below_required: bool) -> str:
    if record.decision is HumanDecision.MANUALLY_VERIFIED:
        if not record.runtime_evidence_id:
            return "No observation linked to manual verification"
        if below_required:
            return "Recorded observation below the required level"
    if record.decision is HumanDecision.CHANGE_REQUIRED:
        return "Change requested"
    if record.decision is HumanDecision.REJECTED_FINDING:
        return "Finding rejected"
    return ""


@dataclass(frozen=True)
class SavedSignals:
    """Use the same active assignments and cautions inside and outside a review."""

    imports: dict[str | None, list[ActiveJUnitResult]]
    repeated: dict[str, tuple[JUnitCaseReference, ...]]
    below: set[str]
    conflicts: set[str]

    @classmethod
    def from_bundle(cls, bundle: ReviewBundle) -> SavedSignals:
        imports: dict[str | None, list[ActiveJUnitResult]] = defaultdict(list)
        for group in active_junit_results(bundle):
            if group.first_issue or group.report_check:
                imports[group.criterion_id].append(group)
        return cls(
            imports, repeated_label_passes(bundle),
            set(below_required_manual_verification_ids(bundle)),
            {f.criterion_id for f in bundle.findings if f.contradictions},
        )

    def concerns(self, cid: str) -> list[str]:
        groups = self.imports.get(cid, ())
        reasons = []
        if cid in self.conflicts:
            reasons.append("Recorded contradiction")
        if any(group.counts_differ for group in groups):
            reasons.append("Check JUnit report totals")
        if any(group.zero_assertion_cases for group in groups):
            reasons.append("Saved JUnit pass with zero assertions")
        if any(group.unknown_zero_case for group in groups):
            reasons.append("Check assertion counts in the saved JUnit report")
        if any(group.failures for group in groups):
            reasons.append("Saved JUnit failure")
        if any(group.errors for group in groups):
            reasons.append("Saved JUnit error")
        if any(group.skipped for group in groups):
            reasons.append("Saved JUnit skip")
        if cid in self.repeated:
            reasons.append("Check repeated JUnit label")
        return reasons


def saved_work(state: ReviewState) -> SavedWork:
    """Project a validated record. A recorded decision can still warrant inspection."""
    if not state.criteria_revision.confirmed:
        return SavedWork(action=InboxAction.CONFIRM, reason="Confirm the current requirements")
    bundle = state.bundle
    if not bundle or not bundle.criteria:
        return SavedWork(action=InboxAction.ANALYZE, reason="Reload the source for analysis")

    signals = SavedSignals.from_bundle(bundle)
    decisions = {r.criterion_id: r for r in bundle.resolutions}
    blockers = set(bundle.gate.blocking_criteria)
    ids = sorted((c.criterion_id for c in bundle.criteria), key=lambda cid: cid not in blockers)
    awaiting = [cid for cid in ids if cid not in decisions]
    concerns = {}
    for cid in ids:
        decision = decisions.get(cid)
        reasons = signals.concerns(cid)
        if decision and (reason := follow_up_reason(decision, below_required=cid in signals.below)):
            reasons.insert(0, reason)
        if reasons:
            concerns[cid] = " · ".join(reasons)
    accepted = state.review.final_acceptance
    unassigned = signals.imports.get(None)
    target = None
    if concerns or unassigned:
        action = InboxAction.REVISIT if accepted else InboxAction.RECHECK
        target = next(iter(concerns), None)
        reason = concerns.get(target, "")
        if unassigned:
            reason = " · ".join(filter(None, (reason, "Inspect unassigned JUnit results")))
    elif blockers or awaiting:
        action = InboxAction.REVISIT if accepted else (
            InboxAction.BLOCKED if blockers else InboxAction.DECIDE
        )
        target = next((cid for cid in ids if cid in blockers), None) if blockers else awaiting[0]
        reason = "Blocking requirement" if blockers else "Awaiting a human decision"
    elif accepted:
        action, reason = InboxAction.RECORDED, "Check for changes before relying on this record"
    elif missing := final_acceptance_blockers(state):
        action = InboxAction.BLOCKED
        reason = FINAL_ACCEPTANCE_BLOCKER_GUIDANCE.get(missing[0], "Inspect unmet prerequisites")
    else:
        action, reason = InboxAction.FINAL, "Inspect the evidence before deciding on acceptance"
    return SavedWork(
        action=action, reason=reason, criterion_id=target, awaiting=len(awaiting),
        rechecks=sum(cid in decisions for cid in concerns),
    )
