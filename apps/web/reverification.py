"""Read-only guidance for two explicitly compared analysis snapshots."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Literal

import streamlit as st

from scopeproof_core.presentation import verification_recheck_action
from scopeproof_core.reviews.comparison import (
    EvidenceChangeKind,
    EvidenceReference,
    ReviewComparison,
)
from scopeproof_core.reviews.decision_context_comparison import DecisionContextSnapshot
from scopeproof_core.reviews.lifecycle import below_required_manual_verification_ids
from scopeproof_core.reviews.scope_comparison import FindingConcerns
from scopeproof_core.schemas.models import (
    Criterion,
    EvidenceLevel,
    HumanDecision,
    HumanResolution,
    ReviewBundle,
)


def _decision_label(decision: HumanDecision) -> str:
    return decision.value.replace("_", " ").capitalize()


def _snapshot_lines(
    comparison: ReviewComparison, side: Literal["previous", "current"],
    snapshot: DecisionContextSnapshot,
) -> dict[str, str]:
    candidates = Counter(
        change.criterion_id for change in comparison.evidence_changes
        if getattr(change, side) is not None
    )
    imports = Counter(
        mapping.criterion_id for change in comparison.junit_import_changes
        if (record := getattr(change, side)) is not None and record.status == "active"
        for mapping in record.mappings
    )
    observations = Counter(item.criterion_id for item in snapshot.runtime_evidence)
    decisions = {item.criterion_id: item.decision for item in snapshot.resolutions}
    lines = {}
    for key in snapshot.criterion_ids:
        label = _decision_label(decisions[key]) if key in decisions else "None"
        lines[key] = (
            f"Candidates {candidates[key]} · Active JUnit imports {imports[key]} · "
            f"Runtime records {observations[key]} · Decision {label}"
        )
    return lines


def needs_follow_up(record: HumanResolution, *, below_required: bool) -> bool:
    if record.decision is HumanDecision.MANUALLY_VERIFIED:
        return not record.runtime_evidence_id or below_required
    return record.decision in (HumanDecision.CHANGE_REQUIRED, HumanDecision.REJECTED_FINDING)


def next_check(
    criterion: Criterion, decision: HumanResolution | None, *, below_required: bool,
    final_acceptance: bool = False,
) -> str:
    if decision is None:
        if criterion.required_evidence_level in (EvidenceLevel.E3, EvidenceLevel.E4):
            level = criterion.required_evidence_level.value
            return f"Check for {level} evidence tied to this commit before deciding."
        return "Inspect the current evidence and record a separate decision."
    if decision.decision is HumanDecision.CHANGE_REQUIRED:
        return "Check the requested change against the current implementation."
    if decision.decision is HumanDecision.REJECTED_FINDING:
        return "Revisit the rejected finding and look for alternative evidence."
    if decision.decision is HumanDecision.MANUALLY_VERIFIED:
        if needs_follow_up(decision, below_required=below_required):
            reason = (
                "The linked observation is below the required level."
                if below_required else "No observation is linked to this decision."
            )
            return reason + " " + verification_recheck_action(
                criterion.required_evidence_level, final_acceptance=final_acceptance,
            )
        return "Check the linked observation and its limitations."
    if decision.decision in (HumanDecision.ACCEPTED_EXCEPTION, HumanDecision.NOT_IN_SCOPE):
        return "Check whether the recorded exception still applies."
    return "Check the evidence cited for the current decision."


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


def render_reverification_guide(comparison: ReviewComparison, bundle: ReviewBundle) -> None:
    """Summarize changed commits without inferring freshness, ancestry or gate outcomes."""
    scope = comparison.file_scope
    same_head = comparison.previous_head_sha == comparison.current_head_sha
    if same_head and not (scope and scope.base_changed):
        return
    context = comparison.decision_context_comparison
    acceptance = comparison.final_acceptance_comparison
    if not matches_current_context(comparison, bundle):
        st.info("Reopen both saved analyses to compare their decision records.")
        return

    assert context is not None and acceptance is not None
    resolutions = {item.criterion_id: item for item in context.current.resolutions}
    previous_decisions = set(comparison.criteria_requiring_decision_review)
    pending = previous_decisions.difference(resolutions)
    blockers = set(bundle.gate.blocking_criteria)
    below_required = set(below_required_manual_verification_ids(bundle))
    previous = _snapshot_lines(comparison, "previous", context.previous)
    current = _snapshot_lines(comparison, "current", context.current)
    changes: dict[str, Counter[str]] = defaultdict(Counter)
    for change in comparison.evidence_changes:
        if change.kind is not EvidenceChangeKind.UNCHANGED:
            changes[change.criterion_id][change.kind.value] += 1
    criteria = sorted(bundle.criteria, key=lambda item: (
        item.criterion_id not in blockers, item.criterion_id not in pending,
        item.criterion_id in resolutions,
    ))

    st.markdown("#### What to recheck on this commit")
    if scope and scope.base_changed:
        st.warning("PR base changed. Recheck the diff and prior decisions against the new base.")
        st.text(
            f"Previous base · {scope.previous.base_sha}\nCurrent base · {scope.current.base_sha}"
        )
    st.caption(
        "Baseline decisions and results stay with that review. Snapshot order reflects "
        "your comparison selection. Commit chronology is unverified."
    )
    before = "Yes" if acceptance.previous.recorded_final_acceptance else "No"
    after = "Yes" if acceptance.current.recorded_final_acceptance else "No"
    st.text(
        f"Recorded final acceptance · Baseline {before} → Current {after}\n"
        f"Current decisions · {len(resolutions)} of {len(criteria)} · "
        f"Decisions recorded only on the baseline · {len(pending)}"
    )
    accepted = bundle.review.final_acceptance

    def destination(key: str) -> str:
        decision = resolutions[key]
        if accepted and decision.decision is HumanDecision.MANUALLY_VERIFIED and (
            needs_follow_up(decision, below_required=key in below_required)
        ):
            return "[Review final acceptance](#final-review-acceptance)."
        return f"[Open Criterion Review](#4-criterion-review) and select {key}."

    follow_up = [
        item for item in criteria
        if item.criterion_id in resolutions and needs_follow_up(
            resolutions[item.criterion_id], below_required=item.criterion_id in below_required,
        )
    ]
    if follow_up:
        item = follow_up[0]
        key = item.criterion_id
        decision = resolutions[key]
        action = next_check(
            item, decision, below_required=key in below_required, final_acceptance=accepted,
        )
        st.warning(
            f"Recorded decisions needing follow-up · {len(follow_up)}\n\n"
            f"{key} · {_decision_label(decision.decision)}. {action} "
            f"{destination(key)}"
        )
    first = next((x.criterion_id for x in criteria if x.criterion_id not in resolutions), None)
    if first:
        st.markdown(f"[Recheck {first} on this commit](#review-{first.lower()})")
    with st.expander("Evidence and decision history by requirement"):
        st.caption(
            "Counts describe candidate references, mapped artifacts and recorded observations. "
            "Inspect the cited records below for results and limitations."
        )
        for item in criteria:
            key = item.criterion_id
            st.text(f"{key} · {item.text}")
            st.text(f"Baseline · {previous[key]}\nCurrent · {current[key]}")
            if changes[key]:
                st.caption("Candidate changes · " + ", ".join(
                    f"{count} {kind}" for kind, count in changes[key].items()
                ))
            st.caption(next_check(
                item, resolutions.get(key), below_required=key in below_required,
                final_acceptance=accepted,
            ))
            if key not in resolutions:
                st.markdown(f"[Go to {key} evidence and decision](#review-{key.lower()})")
            else:
                st.markdown(destination(key))
