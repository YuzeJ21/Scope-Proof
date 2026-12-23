"""Reopen the original comparison or extend its current history with one more attempt."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from io import BytesIO

import streamlit as st
from pydantic import ValidationError

from apps.web.ci_comparison import (
    CIStatusView,
    render_ci_result_summary,
    render_prepared_comparison,
    retire_ci_comparison_download,
)
from apps.web.ci_discovery import render_ci_discovery
from apps.web.ci_preparation import confirm_preparation, group_junit_tests, read_attempt
from apps.web.deferred_exports import DeferredExportUnavailable, ExportRenderer
from scopeproof_core.importers.ci_attempt import ParsedCIAttempt
from scopeproof_core.reviews.ci_comparison import CIStatusComparison
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES, load_ci_continuation
from scopeproof_core.reviews.ci_history import attempt_history_gaps
from scopeproof_core.reviews.ci_preparation import (
    append_blocker,
    append_ci_attempt,
    conflicting_assignments,
)
from scopeproof_core.reviews.ci_status import CI_STATUS_LABELS
from scopeproof_core.schemas.models import ReviewBundle


def _extend_mapping(
    comparison: CIStatusComparison, attempt: ParsedCIAttempt, key: str,
) -> dict[str, list[str]]:
    st.markdown("**2 · Check saved assignments and map new tests**")
    frozen = comparison.current_manifest.expected_tests
    if conflicts := conflicting_assignments(frozen, attempt.suggested_mappings):
        st.dataframe([
            {
                "Test": test,
                "Saved requirements": ", ".join(saved),
                "Rerun requirements": ", ".join(incoming),
            }
            for test, (saved, incoming) in conflicts.items()
        ], hide_index=True)
        # Keep the saved comparison visible and let the engine explain the refusal.
        return frozen
    previous = {row.test_id: row.current.status for row in comparison.test_changes() if row.current}
    declared = {test for tests in attempt.suggested_mappings.values() for test in tests}
    fresh = sorted((declared | attempt.outcomes.keys()) - previous.keys())
    st.dataframe([
        {
            "Test": test,
            "Saved requirements": ", ".join(cid for cid, tests in frozen.items() if test in tests),
            "Saved result": CI_STATUS_LABELS.get(previous.get(test, ""), "New test"),
            "Rerun": CI_STATUS_LABELS.get(attempt.outcomes.get(test, ""), "No result"),
        }
        for test in sorted(previous.keys() | set(fresh))
    ], hide_index=True)
    for test, detail in attempt.failure_details.items():
        st.text(f"{test}\n{detail}")
    mapping = {cid: list(tests) for cid, tests in frozen.items()}
    if fresh:
        additions = {}
        group = st.container()
        for criterion in comparison.bundle.criteria:
            cid = criterion.criterion_id
            st.text(f"{cid} · {criterion.text}")
            selected = st.multiselect(
                f"New tests for {cid}", fresh, key=f"{key}_map_{cid}",
                default=sorted(set(attempt.suggested_mappings.get(cid, [])) & set(fresh)),
            )
            if selected:
                additions[cid] = sorted(selected)
                mapping.setdefault(cid, []).extend(additions[cid])
        if attempt.format == "junit":
            with group:
                group_junit_tests(comparison.bundle, key, set(fresh), additions, frozen=frozen)
    return mapping


def _append_rerun(
    comparison: CIStatusComparison, key: str, uploads: list[tuple[BytesIO, bytes]],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]], review_saved: bool,
    *, fill_gap: bool,
) -> CIStatusView | None:
    bundle = comparison.bundle
    saved = comparison.current_manifest
    if fill_gap:
        st.markdown("**1 · Supply a missing attempt on the reviewed commit**")
        st.caption("Choose the original report for a missing number in the same workflow run.")
    else:
        st.markdown("**1 · Add one rerun on the reviewed commit**")
    st.caption(
        "The saved current results become the baseline. Earlier assignments stay fixed. "
        "Download a new comparison to keep this attempt. Your original file stays unchanged."
    )
    st.dataframe([
        {"Saved run": run.run_id, "Tested commit": run.head_sha, "Source": run.source_url}
        for run in saved.runs
    ], hide_index=True)
    inspection = render_ci_discovery(bundle, widget_suffix=key)
    try:
        label = "Missing attempt" if fill_gap else "New rerun"
        choice = read_attempt(label, key + "_new", uploads, inspection)
        if choice is None:
            return None
        raw, parsed, identity = choice
        raw.bind(bundle)
        mapping_key = key + identity
        mapping = _extend_mapping(comparison, parsed, mapping_key)
        prepared = append_ci_attempt(
            bundle, comparison.current_payload, raw, expected_tests=mapping, fill_gap=fill_gap,
        )
        return confirm_preparation(
            bundle, prepared, uploads, mapping_key=mapping_key, prepare_download=prepare_download,
            review_saved=review_saved,
        )
    except ValidationError:
        st.error("Check the rerun, source fields and new test assignments.")
    except (ValueError, OSError) as error:
        st.error(str(error))
    return None


def render_ci_continuation(
    bundle: ReviewBundle,
    *,
    widget_suffix: str,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool,
) -> CIStatusView | None:
    """Attach an explicitly selected manifest pair to the current review for this session."""
    if prepare_download is None:
        st.caption(
            "Use a current review with confirmed criteria and resolve any pending inputs "
            "before attaching a saved CI comparison file."
        )
        return None
    uploaded = st.file_uploader(
        "Saved CI comparison file", type=["json"],
        key=f"ci_continuation_upload_{widget_suffix}",
        max_upload_size=(MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20,
        help="Upload a ScopeProof comparison file for this review and exact commit.",
        on_change=retire_ci_comparison_download,
    )
    if uploaded is None:
        return None
    if uploaded.size > MAX_CI_CONTINUATION_BYTES:
        st.error("The saved CI comparison file exceeds the size limit.")
        return None
    try:
        payload = uploaded.getvalue()
        comparison = load_ci_continuation(bundle, payload)
    except (OSError, ValueError):
        st.error(
            "The saved CI comparison file is invalid or belongs to another review, "
            "criteria revision, or reviewed commit."
        )
        return None

    reason = append_blocker(comparison)
    if reason:
        st.caption(f"Appending a rerun is unavailable. {reason}")
    else:
        key = f"append_{widget_suffix}_{sha256(payload).hexdigest()}"
        gaps = attempt_history_gaps(comparison.current_manifest, bundle.review.head_sha)
        fill_gap = bool(gaps) and st.checkbox(
            "Fill a missing attempt in this comparison", key=f"{key}_fill",
            help="Supply one earlier numbered result. All saved attempts and links stay in place.",
        )
        if fill_gap or st.checkbox("Append a rerun to this comparison", key=key):
            if fill_gap:
                key += "_missing"
                for note in gaps:
                    st.caption(note)
            extended = _append_rerun(
                comparison, key, [(uploaded, payload)], prepare_download, review_saved,
                fill_gap=fill_gap,
            )
            if extended is not None:
                return extended
            st.subheader("Saved comparison before this rerun")
            st.caption("The dashboard uses the saved inputs until you confirm the new preview.")
            return render_ci_result_summary(
                comparison, comparison.test_changes(), pending_rerun=True,
            )

    def require_current_inputs(authoritative: ReviewBundle) -> None:
        if uploaded.getvalue() != payload or authoritative != comparison.bundle:
            raise DeferredExportUnavailable("The saved comparison or review changed.")

    return render_prepared_comparison(
        comparison, require_current_inputs, prepare_download, review_saved=review_saved,
    )
