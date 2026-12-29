"""Display external CI results for the active analysis without changing the review."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import replace
from io import BytesIO
from os import getenv
from pathlib import Path
from threading import Event

import streamlit as st

from apps.web.ci_comparison import (
    CIStatusView,
    PreviousInputError,
    read_ci_comparison,
    render_ci_comparison,
    render_unchecked_comparison,
    retire_ci_comparison_download,
)
from apps.web.ci_links import CheckedArchives, PendingSources, ReattachedLinks, render_link_sources
from apps.web.ci_preparation import render_ci_preparation
from apps.web.ci_resume import (
    prepare_inspected_job,
    recovery_pin,
    render_ci_continuation,
    render_manifest_rerun,
)
from apps.web.ci_source import attempt_source_columns, render_attempt_source_context
from apps.web.deferred_exports import ExportRenderer, deferred_ci_export
from apps.web.launcher import CI_MANIFEST_DIR_ENV, is_ci_loopback_host
from apps.web.review_handoff import CIInspection, ReturnLaunch, detach_ci_inspection
from scopeproof_core.reporting.ci_snapshot import (
    attempts_to_inspect,
    build_ci_status_snapshot,
    ci_run_label,
    ci_test_reason,
    export_ci_status_snapshot_html,
    reported_skips,
)
from scopeproof_core.reporting.references import render_artifact_reference_markdown
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_handoff import load_exact_ci_manifest_with_payload
from scopeproof_core.reviews.ci_history import github_actions_link_label
from scopeproof_core.reviews.ci_preparation import append_blocker, manifest_append_blocker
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
    links: ReattachedLinks | None,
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
            if links is None:
                raise ValueError(_SNAPSHOT_EXPIRED)
            links.require_current()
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
    links: ReattachedLinks,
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

    def render(_: ReviewBundle) -> str:
        if links.audit or links.fingerprints:
            return export_ci_status_snapshot_html(
                snapshot, mapping_audit=links.audit, report_fingerprints=links.fingerprints,
                zip_warnings=links.archives.export,
            )
        return export_ci_status_snapshot_html(snapshot)

    st.download_button(
        "Download CI snapshot",
        data=deferred_ci_export(
            prepare_download, render,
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
    skips: dict[str, int],
) -> None:
    st.subheader("CI follow-up")
    advisory = view.mapping_advisory
    if advisory:
        st.warning(advisory)
    if view.previous_warning:
        st.warning(view.previous_warning + " Replace the previous file to compare results.")
    if follow_up.tests:
        st.table(
            [
                {
                    "Expected test": test.test_id,
                    "Mapped criteria": ", ".join(test.criterion_ids),
                    "CI status": CI_STATUS_LABELS[test.status],
                    "Why": ci_test_reason(test, skips),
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
    elif view.mapping_changes:
        st.warning("Check changed test links before relying on the remaining passes.")
    elif view.source_check_pending:
        st.warning("The manifest reports passes. Resolve the source check before relying on them.")
    elif not (
        advisory or view.history.needs_review or view.previous_warning
        or view.report_warnings or view.archive_warnings
    ):
        st.caption("All mapped CI tests reported a pass for this commit.")
    if follow_up.unmapped_criterion_ids:
        criteria = ", ".join(follow_up.unmapped_criterion_ids)
        st.caption(f"No CI tests are mapped to {criteria}.")


def render_criterion_ci_status(
    bundle: ReviewBundle, *, available: bool,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None = None,
    review_saved: bool = False, before_note: AbstractContextManager | None = None,
    draft_context: tuple[str, str] | None = None,
    inbox_return: ReturnLaunch | None = None, inspection: CIInspection | None = None,
) -> CIStatusView | None:
    """Display a session upload scoped to the confirmed criteria and reviewed commit."""
    review = bundle.review
    st.session_state.pop("ci_note_origin", None)
    draft = st.session_state.pop("ci_junit_mapping_draft", None)
    recovery = st.session_state.pop("prepare_recovery", None)
    pin = blocker = ""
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
        restored = inbox_return.manifests if inbox_return else ()
        if inspection:
            restored = inspection.manifests
            receipt = "inbox_" + hashlib.sha256(json.dumps([
                inspection.opened_fingerprint or inspection.fingerprint,
                inspection.reviewer, inspection.lookup_id,
                *[hashlib.sha256(raw).hexdigest() for raw in restored],
            ]).encode()).hexdigest()
            widget_suffix = f"{widget_suffix}_{receipt}_{inspection.criterion_id}"
            st.caption("Viewing the CI inputs selected in the review inbox for this saved build.")
            if st.button("Use different CI inputs", key=f"detach_{widget_suffix}"):
                detach_ci_inspection()
                st.rerun()
        elif inbox_return and restored:
            receipt = hashlib.sha256(inbox_return.payload).hexdigest()
            widget_suffix = f"{widget_suffix}_returned_{receipt}"
            st.caption("Showing the original manifests matched to the opened return.")
            if st.button(
                "Use different CI inputs", key=f"detach_{widget_suffix}",
                help="Keep the returned sheet. Staging requires the original CI context.",
            ):
                st.session_state["handoff_return"] = replace(inbox_return, manifests=())
                st.rerun()
        if restored:
            for n, data in enumerate(restored, 1):
                st.text(f"Restored input {n} · SHA-256 {hashlib.sha256(data).hexdigest()}")
        if inspection and len(restored) in (1, 2):
            listing = inspection.listing
            if listing is not None:
                # A queue preview can seed only this navigation, never a later failed refresh.
                st.session_state["handoff_inspection"] = replace(inspection, listing=None)
            try:
                if len(restored) == 2:
                    reason = append_blocker(compare_ci_status(bundle, *restored))
                else:
                    baseline = load_ci_status_manifest(restored[0])
                    criterion_ci_statuses(bundle, baseline)
                    reason = manifest_append_blocker(bundle, baseline)
            except ValueError:
                reason = "Recheck the original inputs for this review."
            if reason:
                st.caption(f"Recovery from this inbox report is unavailable. {reason}")
            elif st.toggle(
                "Recover attempts from this inbox report", key=f"recover_{widget_suffix}",
                value=bool(inspection.lookup_id),
                on_change=retire_ci_snapshot_download,
                help="Extend the current input or fill a gap. Turn off to restore the inbox view.",
            ):
                st.caption(
                    f"Restored input {len(restored)} is the baseline for this new comparison. "
                    "Turn off recovery to return to the original evidence."
                )
                return render_manifest_rerun(
                    bundle, widget_suffix=widget_suffix, prepare_download=prepare_download,
                    review_saved=review_saved, inbox_baseline=restored[-1], inbox_listing=listing,
                    inbox_report=inspection.recovery,
                )
        if not restored and st.toggle(
            "Resume from a saved CI comparison file",
            key=f"ci_resume_mode_{widget_suffix}",
            on_change=retire_ci_snapshot_download,
        ):
            st.session_state["ci_note_origin"] = "saved"
            prior = st.session_state.get("ci_note_snapshot")
            # A comparison opened before this draft stays frozen with no uploader.
            draft_key = None
            if draft_context and (prior is None or prior.origin != "saved"):
                draft_key = hashlib.sha256(json.dumps(draft_context).encode()).hexdigest()
            return render_ci_continuation(
                bundle, widget_suffix=widget_suffix, prepare_download=prepare_download,
                review_saved=review_saved, before_note=before_note, draft_key=draft_key,
                recovery=recovery,
            )
        if not restored and st.toggle(
            "Prepare CI results from individual attempts",
            key=f"ci_prepare_mode_{widget_suffix}", on_change=retire_ci_snapshot_download,
        ):
            if st.checkbox(
                "Start from a prepared manifest", key=f"ci_baseline_{widget_suffix}",
                help="Add a rerun or fill a gap without uploading the original reports again.",
                on_change=retire_ci_snapshot_download,
            ):
                return render_manifest_rerun(
                    bundle, widget_suffix=widget_suffix, prepare_download=prepare_download,
                    review_saved=review_saved,
                )
            return render_ci_preparation(
                bundle, widget_suffix=widget_suffix, prepare_download=prepare_download,
                review_saved=review_saved, draft=draft,
            )

        configured_directory = (
            getenv(CI_MANIFEST_DIR_ENV)
            if not restored and is_ci_loopback_host(st.get_option("server.address")) else None
        )
        handoff_directory = Path(configured_directory) if configured_directory else None
        if handoff_directory:
            st.button("Refresh CI status", key=f"criterion_ci_refresh_{widget_suffix}")
        uploaded = BytesIO(restored[-1]) if restored else st.file_uploader(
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
            if not restored and uploaded.size > MAX_CI_STATUS_BYTES:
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
                st.session_state["ci_note_origin"] = "rejected-local"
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
        if recovery and manifest:
            st.caption("Original CI before recovery. Updated results appear below.")
        st.table(
            [
                {"Criterion": item.criterion_id, "CI status": CI_STATUS_LABELS[item.status]}
                for item in statuses
            ],
            hide_index=True,
        )
        if manifest is None:
            if uploaded is not None or manifest_payload is not None:
                st.session_state["ci_note_origin"] = (
                    "rejected-upload" if uploaded is not None else "rejected-local"
                )
            st.caption("Upload a matching CI manifest to see exact-commit results.")
            return
        if not statuses:
            return
        assert manifest_payload is not None
        origin = "manual" if uploaded is not None else "local"
        st.session_state["ci_note_origin"] = f"returned:{receipt}" if restored else origin
        follow_up = summarize_ci_follow_up(statuses)
        follow_up_panel = st.container()
        previous_rejected = False
        view = None
        links = ReattachedLinks()
        pending = None
        if any(run.head_sha == review.head_sha for run in manifest.runs):
            assert manifest_payload is not None
            if restored:
                inputs = None
                if len(restored) == 2:
                    try:
                        pair = compare_ci_status(bundle, restored[0], manifest_payload)
                    except ValueError:
                        st.error("Reopen the review and check both original CI inputs.")
                        return None
                    inputs = pair, BytesIO(restored[0])
            else:
                try:
                    inputs = read_ci_comparison(
                        bundle, current_payload=manifest_payload, widget_suffix=widget_suffix,
                    )
                except PreviousInputError as error:
                    st.error(str(error))
                    previous_rejected = True
                    inputs = None
            selection = render_link_sources(
                bundle, manifest_payload, key=widget_suffix,
                comparison=inputs[0] if inputs is not None else None,
            )
            if isinstance(selection, PendingSources):
                pending, links = selection, None
            else:
                links = selection
            if inputs is not None and links is not None and links.uploads:
                # A snapshot issued during report inspection also depends on the earlier input.
                comparison, previous_upload = inputs
                links = replace(
                    links, uploads=(*links.uploads, (previous_upload, comparison.previous_payload)),
                )
            require_current_manifest = _current_manifest_guard(
                manifest_payload, uploaded, handoff_directory, links,
            )
            if (
                uploaded is not None and review_saved and links is not None
                and not previous_rejected and (prepare_download is not None or recovery)
            ):
                blocker = (
                    append_blocker(inputs[0]) if inputs
                    else manifest_append_blocker(bundle, manifest)
                ) or ""
                if not blocker:
                    uploads = [(uploaded, manifest_payload)]
                    if inputs:
                        uploads.insert(0, (inputs[1], inputs[0].previous_payload))
                    pin = recovery_pin(widget_suffix, uploads, links)
                    if recovery is not None:
                        prepared = prepare_inspected_job(
                            recovery, pin, bundle, manifest, manifest_payload, links, uploads,
                            prepare_download, before_note=before_note,
                            comparison=inputs[0] if inputs else None,
                        )
                        if prepared is not None or "prepare_recovery" in st.session_state:
                            return prepared
            if prepare_download is not None and links is not None:
                _render_snapshot_download(
                    bundle, manifest, manifest_payload=manifest_payload,
                    manual_upload=uploaded is not None, links=links,
                    require_current_manifest=require_current_manifest,
                    prepare_download=prepare_download,
                )
            if inputs is not None and pending is not None:
                view = render_unchecked_comparison(inputs[0], pending)
            elif inputs is not None and links is not None:
                view = render_ci_comparison(
                    *inputs, require_current_manifest=require_current_manifest,
                    prepare_download=prepare_download, review_saved=review_saved, links=links,
                )
        else:
            st.caption(
                "The current manifest has no run for the exact reviewed commit. "
                "Upload a manifest for the commit shown above to compare or download a CI snapshot."
            )

        runs = {run.run_id: run for run in manifest.runs}
        skips = reported_skips(manifest, review.head_sha)
        with follow_up_panel:
            if view is None:
                view = CIStatusView.from_manifest(
                    bundle, manifest, statuses, hashlib.sha256(manifest_payload).hexdigest(),
                    previous_rejected=previous_rejected,
                    mapping_changes=links.changes if links else (),
                    report_fingerprints=links.fingerprints if links else None,
                    uploaded_cases=links.uploaded_cases if links else (),
                    archives=links.archives if links else CheckedArchives(),
                )
                if pending is not None:
                    view = view.awaiting_sources(pending)
                for note in view.history.source_warnings:
                    st.warning(f"Repeated source · {note}")
                for note in view.history.gaps:
                    st.warning(f"Incomplete attempt history · {note}")
                if view.history.guidance:
                    st.text(view.history.guidance)
            _render_ci_follow_up(follow_up, view, runs, skips)
            attempts = attempts_to_inspect(manifest, bundle.review.head_sha)
            if attempts:
                st.caption("Attempts to inspect · Current input · Reported tests and requirements")
                st.dataframe([
                    {"Attempt": item.run_id, "Reported tests": "\n".join(item.observations),
                     "Check": item.warning}
                    for item in attempts
                ], hide_index=True)
        by_criterion = {item.criterion_id: item for item in statuses}
        picker = f"criterion_ci_inspect_{widget_suffix}"
        focus = None
        if inspection:
            focus = st.session_state.get("selected_criterion", inspection.criterion_id)
            picker += f"_{focus}"
        criterion_id = st.selectbox(
            "Inspect CI criterion", list(by_criterion), key=picker,
            index=list(by_criterion).index(focus) if focus in by_criterion else 0,
        )
        tests = by_criterion[criterion_id].tests
        # Keep skipped reports available for inspection, outside the effective result citations.
        other_skips = {
            test.test_id: [
                run.run_id for run in manifest.runs if run.head_sha == review.head_sha
                and run.outcomes.get(test.test_id) == "skipped"
            ]
            for test in tests if test.test_id in skips
        }
        if any(criterion_id in item.criterion_ids for item in view.disagreements):
            st.warning(
                f"Conflicting reports affect {criterion_id}. The table shows the current input. "
                "Check both sources in the comparison."
            )
        if not tests:
            st.caption("The manifest does not identify expected tests for this criterion.")
        else:
            sources = render_attempt_source_context(bundle, view.uploaded_cases)
            st.dataframe(
                [
                    {
                        "Mapping position": f"{criterion_id} #{position}",
                        "Expected test": test.test_id,
                        "CI status": CI_STATUS_LABELS[test.status],
                        "Why": ci_test_reason(test, skips),
                        "CI runs": _run_labels(test, runs),
                        **({"Other skipped reports": ", ".join(other_skips.get(test.test_id, ()))}
                           if other_skips else {}),
                        **attempt_source_columns(sources, test.test_id, criterion_id),
                    }
                    for position, test in enumerate(tests, 1)
                ],
                hide_index=True,
            )
        run_ids = {run_id for test in (*follow_up.tests, *tests) for run_id in test.run_ids}
        run_ids.update(item.run_id for item in attempts)
        run_ids.update(run_id for ids in other_skips.values() for run_id in ids)
        for run in manifest.runs:
            if run.run_id in run_ids:
                st.text(f"CI run {run.run_id} · {run.head_sha}")
                if label := github_actions_link_label(run.source_url):
                    st.text(f"GitHub Actions link · {label}")
                st.markdown(render_artifact_reference_markdown(run.source_url))
        return replace(view, recovery_pin=pin, recovery_blocker=blocker)
