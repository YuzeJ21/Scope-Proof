"""Display external CI results for the active analysis without changing the review."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from io import BytesIO
from os import getenv
from pathlib import Path
from threading import Event

import streamlit as st

from apps.web.ci_comparison import (
    CIStatusView,
    render_ci_comparison,
    retire_ci_comparison_download,
)
from apps.web.ci_preparation import render_ci_preparation
from apps.web.ci_resume import render_ci_continuation
from apps.web.deferred_exports import ExportRenderer, deferred_ci_export
from apps.web.launcher import CI_MANIFEST_DIR_ENV, is_ci_loopback_host
from scopeproof_core.reporting.ci_snapshot import (
    build_ci_status_snapshot,
    ci_run_label,
    export_ci_status_snapshot_html,
)
from scopeproof_core.reporting.references import render_artifact_reference_markdown
from scopeproof_core.reviews.ci_handoff import load_exact_ci_manifest_with_payload
from scopeproof_core.reviews.ci_history import AttemptHistory
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    EXACT_HEAD_PATTERN,
    MAX_CI_STATUS_BYTES,
    CIFollowUpSummary,
    CIStatusManifest,
    CIStatusRun,
    CITestStatus,
    criterion_ci_statuses,
    load_ci_status_manifest,
    summarize_ci_follow_up,
)
from scopeproof_core.schemas.models import ReviewBundle, normalized_criteria_sha256

_SNAPSHOT_EXPIRED = (
    "CI snapshot expired because the review or manifest changed. "
    "Refresh CI status and use the current download."
)


def retire_ci_snapshot_download() -> None:
    """Revoke the visible download before a new review or upload can replace it."""
    retire_ci_comparison_download()
    lease = st.session_state.get("ci_snapshot_download_expired")
    if lease is not None:
        lease.set()
        st.session_state.pop("ci_snapshot_download_expired", None)


def _current_manifest_guard(
    payload: bytes, uploaded: BytesIO | None, handoff_directory: Path | None,
) -> Callable[[ReviewBundle], None]:
    """A change to the current input retires both its snapshot and its comparisons."""
    expired = Event()

    def require_current(bundle: ReviewBundle) -> None:
        if expired.is_set():
            raise ValueError(_SNAPSHOT_EXPIRED)
        try:
            if uploaded is not None:
                current = uploaded.getvalue()
            elif handoff_directory is not None:
                _, current = load_exact_ci_manifest_with_payload(handoff_directory, bundle)
            else:
                raise ValueError(_SNAPSHOT_EXPIRED)
            if current != payload or expired.is_set():
                raise ValueError(_SNAPSHOT_EXPIRED)
        except (OSError, ValueError):
            expired.set()
            raise

    return require_current


def _render_snapshot_download(
    bundle: ReviewBundle,
    manifest: CIStatusManifest,
    *,
    manifest_payload: bytes,
    manual_upload: bool,
    require_current_manifest: Callable[[ReviewBundle], None],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]],
) -> None:
    review = bundle.review
    snapshot = build_ci_status_snapshot(
        bundle, manifest, manifest_payload=manifest_payload,
        source="manual-upload" if manual_upload else "configured-local",
    )
    lease = Event()
    st.session_state["ci_snapshot_download_expired"] = lease

    st.download_button(
        "Download CI snapshot",
        data=deferred_ci_export(
            prepare_download, lambda _: export_ci_status_snapshot_html(snapshot),
            require_inputs=require_current_manifest, lease=lease, message=_SNAPSHOT_EXPIRED,
        ),
        file_name=(
            f"scopeproof-ci-pr-{review.pr_number}-{review.head_sha[:12]}-"
            f"{snapshot.manifest_sha256[:12]}.html"
        ),
        mime="application/octet-stream",
        key="download_ci_snapshot",
        on_click="ignore",
    )


def _run_labels(test: CITestStatus, runs: dict[str, CIStatusRun]) -> str:
    return ", ".join(ci_run_label(test, runs[run_id]) for run_id in test.run_ids)


def _render_ci_follow_up(
    follow_up: CIFollowUpSummary, view: CIStatusView, runs: dict[str, CIStatusRun],
) -> None:
    st.subheader("CI follow-up")
    if follow_up.tests:
        st.table(
            [
                {
                    "Expected test": test.test_id,
                    "Mapped criteria": ", ".join(test.criterion_ids),
                    "CI status": CI_STATUS_LABELS[test.status],
                    "Why": test.reason,
                    "CI runs": _run_labels(test, runs),
                }
                for test in follow_up.tests
            ],
            hide_index=True,
        )
    elif view.disagreements or view.missing_retests:
        st.warning("The current file reports passes. Check the earlier failures below.")
    elif view.mapping_warning:
        st.warning("The current file reports passes. Check the removed test mappings below.")
    elif not view.history.needs_review:
        st.caption("All mapped CI tests reported a pass for this commit.")
    if follow_up.unmapped_criterion_ids:
        criteria = ", ".join(follow_up.unmapped_criterion_ids)
        st.caption(f"No CI tests are mapped to {criteria}.")


def render_criterion_ci_status(
    bundle: ReviewBundle, *, available: bool,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None = None,
    review_saved: bool = False,
) -> CIStatusView | None:
    """Display a session upload scoped to the confirmed criteria and reviewed commit."""
    review = bundle.review
    with st.expander(
        "CI status by criterion", key="criterion_ci_status_panel", on_change="rerun",
    ):
        if not available:
            st.caption("Refresh this review to see CI status for its reviewed commit.")
            return
        if not review.criteria_confirmed or not re.fullmatch(EXACT_HEAD_PATTERN, review.head_sha):
            st.caption("CI status requires confirmed criteria and a full reviewed commit SHA.")
            return

        criteria_digest = normalized_criteria_sha256(bundle.criteria)
        identity = (
            review.review_id, review.repository, review.pr_number, review.head_sha,
            criteria_digest,
        )
        widget_suffix = hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()
        st.caption(
            "Use a manifest from a CI source you trust. ScopeProof displays externally "
            "supplied results and does not verify who produced them, run tests, or change "
            "the review or its acceptance decision."
        )
        st.text(f"Reviewed pull request · {review.repository} #{review.pr_number}")
        st.text(f"Reviewed commit · {review.head_sha}")
        st.text(f"Confirmed criteria SHA-256 · {criteria_digest}")
        if st.toggle(
            "Resume from a saved CI comparison file",
            key=f"ci_resume_mode_{widget_suffix}",
            on_change=retire_ci_snapshot_download,
        ):
            return render_ci_continuation(
                bundle, widget_suffix=widget_suffix, prepare_download=prepare_download,
                review_saved=review_saved,
            )
        if st.toggle(
            "Prepare CI results from individual attempts",
            key=f"ci_prepare_mode_{widget_suffix}", on_change=retire_ci_snapshot_download,
        ):
            return render_ci_preparation(
                bundle, widget_suffix=widget_suffix, prepare_download=prepare_download,
                review_saved=review_saved,
            )

        configured_directory = (
            getenv(CI_MANIFEST_DIR_ENV) if is_ci_loopback_host(st.get_option("server.address"))
            else None
        )
        handoff_directory = Path(configured_directory) if configured_directory else None
        if handoff_directory:
            st.button("Refresh CI status", key=f"criterion_ci_refresh_{widget_suffix}")
        uploaded = st.file_uploader(
            "CI status manifest",
            type=["json"],
            key=f"criterion_ci_manifest_{widget_suffix}",
            max_upload_size=2,
            help="Upload a local JSON manifest up to 1 MiB. It is only used in this session.",
            on_change=retire_ci_snapshot_download,
        )
        manifest = None
        manifest_payload = None
        if uploaded is not None:
            if uploaded.size > MAX_CI_STATUS_BYTES:
                st.error("The CI status manifest exceeds the 1 MiB limit.")
            else:
                payload = uploaded.getvalue()
                try:
                    manifest = load_ci_status_manifest(payload)
                except ValueError:
                    st.error("The file does not match the CI status manifest format.")
                else:
                    manifest_payload = payload
        elif handoff_directory:
            try:
                manifest, manifest_payload = load_exact_ci_manifest_with_payload(
                    handoff_directory, bundle,
                )
            except FileNotFoundError:
                st.caption("No local CI manifest was found for this exact review.")
            except (OSError, ValueError):
                st.error("The local CI manifest could not be loaded for this exact review.")
            else:
                st.caption("CI source: configured local manifest.")

        try:
            statuses = criterion_ci_statuses(bundle, manifest)
        except ValueError:
            st.error(
                "The CI status manifest does not match this review or its confirmed criteria."
            )
            manifest = None
            statuses = criterion_ci_statuses(bundle)
        if uploaded is not None and manifest is not None and handoff_directory:
            st.caption("CI source: manual upload.")
        st.table(
            [
                {"Criterion": item.criterion_id, "CI status": CI_STATUS_LABELS[item.status]}
                for item in statuses
            ],
            hide_index=True,
        )
        if manifest is None:
            st.caption("Upload a matching CI manifest to see exact-commit results.")
            return
        if not statuses:
            return
        follow_up = summarize_ci_follow_up(statuses)
        follow_up_panel = st.container()
        view = None
        if any(run.head_sha == review.head_sha for run in manifest.runs):
            assert manifest_payload is not None
            require_current_manifest = _current_manifest_guard(
                manifest_payload, uploaded, handoff_directory,
            )
            if prepare_download is not None:
                _render_snapshot_download(
                    bundle, manifest, manifest_payload=manifest_payload,
                    manual_upload=uploaded is not None,
                    require_current_manifest=require_current_manifest,
                    prepare_download=prepare_download,
                )
            view = render_ci_comparison(
                bundle, current_payload=manifest_payload,
                require_current_manifest=require_current_manifest,
                widget_suffix=widget_suffix, prepare_download=prepare_download,
                review_saved=review_saved,
            )
        else:
            st.caption(
                "The current manifest has no run for the exact reviewed commit. "
                "Upload a manifest for the commit shown above to compare or download a CI snapshot."
            )

        runs = {run.run_id: run for run in manifest.runs}
        with follow_up_panel:
            if view is None:
                view = CIStatusView(
                    statuses,
                    history=AttemptHistory.for_manifest(manifest, review.head_sha),
                )
                for note in view.history.source_warnings:
                    st.warning(f"Repeated source · {note}")
                for note in view.history.gaps:
                    st.warning(f"Incomplete attempt history · {note}")
                if view.history.guidance:
                    st.text(view.history.guidance)
            _render_ci_follow_up(follow_up, view, runs)
        by_criterion = {item.criterion_id: item for item in statuses}
        criterion_id = st.selectbox(
            "Inspect CI criterion", list(by_criterion), key=f"criterion_ci_inspect_{widget_suffix}",
        )
        tests = by_criterion[criterion_id].tests
        if any(criterion_id in item.criterion_ids for item in view.disagreements):
            st.warning(
                f"Conflicting reports affect {criterion_id}. The table shows the current input. "
                "Check both sources in the comparison."
            )
        if not tests:
            st.caption("The manifest does not identify expected tests for this criterion.")
        else:
            st.dataframe(
                [
                    {
                        "Expected test": test.test_id,
                        "CI status": CI_STATUS_LABELS[test.status],
                        "Why": test.reason,
                        "CI runs": _run_labels(test, runs),
                    }
                    for test in tests
                ],
                hide_index=True,
            )
        run_ids = {run_id for test in (*follow_up.tests, *tests) for run_id in test.run_ids}
        for run in manifest.runs:
            if run.run_id in run_ids:
                st.text(f"CI run {run.run_id} · {run.head_sha}")
                st.markdown(render_artifact_reference_markdown(run.source_url))
        return view
