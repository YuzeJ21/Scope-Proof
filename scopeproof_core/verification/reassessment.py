"""Turn explicit saved comparisons into current check choices, never decisions."""

from collections import Counter, defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.comparison import (
    ComparisonIncompatible,
    ComparisonRejectionReason,
    EvidenceChangeKind,
    EvidenceReference,
    ReviewComparison,
    compare_reviews,
)
from scopeproof_core.reviews.criteria_comparison import (
    RecordedCriteriaDiff,
    analysis_criteria_snapshot,
)
from scopeproof_core.reviews.decision_context_comparison import DecisionContextSnapshot
from scopeproof_core.reviews.scope_comparison import FindingConcerns
from scopeproof_core.schemas.models import HumanDecision, ReviewBundle
from scopeproof_core.verification.plan import verification_plans


class RecheckRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    criterion_id: str
    reasons: tuple[str, ...] = Field(min_length=1)
    previous_decision: HumanDecision | None
    current_decision: HumanDecision | None
    disposition: Literal["Open check", "Inspect separately", "Absent from current requirements"]


class WordingLead(BaseModel, frozen=True, strict=True, extra="forbid"):
    """A changed or absent baseline ID whose literal wording occurs under other IDs."""

    baseline_id: str
    decision: HumanDecision
    id_reused: bool
    target_ids: tuple[str, ...] = Field(min_length=1)
    open_ids: tuple[str, ...]

    def summary(self) -> str:
        label = self.decision.value.replace("_", " ")
        status = "ID reused" if self.id_reused else "ID absent"
        return (
            f"Same wording · Baseline {self.baseline_id} ({label}, {status}) · "
            f"Target {', '.join(self.target_ids)}"
        )


class RecheckBrief(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: Literal["analysis", "requirements_only"]
    previous_review_id: str
    previous_head: str
    previous_revision: int | Literal["unknown"]
    current_review_id: str
    current_head: str
    current_revision: int | Literal["unknown"]
    guidance: str
    changes: tuple[RecheckRow, ...]
    open_checks: tuple[str, ...]
    other_open_checks: tuple[str, ...]
    wording_leads: tuple[WordingLead, ...] = Field(default=(), exclude_if=lambda v: not v)


def matches_current_context(comparison: ReviewComparison, bundle: ReviewBundle) -> bool:
    scope = comparison.file_scope
    context = comparison.decision_context_comparison
    acceptance = comparison.final_acceptance_comparison
    selected = comparison.selected_reference_comparison
    return (
        context is not None and acceptance is not None
        and bundle.review.criteria_source_provenance is not None
        and comparison.current_head_sha == bundle.review.head_sha
        and scope is not None and scope.current.base_sha in (None, bundle.review.base_sha)
        and (
            scope.current.finding_concerns is None
            or scope.current.finding_concerns == FindingConcerns.for_bundle(bundle)
        )
        and (scope.current.inventory is None) == (bundle.review.changed_file_inventory is None)
        and {d.path: d.criterion_id for d in scope.current.latest_decisions} == {
            d.path: d.criterion_id for d in bundle.file_scope_decisions
        }
        and scope.current.finding_evidence_ids == {
            row.criterion_id: sorted(set(row.evidence_ids)) for row in bundle.findings
        }
        and {
            row.current.evidence_id: row.current
            for row in comparison.evidence_changes if row.current is not None
        } == {item.evidence_id: EvidenceReference.from_item(item) for item in bundle.evidence}
        and context.current == DecisionContextSnapshot.from_bundle(bundle)
        and comparison.matches_current_junit(bundle)
        and (selected is None or selected.matches_current_selection(bundle))
        and acceptance.current.recorded_final_acceptance == bundle.review.final_acceptance
    )


def _analysis_changes(comparison: ReviewComparison) -> dict[str, list[str]]:
    """Retain prior decision reasons and include evidence changes on undecided checks."""
    changes: dict[str, list[str]] = defaultdict(list)
    for cid, reasons in comparison.decision_recheck_reasons().items():
        changes[cid].extend(reasons)
    counts: Counter[tuple[str, str]] = Counter()
    for change in comparison.evidence_changes:
        if change.finding_citation_change(comparison.file_scope):
            changes[change.criterion_id].append("Finding citations changed")
        if change.kind == EvidenceChangeKind.UNCHANGED:
            continue
        if change.kind == EvidenceChangeKind.RELOCATED:
            # The comparison also calls a commit-only move a relocation. Keep previous
            # decisions in scope above without marking every undecided line as moved.
            before, after = change.previous, change.current
            ignored = {"commit_sha", "permalink", "evidence_id"}
            if (
                before and after and before.commit_sha != after.commit_sha
                and before.model_dump(exclude=ignored) == after.model_dump(exclude=ignored)
            ):
                continue
        counts[change.criterion_id, change.kind.value] += 1
    for (cid, kind), count in sorted(counts.items()):
        changes[cid].append(f"Static candidates {kind} · {count}")
    for finding in comparison.changed_finding_statuses:
        changes[finding.criterion_id].append("Finding status changed")
    if context := comparison.decision_context_comparison:
        for record in context.record_changes:
            if record.runtime_differences():
                changes[record.criterion_id].append("Runtime evidence changed")
    if references := comparison.selected_reference_comparison:
        for record in references.record_changes:
            reference = record.previous or record.current
            if reference and record.kind != "identical_record":
                changes[reference.criterion_id].append("Selected source references changed")
        for cid in references.lost_active_reference_criteria():
            changes[cid].append("Selected source references changed")
    for cid in comparison.junit_link_summaries():
        changes[cid].append("JUnit mapping changed")
    if comparison.file_scope:
        for cid, labels in comparison.file_scope.finding_concern_changes().items():
            changes[cid].extend(labels)
        for cid in comparison.file_scope.changed_criterion_links():
            changes[cid].append("Linked file scope changed")
    return changes


def distinct_recheck_target(left: ReviewBundle | None, right: ReviewBundle | None) -> bool:
    """Offer pairs from one PR only when the head, base or requirements changed."""
    if left is None or right is None:
        return False
    a, b = left.review, right.review
    if a.repository.casefold() != b.repository.casefold() or a.pr_number != b.pr_number:
        return False
    if a.head_sha != b.head_sha or a.base_sha != b.base_sha:
        return True
    old, new = a.criteria_source_provenance, b.criteria_source_provenance
    if not old or not new:
        return False
    return (
        old.source_uri != new.source_uri or old.source_revision != new.source_revision
        or old.normalized_criteria_sha256 != new.normalized_criteria_sha256
        or old.source_text_sha256 != new.source_text_sha256
    )


def definition_decisions(bundle: ReviewBundle) -> dict[str, HumanDecision]:
    """Only expose decision labels from a confirmed, attributable earlier analysis."""
    if not bundle.review.criteria_confirmed or bundle.review.criteria_source_provenance is None:
        return {}
    return {r.criterion_id: r.decision for r in bundle.resolutions}


def _definition_changes(
    diff: RecordedCriteriaDiff, earlier: dict[str, HumanDecision],
) -> dict[str, list[str]]:
    context = []
    before, after = diff.previous.source_provenance, diff.current.source_provenance
    if before is not None and after is not None:
        if before.source_uri != after.source_uri:
            context.append("Requirements source changed")
        if before.source_revision != after.source_revision:
            context.append("Requirements source revision changed")
    if diff.source_text_changed:
        context.append("Requirements source text changed")
    if diff.previous.head_sha != diff.current.head_sha:
        context.append("Reviewed commit changed")
    rows = diff.criterion_changes
    definitions_unchanged = all(r.kind == "identical" for r in rows)
    reordered = diff.criterion_order_changed
    changes = {}
    for row in rows:
        reasons = []
        if row.kind == "only_current":
            reasons.append("Only in the current requirements")
        elif row.kind == "only_previous":
            reasons.append("Only in the baseline requirements")
        elif row.kind == "fields_changed":
            reasons.append("Changed fields · " + ", ".join(row.changed_fields))
        if reordered and row.previous and row.current and (
            row.previous_position != row.current_position
        ):
            reasons.append("Checklist position changed")
        # A changed source can introduce obligations outside the normalized text.
        # Revisit prior decisions even if another row accounts for the wording change.
        if reasons or definitions_unchanged or row.criterion_id in earlier:
            reasons.extend(context)
        if reasons:
            changes[row.criterion_id] = reasons
    return changes


def _wording_leads(
    comparison: RecordedCriteriaDiff, previous: dict[str, HumanDecision], open_ids: set[str],
) -> tuple[WordingLead, ...]:
    """Return exact text matches only. A shared sentence cannot establish continuity."""
    by_text = defaultdict(list)
    by_id = {}
    for row in comparison.current.criteria:
        by_text[row.text].append(row.criterion_id)
        by_id[row.criterion_id] = row.text
    leads = []
    for row in comparison.previous.criteria:
        cid = row.criterion_id
        if cid not in previous or not row.text.strip() or by_id.get(cid) == row.text:
            continue
        if matches := by_text.get(row.text):
            leads.append(WordingLead(
                baseline_id=cid, decision=previous[cid], id_reused=cid in by_id,
                target_ids=tuple(matches), open_ids=tuple(k for k in matches if k in open_ids),
            ))
    return tuple(leads)


def recheck_brief(
    current: ReviewBundle, comparison: ReviewComparison | RecordedCriteriaDiff,
    *, earlier_decisions: dict[str, HumanDecision] | None = None,
) -> RecheckBrief:
    previous_decisions = {}
    if isinstance(comparison, RecordedCriteriaDiff):
        if comparison.current != analysis_criteria_snapshot(current):
            raise ValueError("The requirements comparison is no longer current.")
        source = comparison.previous
        previous_id, head, revision = source.review_id, source.head_sha, source.revision_number
        if source.confirmed and source.source_provenance is not None:
            previous_decisions = earlier_decisions or {}
            if previous_decisions.keys() - {c.criterion_id for c in source.criteria}:
                raise ValueError("An earlier decision is outside the selected requirements.")
        changes = _definition_changes(comparison, previous_decisions)
        scope = "requirements_only"
        guidance = (
            "Requirements only. Evidence was not compared. Earlier decisions apply to the "
            "earlier definition only. A shared ID does not establish equivalent wording. "
            "Review the current source independently. No decisions or results transfer."
        )
    else:
        if not matches_current_context(comparison, current):
            raise ValueError("The analysis comparison is no longer current.")
        context = comparison.decision_context_comparison
        assert context is not None
        previous_id = context.previous.review_id
        head = context.previous.head_sha
        revision = context.previous.criteria_revision_number
        previous_decisions = {r.criterion_id: r.decision for r in context.previous.resolutions}
        changes = _analysis_changes(comparison)
        scope = "analysis"
        guidance = (
            "Changes between selected records only. Other open checks still need review. "
            "No decision or result transfers between builds."
        )
    plans = verification_plans(current)
    decisions = {row.criterion_id: row.decision for row in current.resolutions}
    ids = [c.criterion_id for c in current.criteria]
    rows = []
    for cid in (*ids, *sorted(changes.keys() - set(ids))):
        if not changes.get(cid):
            continue
        disposition = "Open check" if cid in plans else "Inspect separately"
        if cid not in ids:
            disposition = "Absent from current requirements"
        rows.append(RecheckRow(
            criterion_id=cid, reasons=tuple(dict.fromkeys(changes[cid])),
            previous_decision=previous_decisions.get(cid), current_decision=decisions.get(cid),
            disposition=disposition,
        ))
    return RecheckBrief(
        scope=scope, previous_review_id=previous_id, previous_head=head,
        previous_revision=revision, current_review_id=current.review.review_id,
        current_head=current.review.head_sha, current_revision=current.criteria_revision_number,
        guidance=guidance, changes=tuple(rows),
        open_checks=tuple(row.criterion_id for row in rows if row.criterion_id in plans),
        other_open_checks=tuple(cid for cid in plans if not changes.get(cid)),
        wording_leads=(
            _wording_leads(comparison, previous_decisions, set(plans))
            if isinstance(comparison, RecordedCriteriaDiff) else ()
        ),
    )


def compare_for_rechecks(previous: ReviewBundle, current: ReviewBundle) -> RecheckBrief:
    try:
        comparison = compare_reviews(previous, current)
    except ComparisonIncompatible as error:
        if error.reason not in {
            ComparisonRejectionReason.DIFFERENT_CRITERIA,
            ComparisonRejectionReason.DIFFERENT_CRITERIA_SOURCE,
        }:
            raise
        return recheck_brief(current, RecordedCriteriaDiff(
            previous=analysis_criteria_snapshot(previous),
            current=analysis_criteria_snapshot(current),
        ), earlier_decisions=definition_decisions(previous))
    return recheck_brief(current, comparison)
