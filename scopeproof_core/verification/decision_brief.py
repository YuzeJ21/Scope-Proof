"""Gather current evidence for a human explanation. Never generate a resolution."""

from collections.abc import Callable
from textwrap import indent

from pydantic import BaseModel, Field

from scopeproof_core.gates.validation import validated_review_bundle
from scopeproof_core.presentation import linked_verification_level
from scopeproof_core.reviews.inbox import SavedSignals, follow_up_reason
from scopeproof_core.reviews.reference_audit import active_references
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    EvidenceLevel,
    FindingStatus,
    HumanDecision,
    IngestionState,
    ReviewBundle,
)
from scopeproof_core.verification.plan import (
    CheckLead,
    external_verification_steps,
    saved_junit_checks,
)


class DecisionBrief(BaseModel, frozen=True, extra="forbid"):
    """Read-only facts for the current revision, separate from a reviewer-authored note."""

    review_id: str = Field(min_length=1)
    revision: int = Field(gt=0)
    head: str = Field(pattern=EXACT_HEAD_PATTERN)
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    requirement: str = Field(min_length=1)
    required: EvidenceLevel
    status: FindingStatus
    found: EvidenceLevel
    decision: HumanDecision | None
    accepted: bool
    blocking: bool
    observations: tuple[str, ...]
    missing: tuple[str, ...]
    contradictions: tuple[str, ...]
    leads: tuple[CheckLead, ...]
    selected: tuple[CheckLead, ...]
    junit: tuple[str, ...]
    unassigned: bool
    ci: str | None
    follow_up: tuple[str, ...]

    def text(self) -> str:
        lines = [
            f"Decision brief · {self.criterion_id}",
            f"Review {self.review_id} · Criteria revision {self.revision}",
            f"Reviewed commit · {self.head}",
            "Confirmed requirement", indent(self.requirement, "  "),
            "Recorded decision · " + (self.decision.value if self.decision else "None"),
            "Final acceptance recorded" if self.accepted else "No final acceptance recorded",
            *self.observations,
        ]
        if self.blocking:
            lines.append("This requirement blocks the saved gate.")
        if self.follow_up:
            lines.extend(("", "What needs attention", *self.follow_up))
        lines.extend((
            "",
            f"Finding · {self.status.value} · {self.found.value} · Required {self.required.value}",
            *(f"Finding gap · {indent(gap, '  ').lstrip()}" for gap in self.missing),
            *(f"Recorded contradiction · {indent(c, '  ').lstrip()}" for c in self.contradictions),
            "Static sources only. These lines do not show execution.",
        ))
        if self.decision == HumanDecision.REJECTED_FINDING:
            lines.append("Reviewer rejected this finding. Its citations are excluded.")
        elif not self.leads:
            lines.append("No cited source in the saved finding.")
        for lead in self.leads:
            lines.extend((lead.label(), *lead.cautions))
        if self.selected:
            lines.append("Reviewer-selected context · Leaves the finding unchanged.")
            for lead in self.selected:
                lines.extend((lead.label(), *lead.cautions))
        if self.junit:
            lines.extend(("", "Saved JUnit · External results for this requirement", *self.junit))
        if self.unassigned:
            lines.append("Unassigned JUnit issues in this review. Check mappings separately.")
        lines.extend((
            "", "CI supplied for inspection now. Its use in any earlier decision is unknown."
            if self.ci else "No CI inputs supplied for this inspection.",
            *([self.ci] if self.ci else []),
            "", "Reviewer question · Which evidence do you rely on, what remains uncertain, "
            "and what would change your decision?",
            "Write your own reasons. This brief leaves decisions and the gate unchanged.",
        ))
        return "\n".join(lines)


def decision_brief(
    bundle: ReviewBundle, cid: str, *, recheck: Callable[[str], str] | None = None,
) -> DecisionBrief:
    bundle = validated_review_bundle(bundle)
    review = bundle.review
    criterion = next((c for c in bundle.criteria if c.criterion_id == cid), None)
    finding = next((f for f in bundle.findings if f.criterion_id == cid), None)
    if (
        not criterion or not finding or not review.criteria_confirmed
        or bundle.criteria_revision_number == "unknown" or not review.criteria_source_provenance
        or review.ingestion_state != IngestionState.COMPLETE
        or review.skipped_files or review.ingestion_warnings
    ):
        raise ValueError("Choose a confirmed requirement with a complete saved analysis.")
    record = next((r for r in bundle.resolutions if r.criterion_id == cid), None)
    decision = record.decision if record else None
    signals = SavedSignals.from_bundle(bundle)
    follow_up = signals.concerns(cid)
    observations = []
    level = criterion.required_evidence_level
    linked = None
    if record:
        if reason := follow_up_reason(record, below_required=cid in signals.below):
            follow_up.insert(0, reason)
        if decision == HumanDecision.ACCEPTED_EXCEPTION:
            follow_up.append("Review the recorded exception and whether it still applies.")
        if record.observation_id:
            item = next((r for r in bundle.runtime_evidence if record.matches_observation(r)), None)
            if not item or item.head_sha != review.head_sha:
                raise ValueError("Check the saved observation against the reviewed commit.")
            if record.change_observation_id:
                label = "Change request observation · No verification credit"
            else:
                label = "Linked human verification"
                linked = linked_verification_level(record)
            observations.append(
                f"{label} · {item.runtime_evidence_id} · {item.evidence_level.value} · "
                f"{item.timestamp.isoformat()} · Limitations recorded {len(item.limitations)}"
            )
    if linked is None or linked.rank < level.rank:
        follow_up.extend(external_verification_steps(level))

    cited = set(finding.evidence_ids) if decision != HumanDecision.REJECTED_FINDING else set()
    return DecisionBrief(
        review_id=review.review_id, revision=bundle.criteria_revision_number, head=review.head_sha,
        criterion_id=cid, requirement=criterion.text, required=level, status=finding.status,
        found=finding.evidence_level, decision=decision, accepted=review.final_acceptance,
        blocking=cid in bundle.gate.blocking_criteria, observations=tuple(observations),
        missing=tuple(finding.missing_evidence), contradictions=tuple(finding.contradictions),
        leads=tuple(
            CheckLead.from_source(item) for item in bundle.evidence
            if item.criterion_id == cid and item.evidence_id in cited
            and item.commit_sha == review.head_sha
        ),
        selected=tuple(
            CheckLead.from_source(ref) for ref in active_references(bundle)
            if ref.criterion_id == cid and ref.head_sha == review.head_sha
        ),
        junit=tuple(saved_junit_checks(bundle, include_passes=True).get(cid, ())),
        unassigned=bool(signals.imports.get(None)), ci=recheck(cid) if recheck else None,
        follow_up=tuple(follow_up),
    )
