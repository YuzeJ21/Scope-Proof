"""Navigation and a read-only summary of the validated workbench view."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import streamlit as st

from scopeproof_core.presentation import review_status_label
from scopeproof_core.reviews.ci_status import CriterionCIStatus, summarize_ci_follow_up
from scopeproof_core.reviews.comparison import ReviewComparison
from scopeproof_core.schemas.models import ReviewBundle, ReviewInputOrigin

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


def render_dashboard(
    bundle: ReviewBundle, *, statuses: Sequence[CriterionCIStatus] | None,
    comparison: ReviewComparison | None, pending: bool, conflict: bool,
    unresolved: list[str], blockers: list[str],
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
        st.markdown(f"[Supplied CI tests](#verification) · {_reported_ci(statuses)}")
        if comparison is not None:
            st.markdown(
                f"[Compared reviews](#re-review-comparison) · "
                f"{len(comparison.changed_finding_statuses)} changed findings · "
                f"{len(comparison.changed_human_resolutions)} changed decisions · "
                f"{len(comparison.criteria_requiring_decision_review)} to revisit"
            )
        if pending:
            st.caption("Pending changes are excluded. Submit or discard drafts before export.")
        elif blockers:
            st.markdown(
                f"**Next** · [Inspect {blockers[0]}](#3-decision-progress) "
                "and its supporting evidence. "
                f"{len(blockers)} blocking {'criterion' if len(blockers) == 1 else 'criteria'}."
            )
        elif unresolved:
            st.markdown(
                f"**Next** · [Review {unresolved[0]}](#review-{unresolved[0].lower()}) "
                "before recording final acceptance."
            )
        elif not bundle.review.final_acceptance:
            st.markdown("**Next** · [Check the acceptance requirements](#final-review-acceptance).")
        else:
            st.markdown("**Next** · [Inspect or download the report](#6-summary-and-export).")
        if bundle.review.input_origin is ReviewInputOrigin.CONSTRUCTED_DEMO and not pending:
            st.caption(
                "Practice with the sample · Inspect candidate lines and missing evidence, "
                "then open Report and download HTML. A report can show outstanding work."
            )
