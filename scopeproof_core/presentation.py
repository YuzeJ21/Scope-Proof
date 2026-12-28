"""Honest, UI-independent labels for deterministic acceptance coverage."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.gates.validation import validated_review_bundle
from scopeproof_core.reviews.lifecycle import (
    FinalAcceptanceBlocker,
    below_required_manual_verification_ids,
)
from scopeproof_core.schemas.models import (
    CriterionRetrievalDiagnostic,
    EvidenceLevel,
    EvidenceSourceScope,
    EvidenceType,
    Finding,
    FindingStatus,
    GateVerdict,
    HumanDecision,
    HumanResolution,
    ReviewBundle,
)

if TYPE_CHECKING:
    from scopeproof_core.reviews.comparison import EvidenceReference

FINAL_ACCEPTANCE_BLOCKER_GUIDANCE = {
    FinalAcceptanceBlocker.ANALYSIS_REQUIRED: (
        "Confirm criteria and run analysis before recording final acceptance."
    ),
    FinalAcceptanceBlocker.CRITERIA_CONFIRMATION_REQUIRED: (
        "Confirm the criteria and their source before recording final acceptance."
    ),
    FinalAcceptanceBlocker.INCOMPLETE_INGESTION: (
        "The reviewed source is incomplete. Reload the pull request and run a confirmed analysis."
    ),
    FinalAcceptanceBlocker.CHECKS_FAILING: (
        "Observed GitHub checks are failing. Review them on the pull request, "
        "then check the current head."
    ),
    FinalAcceptanceBlocker.CHECKS_PENDING: (
        "Observed GitHub checks are pending. Wait for them to finish, then check the current head."
    ),
    FinalAcceptanceBlocker.CHECKS_UNAVAILABLE: (
        "Passing GitHub checks could not be confirmed. Check the current head when results "
        "are available."
    ),
    FinalAcceptanceBlocker.CHANGED_FILE_INVENTORY_UNAVAILABLE: (
        "The changed-file inventory is unavailable. Check the current head and run "
        "a new confirmed analysis."
    ),
    FinalAcceptanceBlocker.UNRESOLVED_FILE_SCOPE: (
        "Changed-file scope is unresolved. Review the uncited files and record their scope "
        "or obtain criterion evidence."
    ),
    FinalAcceptanceBlocker.CRITERION_DECISIONS_REQUIRED: (
        "Review criteria without a decision or marked Change required or Rejected finding "
        "before recording final acceptance."
    ),
    FinalAcceptanceBlocker.UNLINKED_MANUAL_VERIFICATION: (
        "Record external verification at the required level for criteria with unlinked "
        "manual verification."
    ),
}


class EvidenceStatus(StrEnum):
    """Candidate or reviewer state without implying criterion satisfaction."""

    STRONG_CANDIDATE = "strong_candidate"
    WEAK_CANDIDATE = "weak_candidate"
    NO_CANDIDATE = "no_candidate"
    ANALYSIS_INCOMPLETE = "analysis_incomplete"
    REVIEWER_VERIFIED = "reviewer_verified"
    VERIFICATION_NEEDS_REVIEW = "verification_needs_review"
    REJECTED = "rejected"


class CriterionCoverageRow(BaseModel):
    """Validated human-facing view of one criterion's current coverage."""

    model_config = ConfigDict(extra="forbid")

    criterion_id: str = Field(min_length=1)
    criterion_text: str = Field(min_length=1)
    source: str = Field(min_length=1)
    priority: str = Field(min_length=1)
    evidence_status: EvidenceStatus
    evidence_types: list[str]
    reviewer_decision: str = Field(min_length=1)
    candidate_count: int = Field(ge=0)
    concern: str = Field(min_length=1)


_FINDING_STATUS = {
    FindingStatus.EVIDENCE_FOUND: EvidenceStatus.STRONG_CANDIDATE,
    FindingStatus.PARTIAL: EvidenceStatus.WEAK_CANDIDATE,
    FindingStatus.MISSING: EvidenceStatus.NO_CANDIDATE,
    FindingStatus.NEEDS_REVIEW: EvidenceStatus.ANALYSIS_INCOMPLETE,
    FindingStatus.ACCEPTED: EvidenceStatus.REVIEWER_VERIFIED,
    FindingStatus.ACCEPTED_EXCEPTION: EvidenceStatus.REVIEWER_VERIFIED,
}

_REVIEW_STATUS = {
    GateVerdict.READY: "Review complete",
    GateVerdict.CONDITIONAL: "Accepted with exceptions",
    GateVerdict.BLOCKED: "Action required",
    GateVerdict.NEEDS_REVIEW: "Review incomplete",
}


def _label(value: str) -> str:
    return value.replace("_", " ").capitalize()


def comparison_candidate_label(reference: EvidenceReference) -> str:
    """Describe the recorded static source independently of any reported execution."""
    scope = (
        "Changed file" if reference.source_scope is EvidenceSourceScope.CHANGED_FILE
        else "Unchanged file"
    )
    is_test = reference.evidence_type is EvidenceType.TEST
    kind = "Test source" if is_test else _label(reference.evidence_type.value)
    limit = "This citation does not show a test run" if is_test else "Static evidence only"
    return f"{kind} · {reference.evidence_level.value} · {scope} · {limit}"


def evidence_status_label(
    finding: Finding,
    resolution: HumanResolution | None = None,
    *,
    required: EvidenceLevel | None = None,
) -> EvidenceStatus:
    """Return the current presentation status without rewriting static evidence."""

    if resolution is not None:
        if resolution.decision is HumanDecision.MANUALLY_VERIFIED:
            level = linked_verification_level(resolution)
            if level is None or (required is not None and level.rank < required.rank):
                return EvidenceStatus.VERIFICATION_NEEDS_REVIEW
            return EvidenceStatus.REVIEWER_VERIFIED
        if resolution.decision is HumanDecision.REJECTED_FINDING:
            return EvidenceStatus.REJECTED
    return _FINDING_STATUS[finding.status]


def review_status_label(verdict: GateVerdict) -> str:
    """Translate an internal deterministic gate into reviewer-owned language."""

    return _REVIEW_STATUS[verdict]


def candidate_selection_text(diagnostic: CriterionRetrievalDiagnostic) -> str:
    """Disclose a recorded selection bound without inferring historical counts."""
    if diagnostic.eligible_candidate_count is None:
        return "Candidate selection completeness was not recorded for this review."
    return (
        f"{diagnostic.accepted_candidate_count} of {diagnostic.eligible_candidate_count} "
        "candidates passing search filters shown; "
        f"{diagnostic.omitted_candidate_count} omitted during selection "
        f"(limit: {diagnostic.candidate_limit})."
    )


def evidence_status_text(status: EvidenceStatus) -> str:
    """Return sentence-case evidence language for human-facing surfaces."""

    return status.value.replace("_", " ").capitalize()


def manual_verification_warnings(bundle: ReviewBundle) -> tuple[str, ...]:
    """Qualify the recorded gate without applying new evidence or exposing runtime details."""
    below = below_required_manual_verification_ids(bundle)
    unlinked = sorted(
        r.criterion_id for r in bundle.resolutions
        if r.decision is HumanDecision.MANUALLY_VERIFIED and not r.runtime_evidence_id
    )
    messages = []
    if below:
        messages.append(
            "Previously recorded manual verification is below the required evidence level for "
            + ", ".join(below) + ". E4 requires explicit human acceptance for the reviewed commit."
        )
    if unlinked:
        messages.append(
            "Manual verification has no linked runtime record for " + ", ".join(unlinked)
            + ". Reconfirm verification on the reviewed commit."
        )
    return tuple(messages)


VERIFICATION_LOCK_GUIDANCE = "To replace recorded verification, revoke final acceptance first."


def verification_recheck_action(required: EvidenceLevel, *, final_acceptance: bool) -> str:
    """Existing acceptance locks the verification editor until an explicit revocation."""
    action = (
        VERIFICATION_LOCK_GUIDANCE if final_acceptance else
        "Recheck the required level and link a current observation to reconfirm verification."
    )
    if required is EvidenceLevel.E4:
        return "E4 requires explicit human acceptance for the reviewed commit. " + action
    return action


def linked_verification_level(resolution: HumanResolution | None) -> EvidenceLevel | None:
    """Only current decisions linked to a validated runtime record supply a level."""
    if resolution is None or resolution.runtime_evidence_id is None:
        return None
    return resolution.claimed_evidence_level


def verification_level_label(level: EvidenceLevel | None, required: EvidenceLevel) -> str:
    if level is None:
        return ""
    if level.rank < required.rank:
        return f"{level.value} (below required {required.value})"
    return level.value


def criterion_coverage_rows(bundle: ReviewBundle) -> list[CriterionCoverageRow]:
    """Build stable presentation rows from a revalidated review bundle."""

    bundle = validated_review_bundle(bundle)
    finding_by_id = {finding.criterion_id: finding for finding in bundle.findings}
    resolution_by_id = {
        resolution.criterion_id: resolution for resolution in bundle.resolutions
    }
    evidence_by_id = {item.evidence_id: item for item in bundle.evidence}
    rows: list[CriterionCoverageRow] = []
    for criterion in bundle.criteria:
        finding = finding_by_id[criterion.criterion_id]
        resolution = resolution_by_id.get(criterion.criterion_id)
        evidence_types = sorted(
            {
                _label(evidence_by_id[evidence_id].evidence_type.value)
                for evidence_id in finding.evidence_ids
            }
        )
        rows.append(
            CriterionCoverageRow(
                criterion_id=criterion.criterion_id,
                criterion_text=criterion.text,
                source=_label(criterion.criterion_source.value),
                priority=_label(criterion.priority.value),
                evidence_status=evidence_status_label(
                    finding, resolution, required=criterion.required_evidence_level
                ),
                evidence_types=evidence_types,
                reviewer_decision=(
                    _label(resolution.decision.value) if resolution else "Unresolved"
                ),
                candidate_count=len(finding.evidence_ids),
                concern=finding.reason,
            )
        )
    return rows
