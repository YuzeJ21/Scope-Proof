"""Follow one requirement across selected saved snapshots without assuming continuity."""

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.criteria_comparison import changed_criterion_fields
from scopeproof_core.reviews.reference_audit import active_references
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    EvidenceLevel,
    EvidenceSourceScope,
    EvidenceType,
    FindingStatus,
    LocalReviewId,
    ReviewInputOrigin,
    ReviewState,
)
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.review_handoff import (
    MAX_HANDOFF_BYTES,
    HandoffCriterion,
    HandoffRecord,
    ReviewHandoff,
)
from scopeproof_core.verification.decision_brief import DecisionBrief, decision_brief
from scopeproof_core.verification.reassessment import compare_for_rechecks

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class BuildCheck(_Record):
    review_id: LocalReviewId
    state_fingerprint: _Digest
    head_sha: str
    revision: int = Field(gt=0)
    criteria_revision_sha256: _Digest
    recorded_final_acceptance: bool
    same_id: HandoffCriterion | None
    decision_at: datetime | None
    changed_fields: tuple[str, ...]
    other_wording_matches: tuple[HandoffCriterion, ...]
    comparison: Literal["anchor", "requirements_only", "analysis", "unavailable"]
    changes: tuple[str, ...]


class RequirementTrace(_Record):
    format: Literal["scopeproof-requirement-comparison-v1"] = "scopeproof-requirement-comparison-v1"
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    pr_number: int = Field(gt=0)
    input_origin: ReviewInputOrigin
    anchor: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    builds: tuple[BuildCheck, ...] = Field(min_length=2, max_length=DISCOVERY_PAGE_SIZE)
    excluded: tuple[LocalReviewId, ...]
    guidance: str = (
        "Compare each saved record with the chosen anchor. Order is not chronology. "
        "IDs may be reused. Identical wording under a different ID is a lead only. "
        "Requirements-only comparisons cannot establish evidence changes. No decisions "
        "transfer. Recheck live source and temporary CI inputs separately."
    )

    def export(self) -> str:
        raw = self.model_dump_json(indent=2)
        if len(raw.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("Comparison exceeds 1 MiB. Choose fewer records.")
        return raw


def _same_pr(left: HandoffRecord, right: HandoffRecord) -> bool:
    return (
        left.repository.casefold() == right.repository.casefold()
        and left.pr_number == right.pr_number and left.input_origin == right.input_origin
    )


def trace_anchors(packet: ReviewHandoff) -> tuple[HandoffRecord, ...]:
    active = [r for r in packet.records if r.criteria and r.criteria_confirmed]
    return tuple(
        r for r in active if any(o.review_id != r.review_id and _same_pr(r, o) for o in active)
    )


def _require_current(packet: ReviewHandoff, sources: Mapping[str, ReviewState]) -> None:
    if set(sources) != {r.review_id for r in packet.records} or any(
        JsonReviewStore.state_fingerprint(sources[r.review_id]) != r.state_fingerprint
        for r in packet.records
    ):
        raise ValueError("Reload the selected saved reviews before comparing requirements.")


def trace_requirement(
    packet: ReviewHandoff, sources: Mapping[str, ReviewState], anchor: str, cid: str,
) -> RequirementTrace:
    _require_current(packet, sources)
    chosen = next((r for r in trace_anchors(packet) if r.review_id == anchor), None)
    if chosen is None or not (target := sources[anchor].bundle):
        raise ValueError("Select two confirmed analyses of the same PR and input origin.")
    definition = next((c for c in target.criteria if c.criterion_id == cid), None)
    if definition is None:
        raise ValueError("Select a requirement in the anchor review.")
    builds = []
    excluded = []
    for record in sorted(packet.records, key=lambda r: (r.review_id != anchor, r.review_id)):
        bundle = sources[record.review_id].bundle
        if not bundle or not record.criteria_confirmed or not _same_pr(record, chosen):
            excluded.append(record.review_id)
            continue
        checks = {c.criterion_id: c for c in record.criteria}
        same = next((c for c in bundle.criteria if c.criterion_id == cid), None)
        decisions = {r.criterion_id: r for r in bundle.resolutions}
        comparison = "anchor"
        changes = ()
        if record.review_id != anchor:
            try:
                brief = compare_for_rechecks(bundle, target)
            except ValueError:
                comparison = "unavailable"
            else:
                comparison = brief.scope
                changes = next((r.reasons for r in brief.changes if r.criterion_id == cid), ())
        builds.append(BuildCheck(
            review_id=record.review_id, head_sha=record.head_sha,
            state_fingerprint=record.state_fingerprint, revision=record.criteria_revision_number,
            criteria_revision_sha256=record.criteria_revision_sha256,
            recorded_final_acceptance=record.recorded_final_acceptance,
            same_id=checks.get(cid),
            decision_at=decisions[cid].timestamp if cid in decisions else None,
            changed_fields=tuple(changed_criterion_fields(same, definition)) if same else (),
            other_wording_matches=tuple(
                checks[c.criterion_id] for c in bundle.criteria
                if c.criterion_id != cid and c.text == definition.text
            ),
            comparison=comparison, changes=changes,
        ))
    return RequirementTrace(
        repository=chosen.repository, pr_number=chosen.pr_number, input_origin=chosen.input_origin,
        anchor=anchor, criterion_id=cid, builds=tuple(builds), excluded=tuple(excluded),
    )


class CitationComparison(_Record):
    position: int = Field(gt=0)
    kind: EvidenceType
    scope: EvidenceSourceScope
    reviewer_selected: bool
    excerpt: str | None = Field(default=None, exclude=True, repr=False)
    cautions: int = Field(ge=0)
    other_position: int | None = Field(gt=0)
    comparison: Literal[
        "Same excerpt", "Different excerpt", "No matching location", "Ambiguous location",
    ]


class EvidenceSide(_Record):
    review_id: LocalReviewId
    fingerprint: _Digest
    head: str
    revision: int = Field(gt=0)
    criteria_revision_sha256: _Digest
    check: HandoffCriterion
    final_acceptance: bool
    decision_at: datetime | None
    finding: FindingStatus
    found: EvidenceLevel
    blocking: bool
    missing_count: int = Field(ge=0)
    contradictions: int = Field(ge=0)
    citations: tuple[CitationComparison, ...]
    linked_observation: bool
    unassigned_junit_issues: bool
    local: DecisionBrief | None = Field(default=None, exclude=True, repr=False)


class EvidencePair(_Record):
    format: Literal["scopeproof-selected-evidence-v1"] = "scopeproof-selected-evidence-v1"
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    pr_number: int = Field(gt=0)
    input_origin: ReviewInputOrigin
    anchor: EvidenceSide
    other: EvidenceSide
    changed_fields: tuple[str, ...]
    guidance: str = (
        "Two independently selected checks. Neither ID nor wording establishes continuity. "
        "Positions refer to finding citations followed by reviewer-selected context on each "
        "side. Only matching paths, line ranges, source kinds, scopes and roles are compared. "
        "An absent citation does not establish removal. Static excerpts cannot show execution. "
        "Inspect saved JUnit and human observations separately. No decision transfers."
    )

    def export(self) -> str:
        raw = self.model_dump_json(indent=2)
        if len(raw.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("The selected evidence comparison exceeds 1 MiB.")
        return raw


def _locations(state: ReviewState, brief: DecisionBrief) -> dict[tuple, list[tuple[int, str]]]:
    """Align citations only by saved location. IDs and file order can differ across analyses."""
    bundle = state.bundle
    excerpts = {
        (False, e.evidence_id): e.excerpt for e in bundle.evidence
        if e.criterion_id == brief.criterion_id and e.commit_sha == brief.head
    }
    excerpts.update({
        (True, ref.reference_id): ref.excerpt for ref in active_references(bundle)
        if ref.criterion_id == brief.criterion_id and ref.head_sha == brief.head
    })
    positions = {}
    for n, lead in enumerate((*brief.leads, *brief.selected), 1):
        selected = n > len(brief.leads)
        slot = (lead.path, lead.start, lead.end, lead.kind, lead.scope, selected)
        positions.setdefault(slot, []).append((n, excerpts[selected, lead.locator_id]))
    return positions


def _side(
    record: HandoffRecord, state: ReviewState, brief: DecisionBrief, own: dict, other: dict,
) -> EvidenceSide:
    cid = brief.criterion_id
    check = next(c for c in record.criteria if c.criterion_id == cid)
    decision = next((r for r in state.bundle.resolutions if r.criterion_id == cid), None)
    citations = []
    leads = (*brief.leads, *brief.selected)
    for slot, members in own.items():
        matches = other.get(slot, [])
        for position, excerpt in members:
            other_position = None
            if not matches:
                label = "No matching location"
            elif len(matches) != 1 or len(members) != 1:
                label = "Ambiguous location"
            else:
                other_position, text = matches[0]
                label = "Same excerpt" if excerpt == text else "Different excerpt"
            lead = leads[position - 1]
            citations.append(CitationComparison(
                position=position, kind=lead.kind, scope=lead.scope,
                reviewer_selected=position > len(brief.leads), cautions=len(lead.cautions),
                other_position=other_position, comparison=label, excerpt=excerpt,
            ))
    return EvidenceSide(
        review_id=brief.review_id, fingerprint=record.state_fingerprint, head=brief.head,
        revision=brief.revision, criteria_revision_sha256=record.criteria_revision_sha256,
        check=check, final_acceptance=brief.accepted,
        decision_at=decision.timestamp if decision else None, finding=brief.status,
        found=brief.found, blocking=brief.blocking, missing_count=len(brief.missing),
        contradictions=len(brief.contradictions), linked_observation=bool(brief.observations),
        unassigned_junit_issues=brief.unassigned,
        citations=tuple(sorted(citations, key=lambda c: c.position)), local=brief,
    )


def compare_selected_checks(
    packet: ReviewHandoff, sources: Mapping[str, ReviewState],
    anchor: str, cid: str, other: str, other_cid: str,
) -> EvidencePair:
    """Inspect two explicit choices without relabeling requirements or joining their evidence."""
    _require_current(packet, sources)
    eligible = {r.review_id: r for r in trace_anchors(packet)}
    if (
        anchor == other or anchor not in eligible or other not in eligible
        or not _same_pr(eligible[anchor], eligible[other])
    ):
        raise ValueError("Choose two distinct saved analyses of the same PR and input origin.")
    left, right = sources[anchor], sources[other]
    a, b = decision_brief(left.bundle, cid), decision_brief(right.bundle, other_cid)
    first = next(c for c in left.bundle.criteria if c.criterion_id == cid)
    second = next(c for c in right.bundle.criteria if c.criterion_id == other_cid)
    x, y = _locations(left, a), _locations(right, b)
    return EvidencePair(
        repository=eligible[anchor].repository, pr_number=eligible[anchor].pr_number,
        input_origin=eligible[anchor].input_origin,
        anchor=_side(eligible[anchor], left, a, x, y),
        other=_side(eligible[other], right, b, y, x),
        changed_fields=tuple(changed_criterion_fields(first, second)),
    )
