"""Read-only follow-ups derived from the current review and explicitly supplied evidence."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256

import streamlit as st

from apps.web.ci_comparison import CIStatusView
from apps.web.ci_note import (
    CHECKED_REPORT_GUIDANCE,
    actions_link_column,
    attempt_outcomes,
    ci_input_identity,
    cross_input_conflicts,
    input_labels,
    render_mapping_changes,
    render_reassigned_conflicts,
    reported_test_reason,
)
from apps.web.ci_source import (
    attempt_source_columns,
    inspect_test_source,
    render_attempt_source_context,
)
from apps.web.criteria_comparison import DefinitionBaseline
from apps.web.reverification import matches_current_context, needs_follow_up, next_check
from scopeproof_core.presentation import CriterionCoverageRow, EvidenceStatus, evidence_status_text
from scopeproof_core.reporting.criteria_comparison import export_change_worksheet
from scopeproof_core.reviews.ci_status import CI_STATUS_LABELS
from scopeproof_core.reviews.comparison import ReviewComparison
from scopeproof_core.reviews.criteria_comparison import (
    CriterionRecordChange,
    analysis_criteria_snapshot,
    criteria_snapshot_fingerprint,
)
from scopeproof_core.reviews.junit_audit import (
    ActiveJUnitResult,
    JUnitCaseReference,
    active_junit_results,
    repeated_label_passes,
)
from scopeproof_core.reviews.lifecycle import below_required_manual_verification_ids
from scopeproof_core.reviews.related_source import saved_test_cautions
from scopeproof_core.reviews.selected_reference_comparison import REFERENCE_RECHECK_REASON
from scopeproof_core.schemas.models import HumanDecision, ReviewBundle
from scopeproof_core.verification.plan import VerificationPlan, changed_requirement_check


def queue_context(
    fingerprint: str, reviewer: str, comparison: ReviewComparison | None, view: CIStatusView | None,
    definitions: tuple[DefinitionBaseline, ...],
) -> str:
    """Bind transient controls to the inputs that determined their follow-ups."""
    identity = (
        fingerprint, reviewer.strip(),
        sha256(comparison.model_dump_json(exclude_computed_fields=True).encode()).hexdigest()
        if comparison is not None else None,
        tuple(criteria_snapshot_fingerprint(item.diff.previous) for item in definitions),
        ci_input_identity(view),
    )
    return sha256(json.dumps(identity).encode()).hexdigest()


@dataclass(frozen=True)
class QueueEntry:
    criterion_id: str
    reasons: tuple[str, ...]
    ci: tuple[str, ...]
    changes: tuple[str, ...]
    action: str
    definitions: tuple[tuple[DefinitionBaseline, CriterionRecordChange], ...]
    imports: tuple[ActiveJUnitResult, ...]
    repeated_passes: tuple[JUnitCaseReference, ...]


def _comparison_changes(
    bundle: ReviewBundle, comparison: ReviewComparison | None,
) -> dict[str, list[str]]:
    changes: dict[str, list[str]] = defaultdict(list)
    if comparison is None or not matches_current_context(comparison, bundle):
        return changes
    context = comparison.decision_context_comparison
    assert context is not None
    levels = comparison.cited_level_changes()
    for cid, labels in comparison.decision_recheck_reasons().items():
        changes[cid].extend(labels)
        if cid in levels:
            changes[cid].append(f"Cited static evidence · {levels[cid]}")
    for row in context.record_changes:
        if not (row.previous and row.previous.resolution) and row.runtime_differences():
            changes[row.criterion_id].append("Runtime evidence changed")
    for cid, summaries in comparison.junit_link_summaries().items():
        changes[cid].append("JUnit mapping changed")
        changes[cid].extend(summaries)
    return changes


def _ci_issues(view: CIStatusView | None) -> dict[str, list[str]]:
    issues: dict[str, list[str]] = defaultdict(list)
    if view is None:
        return issues
    disputed = {cid for item in view.disagreements for cid in item.criterion_ids}
    unanswered = {
        cid for item in view.missing_retests
        for cid in (*item.previous_criterion_ids, *item.current_criterion_ids)
    }
    for row in view.statuses:
        cid = row.criterion_id
        if view.pending_sources and view.pending_sources.runs_for(cid):
            issues[cid].append("Attached report differs")
        if view.pending_sources and view.pending_sources.hash_warnings_for(cid):
            issues[cid].append("File hash mismatch")
        if cid in disputed or any(t.status == "unknown" and t.run_ids for t in row.tests):
            issues[cid].append("Conflicting CI results")
        if cid in unanswered:
            issues[cid].append("Earlier failure without a retest")
        if not row.tests:
            issues[cid].append("No mapped CI tests")
        if any(t.status == "unknown" and not t.run_ids for t in row.tests):
            issues[cid].append("Missing CI results")
        for status, label in (
            ("failed", "Failed CI tests"), ("skipped", "Skipped CI tests"),
            ("stale", "Stale CI results"),
        ):
            if any(t.status == status for t in row.tests):
                issues[cid].append(label)
    for cid in view.wording_checks:
        issues[cid].append("Check JUnit wording")
    for cid in view.marker_checks:
        issues[cid].append("Check test markers")
    for cid in {cid for change in view.mapping_changes for cid in change.affected}:
        issues[cid].append("Changed test links")
    for review in view.reviews:
        if review.incomplete_history:
            issues[review.criterion_id].append("Incomplete CI attempt history")
        if review.zero_assertions:
            issues[review.criterion_id].append("JUnit pass with zero assertions")
        if review.changed_job_result:
            issues[review.criterion_id].append("Changed results for the same CI job")
        if review.reused_source:
            issues[review.criterion_id].append("Repeated CI source")
        if review.archive_check:
            issues[review.criterion_id].append("Check ZIP source")
        if review.reused_report:
            issues[review.criterion_id].append("Identical CI reports")
        if review.mapping_removed:
            issues[review.criterion_id].append("CI mapping removed")
    return issues


def queue_entries(
    bundle: ReviewBundle, *, comparison: ReviewComparison | None = None,
    ci_view: CIStatusView | None = None, definitions: tuple[DefinitionBaseline, ...] = (),
) -> tuple[QueueEntry, ...]:
    """Retain one row per affected requirement. Only the saved gate determines blocking."""
    changes = _comparison_changes(bundle, comparison)
    edited: dict[str, list[tuple[DefinitionBaseline, CriterionRecordChange]]] = defaultdict(list)
    if definitions:
        current = analysis_criteria_snapshot(bundle)
        for baseline in definitions:
            if baseline.diff.current == current:
                for change in baseline.diff.criterion_changes:
                    if change.kind in ("fields_changed", "only_current"):
                        edited[change.criterion_id].append((baseline, change))
    ci = _ci_issues(ci_view)
    repeated = repeated_label_passes(bundle)
    imported: dict[str, list[ActiveJUnitResult]] = defaultdict(list)
    for group in active_junit_results(bundle):
        if group.criterion_id is not None and (group.first_issue or group.report_check):
            imported[group.criterion_id].append(group)
    decisions = {d.criterion_id: d for d in bundle.resolutions}
    below = set(below_required_manual_verification_ids(bundle))
    gaps = {f.criterion_id for f in bundle.findings if f.missing_evidence}
    conflicts = {f.criterion_id for f in bundle.findings if f.contradictions}
    blockers = set(bundle.gate.blocking_criteria)
    rows = []
    for criterion in bundle.criteria:
        cid = criterion.criterion_id
        decision = decisions.get(cid)
        reasons = []
        if cid in blockers:
            reasons.append("Blocking")
        if decision is None:
            reasons.append("Awaiting decision")
        elif needs_follow_up(decision, below_required=cid in below):
            reasons.append("Follow-up required")
        elif cid in edited or cid in conflicts or (
            (ci[cid] or changes[cid] or imported[cid] or cid in repeated)
            and decision.decision is not HumanDecision.NOT_IN_SCOPE
        ):
            reasons.append("Recheck decision")
        if cid in edited:
            reasons.append(
                "Definition differs from baseline" if any(c.previous for _, c in edited[cid])
                else "Only in current requirements"
            )
        if cid in conflicts:
            reasons.append("Recorded contradiction")
        if any(group.counts_differ for group in imported[cid]):
            reasons.append("Check JUnit report totals")
        if any(group.zero_assertion_cases for group in imported[cid]):
            reasons.append("Saved JUnit pass with zero assertions")
        if any(group.unknown_zero_case for group in imported[cid]):
            reasons.append("Check assertion counts in the saved JUnit report")
        if any(group.failures for group in imported[cid]):
            reasons.append("Saved JUnit failure")
        if any(group.errors for group in imported[cid]):
            reasons.append("Saved JUnit error")
        if any(group.skipped for group in imported[cid]):
            reasons.append("Saved JUnit skip")
        if cid in repeated:
            reasons.append("Check repeated JUnit label")
        if reasons and cid in gaps:
            reasons.append("Evidence gap")
        if reasons or changes[cid] or ci[cid]:
            rows.append(QueueEntry(
                cid, (*reasons, *changes[cid], *ci[cid]), tuple(ci[cid]), tuple(changes[cid]),
                next_check(
                    criterion, decision, below_required=cid in below,
                    final_acceptance=bundle.review.final_acceptance,
                ), tuple(edited[cid]), tuple(imported[cid]), repeated.get(cid, ()),
            ))
    return tuple(sorted(rows, key=lambda row: row.criterion_id not in blockers))


def _focus(rows: tuple[QueueEntry, ...], bundle: ReviewBundle, context: str) -> list[QueueEntry]:
    if len(rows) < 2:
        return list(rows)
    owner = (bundle.review.review_id, bundle.review.head_sha, bundle.criteria_revision_number)
    if st.session_state.get("review_queue_owner") != owner:
        st.session_state.pop("review_queue_focus", None)
        st.session_state["review_queue_owner"] = owner
    groups = {
        "Priority": lambda r: True,
        "Evidence gaps": lambda r: "Evidence gap" in r.reasons,
        "Awaiting decision": lambda r: "Awaiting decision" in r.reasons,
        "Requirement changes": lambda r: bool(r.definitions),
        "Verification": lambda r: bool(r.ci or r.changes or r.imports or r.repeated_passes),
        "Decision rechecks": lambda r: "Recheck decision" in r.reasons,
    }
    options = [k for k, match in groups.items() if any(map(match, rows))]
    if len(options) == 1:
        return list(rows)
    if st.session_state.get("review_queue_focus") not in options:
        st.session_state.pop("review_queue_focus", None)
    focus = st.radio("Show first", options, key="review_queue_focus", horizontal=True)
    ordered = sorted(rows, key=lambda row: not groups[focus](row))
    if focus != "Verification":
        return ordered
    issues = sorted({issue for row in rows for issue in row.ci})
    if len(issues) < 2:
        return ordered
    selected = st.selectbox(
        "Prioritize a CI issue", issues, index=None, key=f"queue_ci_issue_{context}",
        placeholder="All verification items",
        help="Move affected requirements to the top. Other follow-ups stay visible.",
    )
    if selected not in issues:
        return ordered
    matches = [row for row in ordered if selected in row.ci]
    st.caption(f"{selected} · {len(matches)} of {len(rows)} requirements in the queue")
    for row in matches:
        if "Awaiting decision" not in row.reasons:
            cid = row.criterion_id
            st.markdown(f"[Recheck {cid}](#recheck-{cid.lower()})")
    return sorted(ordered, key=lambda row: selected not in row.ci)


def _inspect_attempts(view: CIStatusView, cid: str, bundle: ReviewBundle, context: str) -> None:
    key = f"queue_ci_{cid}_{context}"
    if not view.inputs or not st.toggle(f"Inspect {cid} CI attempts", key=key):
        return
    tests = _attempt_tables(view, cid, bundle, key)
    if tests:
        inspect_test_source(bundle, tests, key=key, uploaded=view.uploaded_cases)


def render_plan_attempts(
    view: CIStatusView, plan: VerificationPlan, bundle: ReviewBundle, context: str,
) -> None:
    """Keep supplied CI next to the proposed check and out of its copyable instructions."""
    if not view.inputs:
        return
    cid = plan.criterion_id
    st.markdown("**Supplied CI for this check**")
    if view.pending_rerun:
        st.caption("Baseline results only. The new attempt awaits confirmation.")
    for warning in view.archive_warnings:
        st.warning(warning)
    if row := next((item for item in view.local_reviews if item.criterion_id == cid), None):
        st.text(row.next_action)
    _attempt_tables(view, cid, bundle, f"plan_ci_{cid}_{context}", show_source=not plan.rejected)


def _attempt_tables(
    view: CIStatusView, cid: str, bundle: ReviewBundle, key: str, *, show_source: bool = True,
) -> list[str]:
    render_mapping_changes(tuple(row for row in view.mapping_changes if cid in row.affected))
    head = bundle.review.head_sha
    sources = (
        render_attempt_source_context(bundle, view.uploaded_cases)
        if show_source and not view.pending_sources else {}
    )
    if view.pending_sources:
        st.warning("Source check incomplete. Only the manifest results are shown.")
        for warning in view.pending_sources.hash_warnings_for(cid):
            st.text(warning)
        for run in view.pending_sources.runs_for(cid):
            st.text(f"Recheck {run} for {cid} under Verification. The attached results differ.")
    if view.previous_warning:
        st.warning(view.previous_warning)
    st.caption(
        "Reported outcomes in file order. Row numbers restart for each input. "
        "Only results for the reviewed commit count toward the displayed CI result. "
        "A reported pass cannot verify execution or grant acceptance."
    )
    st.text(f"Reviewed commit · {head}")
    sides = input_labels(view.inputs, pending_rerun=view.pending_rerun)
    conflicts = cross_input_conflicts(view)
    tests, runs = [], []
    show_reports = not view.pending_sources and any(item.checked_reports for item in view.inputs)
    for side, source in zip(sides, view.inputs, strict=True):
        st.text(f"{side} input SHA-256 · {source.digest}")
        row = next((item for item in source.criteria if item.criterion_id == cid), None)
        if not row or not row.tests:
            st.caption(f"{side} · No tests mapped to {cid}.")
            continue
        outcomes = attempt_outcomes(source, head, criterion_id=cid)
        for position, test in enumerate(row.tests, 1):
            tests.append({
                "Input": side, "Mapping position": f"{cid} #{position}",
                "Mapped test": test.test_id, "Result": CI_STATUS_LABELS[test.status],
                "Supplying attempts": ", ".join(test.run_ids) or "No result",
                "Attempt outcomes": outcomes[test.test_id],
                "Review": reported_test_reason(test, conflicts),
                **attempt_source_columns(sources, test.test_id, cid),
            })
        for number, (run, commit, url, _) in enumerate(source.runs, 1):
            runs.append({
                "Input": side, "Report row": number, "Attempt": run,
                **(source.report_columns(run) if show_reports else {}),
                **actions_link_column(url),
                "Reported commit": commit, "Source": url,
            })
    if tests:
        st.dataframe(tests, hide_index=True, key=f"{key}_tests")
    if runs:
        if show_reports:
            st.caption(CHECKED_REPORT_GUIDANCE)
        st.dataframe(runs, hide_index=True, key=f"{key}_runs")
    render_reassigned_conflicts(
        view.inputs, sides, conflicts, cid, head, key=key, show_reports=show_reports,
    )
    return list(dict.fromkeys(row["Mapped test"] for row in tests))


def _show_definition(
    baseline: DefinitionBaseline, change: CriterionRecordChange, *,
    worksheet_key: str | None = None,
) -> None:
    diff = baseline.diff
    retained = baseline.historical_decisions is not None
    label = "Retained" if retained else "Baseline"
    st.caption(
        f"{label} revision {diff.previous.revision_number} · "
        f"Current revision {diff.current.revision_number}. "
        "Check the current definition independently of baseline evidence."
    )
    if baseline.historical_decisions and change.criterion_id in baseline.historical_decisions:
        decision = baseline.historical_decisions[change.criterion_id]
        st.caption(
            f"Historical decision · {decision.value.replace('_', ' ').capitalize()} · "
            "Applies only to the earlier definition."
        )
    if change.previous and change.current:
        for field in change.changed_fields:
            label = field.replace("_", " ")
            value = getattr(change.previous, field)
            st.text(f"Baseline {label} · {value if value is not None else 'Unset'}")
            if field != "text":
                value = getattr(change.current, field)
                st.text(f"Current {label} · {value if value is not None else 'Unset'}")
    else:
        st.caption("This requirement ID is absent from this baseline.")
    if check := changed_requirement_check(diff, change):
        st.text(check)
        if worksheet_key and st.toggle(
            f"Prepare a change worksheet · {'Retained' if retained else 'Baseline'} "
            f"revision {diff.previous.revision_number}",
            key=worksheet_key,
            help="Copy cases for both confirmed versions. Earlier wording stays out of "
                 "the assistant request.",
        ):
            sheet = export_change_worksheet(diff, change.criterion_id)
            st.code(sheet, language=None, wrap_lines=True)
    if retained:
        st.markdown("[Compare retained revision](#saved-criteria-revision-changes)")
    else:
        st.markdown("[Compare recorded definitions](#saved-requirements-comparison)")


def render_plan_changes(
    rows: tuple[QueueEntry, ...], plan: VerificationPlan, context: str,
) -> None:
    """Use the queue's validated comparisons without adding old claims to the current plan."""
    selected = next((row for row in rows if row.criterion_id == plan.criterion_id), None)
    if selected and selected.definitions:
        st.markdown("**What changed for this check**")
        for i, (baseline, change) in enumerate(selected.definitions):
            _show_definition(
                baseline, change, worksheet_key=f"change_sheet_{context}_{plan.criterion_id}_{i}",
            )


def render_review_queue(
    bundle: ReviewBundle, *, comparison: ReviewComparison | None, ci_view: CIStatusView | None,
    coverage: dict[str, CriterionCoverageRow], actions: dict[str, str], pending: bool,
    inspect: Callable[[str], None], context: str, definitions: tuple[DefinitionBaseline, ...],
) -> tuple[QueueEntry, ...]:
    rows = queue_entries(
        bundle, comparison=comparison, ci_view=ci_view, definitions=definitions,
    )
    if not rows:
        return ()
    st.markdown("### Reviewer queue")
    unanswered = sum("Awaiting decision" in row.reasons for row in rows)
    st.caption(
        f"Unresolved criteria queue · {unanswered} awaiting a decision · "
        f"{len(rows) - unanswered} recorded decisions to revisit. "
        "Review candidate evidence and record an explicit human decision for each item. "
        "CI and comparison flags do not change the saved gate or acceptance."
    )
    if pending:
        st.info("Save or discard pending edits before opening another requirement.")
    ordered = _focus(rows, bundle, context)
    for row in ordered:
        if "Awaiting decision" in row.reasons:
            cid = row.criterion_id
            st.markdown(f"[Review {cid}](#review-{cid.lower()})")
    findings = {f.criterion_id: f for f in bundle.findings}
    scope = comparison.file_scope if comparison else None
    file_links = scope.changed_criterion_links() if scope else {}
    ci_reviews = {r.criterion_id: r for r in ci_view.local_reviews} if ci_view else {}
    wording = ci_view.wording_checks if ci_view else {}
    markers = ci_view.marker_checks if ci_view else {}
    evidence = {item.evidence_id: item for item in bundle.evidence} if markers else {}
    for row in ordered:
        cid = row.criterion_id
        awaiting = "Awaiting decision" in row.reasons
        with st.container(border=True):
            st.markdown(f"#### {'Review' if awaiting else 'Recheck'} {cid}")
            st.text(coverage[cid].criterion_text)
            st.caption(" · ".join(row.reasons))
            if not awaiting:
                st.caption(f"Recorded decision · {coverage[cid].reviewer_decision}")
            st.caption(f"Candidate evidence: {evidence_status_text(coverage[cid].evidence_status)}")
            for conflict in findings[cid].contradictions:
                st.text(f"Recorded contradiction · {conflict}")
            if "Evidence gap" in row.reasons:
                st.text("Saved analysis · " + " · ".join(findings[cid].missing_evidence))
            for baseline, change in row.definitions:
                _show_definition(baseline, change)
            if REFERENCE_RECHECK_REASON in row.changes:
                st.text(
                    "Compare the original selection and its audit history. Check whether the "
                    "decision still holds without the original reference."
                )
            if row.changes:
                for label, paths in file_links.get(cid, {}).items():
                    st.text(f"{label} · " + ", ".join(paths))
                st.markdown("[Compare saved evidence](#re-review-comparison)")
            for group in row.imports:
                if report_check := group.report_check:
                    st.text(report_check)
            if any(group.first_issue for group in row.imports):
                st.caption(
                    "First case to inspect in each affected import. Open this requirement "
                    "and review Recorded imported JUnit results for the full assignment."
                )
                for group in row.imports:
                    if group.first_issue:
                        st.text(f"{group.import_id} · {group.first_issue}")
            if row.repeated_passes:
                first = row.repeated_passes[0]
                st.text(f"Check reported pass · {first.import_id} · {first.case_id}")
                st.caption(
                    f"Passing cases to check for {cid} · {len(row.repeated_passes)}. "
                    "A matching label has another result. Compare the case IDs and assignments "
                    "under Saved JUnit results before treating these as the same test."
                )
            if ci_view:
                if ci_view.pending_rerun:
                    st.caption("Baseline results only. The new attempt awaits confirmation.")
                if checks := wording.get(cid):
                    test, reason = checks[0]
                    st.text(f"Check this link · {test} · {reason}")
                    if len(checks) > 1:
                        st.caption(f"Inspect {cid} CI attempts for all {len(checks)} checks.")
                if citations := markers.get(cid):
                    test, eid = citations[0]
                    item = evidence[eid]
                    st.text(
                        f"Check declaration · {test} · {eid} · {item.file_path}:{item.line_start}"
                    )
                    for warning in saved_test_cautions(item):
                        st.text(warning)
                    if len(citations) > 1:
                        st.caption(
                            f"Inspect {cid} CI attempts for all {len(citations)} marked matches."
                        )
                _inspect_attempts(ci_view, cid, bundle, context)
            verification_due = (
                coverage[cid].evidence_status is EvidenceStatus.VERIFICATION_NEEDS_REVIEW
            )
            action = actions[cid] if awaiting else row.action
            if row.ci:
                st.markdown("[Inspect supplied CI](#verification)")
                sources = ci_view.pending_sources if ci_view else None
                pending_runs = sources.runs_for(cid) if sources else ()
                hash_warnings = sources.hash_warnings_for(cid) if sources else ()
                for warning in hash_warnings:
                    st.text(warning)
                if pending_runs:
                    st.text(
                        f"Compare {', '.join(pending_runs)} with the saved results under "
                        "Verification before relying on this decision."
                    )
                elif not hash_warnings and (review := ci_reviews.get(cid)):
                    if review.recheck and review.input_transition:
                        st.text(review.input_transition)
                        st.text(review.test_changes)
                    if verification_due and review.recheck:
                        # CI already includes the verification step alongside any run warnings.
                        st.text(review.evidence)
                        action = review.next_action
                    else:
                        st.text(review.next_action)
            st.text(action)
            if row.imports or row.repeated_passes:
                st.markdown("[Inspect saved JUnit results](#final-review-acceptance)")
            elif verification_due and bundle.review.final_acceptance:
                st.markdown("[Review final acceptance](#final-review-acceptance)")
            st.button(
                f"Open {cid} decision controls",
                key=f"{'inspect' if awaiting else 'recheck'}_queue_{cid}", disabled=pending,
                on_click=inspect, args=(cid,),
            )
    return rows
