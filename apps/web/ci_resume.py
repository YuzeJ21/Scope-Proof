"""Reopen the original comparison or extend its current history with selected reports."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import replace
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
from apps.web.ci_discovery import RecoveryStart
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
from scopeproof_core.github.discovery import RunPreview
from scopeproof_core.importers.ci_attempt import ParsedCIAttempt
from scopeproof_core.reviews.ci_comparison import CIStatusComparison
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES, load_ci_continuation
from scopeproof_core.reviews.ci_history import attempt_history_gaps, missing_actions_attempts
from scopeproof_core.reviews.ci_preparation import (
    append_blocker,
    append_ci_attempt,
    conflicting_assignments,
    manifest_append_blocker,
    saved_parallel_jobs,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    MAX_CI_STATUS_BYTES,
    MAX_GUIDED_ATTEMPTS,
    CIStatusManifest,
    criterion_ci_statuses,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle
from scopeproof_core.storage.ci_queue import SelectedRecovery


def _extend_mapping(
    bundle: ReviewBundle, saved: CIStatusManifest, attempts: list[ParsedCIAttempt], key: str,
) -> dict[str, list[str]]:
    st.markdown("**2 · Check saved assignments and map new tests**")
    frozen = saved.expected_tests
    labels = ["Rerun"] if len(attempts) == 1 else [
        f"Report {n}" for n in range(1, len(attempts) + 1)
    ]
    suggestions = [attempt.suggested_mappings for attempt in attempts]
    if conflicts := conflicting_assignments(frozen, *suggestions):
        st.dataframe([
            {
                "Test": test,
                "Saved requirements": ", ".join(assignments[0]),
                **{
                    f"{label} requirements": ", ".join(ids)
                    for label, ids in zip(labels, assignments[1:], strict=True)
                },
            }
            for test, assignments in conflicts.items()
        ], hide_index=True)
        # Keep the saved comparison visible and let the engine explain the refusal.
        return frozen
    previous = {
        test.test_id: test.status
        for row in criterion_ci_statuses(bundle, saved) for test in row.tests
    }
    declared = {test for mapping in suggestions for tests in mapping.values() for test in tests}
    reported = {test for attempt in attempts for test in attempt.outcomes}
    fresh = sorted((declared | reported) - previous.keys())
    case_labels = render_mapping_results([
        {
            "Test": test,
            "Saved requirements": ", ".join(cid for cid, tests in frozen.items() if test in tests),
            "Saved result": CI_STATUS_LABELS.get(previous.get(test, ""), "New test"),
            **{
                label: CI_STATUS_LABELS.get(attempt.outcomes.get(test, ""), "No result")
                for label, attempt in zip(labels, attempts, strict=True)
            },
        }
        for test in sorted(previous.keys() | set(fresh))
    ], attempts, rerun_only=True)
    for label, attempt in zip(labels, attempts, strict=True):
        for test, detail in attempt.failure_details.items():
            prefix = f"{label} · " if len(attempts) > 1 else ""
            st.text(f"{prefix}{test}\n{detail}")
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
                default=sorted({
                    test for proposal in suggestions for test in proposal.get(cid, ())
                } & set(fresh)),
            )
            if selected:
                additions[cid] = sorted(selected)
                mapping.setdefault(cid, []).extend(additions[cid])
        if attempts[0].format == "junit":
            with group:
                group_junit_tests(
                    bundle, key, set(fresh), additions, frozen=frozen, attempts=attempts,
                )
    if attempts[0].format == "junit":
        render_assigned_name_cautions(bundle, mapping, attempts, saved=True)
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


def _parallel_target(saved: CIStatusManifest, key: str) -> tuple[str, int] | None:
    jobs = saved_parallel_jobs(saved)
    if not jobs or not st.checkbox(
        "Add parallel jobs to a saved attempt", key=f"{key}_parallel",
        on_change=invalidate_note_evidence,
        help="Recover reports from other jobs even after a newer attempt was saved.",
    ):
        return None
    choices = {
        f"Run {run} · Attempt {number} · Jobs {', '.join(existing)}": (run, number)
        for (run, number), existing in jobs.items()
    }
    label = st.selectbox(
        "Saved attempt", list(choices), key=f"{key}_parallel_target",
        on_change=invalidate_note_evidence,
    )
    return choices[label]


def recovery_pin(
    suffix: str, uploads: list[tuple[BytesIO, bytes]], links: ReattachedLinks,
) -> str:
    """Bind the live inputs independently of the saved decision history."""
    return sha256(repr((
        suffix,
        tuple(sha256(raw).digest() for _, raw in uploads),
        tuple(sha256(raw).digest() for _, raw in links.uploads),
    )).encode()).hexdigest()


def prepare_inspected_job(
    start: RecoveryStart, pin: str, bundle: ReviewBundle, saved: CIStatusManifest,
    baseline: bytes, links: ReattachedLinks, uploads: list[tuple[BytesIO, bytes]],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None, *,
    before_note: AbstractContextManager | None, comparison: CIStatusComparison | None,
) -> CIStatusView | None:
    fingerprints = (
        (comparison.previous_sha256, comparison.current_sha256)
        if comparison else (sha256(baseline).hexdigest(),)
    )
    try:
        if (
            pin != start.pin or fingerprints != start.plan.manifest_sha256
            or start.saved_fingerprint != st.session_state.get("saved_review_fingerprint")
        ):
            raise ValueError
        start.require_current(bundle, st.session_state.get("decision_reviewer", ""))
    except ValueError:
        st.warning("The job preparation expired. Select the current inputs and inspect again.")
        return None
    run = start.preview.attempt
    st.markdown("**Recover a report from the inspected job**")
    st.text(
        f"Run {run.id} · Attempt {run.run_attempt} · Job {start.job_id}\n"
        f"Selected checks · {', '.join(start.plan.selected)}"
    )
    st.caption(
        "Check the job output and actual checkout. The original CI remains visible until "
        "you confirm. Keep the downloaded comparison to resume later."
    )
    if st.button(
        "Return to original CI", key=f"exit_recovery_{start.nonce}",
        on_click=invalidate_note_evidence,
    ):
        st.session_state.pop("recovery_attempt", None)
        st.rerun()
    st.session_state["prepare_recovery"] = start
    view, sources = _append_rerun(
        bundle, saved, baseline, f"job_recovery_{start.nonce}", uploads, prepare_download, True,
        fill_gap=True, parallel_to=None, links=links, before_note=before_note, inspected=start,
    )
    if view is not None or st.session_state.get("ci_note_origin", "").startswith("prepared:"):
        return view
    # Do not offer the original as an updated download while the new report is pending.
    if comparison:
        if isinstance(sources, PendingSources):
            return render_unchecked_comparison(comparison, sources)
        return render_ci_result_summary(
            comparison, comparison.test_changes(), pending_rerun=True,
            mapping_changes=links.changes, report_fingerprints=links.fingerprints,
            uploaded_cases=links.uploaded_cases, archives=sources,
        )
    original = CIStatusView.from_manifest(
        bundle, saved, criterion_ci_statuses(bundle, saved), fingerprints[-1], pending_rerun=True,
        mapping_changes=links.changes, report_fingerprints=links.fingerprints,
        uploaded_cases=links.uploaded_cases,
        archives=sources if isinstance(sources, CheckedArchives) else CheckedArchives(),
    )
    if isinstance(sources, PendingSources):
        return original.awaiting_sources(sources)
    return original


def _append_rerun(
    bundle: ReviewBundle, saved: CIStatusManifest, baseline: bytes, key: str,
    uploads: list[tuple[BytesIO, bytes]],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None, review_saved: bool,
    *, fill_gap: bool, parallel_to: tuple[str, int] | None, links: ReattachedLinks,
    before_note: AbstractContextManager | None = None,
    inspected: RecoveryStart | None = None, inbox_recovery: bool = False,
    inbox_report: SelectedRecovery | None = None,
) -> tuple[CIStatusView | None, CheckedArchives | PendingSources]:
    """Return the confirmed view or a separate source check for the saved baseline."""
    if parallel_to:
        run, number = parallel_to
        key += f"_parallel_{run}_{number}"
        st.markdown("**1 · Supply another job from this attempt**")
        st.caption(
            "Verify the original job and tested commit. Use a different numbered job link for "
            "each report. Saved job numbers alone cannot establish whether all jobs are present."
        )
        st.code(
            f"https://github.com/{saved.repository}/actions/runs/{run}/attempts/{number}/job/JOB_ID",
            language=None,
        )
    elif fill_gap:
        st.markdown("**1 · Supply missing attempts on the reviewed commit**")
        st.caption("Choose the original reports for missing numbers in the same workflow run.")
    else:
        st.markdown("**1 · Add reruns on the reviewed commit**")
    st.caption(
        "The saved current results become the baseline. Earlier assignments stay fixed. "
        "Download a new comparison to keep these results. Your original file stays unchanged."
    )
    _render_saved_runs(saved)
    archives = ArchiveReview(
        inspected.preview, recovery_job=inspected.job_id, recovery_manifest=saved,
    ) if inspected else ArchiveReview.for_review(
        bundle, key, discover=prepare_download is not None, recover=saved,
        later=not fill_gap and not parallel_to, parallel_to=parallel_to,
    )
    archives.baseline_sha256 = sha256(baseline).hexdigest()
    if inspected is None:
        archives.recovery_target = parallel_to or ("missing" if fill_gap else "later")
    # Retain only matched uploads. A gap fill can shift every subsequent report row,
    # so compare ZIPs by run ID and let the combined manifest assign positions.
    baseline_sources: CheckedArchives | PendingSources = PendingSources()
    try:
        baseline_sources = archives.recheck_saved(saved, links.archives)
        label = "Missing attempt" if fill_gap else "New rerun"
        if parallel_to:
            label = "Parallel job"
        choice = read_attempt(
            label, key + "_new", uploads, archives, bundle, inbox_report=inbox_report,
        )
        if choice is None:
            return None, baseline_sources
        selected = [choice]
        capacity = MAX_GUIDED_ATTEMPTS - len(saved.runs) - 1
        if capacity > 0 and inspected is None:
            extra = st.number_input(
                "Additional reports", min_value=0, max_value=capacity, value=0,
                key=f"{key}_additional", on_change=invalidate_note_evidence,
                help="Include reports in attempt order. For parallel jobs use distinct job links.",
            )
            if extra:
                st.caption(
                    f"Report 1 is the first upload above. Add {extra} more in the same format. "
                    "Check all sources and mappings together before confirming."
                )
            first_zip = uploads[-1][1] if label in archives.multi_report_zips else None
            for index in range(2, extra + 2):
                report_key = f"{key}_report_{index}"
                reuse = False
                if first_zip is not None:
                    digest = sha256(first_zip).hexdigest()
                    reuse = st.checkbox(
                        f"Use the first ZIP for additional report {index}",
                        key=f"{report_key}_reuse_{digest}", on_change=invalidate_note_evidence,
                        help="Choose a separate report. Verify each source and attempt.",
                    )
                    if reuse:
                        report_key += f"_from_first_{digest}"
                item = read_attempt(
                    f"Additional report {index}", report_key, uploads, archives, bundle,
                    reuse_zip=first_zip if reuse else None,
                )
                if item is None:
                    return None, baseline_sources
                selected.append(item)
        attempts = [item[1] for item in selected]
        if len({attempt.format for attempt in attempts}) > 1:
            raise ValueError("Use the same result format for all new reports.")
        mapping_key = key + "".join(item[2] for item in selected)
        mapping = _extend_mapping(bundle, saved, attempts, mapping_key)
        reports = tuple(raw for raw, _, _ in selected if raw is not None)
        if len(reports) != len(selected):
            return None, baseline_sources
        render_linked_test_source(bundle, mapping_key, selected, mapping)
        prepared = append_ci_attempt(
            bundle, baseline, reports[0], expected_tests=mapping, fill_gap=fill_gap,
            additional_reruns=reports[1:], parallel_to=parallel_to,
            baseline_links=links.audit, baseline_reports=links.fingerprints,
        )
        if links.uploads:
            uploads.extend(links.uploads)
            mapping_key += sha256(b"".join(
                sha256(data).digest() for _, data in links.uploads
            )).hexdigest()
        confirmed = confirm_preparation(
            bundle, prepared, uploads, mapping_key=mapping_key, prepare_download=prepare_download,
            review_saved=review_saved, archives=archives, attempts=attempts,
            retained_cases=links.uploaded_cases,
            retained_run_ids=frozenset(run.run_id for run in saved.runs), before_note=before_note,
            inbox_recovery=inbox_recovery,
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
    review_saved: bool, inbox_baseline: bytes | None = None,
    inbox_listing: RunPreview | None = None, inbox_report: SelectedRecovery | None = None,
) -> CIStatusView | None:
    """Extend an explicitly supplied baseline without fabricating a previous comparison."""
    key = f"baseline_{widget_suffix}_{bundle.criteria_revision_number}"
    if inbox_baseline is None:
        st.caption(
            "Use a prepared manifest for this PR, confirmed criteria and tested commit. "
            "It contains only the results and mappings you saved. If you have a comparison "
            "file, resume that file to retain both inputs."
        )
        uploaded = st.file_uploader(
            "Prepared CI manifest", type=["json"], max_upload_size=1, key=key,
            on_change=invalidate_note_evidence,
        )
        if uploaded is None:
            return None
        if uploaded.size > MAX_CI_STATUS_BYTES:
            st.error("Choose a manifest up to 1 MiB.")
            return None
    else:
        uploaded = BytesIO(inbox_baseline)
    try:
        payload = uploaded.getvalue()
        if len(payload) > MAX_CI_STATUS_BYTES:
            raise ValueError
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
    if inbox_listing is not None:
        st.session_state.pop("github_preview_error", None)
        st.session_state.pop("github_attempt", None)
        st.session_state.pop("ci_archive_confirmation", None)
        target = key
        if inbox_listing.cited_run_id and any(
            gap.run_id == str(inbox_listing.cited_run_id)
            for gap in missing_actions_attempts(saved, bundle.review.head_sha)
        ):
            # Seed this navigation once. A later toggle or failed refresh stays authoritative.
            st.session_state[key + "_fill"] = True
            target += "_missing"
        st.session_state["github_runs"] = (target, inbox_listing)
    links = render_link_sources(bundle, payload, key=key)
    if isinstance(links, PendingSources):
        view = CIStatusView.from_manifest(bundle, saved, statuses, digest).awaiting_sources(links)
        _inspect_saved_results(saved, view, bundle.review.head_sha)
        return view
    gaps = attempt_history_gaps(saved, bundle.review.head_sha)
    baseline_notices = st.container()
    if inbox_report and (inbox_baseline is None or inbox_report.baseline_sha256 != digest):
        st.error("Reopen this report with the original inbox files.")
        return None
    if inbox_report and inbox_report.lead:
        lead = inbox_report.lead
        fill_gap = lead.kind == "Missing attempt"
        parallel = (lead.run, lead.attempt) if lead.kind == "Parallel job" else None
        st.text(f"Selected ZIP member {lead.member} · {lead.label()}")
    else:
        if inbox_report:
            st.text(f"Selected ZIP member {inbox_report.member} · Unverified JUnit")
        fill_gap = bool(gaps) and st.checkbox(
            "Fill a missing attempt in this manifest", key=key + "_fill",
        )
        parallel = None if fill_gap else _parallel_target(saved, key)
    if fill_gap:
        key += "_missing"
    result, sources = _append_rerun(
        bundle, saved, payload, key, [(uploaded, payload)], prepare_download, review_saved,
        fill_gap=fill_gap, links=links,
        parallel_to=parallel, inbox_recovery=inbox_baseline is not None,
        inbox_report=inbox_report,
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
    draft_key: str | None = None, recovery: RecoveryStart | None = None,
) -> CIStatusView | None:
    """Attach an explicitly selected manifest pair to the current review for this session."""
    locked = prepare_download is None and not draft_key
    if locked and (
        not recovery or not review_saved or st.session_state.get("final_acceptance_note_context")
    ):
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
    pin = ""
    if not reason and review_saved and (prepare_download is not None or recovery):
        uploads = [(uploaded, payload)]
        pin = recovery_pin(key, uploads, links)
        if recovery:
            prepared = prepare_inspected_job(
                recovery, pin, bundle, comparison.current_manifest, comparison.current_payload,
                links, uploads, prepare_download, before_note=before_note, comparison=comparison,
            )
            if prepared is not None or "prepare_recovery" in st.session_state:
                return prepared
    if locked:
        return None
    if reason:
        st.caption(f"Appending a rerun is unavailable. {reason}")
    else:
        key = f"append_{widget_suffix}_{digest}"
        gaps = attempt_history_gaps(comparison.current_manifest, bundle.review.head_sha)
        fill_gap = bool(gaps) and st.checkbox(
            "Fill a missing attempt in this comparison", key=f"{key}_fill",
            on_change=invalidate_note_evidence,
            help="Supply earlier numbered results. All saved attempts and links stay in place.",
        )
        parallel = None if fill_gap else _parallel_target(comparison.current_manifest, key)
        if fill_gap or parallel or st.checkbox(
            "Append a rerun to this comparison", key=key, on_change=invalidate_note_evidence,
        ):
            if fill_gap:
                key += "_missing"
                for note in gaps:
                    st.caption(note)
            extended, sources = _append_rerun(
                bundle, comparison.current_manifest, comparison.current_payload, key,
                [(uploaded, payload)], prepare_download, review_saved,
                fill_gap=fill_gap, parallel_to=parallel, links=links, before_note=before_note,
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

    view = render_prepared_comparison(
        comparison, require_current_inputs, prepare_download, review_saved=review_saved,
        mapping_audit=links.audit, report_fingerprints=links.fingerprints,
        uploaded_cases=links.uploaded_cases, archives=links.archives,
    )
    return replace(view, recovery_pin=pin, recovery_blocker=reason or "")
