"""Compare explicit CI inputs using the same projection and export as the CLI."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event

import streamlit as st

from apps.web.deferred_exports import DeferredExportUnavailable, ExportRenderer, deferred_ci_export
from scopeproof_core.presentation import review_status_label
from scopeproof_core.reporting.ci_comparison import (
    CI_CHANGE_GUIDE,
    CONFLICT_GUIDANCE,
    change_label,
    export_ci_comparison_html,
    removed_mapping_guidance,
    requirement_reviews,
    summarize_ci_results,
)
from scopeproof_core.reviews.ci_comparison import (
    CI_COMPARISON_BOUNDARY,
    CIStatusComparison,
    CITestComparison,
    ConflictingObservation,
    compare_ci_status,
)
from scopeproof_core.reviews.ci_continuation import export_ci_continuation
from scopeproof_core.reviews.ci_history import AttemptHistory, comparison_history
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    MAX_CI_STATUS_BYTES,
    CITestStatus,
    CriterionCIStatus,
    criterion_ci_statuses,
)
from scopeproof_core.schemas.models import ReviewBundle

_LEASE_KEY = "ci_comparison_download_expired"
_EXPIRED = (
    "CI comparison expired because the review or an input changed. "
    "Refresh CI status and use the current comparison download."
)
_CHANGES = {
    "added": "Introduced", "removed": "Removed", "changed": "Changed", "unchanged": "Retained",
}


@dataclass(frozen=True)
class CIStatusView:
    # Rebuilt on each render. Comparing files must never rewrite the current input.
    statuses: list[CriterionCIStatus]
    disagreements: tuple[ConflictingObservation, ...] = ()
    missing_retests: tuple[CITestComparison, ...] = ()
    mapping_warning: str = ""
    pending_rerun: bool = False
    history: AttemptHistory = field(default_factory=AttemptHistory)

    @property
    def review_advisory(self) -> str:
        """Point to the most urgent supplied context without changing acceptance eligibility."""
        def affected(ids: set[str]) -> str:
            visible = ", ".join(sorted(ids)[:5])
            return visible if len(ids) <= 5 else f"{visible} and {len(ids) - 5} more"

        disputed = {cid for item in self.disagreements for cid in item.criterion_ids}
        disputed.update(
            row.criterion_id for row in self.statuses
            if any(test.status == "unknown" and test.run_ids for test in row.tests)
        )
        if disputed:
            return f"Disputed results affect {affected(disputed)}."
        failed = {row.criterion_id for row in self.statuses if row.status == "failed"}
        if failed:
            return f"Reported failures affect {affected(failed)}."
        if self.missing_retests:
            earlier = {cid for row in self.missing_retests for cid in row.previous_criterion_ids}
            return f"Earlier failures for {affected(earlier)} have no current pass or failure."
        if self.pending_rerun:
            return "The new attempt is still awaiting confirmation."
        if self.mapping_warning:
            return self.mapping_warning
        if self.history.source_warnings or self.history.recovery == "unconfirmed":
            return self.history.guidance
        if self.history.needs_review:
            return "Check the missing results in the current attempt history."
        gaps = {row.criterion_id for row in self.statuses if row.status != "passed"}
        if gaps:
            return f"Check test mappings and incomplete results for {affected(gaps)}."
        return ""

    @property
    def conflict_count(self) -> int:
        tests = {item.test_id for item in self.disagreements}
        tests.update(
            test.test_id for row in self.statuses for test in row.tests
            if test.status == "unknown" and test.run_ids
        )
        return len(tests)


def retire_ci_comparison_download() -> None:
    """Revoke callbacks already handed to Streamlit before replacing their context."""
    lease = st.session_state.pop(_LEASE_KEY, None)
    if lease is not None:
        lease.set()


def render_ci_comparison(
    bundle: ReviewBundle,
    *,
    current_payload: bytes,
    require_current_manifest: Callable[[ReviewBundle], None],
    widget_suffix: str,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool,
) -> CIStatusView | None:
    if not st.checkbox(
        "Compare with a previous CI manifest", key=f"ci_comparison_mode_{widget_suffix}",
        on_change=retire_ci_comparison_download,
    ):
        return
    st.caption(
        "Current input: the CI status manifest displayed above. "
        "Upload the previous input explicitly."
    )
    previous_upload = st.file_uploader(
        "Previous CI status manifest", type=["json"],
        key=f"ci_comparison_previous_{widget_suffix}", max_upload_size=2,
        help="Upload a JSON manifest up to 1 MiB for the same criteria and reviewed commit.",
        on_change=retire_ci_comparison_download,
    )
    if previous_upload is None:
        return
    if previous_upload.size > MAX_CI_STATUS_BYTES:
        st.error("The previous CI status manifest exceeds the 1 MiB limit.")
        return
    try:
        previous_payload = previous_upload.getvalue()
        comparison = compare_ci_status(bundle, previous_payload, current_payload)
    except (OSError, ValueError):
        st.error(
            "The comparison inputs must be valid CI manifests for this review, "
            "its confirmed criteria and exact reviewed commit."
        )
        return

    def require_current_inputs(authoritative: ReviewBundle) -> None:
        require_current_manifest(authoritative)
        if previous_upload.getvalue() != previous_payload:
            raise DeferredExportUnavailable(_EXPIRED)

    return render_prepared_comparison(
        comparison, require_current_inputs, prepare_download, review_saved=review_saved,
    )


def _result_label(test: CITestStatus | None) -> str:
    if test is None:
        return "Not mapped"
    label = CI_STATUS_LABELS[test.status]
    if test.status == "unknown":
        # The projection cites both sides of a conflict and no runs for a missing result.
        reason = "conflicting results" if test.run_ids else "no result supplied"
        return f"{label} · {reason}"
    return label


def _inspect_conflict(
    comparison: CIStatusComparison, conflicts: tuple[ConflictingObservation, ...],
) -> None:
    """Inspect saved evidence in place without switching or editing an active decision form."""
    bundle = comparison.bundle
    tests = sorted({item.test_id for item in conflicts})
    with st.expander("Review evidence for a disputed test"):
        test = st.selectbox("Inspect disputed test", tests)
        observed = [item for item in conflicts if item.test_id == test]
        affected = {cid for item in observed for cid in item.criterion_ids}
        selected = st.selectbox("Affected requirement", sorted(affected))
        criterion = next(c for c in bundle.criteria if c.criterion_id == selected)
        finding = next(f for f in bundle.findings if f.criterion_id == selected)
        review = next(r for r in requirement_reviews(comparison) if r.criterion_id == selected)
        st.text(f"{selected} · {criterion.text}")
        for item in observed:
            st.text(
                f"{item.side.title()} · {item.run_id} · {CI_STATUS_LABELS[item.outcome]} · "
                f"{', '.join(item.criterion_ids)}"
            )
        st.text(f"Recorded decision · {review.decision} · Gate · {review.gate_effect}")
        st.text(review.evidence)
        for gap in finding.missing_evidence:
            st.text(f"Missing evidence · {gap}")
        if finding.evidence_ids:
            st.caption("Saved candidate references cannot settle a CI dispute.")
            cited = set(finding.evidence_ids)
            st.dataframe([
                {
                    "Candidate ID": item.evidence_id,
                    "Type": item.evidence_type.value,
                    "File": item.file_path,
                    "Lines": f"L{item.line_start}-L{item.line_end}",
                    "Commit": item.commit_sha,
                }
                for item in bundle.evidence if item.evidence_id in cited
            ], hide_index=True)
        st.text(review.next_action)
        if review.awaiting:
            st.markdown(f"[Review {selected} evidence and decision](#review-{selected.lower()})")
        else:
            st.markdown(f"[Open Criterion Review](#4-criterion-review) and select {selected}.")


def render_ci_result_summary(
    comparison: CIStatusComparison, rows: tuple[CITestComparison, ...], *,
    pending_rerun: bool = False,
) -> CIStatusView:
    """Use the same inputs for the evidence summary and the dashboard."""
    conflicts = comparison.conflicting_observations()
    head = comparison.bundle.review.head_sha
    view = CIStatusView(
        statuses=criterion_ci_statuses(comparison.bundle, comparison.current_manifest),
        disagreements=conflicts,
        missing_retests=tuple(row for row in rows if row.missing_retest),
        mapping_warning=removed_mapping_guidance(rows),
        pending_rerun=pending_rerun,
        history=comparison_history(comparison.previous_manifest, comparison.current_manifest, head),
    )
    summary = summarize_ci_results(
        rows, disagreements=conflicts, unmapped=tuple(
            criterion.criterion_id for criterion in comparison.bundle.criteria
            if criterion.criterion_id not in comparison.current_manifest.expected_tests
        ),
    )
    review = comparison.bundle
    status = review_status_label(review.gate.verdict)
    accepted = "Yes" if review.review.final_acceptance else "No"
    st.markdown(f"**Recorded review · {status}** — Final acceptance · **{accepted}** (unchanged)")
    st.text(summary.outcomes)
    st.text(summary.transitions)
    st.text(summary.context)
    for note in view.history.source_warnings:
        st.warning(f"Repeated source · {note}")
    for note in view.history.gaps:
        if view.history.recovery == "filled":
            st.info(f"Earlier gap filled · {note}")
        else:
            st.warning(f"Incomplete attempt history · {note}")
    if view.missing_retests:
        st.warning("Earlier failures without a current result")
        st.dataframe([
            {
                "Earlier failing test": row.test_id,
                "Previous requirements": ", ".join(row.previous_criterion_ids),
                "Failing runs": ", ".join(row.previous.run_ids),
                "Current requirements": ", ".join(row.current_criterion_ids) or "None",
                "Current evidence": row.missing_retest,
                "Current runs": ", ".join(row.current.run_ids) if row.current else "",
            }
            for row in view.missing_retests if row.previous
        ], hide_index=True)
    if conflicts:
        st.warning("Conflicting results on the reviewed commit")
        st.caption(CONFLICT_GUIDANCE)
        st.dataframe([
            {
                "Conflicting test": item.test_id,
                "Requirements": ", ".join(item.criterion_ids),
                "Input": item.side.title(),
                "Reported result": CI_STATUS_LABELS[item.outcome],
                "Run": item.run_id,
                "Source": item.source_url,
            }
            for item in conflicts
        ], hide_index=True)
        _inspect_conflict(comparison, conflicts)
    st.markdown("**What to check next**")
    if view.history.guidance:
        st.text(view.history.guidance)
    for step in summary.next_steps:
        st.text(step)
    st.caption(CI_COMPARISON_BOUNDARY)
    with st.expander("How to read changes and verify inputs"):
        if not conflicts:
            st.caption(CI_CHANGE_GUIDE)
        st.text(f"Reviewed commit · {comparison.bundle.review.head_sha}")
        st.text(f"Previous input SHA-256 · {comparison.previous_sha256}")
        st.text(f"Current input SHA-256 · {comparison.current_sha256}")
    return view


def render_prepared_comparison(
    comparison: CIStatusComparison,
    require_current_inputs: Callable[[ReviewBundle], None],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    *,
    review_saved: bool,
) -> CIStatusView:
    st.subheader("CI context comparison")
    changes = comparison.test_changes()
    view = render_ci_result_summary(comparison, changes)
    # A criterion absent from both manifests has no test row to carry a warning.
    previous, current = (
        ", ".join(
            criterion.criterion_id for criterion in comparison.bundle.criteria
            if criterion.criterion_id not in manifest.expected_tests
        )
        for manifest in (comparison.previous_manifest, comparison.current_manifest)
    )
    if current and previous == current:
        st.warning(f"Neither manifest maps a CI test to {current}.")
    else:
        if current:
            st.warning(f"The current manifest has no CI test mapping for {current}.")
        if previous:
            st.caption(f"The previous manifest has no CI test mapping for {previous}.")
    st.table([
        {
            "Expected test": f"`{row.test_id}`",
            "Context change": (
                change_label(row) if row.change == "changed" else _CHANGES[row.change]
            ),
            "Previous criteria": ", ".join(row.previous_criterion_ids),
            "Current criteria": ", ".join(row.current_criterion_ids),
            "Previous result": _result_label(row.previous),
            "Current result": _result_label(row.current),
            "Previous runs": (
                ", ".join(f"`{run}`" for run in row.previous.run_ids) if row.previous else ""
            ),
            "Current runs": (
                ", ".join(f"`{run}`" for run in row.current.run_ids) if row.current else ""
            ),
        }
        for row in changes
    ], hide_index=True)
    with st.container(key="ci_comparison_runs"):
        st.dataframe([
            {
                "Run assertion": row.run_id, "Context change": _CHANGES[row.change],
                "Previous commit": row.previous.head_sha if row.previous else "",
                "Current commit": row.current.head_sha if row.current else "",
                "Previous source": row.previous.source_url if row.previous else "",
                "Current source": row.current.source_url if row.current else "",
                "Previous outcomes": (
                    json.dumps(row.previous.outcomes, sort_keys=True)
                    if row.previous else "No previous run"
                ),
                "Current outcomes": (
                    json.dumps(row.current.outcomes, sort_keys=True)
                    if row.current else "No current run"
                ),
            }
            for row in comparison.run_changes()
        ], hide_index=True)
    st.caption(
        "Run outcomes are reported assertions. A changed run record can leave the "
        "effective test result unchanged; an empty outcome map is shown as {}."
    )
    if prepare_download is None:
        st.caption("Resolve pending review inputs before downloading the CI comparison.")
        return view

    lease = Event()
    st.session_state[_LEASE_KEY] = lease

    def guarded(renderer: Callable[[CIStatusComparison], str]) -> Callable[[], str]:
        def render(authoritative: ReviewBundle) -> str:
            return renderer(
                compare_ci_status(
                    authoritative, comparison.previous_payload, comparison.current_payload,
                ),
            )
        return deferred_ci_export(
            prepare_download, render, require_inputs=require_current_inputs,
            lease=lease, message=_EXPIRED,
        )

    review = comparison.bundle.review
    filename = (
        f"scopeproof-ci-comparison-pr-{review.pr_number}-{review.head_sha[:12]}-"
        f"{comparison.previous_sha256[:12]}-{comparison.current_sha256[:12]}"
    )
    group_by_requirement = st.checkbox(
        "Group test results by requirement in the HTML comparison",
        help="Show the decision, gate status, evidence gaps and cited runs per requirement. "
             "Both formats include confirmed wording. Reviewer names and notes stay private.",
        key=(
            f"ci_wording_{review.review_id}_{comparison.bundle.criteria_revision_number}_"
            f"{comparison.previous_sha256}_{comparison.current_sha256}"
        ),
        on_change=retire_ci_comparison_download,
    )

    if group_by_requirement:
        rows = requirement_reviews(comparison)
        st.caption(
            f"{sum(row.awaiting for row in rows)} awaiting a decision · "
            f"{sum(row.recheck for row in rows)} prior acceptances or verifications to recheck. "
            "Reported CI cannot update the saved gate."
        )
        st.dataframe([
            {
                "Requirement": row.criterion_id,
                "Reported CI": row.reported_ci,
                "Recorded decision": row.decision,
                "Gate effect": row.gate_effect,
                "Saved evidence": row.evidence,
                "Next action": row.next_action,
            }
            for row in rows
        ], hide_index=True)

    def report(value: CIStatusComparison) -> str:
        if group_by_requirement:
            return export_ci_comparison_html(value, group_by_requirement=True)
        return export_ci_comparison_html(value)

    st.download_button(
        "Download CI comparison",
        data=guarded(report),
        file_name=f"{filename}.html",
        mime="application/octet-stream", key="download_ci_comparison", on_click="ignore",
    )
    if not review_saved:
        st.caption("Save this review locally to download a CI comparison file for a later session.")
        return view
    st.download_button(
        "Download CI comparison file",
        data=guarded(lambda value: export_ci_continuation(value)),
        file_name=f"{filename}.json",
        help="Keep this file with the saved review to reattach both manifests in a later session.",
        mime="application/octet-stream", key="download_ci_continuation", on_click="ignore",
    )
    return view
