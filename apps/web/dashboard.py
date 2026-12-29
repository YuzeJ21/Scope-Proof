"""Navigation and a read-only summary of the validated workbench view."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import streamlit as st

from apps.web.ci_comparison import CIStatusView
from apps.web.junit_audit import JUnitFollowUp
from apps.web.reverification import matches_current_context
from scopeproof_core.presentation import manual_verification_warnings, review_status_label
from scopeproof_core.reviews.ci_status import CriterionCIStatus, summarize_ci_follow_up
from scopeproof_core.reviews.comparison import ReviewComparison
from scopeproof_core.schemas.models import ReviewBundle, ReviewInputOrigin

CI_REVIEW_LINK = "[Review supplied CI](#verification)"
RECHECK_LINK = "[Recheck the flagged decisions](#reviewer-queue)"

_STAGES = (
    ("Requirements", "#1-start-review"),
    ("Evidence", "#5-evidence-matrix"),
    ("Verification", "#verification"),
    ("Decision", "#4-criterion-review"),
    ("Report", "#6-summary-and-export"),
)


def render_navigation(*, analyzed: bool) -> None:
    """Only link to sections present in this render. Never interpolate source text."""
    items = []
    for index, (label, href) in enumerate(_STAGES, 1):
        content = f'<span aria-hidden="true">{index:02d}</span> {label}'
        if analyzed or index == 1:
            items.append(f'<a href="{href}">{content}</a>')
        else:
            items.append(f'<span aria-disabled="true">{content}</span>')
    st.markdown(
        '<nav class="sp-journey" aria-label="Review stages">' + "".join(items) + "</nav>",
        unsafe_allow_html=True,
    )


def render_intake_guide(
    *, has_source: bool, prepared: bool, demo: bool, can_analyze: bool, pending_text: bool,
) -> None:
    render_navigation(analyzed=False)
    if not has_source:
        if prepared:
            st.caption("Reload the matching source before running a new analysis.")
        return
    label = "**Constructed sample**" if demo else "**Next step**"
    if pending_text or not prepared:
        st.markdown(f"{label} · [Prepare the requirements](#requirements-input).")
    elif can_analyze:
        st.markdown(
            f"{label} · [Run analysis](#run-deterministic-analysis) to find code and test "
            "candidates. Then inspect the gaps before recording a decision."
        )
    else:
        st.markdown(
            f"{label} · [Review each draft](#2-confirm-criteria), enter your name or role "
            "in **Confirmed by** and explicitly confirm the set."
        )


def _reported_ci(statuses: Sequence[CriterionCIStatus] | None) -> str:
    if not statuses:
        return "No matching CI history supplied."
    follow_up = summarize_ci_follow_up(statuses)
    counts = Counter(test.status for test in follow_up.tests)
    unmapped = len(follow_up.unmapped_criterion_ids)
    unit = "criterion" if unmapped == 1 else "criteria"
    return (
        f"{counts['failed']} failed · {counts['skipped']} skipped · {counts['unknown']} "
        f"unknown · {counts['stale']} stale · {unmapped} unmapped {unit}."
    )


def _comparison_summary(comparison: ReviewComparison) -> str:
    parts = [
        "[Compared reviews](#re-review-comparison)",
        f"{len(comparison.changed_finding_statuses)} changed findings",
        f"{len(comparison.changed_human_resolutions)} changed decision labels",
        f"{len(comparison.decision_recheck_reasons())} to revisit",
    ]
    context = comparison.decision_context_comparison
    if context:
        count = sum(bool(row.runtime_differences()) for row in context.record_changes)
        if count:
            unit = "requirement" if count == 1 else "requirements"
            parts.append(
                f"[{count} {unit} with changed runtime records or links]"
                "(#recorded-decision-and-runtime-context)"
            )
    cases = sum(
        len(row.case_ids) for artifact in comparison.junit_import_changes
        for row in artifact.active_mapping_changes() or ()
    )
    if cases:
        parts.append(f"{cases} JUnit {'case' if cases == 1 else 'cases'} with a mapping change")
    return " · ".join(parts)


def render_dashboard(
    bundle: ReviewBundle, *, ci_view: CIStatusView | None,
    comparison: ReviewComparison | None, pending: bool, conflict: bool,
    unresolved: list[str], blockers: list[str], queue_count: int,
    junit_follow_up: JUnitFollowUp | None,
) -> None:
    render_navigation(analyzed=True)
    if conflict:
        st.markdown(
            "**Refresh required** · [Resolve the review conflict](#6-summary-and-export) "
            "before using the saved decision."
        )
        return

    with st.container(border=True, key="review_dashboard"):
        origin = (
            "Constructed sample"
            if bundle.review.input_origin is ReviewInputOrigin.CONSTRUCTED_DEMO
            else "Recorded review"
        )
        status = review_status_label(bundle.gate.verdict)
        accepted = "Yes" if bundle.review.final_acceptance else "No"
        st.markdown(f"**{origin}** · {status} · Final acceptance **{accepted}**")
        for message in manual_verification_warnings(bundle):
            st.warning(message)
        # No requirement, repository, commit or result string is rendered as HTML.
        metrics = (
            ("Confirmed criteria", len(bundle.criteria)),
            ("With candidates", sum(bool(f.evidence_ids) for f in bundle.findings)),
            ("With evidence gaps", sum(bool(f.missing_evidence) for f in bundle.findings)),
            ("Awaiting decision", len(unresolved)),
        )
        st.markdown(
            '<dl class="sp-summary">'
            + "".join(f"<div><dt>{title}</dt><dd>{value}</dd></div>" for title, value in metrics)
            + "</dl>",
            unsafe_allow_html=True,
        )
        st.caption(
            "A criterion with code or test candidates may still lack required evidence. "
            f"Recorded workflow checks · {bundle.review.ci_observation.state.value.capitalize()}"
        )
        summary = _reported_ci(ci_view.statuses if ci_view else None)
        if ci_view and (count := ci_view.conflict_count):
            affected = "1 test has" if count == 1 else f"{count} tests have"
            st.warning(
                f"{affected} conflicting pass and failure reports on this commit. "
                "Check the cited runs under Verification."
            )
        if ci_view and ci_view.missing_retests:
            count = len(ci_view.missing_retests)
            affected = "1 earlier failure has" if count == 1 else f"{count} earlier failures have"
            st.warning(f"{affected} no current pass or failure. Check the gaps under Verification.")
        if ci_view and ci_view.previous_warning:
            st.warning(ci_view.previous_warning + " Check the file under Verification.")
        if ci_view and ci_view.mapping_warning:
            st.warning(ci_view.mapping_warning + " Check the comparison under Verification.")
        if ci_view and ci_view.archive_warnings:
            st.warning("ZIP source needs review. Check the uploaded archives under Verification.")
        if ci_view and ci_view.zero_assertion_warning:
            st.warning(ci_view.zero_assertion_warning + " Check the tests in the reviewer queue.")
        if ci_view and ci_view.report_warnings:
            st.warning("Identical CI reports. Check affected requirements in the reviewer queue.")
        if ci_view and ci_view.history.job_changes:
            st.warning("Results differ for one GitHub job. Compare reports under Verification.")
        if ci_view and ci_view.history.source_warnings:
            st.warning(
                "CI attempts share a source link or GitHub job. Check reports under Verification."
            )
        if ci_view and ci_view.history.recovery == "filled":
            st.caption("Only the previous CI input has gaps in its numbered attempts.")
        elif ci_view and ci_view.history.recovery == "unconfirmed":
            st.warning(ci_view.history.guidance)
        elif ci_view and ci_view.history.gaps:
            st.warning("CI attempt history is incomplete. See missing attempts under Verification.")
        if ci_view and ci_view.pending_sources:
            if ci_view.pending_sources.warning:
                st.warning(ci_view.pending_sources.warning)
            summary = f"Source check incomplete · Manifest results only · {summary}"
            st.warning(
                "Resolve or clear the report or link check under Verification to resume "
                "CI downloads and note references."
            )
        elif ci_view and ci_view.pending_rerun:
            saved = "Saved comparison" if len(ci_view.inputs) == 2 else "Saved manifest"
            summary = f"{saved} · Rerun pending confirmation · {summary}"
        elif ci_view and (
            ci_view.conflict_count or ci_view.missing_retests or ci_view.previous_warning
            or ci_view.mapping_warning or ci_view.history.gaps or ci_view.history.source_warnings
            or ci_view.history.job_changes or ci_view.report_warnings or ci_view.archive_warnings
            or ci_view.zero_assertion_warning
        ):
            summary = "Current input · " + summary
        if queue_count:
            unit = "requirement" if queue_count == 1 else "requirements"
            st.markdown(f"[Reviewer queue](#reviewer-queue) · {queue_count} {unit}")
        st.markdown(f"[Supplied CI tests](#verification) · {summary}")
        if junit_follow_up:
            st.warning(f"{junit_follow_up.summary}. Check the original reports.")
        if comparison is not None and matches_current_context(comparison, bundle):
            st.markdown(_comparison_summary(comparison))
        if pending:
            st.caption("Pending changes are excluded. Submit or discard drafts before export.")
        elif blockers:
            first = blockers[0]
            target = "review" if first in unresolved else "recheck"
            st.markdown(
                f"**Next** · [Inspect {first}](#{target}-{first.lower()}) "
                "and its supporting evidence. "
                f"{len(blockers)} blocking {'criterion' if len(blockers) == 1 else 'criteria'}."
            )
        elif unresolved:
            st.markdown(
                f"**Next** · [Review {unresolved[0]}](#review-{unresolved[0].lower()}) "
                "before recording final acceptance."
            )
        elif ci_view and ci_view.review_advisory:
            st.markdown(f"**Next** · {CI_REVIEW_LINK} before relying on this review.")
        elif junit_follow_up:
            follow_up = f" · {RECHECK_LINK}" if queue_count else ""
            st.markdown(f"**Next** · {junit_follow_up.link}{follow_up}.")
        elif queue_count:
            st.markdown(f"**Next** · {RECHECK_LINK}.")
        elif not bundle.review.final_acceptance:
            st.markdown("**Next** · [Check the acceptance requirements](#final-review-acceptance).")
        else:
            st.markdown("**Next** · [Inspect or download the report](#6-summary-and-export).")
        if bundle.review.input_origin is ReviewInputOrigin.CONSTRUCTED_DEMO and not pending:
            st.caption(
                "Practice with the sample · Inspect candidate lines and missing evidence, "
                "then open Report and download HTML. A report can show outstanding work."
            )
