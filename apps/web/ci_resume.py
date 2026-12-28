"""Reopen the original comparison or extend its current history with one more attempt."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from hashlib import sha256
from io import BytesIO

import streamlit as st
from pydantic import ValidationError

from apps.web.ci_comparison import (
    CIStatusView,
    render_ci_result_summary,
    render_prepared_comparison,
    render_unchecked_comparison,
    retire_ci_comparison_download,
)
from apps.web.ci_links import CheckedArchives, PendingSources, ReattachedLinks, render_link_sources
from apps.web.ci_note import actions_link_column, attempt_outcomes, invalidate_note_evidence
from apps.web.ci_preparation import (
    ArchiveReview,
    confirm_preparation,
    group_junit_tests,
    read_attempt,
    render_assigned_name_cautions,
    render_linked_test_source,
    render_mapping_results,
)
from apps.web.deferred_exports import DeferredExportUnavailable, ExportRenderer
from scopeproof_core.importers.ci_attempt import ParsedCIAttempt
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES, load_ci_continuation
from scopeproof_core.reviews.ci_history import attempt_history_gaps
from scopeproof_core.reviews.ci_preparation import (
    append_blocker,
    append_ci_attempt,
    conflicting_assignments,
    manifest_append_blocker,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    criterion_ci_statuses,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle


def _extend_mapping(
    bundle: ReviewBundle, saved: CIStatusManifest, attempt: ParsedCIAttempt, key: str,
) -> dict[str, list[str]]:
    st.markdown("**2 · Check saved assignments and map new tests**")
    frozen = saved.expected_tests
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
    previous = {
        test.test_id: test.status
        for row in criterion_ci_statuses(bundle, saved) for test in row.tests
    }
    declared = {test for tests in attempt.suggested_mappings.values() for test in tests}
    fresh = sorted((declared | attempt.outcomes.keys()) - previous.keys())
    case_labels = render_mapping_results([
        {
            "Test": test,
            "Saved requirements": ", ".join(cid for cid, tests in frozen.items() if test in tests),
            "Saved result": CI_STATUS_LABELS.get(previous.get(test, ""), "New test"),
            "Rerun": CI_STATUS_LABELS.get(attempt.outcomes.get(test, ""), "No result"),
        }
        for test in sorted(previous.keys() | set(fresh))
    ], [attempt], rerun_only=True)
    for test, detail in attempt.failure_details.items():
        st.text(f"{test}\n{detail}")
    mapping = {cid: list(tests) for cid, tests in frozen.items()}
    if fresh:
        additions = {}
        group = st.container()
        for criterion in bundle.criteria:
            cid = criterion.criterion_id
            st.text(f"{cid} · {criterion.text}")
            selected = st.multiselect(
                f"New tests for {cid}", fresh, key=f"{key}_map_{cid}",
                format_func=lambda test: case_labels.get(test, test),
                on_change=invalidate_note_evidence,
                default=sorted(set(attempt.suggested_mappings.get(cid, [])) & set(fresh)),
            )
            if selected:
                additions[cid] = sorted(selected)
                mapping.setdefault(cid, []).extend(additions[cid])
        if attempt.format == "junit":
            with group:
                group_junit_tests(
                    bundle, key, set(fresh), additions, frozen=frozen, attempts=[attempt],
                )
    if attempt.format == "junit":
        render_assigned_name_cautions(bundle, mapping, [attempt], saved=True)
    return mapping


def _render_saved_runs(saved: CIStatusManifest) -> None:
    st.dataframe([
        {
            "Report row": index, "Saved run": run.run_id, **actions_link_column(run.source_url),
            "Tested commit": run.head_sha, "Source": run.source_url,
        }
        for index, run in enumerate(saved.runs, 1)
    ], hide_index=True)


def _inspect_saved_results(saved: CIStatusManifest, view: CIStatusView, head: str) -> None:
    st.caption(
        "Saved results only. You can inspect the reports, but cannot add a rerun to this file. "
        "Outcome numbers refer to report rows in the supplied file."
    )
    for warning in view.history.source_warnings:
        st.warning(f"Repeated source · {warning}")
    for gap in view.history.gaps:
        st.warning(f"Incomplete attempt history · {gap}")
    _render_saved_runs(saved)
    outcomes = attempt_outcomes(view.inputs[0], head)
    st.dataframe([
        {
            "Requirement": row.criterion_id,
            "Saved test": test.test_id if test else "No test mapped",
            "Result": CI_STATUS_LABELS[test.status] if test else "Unknown",
            "Why": test.reason if test else "No test mapped to this requirement.",
            "Attempt outcomes": outcomes[test.test_id] if test else "",
        }
        for row in view.statuses for test in row.tests or (None,)
    ], hide_index=True)


def _append_rerun(
    bundle: ReviewBundle, saved: CIStatusManifest, baseline: bytes, key: str,
    uploads: list[tuple[BytesIO, bytes]],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None, review_saved: bool,
    *, fill_gap: bool, links: ReattachedLinks, before_note: AbstractContextManager | None = None,
) -> tuple[CIStatusView | None, CheckedArchives | PendingSources]:
    """Return the confirmed view or a separate source check for the saved baseline."""
    if fill_gap:
        st.markdown("**1 · Supply a missing attempt on the reviewed commit**")
        st.caption("Choose the original report for a missing number in the same workflow run.")
    else:
        st.markdown("**1 · Add one rerun on the reviewed commit**")
    st.caption(
        "The saved current results become the baseline. Earlier assignments stay fixed. "
        "Download a new comparison to keep this attempt. Your original file stays unchanged."
    )
    _render_saved_runs(saved)
    archives = ArchiveReview.for_review(bundle, key, discover=prepare_download is not None)
    # Retain only matched uploads. A gap fill can shift every subsequent report row,
    # so compare ZIPs by run ID and let the combined manifest assign positions.
    baseline_sources: CheckedArchives | PendingSources = PendingSources()
    try:
        baseline_sources = archives.recheck_saved(saved, links.archives)
        label = "Missing attempt" if fill_gap else "New rerun"
        choice = read_attempt(label, key + "_new", uploads, archives, bundle)
        if choice is None:
            return None, baseline_sources
        raw, parsed, identity = choice
        mapping_key = key + identity
        mapping = _extend_mapping(bundle, saved, parsed, mapping_key)
        if raw is None:
            return None, baseline_sources
        render_linked_test_source(bundle, mapping_key, [choice], mapping)
        prepared = append_ci_attempt(
            bundle, baseline, raw, expected_tests=mapping, fill_gap=fill_gap,
            baseline_links=links.audit, baseline_reports=links.fingerprints,
        )
        if links.uploads:
            uploads.extend(links.uploads)
            mapping_key += sha256(b"".join(
                sha256(data).digest() for _, data in links.uploads
            )).hexdigest()
        confirmed = confirm_preparation(
            bundle, prepared, uploads, mapping_key=mapping_key, prepare_download=prepare_download,
            review_saved=review_saved, archives=archives, attempts=[parsed],
            retained_cases=links.uploaded_cases,
            retained_run_ids=frozenset(run.run_id for run in saved.runs), before_note=before_note,
        )
        return confirmed, baseline_sources
    except ValidationError:
        st.error("Check the rerun, source fields and new test assignments.")
    except (ValueError, OSError) as error:
        st.error(str(error))
    return None, baseline_sources


def render_manifest_rerun(
    bundle: ReviewBundle, *, widget_suffix: str,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool,
) -> CIStatusView | None:
    """Extend an explicitly supplied baseline without fabricating a previous comparison."""
    st.caption(
        "Use a prepared manifest for this PR, confirmed criteria and tested commit. "
        "It contains only the results and mappings you saved. If you have a comparison "
        "file, resume that file to retain both inputs."
    )
    key = f"baseline_{widget_suffix}_{bundle.criteria_revision_number}"
    uploaded = st.file_uploader(
        "Prepared CI manifest", type=["json"], max_upload_size=1, key=key,
        on_change=invalidate_note_evidence,
    )
    if uploaded is None:
        return None
    try:
        if uploaded.size > MAX_CI_STATUS_BYTES:
            raise ValueError
        payload = uploaded.getvalue()
        saved = load_ci_status_manifest(payload)
        statuses = criterion_ci_statuses(bundle, saved)
    except (OSError, ValueError):
        st.error("Choose a valid manifest up to 1 MiB for this PR and confirmed criteria.")
        return None
    digest = sha256(payload).hexdigest()
    if reason := manifest_append_blocker(bundle, saved):
        st.error(reason)
        head = bundle.review.head_sha
        if not saved.runs or any(run.head_sha != head or not run.outcomes for run in saved.runs):
            return None
        # Extension rules are stricter than inspection of the supplied, validated results.
        view = CIStatusView.from_manifest(bundle, saved, statuses, digest)
        _inspect_saved_results(saved, view, head)
        st.session_state["ci_note_origin"] = f"baseline:{digest}"
        return view
    key += "_" + digest
    links = render_link_sources(bundle, payload, key=key)
    if isinstance(links, PendingSources):
        view = CIStatusView.from_manifest(bundle, saved, statuses, digest).awaiting_sources(links)
        _inspect_saved_results(saved, view, bundle.review.head_sha)
        return view
    gaps = attempt_history_gaps(saved, bundle.review.head_sha)
    baseline_notices = st.container()
    fill_gap = bool(gaps) and st.checkbox(
        "Fill a missing attempt in this manifest", key=key + "_fill",
    )
    if fill_gap:
        key += "_missing"
    result, sources = _append_rerun(
        bundle, saved, payload, key, [(uploaded, payload)], prepare_download, review_saved,
        fill_gap=fill_gap, links=links,
    )
    if result is not None or st.session_state.get("ci_note_origin"):
        # A confirmed preview owns the history notices, including any resolved gaps.
        # Pending review edits can suspend its downloads and leave only its note binding.
        return result
    if isinstance(sources, PendingSources):
        view = CIStatusView.from_manifest(bundle, saved, statuses, digest).awaiting_sources(sources)
        _inspect_saved_results(saved, view, bundle.review.head_sha)
        return view
    for gap in gaps:
        baseline_notices.warning(f"Incomplete attempt history · {gap}")
    st.caption("Only the supplied baseline is shown until you confirm the new preview.")
    st.session_state["ci_note_origin"] = f"baseline:{digest}"
    return CIStatusView.from_manifest(
        bundle, saved, statuses, digest, pending_rerun=True, mapping_changes=links.changes,
        report_fingerprints=links.fingerprints,
        uploaded_cases=links.uploaded_cases, archives=sources,
    )


def _saved_comparison_changed() -> None:
    retire_ci_comparison_download()
    invalidate_note_evidence()


def render_ci_continuation(
    bundle: ReviewBundle,
    *,
    widget_suffix: str,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool, before_note: AbstractContextManager | None = None,
    draft_key: str | None = None,
) -> CIStatusView | None:
    """Attach an explicitly selected manifest pair to the current review for this session."""
    if prepare_download is None and not draft_key:
        st.caption(
            "Use a current review with confirmed criteria and resolve any pending inputs "
            "before attaching a saved CI comparison file."
        )
        return None
    key = f"ci_continuation_upload_{widget_suffix}"
    if draft_key:
        key = f"ci_draft_pair_{draft_key}"
        st.caption(
            "Inspect a saved comparison with this draft. Reruns and downloads stay locked. "
            "The file selection clears when you close the note."
        )
    uploaded = st.file_uploader(
        "Saved CI comparison file", type=["json"], key=key,
        max_upload_size=(MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20,
        help="Upload a ScopeProof comparison file for this review and exact commit.",
        on_change=_saved_comparison_changed,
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

    digest = sha256(payload).hexdigest()
    links = render_link_sources(
        bundle, comparison.current_payload, key=f"{key}_{digest}", comparison=comparison,
    )
    if isinstance(links, PendingSources):
        return render_unchecked_comparison(comparison, links)
    if draft_key:
        st.session_state["ci_note_origin"] = f"draft-pair:{digest}"
        return render_ci_result_summary(
            comparison, comparison.test_changes(), mapping_changes=links.changes,
            report_fingerprints=links.fingerprints,
            uploaded_cases=links.uploaded_cases, archives=links.archives,
        )

    reason = append_blocker(comparison)
    if reason:
        st.caption(f"Appending a rerun is unavailable. {reason}")
    else:
        key = f"append_{widget_suffix}_{digest}"
        gaps = attempt_history_gaps(comparison.current_manifest, bundle.review.head_sha)
        fill_gap = bool(gaps) and st.checkbox(
            "Fill a missing attempt in this comparison", key=f"{key}_fill",
            on_change=invalidate_note_evidence,
            help="Supply one earlier numbered result. All saved attempts and links stay in place.",
        )
        if fill_gap or st.checkbox(
            "Append a rerun to this comparison", key=key, on_change=invalidate_note_evidence,
        ):
            if fill_gap:
                key += "_missing"
                for note in gaps:
                    st.caption(note)
            extended, sources = _append_rerun(
                bundle, comparison.current_manifest, comparison.current_payload, key,
                [(uploaded, payload)], prepare_download, review_saved,
                fill_gap=fill_gap, links=links, before_note=before_note,
            )
            if extended is not None:
                return extended
            if isinstance(sources, PendingSources):
                return render_unchecked_comparison(comparison, sources)
            if before_note is not None:
                with before_note:
                    st.warning(
                        "Opening a note clears the unconfirmed rerun. Only the saved comparison "
                        "will appear in the note. [Finish the preview first](#verification) "
                        "to include the new attempt."
                    )
            st.subheader("Saved comparison before this rerun")
            st.caption("The dashboard uses the saved inputs until you confirm the new preview.")
            return render_ci_result_summary(
                comparison, comparison.test_changes(), pending_rerun=True,
                mapping_changes=links.changes, report_fingerprints=links.fingerprints,
                uploaded_cases=links.uploaded_cases, archives=sources,
            )

    def require_current_inputs(authoritative: ReviewBundle) -> None:
        links.require_current()
        if uploaded.getvalue() != payload or authoritative != comparison.bundle:
            raise DeferredExportUnavailable("The saved comparison or review changed.")

    return render_prepared_comparison(
        comparison, require_current_inputs, prepare_download, review_saved=review_saved,
        mapping_audit=links.audit, report_fingerprints=links.fingerprints,
        uploaded_cases=links.uploaded_cases, archives=links.archives,
    )
