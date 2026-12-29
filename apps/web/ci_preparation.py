"""Prepare an inspectable comparison from separate local results in the workbench."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from io import BytesIO
from threading import Event

import streamlit as st
from pydantic import ValidationError

from apps.web.ci_comparison import CIStatusView, render_prepared_comparison
from apps.web.ci_discovery import attempt_url, render_ci_discovery
from apps.web.ci_links import CheckedArchives, job_summary_input, record_artifact_claim
from apps.web.ci_note import (
    SelectedArchive,
    actions_link_column,
    archive_columns,
    invalidate_note_evidence,
    render_mapping_changes,
)
from apps.web.ci_source import (
    UploadedCase,
    attempt_source_columns,
    inspect_test_source,
    mapped_source_cases,
    mapping_cautions,
    match_uploaded_cases,
    render_attempt_source_context,
    render_wording_conflicts,
    source_matches,
    title_signs,
    wording_groups,
)
from apps.web.deferred_exports import ExportRenderer, deferred_ci_export
from apps.web.report_candidates import render_scan, search_member_titles
from scopeproof_core.github.discovery import AttemptPreview
from scopeproof_core.importers.ci_artifact import (
    MAX_CI_ARTIFACT_BYTES,
    JUnitPreparationFingerprints,
    inspect_ci_artifact,
    normalize_archive_sha256,
    prepare_junit_with_fingerprints,
    read_ci_artifact_member,
)
from scopeproof_core.importers.ci_attempt import (
    JUnitOperators,
    JUnitVariant,
    ParsedCIAttempt,
    is_opaque_junit_id,
    parse_ci_attempt,
)
from scopeproof_core.reporting.ci_snapshot import (
    ZipSourceWarnings,
    build_ci_status_snapshot,
    export_ci_status_snapshot_html,
    format_attempt_outcomes,
    shared_zip_sources,
)
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_preparation import (
    MAX_GUIDED_ATTEMPTS,
    CIPreparation,
    JobSummaryHeadMismatch,
    JobSummaryXMLMismatch,
    SuppliedAttempt,
    conflicting_assignments,
    github_attempt_link,
    github_numbered_job_link,
    job_summary_xml_digest,
    numbered_job_id,
    parameter_case_groups,
    prepare_ci_inputs,
    read_junit_job_summary,
    review_mapping_reuse,
    saved_parallel_jobs,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    MAX_TEST_MAPPINGS,
    MAX_TESTS_PER_CRITERION,
    CIStatusManifest,
    CIStatusRun,
    CIStatusRunReference,
    criteria_by_test,
    criterion_ci_statuses,
    github_actions_identity,
    load_ci_status_manifest,
)
from scopeproof_core.reviews.junit_suggestions import review_suggestions
from scopeproof_core.schemas.models import Review, ReviewBundle
from scopeproof_core.storage.ci_queue import SelectedRecovery
from scopeproof_core.verification.report_candidates import (
    RecoveryTarget,
    ReportArchive,
    recovery_choices,
    scan_parsed,
)

_EXPIRED = "Prepared results expired. Confirm the current files and mappings again."


@dataclass
class ArchiveReview:
    """Collect matching ZIP details for this render only, across all fresh uploads."""

    preview: AttemptPreview | None
    matches: list[tuple[str, int, int, tuple[int, int] | None]] = field(default_factory=list)
    zip_sizes: dict[str, int] = field(default_factory=dict)
    zip_by_label: dict[str, str] = field(default_factory=dict)
    selected: tuple[SelectedArchive, ...] = ()
    unmatched: list[tuple[str, tuple[tuple[int, str], ...]]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    zip_notices: list[tuple[str, str]] = field(default_factory=list)
    expected_digests: list[tuple[str, str]] = field(default_factory=list)
    summary_artifacts: list[tuple[str, int, str, str]] = field(default_factory=list)
    xml_checks: set[str] = field(default_factory=set)
    historical: bool = False
    saved_job_ids: frozenset[str] = frozenset()
    recovery_manifest: CIStatusManifest | None = field(default=None, repr=False)
    recovery_job: int | None = None
    recovery_target: RecoveryTarget | None = None
    selected_runs: tuple[CIStatusRun, ...] = field(default=(), repr=False)
    multi_report_zips: set[str] = field(default_factory=set)
    search: ReportArchive | None = field(default=None, repr=False)
    baseline_sha256: str | None = None

    def conflicts_with_skip(self, run: CIStatusRun) -> bool:
        """Only a fresh inspection of this exact source can dispute a new execution claim."""
        if self.historical or self.preview is None:
            return False
        inspected = self.preview.attempt
        citation = github_actions_identity(
            run.source_url, include_subpaths=True, run_id=run.run_id,
        )
        return (
            citation is not None
            and citation[0].casefold() == inspected.repository.full_name.casefold()
            and citation[1:] == (str(inspected.id), inspected.run_attempt)
            and run.head_sha == inspected.head_sha
            and (inspected.was_skipped or (
                self.preview.jobs is not None and numbered_job_id(run) in {
                    str(job.id) for job in self.preview.jobs.jobs if job.was_skipped
                }
            ))
            and any(result != "skipped" for result in run.outcomes.values())
        )

    def merge_mismatch(self, reported: str) -> str | None:
        """Compare an explicit commit claim only with this review's live inspection."""
        if (
            not self.historical and self.preview and self.preview.test_merge_sha
            and reported.lower() == self.preview.test_merge_sha
            and self.preview.test_merge_sha != self.preview.attempt.head_sha
        ):
            return (
                "The supplied commit matches the inspected test merge and differs from the "
                "reviewed PR head. Check the job checkout. If it tested the merge, supply "
                "a new report from the PR head. Do not relabel the merge result."
            )
        return None

    def source_error(self, error: ValueError) -> str:
        if isinstance(error, JobSummaryHeadMismatch):
            return self.merge_mismatch(error.reported) or str(error)
        return str(error)

    def recheck_saved(
        self, saved: CIStatusManifest, checked: CheckedArchives,
    ) -> CheckedArchives:
        """Compare only reattached ZIPs with the inspection for this preparation."""
        self.selected = checked.selected
        self.zip_sizes.update(checked.zip_sizes)
        reported = {}
        for label, artifact, run_id, digest in checked.summary_artifacts:
            reported[label] = self.check_reported_artifact(
                label, artifact, digest, saved.repository, run_id,
            )
        if not self.preview or not self.selected:
            return checked
        digests = {item.run_id: item.sha256 for item in self.selected}
        for position, run in enumerate(saved.runs, 1):
            if digest := digests.get(run.run_id):
                _show_archive_matches(
                    self, f"Saved input · report row {position}", digest, run.source_url,
                    run_id=run.run_id, reported_artifact=reported.get(run.run_id),
                )
        # Freeze only the saved input before reading any proposed rerun. A pending
        # preview can inform the queue and draft but never issue an export.
        disputed = {digest for digest, _ in self.zip_notices}
        return replace(
            checked, warnings=(*checked.warnings, *self.warnings), export=None,
            checks=checked.checks.union(a.run_id for a in self.selected if a.sha256 in disputed),
        )

    def shared_sources(self, manifest: CIStatusManifest) -> dict[str, str]:
        """Compare fresh ZIP uploads only, in the order shown in the preview."""
        sources = {item.run_id: item.sha256 for item in self.selected}
        return shared_zip_sources(manifest, sources)

    def check_reported_artifact(
        self, label: str, artifact: int, digest: str, repository: str, run_id: str,
    ) -> int | None:
        """Scope the comparison to the reported run, even if other ZIPs share its digest."""
        record_artifact_claim(self.summary_artifacts, label, artifact, run_id, digest)
        inspected = self.preview
        if (
            not inspected or not inspected.files
            or inspected.attempt.repository.full_name.casefold() != repository.casefold()
        ):
            return None
        for item in inspected.files.artifacts:
            if item.id != artifact or item.expired:
                continue
            if str(inspected.attempt.id) != run_id:
                raise ValueError(
                    f"GitHub artifact #{artifact} is listed under run {inspected.attempt.id}, "
                    f"but the summary cites run {run_id}. Check the original job and download."
                )
            if item.sha256 not in (None, digest) or item.size_in_bytes != self.zip_sizes[digest]:
                raise ValueError(
                    f"GitHub artifact #{artifact} has a different ZIP digest or size. "
                    "Check the original summary and download."
                )
        return artifact if str(inspected.attempt.id) == run_id else None

    def size_conflicts(self, digest: str | None) -> list[str]:
        """Compare the uploaded ZIP itself, before any member selection or conversion."""
        if digest is None or not self.preview:
            return []
        return [
            f"#{item.id} reports {item.size_in_bytes} bytes" if item.size_in_bytes < 2**63
            else f"#{item.id} reports an unsupported size"
            for item in self.preview.matching_artifacts(digest)
            if self.zip_sizes[digest] != item.size_in_bytes
        ]

    @classmethod
    def for_review(
        cls, bundle: ReviewBundle, suffix: str, *, discover: bool,
        recover: CIStatusManifest | None = None, later: bool = False,
        parallel_to: tuple[str, int] | None = None,
    ) -> ArchiveReview:
        if discover:
            if recover is None:
                return cls(render_ci_discovery(bundle, widget_suffix=suffix))
            preview = render_ci_discovery(
                bundle, widget_suffix=suffix, recover=recover, later=later, parallel_to=parallel_to,
            )
            saved = frozenset(
                job for group in saved_parallel_jobs(recover).values() for job in group
            )
            return cls(preview, saved_job_ids=saved, recovery_manifest=recover)
        # No discovery or copying during a draft. Recheck bytes only against the
        # exact public metadata already inspected for these review inputs.
        review = bundle.review
        prior = st.session_state.get("ci_archive_confirmation")
        bound, cached = st.session_state.get("github_attempt", (None, None))
        if (
            st.session_state.get("final_acceptance_note_context")
            and prior and len(prior) == 3 and bound == suffix
            and isinstance(cached, AttemptPreview)
            and cached.attempt.repository.full_name.casefold() == review.repository.casefold()
            and cached.attempt.head_sha == review.head_sha
            and sha256(cached.model_dump_json().encode()).hexdigest() == prior[2]
        ):
            return cls(cached, historical=True)
        return cls(None)


def _unmatched_artifact_notice(
    preview: AttemptPreview, artifact: int, cited_attempt: int | None,
) -> str:
    """Explain a pasted ID separately from any other artifact matching the ZIP bytes."""
    if preview.files is None:
        return ""
    item = next((row for row in preview.files.artifacts if row.id == artifact), None)
    details = [f"Reported artifact #{artifact} is outside the visible live ZIP matches."]
    if item is None:
        details.append("The ID is not visible in this listing.")
    elif item.expired:
        details.append("The ID is listed as expired. Check the source of the retained copy.")
    elif item.sha256 is None:
        details.append("GitHub supplied no digest for that ID.")
        run = preview.attempt
        if hint := item.junit_attempt_hint:
            details.append(f"The name suggests run {hint[0]}, attempt {hint[1]}.")
        if cited_attempt and (cited_attempt != run.run_attempt or hint):
            details.append(
                f"The summary cites attempt {cited_attempt}. "
                f"You inspected run {run.id}, attempt {run.run_attempt}."
            )
        if item.mentions_commit(preview.test_merge_sha):
            details.append(
                f"The reported artifact name mentions the test merge SHA {preview.test_merge_sha}. "
                "Check the job checkout separately."
            )
    details.append("Check the original job and download.")
    return " ".join(details) + " "


def _show_archive_matches(
    archives: ArchiveReview, label: str, digest: str | None, source_url: str | None = None,
    *, run_id: str | None = None, reported_artifact: int | None = None,
) -> None:
    preview = archives.preview
    if digest is None or preview is None:
        return
    try:
        citation = (
            github_actions_identity(source_url, include_subpaths=True, run_id=run_id)
            if source_url else None
        )
    except ValueError:
        # A partially entered URL is validated separately before confirmation.
        citation = None
    run = preview.attempt
    cited_run = (
        citation is not None and citation[0].casefold() == run.repository.full_name.casefold()
        and citation[1] == str(run.id)
    )
    matches = preview.matching_artifacts(digest)
    skipped = run.was_skipped and (
        (citation is not None and cited_run and citation[2] in (None, run.run_attempt))
        or (citation is None and bool(matches))
    )
    if preview.files is None and not skipped and not (preview.artifact_conflict and cited_run):
        return
    if archives.historical:
        notice = (
            f"Historical GitHub metadata · Run {run.id}, attempt {run.run_attempt} · "
            f"Checked {preview.retrieved_at.isoformat()}. No new lookup was made."
        )
        if notice not in archives.warnings:
            archives.warnings.append(notice)
            st.caption(notice)

    def warn(message: str) -> None:
        notice = f"{label} · {message}"
        archives.warnings.append(notice)
        archives.zip_notices.append((digest, notice))
        st.warning(message)

    skip_notice = (
        f"GitHub marked run {run.id}, attempt {run.run_attempt} as skipped. "
        "Check which job and attempt produced the report."
    )
    if skipped and not matches:
        warn(skip_notice)
    if preview.files is None and not preview.artifact_conflict:
        return
    if preview.files is None:
        warn(
            f"Conflicting artifact metadata for GitHub run {run.id}. "
            "The listing cannot identify this ZIP. Verify the original download, "
            "producing job and tested commit before relying on this report."
        )
        return

    outside = ""
    if reported_artifact and all(item.id != reported_artifact for item in matches):
        outside = _unmatched_artifact_notice(
            preview, reported_artifact, citation[2] if citation else None,
        )
    if matches:
        archives.matches.extend(
            (digest, item.id, item.size_in_bytes, item.junit_attempt_hint) for item in matches
        )

        ids = ", ".join(f"#{item.id}" for item in matches)
        conflicts = [
            f"#{artifact} suggests run {workflow}, attempt {attempt}"
            for artifact, workflow, attempt in preview.conflicting_hints(digest)
        ]
        sizes = archives.size_conflicts(digest)
        if sizes:
            match = (
                f"ZIP digest matches {ids} from GitHub run {run.id}. "
                f"ZIP size differs from GitHub metadata. Uploaded {archives.zip_sizes[digest]} "
                f"bytes. {'. '.join(sizes)}. Check the original archive and job."
            )
        else:
            match = f"ZIP bytes match {ids} from GitHub run {run.id}."
        match = outside + match
        if skipped:
            match += " " + skip_notice
        merge_hints = preview.merge_name_hints(digest)
        if merge_hints:
            labels = ", ".join(f"#{item}" for item in merge_hints)
            match += (
                f" The test merge SHA {preview.test_merge_sha} appears in the name of {labels}. "
                "Compare the job's checkout with the reviewed PR head."
            )
        shared = len(matches) > 1
        if shared:
            match += (
                " Multiple live artifacts share this digest. Check the original job to "
                "identify the download. These matches cannot establish separate executions."
            )
        if conflicts:
            warn(
                f"{match} The artifact name for {'. '.join(conflicts)}. "
                f"You inspected run {run.id}, attempt {run.run_attempt}. "
                "Check the original job summary before confirming the source."
            )
            # Link only within the inspected run when every matching name agrees.
            hints = {item.junit_attempt_hint for item in matches}
            if len(hints) == 1 and (hint := hints.pop()):
                workflow, attempt = hint
                if workflow == run.id and attempt < run.run_attempt:
                    st.markdown(
                        f"[Open suggested attempt {attempt} on GitHub]"
                        f"(https://github.com/{run.repository.full_name}/actions/runs/"
                        f"{run.id}/attempts/{attempt})"
                    )
        if citation and (
            citation[0].casefold() != run.repository.full_name.casefold()
            or citation[1] != str(run.id)
        ):
            warn(
                f"{match} The report cites GitHub run {citation[1]}. "
                "The run or repository differs. Check the selected report before confirming."
            )
        elif citation and citation[2] is not None and citation[2] != run.run_attempt:
            warn(
                f"{match} The report cites attempt {citation[2]}. "
                f"You inspected attempt {run.run_attempt}. "
                "Check which attempt produced the report before confirming."
            )
        elif (shared or sizes or outside or merge_hints or skipped) and not conflicts:
            warn(match)
        elif source_url and not citation:
            st.caption(f"{match} Verify the report source separately using the supplied link.")
        elif not conflicts:
            st.success(match)
        st.caption("The match covers the ZIP only. Check the attempt and tested commit separately.")
    elif cited_run and (unmatched := preview.unmatched_zip_digests(digest)):
        message = (
            f"No live artifact digest matches this ZIP for GitHub run {run.id}. "
            "Check the original download and job before relying on this source."
        )
        archives.unmatched.append((digest, unmatched))
        warn(outside + message)
    elif outside:
        warn(outside + "Incomplete metadata cannot establish a mismatch.")
    elif any(a.sha256 and not a.expired for a in preview.files.artifacts):
        st.caption(
            f"No matching SHA-256 among the visible artifacts for run {preview.attempt.id}. "
            "Check the original ZIP and run before using the file."
        )


# A selected report can keep its mapping widgets while its source is being
# corrected. Only a complete SuppliedAttempt may enter preparation.
ReportSelection = tuple[SuppliedAttempt | None, ParsedCIAttempt, str]


def read_attempt(
    label: str, key: str, uploads: list[tuple[BytesIO, bytes]], archives: ArchiveReview,
    bundle: ReviewBundle, *, initial: bool = False, reuse_zip: bytes | None = None,
    inbox_report: SelectedRecovery | None = None,
) -> ReportSelection | None:
    """Keep parsed JUnit tests editable while the reviewer corrects their provenance."""
    selected = _read_report(
        label, key, uploads, archives, bundle.review, reuse_zip=reuse_zip,
        inbox_report=inbox_report,
    )
    if selected is None:
        return None
    raw, preview, identity = selected
    if raw is not None:
        try:
            _, run = raw.bind(bundle)
        except ValueError as error:
            # An embedded identity mismatch cannot be corrected in the JUnit fields.
            if preview.format != "junit" or isinstance(error, ValidationError):
                raise
            st.error(f"{label} results · {error}")
        else:
            if archives.recovery_job is not None:
                inspected = archives.preview.attempt if archives.preview else None
                if not inspected or github_numbered_job_link(
                    run.source_url, bundle.review.repository,
                ) != (str(inspected.id), inspected.run_attempt, str(archives.recovery_job)):
                    raise ValueError("Choose a report from the selected job, run and attempt.")
            if archives.conflicts_with_skip(run):
                st.error(
                    f"{label} results · This file reports execution, but GitHub marked the "
                    "cited attempt or job as skipped. Check the original job and supply its report "
                    "and source together. The mappings remain a draft."
                )
                return (None, preview, identity) if preview.format == "junit" else None
            if preview.format != "manifest":
                archives.recovery_target = None
            elif archives.recovery_target is not None:
                archives.selected_runs += (run,)
            if digest := archives.zip_by_label.get(label):
                reported = next((
                    artifact for name, artifact, _, _ in archives.summary_artifacts if name == label
                ), None)
                archives.selected += (SelectedArchive(
                    run.run_id, digest, reported, xml_checked=label in archives.xml_checks,
                ),)
            if initial and numbered_job_id(run):
                st.caption(
                    "For a parallel job on this attempt, select Include a targeted rerun and add "
                    "its report in the same format. Use a distinct numbered GitHub job link "
                    "for each report."
                )
            return selected
    st.info(
        f"{label} results · Draft mappings only. Verify the run ID, attempt number, "
        "tested commit and source URL before confirming."
    )
    return None, preview, identity


def _prepare_opaque(label: str, key: str, identity: str) -> bool:
    return st.checkbox(
        f"Prepare opaque IDs for {label.lower()} results", key=f"{key}_opaque_{identity}",
        on_change=invalidate_note_evidence,
        help="For original JUnit XML only. Replace names and paths with stable pseudonyms "
             "in memory. Keep the original for checking each case. Use this on every attempt.",
    )


def _copy_inspected_source(
    archives: ArchiveReview, key: str, label: str, preview: AttemptPreview,
) -> None:
    run = preview.attempt
    url = attempt_url(run)
    if archives.recovery_job is not None:
        st.session_state.setdefault(f"{key}_run", str(run.id))
        st.session_state.setdefault(f"{key}_num", run.run_attempt)
        st.session_state.setdefault(f"{key}_source", f"{url}/job/{archives.recovery_job}")
        return
    suffix = ""
    if preview.jobs:
        options = {
            f"{job.id} · {job.name}": job.id for job in preview.jobs.jobs
            if not job.was_skipped and str(job.id) not in archives.saved_job_ids
        }
        if options:
            selection = st.selectbox(
                f"Job for {label.lower()} results", list(options), index=None,
                key=f"{key}_job_choice_{run.id}_{run.run_attempt}_{preview.jobs_checked_at}",
                on_change=invalidate_note_evidence,
                help="Choose the actual producing job. Already saved and skipped jobs are omitted.",
            )
            if selection is not None:
                job = options[selection]
                url += f"/job/{job}"
                suffix = f" · job {job}"
    if st.button(
        f"Copy run {run.id} · attempt {run.run_attempt}{suffix} to {label.lower()} results",
        key=f"{key}_copy_{run.id}_{run.run_attempt}{suffix}",
        on_click=invalidate_note_evidence,
        help="Replace the run ID, attempt number and URL. Re-enter the commit tested by CI.",
    ):
        st.session_state.update({
            f"{key}_run": str(run.id), f"{key}_num": run.run_attempt,
            f"{key}_source": url, f"{key}_head": "",
        })


def _offer_recovery_reports(
    search: ReportArchive, saved: CIStatusManifest, head: str, focus: str,
    archives: ArchiveReview, label: str, selector: str, expected: str,
) -> None:
    target = archives.recovery_target
    if target is None:
        return
    choices = recovery_choices(search, saved, head, focus, target, archives.selected_runs)
    if isinstance(target, tuple):
        purpose = f"other jobs in run {target[0]} attempt {target[1]}"
    else:
        purpose = "missing attempts" if target == "missing" else "later attempts of saved runs"
    if not choices:
        st.caption(
            f"No distinct compatible JSON report for {purpose} on this check. "
            "For JUnit, choose the file manually and verify the original job."
        )
        return
    st.caption(
        f"{focus} · Possible matches for {purpose}. Positions use the saved mapping. "
        "A file choice changes the preview only. Check the source and tested commit."
    )
    for choice in choices:
        name, report = search.parsed[choice.member - 1]
        if report is None:
            continue
        title = f"Choose member {choice.member} · Run {choice.run} · Attempt {choice.attempt}"
        if choice.job:
            title += f" · Job {choice.job}"
        reasons = [
            f"{reason} " + ", ".join(map(str, positions))
            for reason, positions in (
                ("No saved result at", choice.unreported), ("Saved conflict at", choice.disputed),
                ("Saved skip at", choice.skipped), ("Saved failure at", choice.failed),
                ("Other commit at", choice.stale), ("Opposes saved pass at", choice.opposes_pass),
                ("Only skips in this file at", choice.skip_only),
            ) if positions
        ]
        st.text(f"{name} · " + (" · ".join(reasons) or "Mapped test reported"))
        if st.button(
            f"{title} for {label.lower()}", key=f"{selector}_choose_{focus}_{choice.member}",
            disabled=(
                st.session_state.get(selector) == name
                or bool(expected and expected.removeprefix("sha256:") != search.digest)
            ),
            on_click=invalidate_note_evidence,
        ):
            # Use the ordinary picker and its full binding, source checks and confirmation.
            st.session_state[selector] = name


def _read_report(
    label: str, key: str, uploads: list[tuple[BytesIO, bytes]], archives: ArchiveReview,
    review: Review, *, reuse_zip: bytes | None = None, inbox_report: SelectedRecovery | None = None,
) -> ReportSelection | None:
    uploaded = None if reuse_zip is not None or inbox_report else st.file_uploader(
        f"{label} results", type=["xml", "json", "zip"], key=key,
        on_change=invalidate_note_evidence,
        max_upload_size=MAX_CI_ARTIFACT_BYTES // 2**20,
        help="Choose a JUnit XML, one-run JSON, or a ZIP containing only XML or JSON reports.",
    )
    # Keep the expected digest mounted before inspecting the replacement file.
    # A new ZIP must get a fresh member choice, not silently drop the prior check.
    zipped = inbox_report is not None or reuse_zip is not None or (
        uploaded is not None and uploaded.name.lower().endswith(".zip")
    )
    expected = ""
    if zipped or st.session_state.get(f"{key}_expected_zip"):
        fingerprints_panel = st.expander(f"{label} ZIP and report fingerprints")
        expected = fingerprints_panel.text_input(
            f"{label} expected ZIP SHA-256 (optional)", key=f"{key}_expected_zip",
            on_change=invalidate_note_evidence,
            max_chars=80, help="Paste the digest from the original artifact record.",
        ).strip().lower()
    if inbox_report is not None:
        original = inbox_report.payload
        if (
            reuse_zip is not None or inbox_report.baseline_sha256 != archives.baseline_sha256
            or sha256(original).hexdigest() != inbox_report.report_sha256
        ):
            raise ValueError("Reopen this report from the original ZIP and CI files.")
        uploads.append((BytesIO(original), original))
    elif reuse_zip is not None:
        original = reuse_zip
    elif uploaded is not None:
        original = uploaded.getvalue()
        uploads.append((uploaded, original))
    else:
        return None
    if expected and not zipped:
        st.info(f"Attach the {label.lower()} ZIP or clear its expected digest to use a plain file.")
        return None
    payload = original
    identity = ""
    digest = member = None
    lookup = ""
    opaque = False
    if inbox_report is not None:
        # The complete ZIP was validated at selection. Retain only this report and its pins.
        digest = inbox_report.archive_sha256
        identity = sha256(inbox_report.model_dump_json().encode()).hexdigest()
        fingerprints_panel.text(f"ZIP SHA-256 · {digest}")
        fingerprints_panel.text(f"Report SHA-256 · {inbox_report.report_sha256}")
        if expected:
            if digest != normalize_archive_sha256(expected):
                raise ValueError("The original ZIP does not match the expected SHA-256.")
            archives.expected_digests.append((label, expected))
            st.success(f"{label} ZIP matches the supplied SHA-256.")
        archives.zip_sizes[digest] = inbox_report.archive_size
        archives.zip_by_label[label] = digest
        if inbox_report.lead is None:
            opaque = _prepare_opaque(label, key, identity)
    elif zipped:
        archive = inspect_ci_artifact(payload)
        digest = archive.archive_sha256
        fingerprints_panel.text(f"ZIP SHA-256 · {digest}")
        archives.zip_sizes[digest] = len(payload)
        archives.zip_by_label[label] = digest
        if len(archive.members) > 1:
            archives.multi_report_zips.add(label)
        selection_scope = digest
        selector = f"{key}_member_{digest}"
        if len(archive.members) > 1 and any(
            name.lower().endswith(".xml") for name in archive.members
        ) and st.checkbox(
            f"Find {label.lower()} XML by GitHub job summary", key=f"{selector}_find",
            on_change=invalidate_note_evidence,
            help="Use a summary with a JUnit XML SHA-256 to narrow the list before selection.",
        ):
            lookup = job_summary_input(label, selector)
            if not lookup.strip():
                return None
            expected_xml = job_summary_xml_digest(
                lookup, repository=review.repository, head_sha=review.head_sha,
                archive_sha256=digest,
            )
            archive = inspect_ci_artifact(payload, expected_original_xml_sha256=expected_xml)
            selection_scope += "_" + sha256(lookup.encode()).hexdigest()
            st.caption(
                "Showing only XML files matching the summary. Check which path the job produced. "
                "Identical files can appear more than once."
            )
        saved = archives.recovery_manifest
        if (
            not lookup and saved and saved.expected_tests and len(archive.members) > 1
            and st.toggle(
                f"Find mapped tests in {label.lower()} ZIP", key=f"{selector}_mapped",
                help="Check report contents locally without selecting a file or importing results.",
            )
        ):
            if archives.search is None or archives.search.digest != digest:
                archives.search = ReportArchive.read(payload)
            scan = scan_parsed(
                archives.search, tuple(saved.expected_tests), review.head_sha, saved,
            )
            first_hit = next((c for c in scan.checks if c.current.members), scan.checks[0])
            focus = render_scan(
                scan, focus=first_hit.criterion_id, key=f"{selector}_requirement",
                label=f"Requirement to locate in {label.lower()} ZIP",
            )
            _offer_recovery_reports(
                archives.search, saved, review.head_sha, focus,
                archives, label, selector, expected,
            )
        state = st.session_state.get("review_state")
        if (
            not lookup and len(archive.members) > 1
            and any(name.lower().endswith(".xml") for name in archive.members)
            and state and state.bundle and state.bundle.review == review
            and (not expected or expected.removeprefix("sha256:") == digest)
            and st.toggle(
                f"Search JUnit titles in {label.lower()} ZIP", key=f"{selector}_titles",
                help="Look for renamed tests without selecting a report or changing its mappings.",
            )
        ):
            if archives.search is None or archives.search.digest != digest:
                archives.search = ReportArchive.read(payload)
            choice = search_member_titles(
                archives.search, state, st.session_state.get("decision_reviewer", "Local reviewer"),
                selector, archives.baseline_sha256,
            )
            if choice is not None:
                invalidate_note_evidence()
                st.session_state[selector] = choice
        member = st.selectbox(
            f"{label} report in ZIP", archive.members, index=None,
            placeholder="Choose one report for this attempt",
            key=f"{key}_member_{selection_scope}",
            on_change=invalidate_note_evidence,
        )
        if member is not None:
            if member not in archive.members:
                raise ValueError("Please select a report from the current ZIP.")
            # Keep the choice mounted across digest corrections for this exact
            # member. Read or prepare it only after the archive check succeeds.
            identity = sha256(f"{selection_scope}:{member}".encode()).hexdigest()
            if member.lower().endswith(".xml"):
                opaque = _prepare_opaque(label, key, identity)
        if expected:
            if not re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", expected):
                raise ValueError("Enter 64 hexadecimal digits, optionally prefixed by sha256:.")
            if expected.removeprefix("sha256:") != archive.archive_sha256:
                raise ValueError(
                    f"{label} ZIP does not match the expected SHA-256. "
                    "Check the download and the original artifact record."
                )
            archives.expected_digests.append((label, expected))
            st.success(f"{label} ZIP matches the supplied SHA-256.")
        if member is None:
            _show_archive_matches(archives, label, digest)
            st.info("Select the file produced by this attempt. Other files stay out of the review.")
            return None
        if not opaque:
            payload = read_ci_artifact_member(payload, member)
            fingerprints_panel.text(f"{member} · SHA-256 {sha256(payload).hexdigest()}")
    elif uploaded.name.lower().endswith(".xml"):
        identity = sha256(payload).hexdigest()
        opaque = _prepare_opaque(label, key, identity)
    if opaque:
        report, fingerprints = prepare_junit_with_fingerprints(
            payload, member=member, opaque_ids=True,
        )
        if inbox_report is not None:
            fingerprints = JUnitPreparationFingerprints(
                archive_sha256=digest, original_xml_sha256=fingerprints.original_xml_sha256,
                report_sha256=fingerprints.report_sha256, opaque_ids=True,
            )
        payload = report.encode()
        st.text(f"Original XML SHA-256 · {fingerprints.original_xml_sha256}")
    preview = parse_ci_attempt(payload)
    if inbox_report and preview.format != ("manifest" if inbox_report.lead else "junit"):
        raise ValueError("Reopen this report from the original ZIP and CI files.")
    identity = identity or preview.artifact_sha256
    if opaque:
        # A diagnostic-only edit can yield identical prepared bytes. Retain the
        # original upload identity as well as the transformation for all drafts.
        identity = sha256(f"{identity}:opaque:{preview.artifact_sha256}".encode()).hexdigest()
        st.text(f"Prepared XML SHA-256 · {preview.artifact_sha256}")
        st.caption(
            "The report hash covers the prepared XML. Rebuild it from the original to "
            "recheck this run. Pseudonyms remain linkable across reports."
        )
        with st.expander(f"{label} JUnit preparation receipt"):
            st.caption(
                "Copy this JSON and keep it locally with the original XML or ZIP. Paste it "
                "under Use JUnit preparation receipt to recheck the files. The hashes "
                "cannot establish which job ran or which commit it tested."
            )
            st.code(fingerprints.model_dump_json(indent=2), language="json", wrap_lines=True)
    if preview.format == "constructed":
        st.caption("Constructed walkthrough data. The run link is illustrative.")
    if preview.format != "junit":
        _show_archive_matches(archives, label, digest, preview.source_url, run_id=preview.run_id)
        st.text(f"{preview.run_id} · {preview.head_sha}\n{preview.source_url}")
        return SuppliedAttempt(payload=payload), preview, identity

    st.caption(
        "JUnit does not prove where the tests ran. Copy the actual tested commit and the "
        "attempt URL from CI. A pull request workflow may have tested a merge commit."
    )
    key = f"{key}_{identity}"
    if lookup or (digest and st.checkbox(
        f"Use GitHub job summary for {label.lower()} results", key=f"{key}_summary_mode",
        on_change=invalidate_note_evidence,
        help="Paste the ScopeProof inputs from one job. Older summaries also work.",
    )):
        summary = lookup or job_summary_input(label, key)
        job_url = st.text_input(
            f"{label} numbered job URL (optional)", key=f"{key}_summary_job",
            on_change=invalidate_note_evidence, max_chars=2049,
            help=(
                "For parallel jobs, paste a distinct /attempts/N/job/ID link for each report. "
                "Check which job produced this ZIP before confirming."
            ),
        ).strip()
        try:
            job = read_junit_job_summary(
                summary, repository=review.repository, head_sha=review.head_sha,
                archive_sha256=digest, job_url=job_url,
                xml_sha256=fingerprints.original_xml_sha256 if opaque else preview.artifact_sha256,
            )
        except ValueError as error:
            if summary.strip():
                st.error(f"{label} results · {archives.source_error(error)}")
            if isinstance(error, JobSummaryXMLMismatch) and inbox_report:
                st.caption("Return to the inbox to select a different XML from the original ZIP.")
            elif isinstance(error, JobSummaryXMLMismatch):
                try:
                    matching = inspect_ci_artifact(
                        original, expected_original_xml_sha256=error.expected,
                    )
                except ValueError as mismatch:
                    st.caption(str(mismatch))
                else:
                    st.caption(
                        "These XML paths match the pasted digest. Check the original job, "
                        "choose the intended report above and paste its summary again."
                    )
                    st.text("\n".join(matching.members))
            _show_archive_matches(archives, label, digest)
            return None, preview, identity
        if job.xml_sha256 is not None:
            archives.xml_checks.add(label)
            st.caption("The original XML in this ZIP matches the digest in the pasted summary.")
        else:
            st.caption("No XML digest in this summary. Check the selected report separately.")
        reference, number = job.reference, job.attempt_number
        st.text(f"Reported PR head · {reference.head_sha}\n{reference.source_url}")
        checked_id = None
        if job.artifact_id is not None:
            artifact = job.artifact_id
            st.text(f"Reported artifact #{artifact}")
            try:
                checked_id = archives.check_reported_artifact(
                    label, artifact, digest, review.repository, reference.run_id,
                )
            except ValueError as error:
                st.error(f"{label} results · {error}")
                return None, preview, identity
            if checked_id is None:
                st.caption("No artifact listing for this run was checked against the reported ID.")
        _show_archive_matches(
            archives, label, digest, reference.source_url, reported_artifact=checked_id,
        )
        st.caption(
            "The ZIP digest and reviewed commit match the pasted values. Verify the selected "
            "report and checkout against the original job before confirming."
        )
        return SuppliedAttempt(
            payload=payload, reference=reference, attempt_number=number,
        ), preview, identity

    inspection = None if archives.historical else archives.preview
    inspected = inspection.attempt if inspection else None
    if inspected and inspected.was_skipped:
        st.caption("Copying a skipped attempt is unavailable. Inspect the original job.")
    elif inspection and digest and inspection.artifact_conflict:
        st.caption(
            "Copying the inspected attempt is unavailable for this ZIP because the "
            "artifact listing conflicts. Verify the source and enter it manually."
        )
    elif inspection and inspection.unmatched_zip_digests(digest):
        st.caption(
            "Copying the inspected attempt is unavailable. This ZIP does not match a live "
            "artifact digest for that run. Check the original ZIP or enter the source manually."
        )
    elif inspection and archives.size_conflicts(digest):
        st.caption(
            "Copying the inspected attempt is unavailable because the ZIP sizes differ. "
            "Verify the original archive or enter the source manually."
        )
    elif inspection and inspection.merge_name_hints(digest):
        st.caption(
            "Check the original checkout before entering the source manually. "
            "A merge build cannot verify the PR head."
        )
    elif inspection and inspection.conflicting_hints(digest):
        st.caption(
            "Copying the inspected attempt is unavailable because a matching ZIP name "
            "points elsewhere. Inspect the intended attempt or enter its source manually."
        )
    elif inspection and inspected is not None and inspected.run_attempt <= 999999:
        _copy_inspected_source(archives, key, label, inspection)
    source = st.text_input(
        f"{label} HTTPS attempt URL", key=f"{key}_source",
        on_change=invalidate_note_evidence,
        help="Paste a GitHub Actions attempt link or a job link containing /attempts/N/job/ID.",
    ).strip()
    job = github_numbered_job_link(source, review.repository)
    match = job[:2] if job else github_attempt_link(source, review.repository)
    if match and not (
        inspected and inspected.was_skipped and match == (str(inspected.id), inspected.run_attempt)
    ):
        workflow, attempt = match
        job_label = f" · job {job[2]}" if job else ""
        if (
            st.session_state.get(f"{key}_run") != workflow
            or st.session_state.get(f"{key}_num") != attempt
        ) and st.button(
            f"Fill from URL · run {workflow} · attempt {attempt}{job_label}",
            key=f"{key}_fill_{workflow}_{attempt}" + (f"_job_{job[2]}" if job else ""),
            on_click=invalidate_note_evidence,
            help="Replace the run and attempt numbers. Verify the tested commit again.",
        ):
            st.session_state.update({
                f"{key}_run": workflow, f"{key}_num": attempt, f"{key}_head": "",
            })
    run_id = st.text_input(
        f"{label} run ID", key=f"{key}_run", max_chars=140, on_change=invalidate_note_evidence,
    ).strip()
    number = st.number_input(
        f"{label} attempt number", min_value=1, max_value=999999, value=None, key=f"{key}_num",
        on_change=invalidate_note_evidence,
    )
    head = st.text_input(
        f"{label} tested commit", key=f"{key}_head", on_change=invalidate_note_evidence,
    ).strip()
    if mismatch := archives.merge_mismatch(head):
        st.error(f"{label} results · {mismatch}")
        _show_archive_matches(archives, label, digest, source)
        return None, preview, identity
    if not (run_id and number and head and source):
        _show_archive_matches(archives, label, digest, source)
        return None, preview, identity
    try:
        reference = CIStatusRunReference(
            run_id=run_id, head_sha=head, source_url=source,
        )
    except ValidationError:
        st.error(
            f"{label} results · Use a simple run ID, a full 40-character lowercase commit SHA "
            "and a valid HTTPS URL without embedded credentials."
        )
        return None, preview, identity
    _show_archive_matches(archives, label, digest, reference.source_url)
    return SuppliedAttempt(
        payload=payload, reference=reference, attempt_number=number,
    ), preview, identity


def _mapping_wording(bundle: ReviewBundle, shown: set[str], title: str) -> dict[str, str]:
    """Show long conditions once per visible requirement, not once per mapped test."""
    wording = {c.criterion_id: c.text for c in bundle.criteria if c.criterion_id in shown}
    long = {cid: text for cid, text in wording.items() if len(text) > 160}
    if long:
        with st.expander(title):
            for cid, text in long.items():
                st.text(f"{cid} · {text}")
                wording[cid] = text[:159] + "…"
    return wording


def _show_suggestions(
    bundle: ReviewBundle, remaining: list[str], matches: list[str], key: str,
    saved: dict[str, list[str]] | None, editable_links: dict[str, list[str]] | None,
    name_sha256: dict[str, str], variants: dict[str, JUnitVariant],
    title_lengths: dict[str, int], title_operators: dict[str, JUnitOperators],
    uncertain_parameters: frozenset[str], linked: dict[str, int], traces: dict[str, str],
) -> tuple[list[str], str, dict[str, str]]:
    st.caption(
        "Local text similarity uses confirmed wording and test names only. "
        "Weak or competing matches get no suggestion. Check what each test asserts "
        "before assigning it. Suggestions do not count as evidence."
    )
    # Keep the chosen group stable while the reviewer edits the text filter.
    examples = None
    prior = criteria_by_test(saved or {})
    selected = {}
    disputed = frozenset()
    if saved and sum(t.startswith("junit.") for t in prior) >= 2:
        reviewer = st.session_state.get("decision_reviewer", "").strip()
        context = sha256(reviewer.encode()).hexdigest()
        if st.toggle("Use saved JUnit mappings as examples", key=f"{key}_examples_{context}"):
            examples = saved
            if editable_links is not None:
                selected = criteria_by_test(editable_links)
                disputed = frozenset(
                    test for test, ids in prior.items() if selected.get(test) != ids
                )
            st.caption(
                "For names without a wording match, compare two similar saved cases. "
                "Both must point to the same requirement. Draft assignments cannot supply "
                "examples. Editing a similar saved assignment pauses the suggestion."
            )
    reviews = review_suggestions(
        bundle, remaining, saved=examples, prior_ids=frozenset(prior), disputed_ids=disputed,
        reported_ids=frozenset(name_sha256), variants=variants, title_lengths=title_lengths,
        title_operators=title_operators, uncertain_parameters=uncertain_parameters,
    )
    edits = [(test, selected.get(test, [])) for test in sorted(disputed)]
    source = sha256(repr((bool(examples), edits)).encode()).hexdigest()
    groups = {
        test: review.hint.criterion_id if (review := reviews.get(test)) and review.hint
        else "No suggestion"
        for test in remaining
    }
    counts = Counter(groups.values())
    unlinked = [cid for cid, count in linked.items() if not count]
    if unlinked:
        visible = ", ".join(unlinked[:5])
        if len(unlinked) > 5:
            visible += f" and {len(unlinked) - 5} more"
        st.caption(f"No linked tests · {visible}. Links alone do not establish coverage.")
        if not any(counts[cid] for cid in unlinked):
            st.caption(f"No remaining suggestions for {visible}. Check the assertions manually.")
    comparisons = wording_groups(reviews, len(remaining))
    if len(counts) > 1 or comparisons:
        scope = sha256(repr((groups, unlinked, comparisons)).encode()).hexdigest()
        options = sorted(counts) if len(counts) > 1 else []
        for name, tests in comparisons.items():
            options.append(name)
            counts[name] = len(tests)
        focus = "Requirements without links"
        candidates = sum(counts[cid] for cid in unlinked)
        if 0 < candidates < len(remaining):
            counts[focus] = candidates
            options.insert(0, focus)
        choice = st.selectbox(
            "Filter by suggestion", options, index=None,
            format_func=lambda group: f"{group} · {counts[group]}",
            key=f"{key}_suggested_group_{scope}", placeholder="All remaining groups",
            help="Counts include all unassigned tests before the test ID filter.",
        )
        if choice in comparisons:
            visible_cases = set(comparisons[choice])
            matches = [test for test in matches if test in visible_cases]
        elif choice:
            destinations = set(unlinked) if choice == focus else {choice}
            matches = [test for test in matches if groups[test] in destinations]
    cases = match_uploaded_cases(
        bundle, {test: name_sha256[test] for test in remaining if test in name_sha256}, variants,
    )
    sources = {
        test: row.for_requirement(groups[test]) if groups[test] in linked else row
        for test, row in source_matches(bundle, cases).items()
    }
    filters = Counter(
        tag for row in sources.values() for tag in (row.basis, *row.checks)
    )
    narrower = sorted(tag for tag, count in filters.items() if count < len(remaining))
    if narrower:
        scope = sha256(repr(sources).encode()).hexdigest()
        selected_source = st.selectbox(
            "Filter by static source", narrower, index=None,
            format_func=lambda tag: f"{tag} · {filters[tag]}",
            key=f"{key}_source_group_{scope}", placeholder="All source matches and gaps",
            help="Counts include all unassigned cases. A case can have several checks.",
        )
        if selected_source:
            matches = [
                test for test in matches if (row := sources.get(test))
                and selected_source in (row.basis, *row.checks)
            ]
    if not matches:
        return [], source, {}
    shown = {groups[test] for test in matches}
    shown.update(
        item.criterion_id for test in matches if test in reviews for item in reviews[test].overlaps
    )
    conflicts = [
        (test, cid, saved_id) for test in matches if test in reviews
        for cid, saved_id in reviews[test].saved_conflicts
    ]
    checked = [
        (test, cid, saved_id) for test in matches if test in reviews
        for cid, saved_id in reviews[test].checked_examples
    ]
    shown.update(
        item.criterion_id for test in matches
        if test in reviews and (item := reviews[test].wording_conflict)
    )
    shown.update(cid for _, cid, _ in conflicts)
    shown.update(cid for _, cid, _ in checked)
    wording = _mapping_wording(
        bundle, shown, "Full wording for suggested or competing requirements",
    )
    show_examples = any(r.hint and r.hint.examples for r in reviews.values())
    rows = []
    for test in matches:
        review = reviews.get(test)
        hint = review.hint if review else None
        rows.append({
            "Test to assign": test,
            "Suggested requirement": groups[test],
            "Already linked": str(linked[hint.criterion_id]) if hint else "",
            "Why": review.reason if review else "No comparable JUnit name",
            "Shared words": ", ".join(hint.words) if hint else "",
            "Confirmed wording": wording[hint.criterion_id] if hint else "",
        })
        if traces:
            rows[-1]["Open reports"] = traces[test]
        if test in sources:
            rows[-1].update(sources[test].columns())
        if show_examples:
            for number in (1, 2):
                rows[-1][f"Saved example {number}"] = (
                    hint.examples[number - 1] if hint and hint.examples else ""
                )
    st.dataframe(rows, hide_index=True)
    render_wording_conflicts(reviews, wording, title_operators, visible=matches)
    earlier = {
        old for test in matches if test in reviews for old in reviews[test].same_name_ids
    }
    if earlier:
        st.caption(
            "These earlier IDs share a displayed name with an unassigned test. "
            "Compare the original suite, file and case attributes. "
            "The new result cannot replace an earlier result."
        )
        st.dataframe([
            {"Earlier JUnit ID": old, "Earlier requirements": ", ".join(prior[old])}
            for old in sorted(earlier)
        ], hide_index=True)
    ambiguous_examples = [
        {
            "Test without suggestion": test, "Ambiguous example ID": other,
            "Saved links": ", ".join(prior.get(other, ())) or "No saved link",
        }
        for test in matches if test in reviews for other in reviews[test].ambiguous_examples
    ]
    if ambiguous_examples:
        st.caption(
            "These IDs share a displayed name. Compare the original cases before linking. "
            "They cannot supply independent examples."
        )
        st.dataframe(ambiguous_examples, hide_index=True)
    changed_examples = [
        {
            "Test without suggestion": test, "Edited saved example": old,
            "Saved links": ", ".join(prior[old]),
            "Draft links": ", ".join(selected.get(old, ())) or "Unassigned",
        }
        for test in matches if test in reviews for old in reviews[test].edited_examples
    ]
    if changed_examples:
        st.caption(
            "Check the changed links below. You can keep the edits and map the new test "
            "manually. The matcher skips edited examples."
        )
        st.dataframe(changed_examples, hide_index=True)
    if checked:
        def signs(test: str) -> str:
            if test not in title_lengths:
                return "Saved label only"
            return title_signs(title_operators.get(test, ())) or "None detected"

        st.caption(
            "Compare the test with these similar saved links and the confirmed wording. "
            "The group is in ID order. Numeric signs come only from titles in open reports. "
            "Check the original cases before choosing a requirement."
        )
        st.dataframe([
            {
                "Test without suggestion": test, "New case signs": signs(test),
                "Saved example to inspect": saved_id, "Saved case signs": signs(saved_id),
                "Saved requirement": cid, "Confirmed wording": wording[cid],
            }
            for test, cid, saved_id in checked
        ], hide_index=True)
    if conflicts:
        st.caption(
            "These saved links prevented a suggestion. Review the assertions before "
            "choosing a destination. The links appear in ID order."
        )
        st.dataframe([
            {
                "Test without suggestion": test, "Conflicting saved test": saved_id,
                "Saved requirement": cid, "Confirmed wording": wording[cid],
            }
            for test, cid, saved_id in conflicts
        ], hide_index=True)
    overlaps = [
        {
            "Test to inspect": test,
            "Competing requirement": item.criterion_id,
            "Shared terms": ", ".join(item.words),
            "Distinct terms to check": ", ".join(item.distinct) or "—",
            "Confirmed wording": wording[item.criterion_id],
        }
        for test in matches if test in reviews for item in reviews[test].overlaps
    ]
    if overlaps:
        st.caption(
            "No suggestion for these tests. Requirements appear in ID order. "
            "Check the assertion against up to five additional terms unique to each "
            "requirement in the tie."
        )
        st.dataframe(overlaps, hide_index=True)
    st.caption(
        "Cited for lists the requirements that cite matching test source. A matching name "
        "does not establish execution or coverage. Inspect the assertion before linking."
    )
    inspect_test_source(bundle, matches, key=key, uploaded=cases, name_sha256=name_sha256)
    choices = {test: groups[test] for test in matches if groups[test] in wording}
    return matches, source, choices


def _preview_destination(
    bundle: ReviewBundle, attempts: list[ParsedCIAttempt], target: str,
    selected: list[str], choices: dict[str, str], *, suggesting: bool,
    proposed: dict[str, list[str]],
) -> None:
    """Keep source cautions visible even when the name suggests this destination."""
    cases = mapped_source_cases(bundle, proposed, attempts)
    sources = source_matches(bundle, cases)
    unchecked = [test for test in selected if choices.get(test) != target]
    rows = []
    for test in selected:
        checks = attempt_source_columns(sources, test, target)
        if choices.get(test) == target and not (
            checks.get("Source checks") or checks.get("Mapping caution")
        ):
            continue
        row = {"Check before assigning": test}
        if suggesting:
            row["Name suggestion"] = choices.get(test, "No suggestion")
        rows.append({**row, "Destination": target, **checks})
    if not rows:
        return
    # Show the full destination once even when it was absent from every suggestion.
    wording = next(c.text for c in bundle.criteria if c.criterion_id == target)
    st.text(f"Check against {target} · {wording}")
    if suggesting and unchecked:
        st.warning(
            f"This assignment to {target} includes {len(unchecked)} of {len(selected)} "
            "tests without a matching suggestion. Check their assertions or narrow "
            "the selection."
        )
    else:
        st.caption("Check the assertions. A source name match cannot establish execution.")
    st.dataframe(rows, hide_index=True)


def _choose_links(
    key: str, matches: list[str], choices: dict[str, str], labels: dict[str, str],
    mapping: dict[str, list[str]], frozen: dict[str, list[str]], example_source: str,
    *, bundle: ReviewBundle, attempts: list[ParsedCIAttempt],
) -> None:
    """Preview only explicitly selected links. Apply the entire edit or none of it."""
    reviewer = st.session_state.get("decision_reviewer", "").strip()
    context = (matches, choices, reviewer, example_source, mapping, frozen)
    selection = sha256(repr(context).encode()).hexdigest()
    batch = f"{key}_chosen_{selection}"
    destination = f"{key}_destination_{selection}"
    subset = f"{key}_subset_{selection}_"
    chosen = []
    if choices and len(matches) > 1:
        chosen = st.multiselect(
            "Choose suggested links", list(choices), key=batch,
            format_func=lambda test: f"{choices[test]} · {test}",
            placeholder="Choose individual tests to link",
            help="Only the selected suggestions enter the draft. Clear them to choose a "
                 "single destination for every visible test.",
        )
    if chosen:
        links = {test: choices[test] for test in chosen}
        selected_links: dict[str, list[str]] = {}
        for test, cid in links.items():
            selected_links.setdefault(cid, []).append(test)
        sources = source_matches(bundle, mapped_source_cases(bundle, selected_links, attempts))
        st.dataframe([
            {
                "Chosen test": test, "Draft requirement": cid,
                **attempt_source_columns(sources, test, cid),
                "Confirmed wording": labels[cid],
            }
            for test, cid in links.items()
        ], hide_index=True)
        label = f"Apply {len(links)} chosen link{'s' if len(links) != 1 else ''} to draft"
    else:
        target = st.selectbox(
            "Destination requirement", list(labels), index=None, format_func=labels.get,
            key=destination, placeholder="Choose a confirmed requirement",
        )
        selected = matches
        if target is None:
            if len(matches) != 1 or matches[0] not in choices:
                return
            target = choices[matches[0]]
            label = f"Add suggested link to {target} draft"
        elif len(matches) > 1 and st.toggle(
            "Choose specific tests", key=f"{subset}{target}",
            help="Assign only the cases you select below, including tests without a suggestion.",
        ):
            selected = st.multiselect(
                f"Tests to assign to {target}", matches, key=f"{subset}{target}_cases",
                placeholder="Choose one or more visible tests",
            )
            if not selected:
                return
            label = f"Assign {len(selected)} selected to {target}"
        else:
            label = f"Assign {len(matches)} shown to {target}"
        links = dict.fromkeys(selected, target)
        # A saved link may have the same display name as a proposed test.
        proposed = {
            cid: [*frozen.get(cid, ()), *mapping.get(cid, ())]
            for cid in frozen.keys() | mapping.keys()
        }
        proposed.setdefault(target, []).extend(selected)
        _preview_destination(
            bundle, attempts, target, selected, choices, suggesting=bool(example_source),
            proposed=proposed,
        )

    updates: dict[str, list[str]] = {}
    for test, cid in links.items():
        if cid not in updates:
            updates[cid] = list(mapping.get(cid, []))
        updates[cid].append(test)
        if len(frozen.get(cid, [])) + len(updates[cid]) > MAX_TESTS_PER_CRITERION:
            st.warning(f"Choose fewer tests. {cid} allows up to {MAX_TESTS_PER_CRITERION} tests.")
            return
    total = sum(len(ids) for assignments in (mapping, frozen) for ids in assignments.values())
    if total + len(links) > MAX_TEST_MAPPINGS:
        st.warning(f"Choose fewer tests. A report allows up to {MAX_TEST_MAPPINGS:,} links.")
        return

    # Streamlit can deliver a widget edit and an older button click together.
    # Compare every displayed input affecting the preview before writing any link.
    controls = (
        f"{key}_map_", f"{key}_filter", f"{key}_suggest", f"{key}_examples_",
        f"{key}_source_group_", batch, destination, subset,
    )
    displayed = {
        name: st.session_state[name] for name in st.session_state
        if name.startswith(controls)
    }

    def apply_links() -> None:
        if st.session_state.get("decision_reviewer", "").strip() != reviewer or any(
            st.session_state.get(name) != value for name, value in displayed.items()
        ):
            st.warning("The selection changed. Review the current links and try again.")
            return
        invalidate_note_evidence()
        for cid, tests in updates.items():
            st.session_state[f"{key}_map_{cid}"] = sorted(tests)
        st.session_state[batch if chosen else destination] = [] if chosen else None
        st.session_state[f"{key}_filter"] = ""

    edit = sha256(repr(links).encode()).hexdigest()
    st.button(
        label, key=f"{key}_assign_{selection}_{edit}", on_click=apply_links,
        help="Review all draft mappings before confirming the tested commit and sources.",
    )


def _focus_unassigned_results(
    key: str, remaining: list[str], matches: list[str], attempts: list[ParsedCIAttempt], *,
    rerun_only: bool,
) -> tuple[list[str], dict[str, str]]:
    """Filter the display only. Similarity and collision checks still use the full set."""
    if len(remaining) < 2:
        return matches, {}
    groups: dict[str, set[str]] = {
        "Pass and failure": set(), "Failed": set(), "Explicitly skipped": set(),
        "No result in a report": set(), "Passed": set(),
    }
    for test in remaining:
        results = {a.outcomes.get(test) for a in attempts}
        if {"passed", "failed"} <= results:
            groups["Pass and failure"].add(test)
        for result in results:
            label = CI_STATUS_LABELS[result] if result else "No result in a report"
            groups[label].add(test)
    options = [label for label, ids in groups.items() if 0 < len(ids) < len(remaining)]
    if not options:
        return matches, {}
    scope = sha256(repr(options).encode()).hexdigest()
    focus = st.selectbox(
        "Filter by reported outcome", options, index=None,
        format_func=lambda label: f"{label} · {len(groups[label])}",
        key=f"{key}_filter_outcome_{scope}", placeholder="All reported outcomes",
        help="Counts include every unmapped test in the open reports. A test can appear in "
        "several groups. Saved runs are excluded. Outcomes never rank suggestions.",
    )
    if not focus:
        return matches, {}
    st.caption(
        "These are individual report entries. Check each tested commit and source before "
        "interpreting a difference. No result means the report omitted the test."
    )
    visible = [test for test in matches if test in groups[focus]]
    labels = ["Rerun"] if rerun_only else [_attempt_label(i) for i in range(len(attempts))]
    traces = {
        test: " | ".join(
            f"{label} · {CI_STATUS_LABELS.get(attempt.outcomes.get(test, ''), 'No result')}"
            for label, attempt in zip(labels, attempts, strict=True)
        )
        for test in visible
    }
    return visible, traces


def group_junit_tests(
    bundle: ReviewBundle, key: str, reported: set[str], mapping: dict[str, list[str]],
    *, attempts: list[ParsedCIAttempt], frozen: dict[str, list[str]] | None = None,
    template: dict[str, list[str]] | None = None,
) -> None:
    # Opaque cases have no searchable title. Keep these in the individual
    # requirement pickers so an empty name filter cannot assign an entire file.
    remaining = sorted(
        test for test in reported.difference(*mapping.values()) if not is_opaque_junit_id(test)
    )
    if not remaining:
        return
    title = (
        f"Map unmapped JUnit tests together · {len(remaining)} left"
        if len(reported) > 1 else "Match this JUnit test to a requirement"
    )
    with st.expander(title):
        query = st.text_input(
            "Filter unmapped test IDs", key=f"{key}_filter",
            help="Match part of a test ID. Leave blank to show all unassigned results.",
        ).strip().casefold()
        matches = [test for test in remaining if query in test.casefold()]
        matches, traces = _focus_unassigned_results(
            key, remaining, matches, attempts, rerun_only=frozen is not None,
        )
        example_source = ""
        suggest = st.toggle("Suggest requirements from test names", key=f"{key}_suggest")
        choices = {}
        if suggest:
            matches, example_source, choices = _show_suggestions(
                bundle, remaining, matches, key, frozen or template,
                mapping if template is not None else None,
                {test: digest for a in attempts for test, digest in a.junit_name_sha256.items()},
                {test: variant for a in attempts for test, variant in a.junit_variants.items()},
                {test: n for a in attempts for test, n in a.junit_title_lengths.items()},
                {t: ops for a in attempts for t, ops in a.junit_title_operators.items()},
                frozenset(t for a in attempts for t in a.junit_uncertain_parameters),
                traces=traces,
                linked={
                    c.criterion_id: len(mapping.get(c.criterion_id, ()))
                    + len((frozen or {}).get(c.criterion_id, ()))
                    for c in bundle.criteria
                },
            )
        elif matches:
            rows = [{"Test to assign": test} for test in matches]
            if traces:
                for row in rows:
                    row["Open reports"] = traces[row["Test to assign"]]
            st.dataframe(rows, hide_index=True)
        if not matches:
            st.caption("No unmapped tests match this filter.")
            return
        labels = {c.criterion_id: f"{c.criterion_id} · {c.text}" for c in bundle.criteria}
        _choose_links(
            key, matches, choices, labels, mapping, frozen or {}, example_source,
            bundle=bundle, attempts=attempts,
        )


def _attempt_label(index: int) -> str:
    return ("Initial", "Rerun")[index] if index < 2 else f"Rerun {index}"


def _assignment_columns(assignments: tuple[tuple[str, ...], ...]) -> dict[str, str]:
    return {
        _attempt_label(i) + " requirements": ", ".join(cids) or "Not supplied"
        for i, cids in enumerate(assignments)
    }


@dataclass(frozen=True)
class JUnitMappingDraft:
    """Session-only suggestions. No reports, results or confirmation flags."""

    sources: tuple[str, ...]
    links: dict[str, list[str]]


def _junit_sources(
    key: str, selected: list[ReportSelection],
) -> tuple[str, ...]:
    reviewer = st.session_state.get("decision_reviewer", "").strip()
    identities = []
    for raw, parsed, identity in selected:
        if raw is None or parsed.format != "junit" or raw.reference is None:
            return ()
        source = raw.reference.model_dump_json()
        binding = f"{key}:{identity}:{raw.attempt_number}:{source}:{reviewer}"
        identities.append(sha256(binding.encode()).hexdigest())
    return tuple(identities)


def render_linked_test_source(
    bundle: ReviewBundle, key: str, selected: list[ReportSelection], mapping: dict[str, list[str]],
) -> None:
    sources = _junit_sources(key, selected)
    if not sources or not mapping:
        return
    names = {test: digest for _, a, _ in selected for test, digest in a.junit_name_sha256.items()}
    links = criteria_by_test(mapping)
    # Expire the picker on any change of reviewer, sources or draft links.
    owner = sha256(repr((sources, links)).encode()).hexdigest()
    inspect_test_source(
        bundle, sorted(names.keys() & links.keys()), key=f"linked_{owner}", linked=links,
        name_sha256=names,
        variants={
            test: variant for _, a, _ in selected for test, variant in a.junit_variants.items()
        },
    )


def render_mapping_results(
    rows: list[dict[str, str]], attempts: list[ParsedCIAttempt], *, rerun_only: bool = False,
) -> dict[str, str]:
    """Return picker labels only. Case positions belong to each open XML, never a saved run."""
    positions: dict[str, list[str]] = {}
    for index, attempt in enumerate(attempts):
        if attempt.format != "junit":
            continue
        if rerun_only:
            label = "Rerun" if len(attempts) == 1 else f"Report {index + 1}"
        else:
            label = _attempt_label(index)
        for number, test in enumerate(attempt.outcomes, 1):
            if is_opaque_junit_id(test):
                positions.setdefault(test, []).append(f"{label} #{number}")
    if positions:
        st.caption(
            "For opaque IDs, count test cases from 1 across all suites in each original XML. "
            "Order can change between reports. Compare the source cases locally and select "
            "their IDs under each requirement. Only IDs link results across reports."
        )
        for row in rows:
            row["XML case"] = " · ".join(positions.get(row["Test"], ()))
    groups = parameter_case_groups(attempts)
    if groups:
        st.caption(
            "Parameter groups use matching function names and supplied suite, class and file "
            "details in open JUnit reports. Check tested commits and sources before confirming. "
            "Saved results and templates are excluded from the case checks."
        )
        by_id = {row["Test"]: row for row in rows}
        for row in rows:
            row.update({"Parameter group": "", "Case check": ""})
        different_pass = False
        for number, ids in enumerate(groups, 1):
            results = {
                test: {a.outcomes[test] for a in attempts if test in a.junit_variants}
                for test in ids
            }
            has_pass = any("passed" in outcomes for outcomes in results.values())
            for test, outcomes in results.items():
                row = by_id[test]
                row["Parameter group"] = f"{number} · {len(ids)} cases"
                if {"passed", "failed"} <= outcomes:
                    row["Case check"] = "Conflicting outcomes for this case"
                elif "passed" not in outcomes:
                    result = "Failed" if "failed" in outcomes else "Skipped"
                    row["Case check"] = f"{result} · No pass reported for this case"
                    different_pass |= has_pass
        if different_pass:
            st.warning(
                "A pass for a different parameter cannot resolve a failed or skipped case. "
                "Check the exact test IDs before linking these results."
            )
    st.dataframe(rows, hide_index=True)
    return {test: " · ".join([*labels, test]) for test, labels in positions.items()}


def render_assigned_name_cautions(
    bundle: ReviewBundle, mapping: dict[str, list[str]], attempts: list[ParsedCIAttempt],
    *, saved: bool = False,
) -> None:
    checks = mapping_cautions(bundle, mapping, attempts)
    if not checks:
        return
    st.warning(
        "Check the linked test names against the requirements. A negative case may be "
        "intentional. Inspect the assertions before confirming these links."
    )
    st.caption(
        "This local wording check ignores outcomes and leaves assignments unchanged. "
        + ("For a different saved assignment, prepare a separate comparison." if saved else
           "Use the test pickers above to revise a draft link.")
    )
    wording = _mapping_wording(
        bundle, {row.criterion_id for row in checks}, "Full wording for links to check",
    )
    st.dataframe([
        {
            "Requirement": row.criterion_id, "Linked test": row.test_id,
            "Wording to check": row.reason, "Shared words": ", ".join(row.words),
            "Confirmed wording": wording[row.criterion_id],
        }
        for row in checks
    ], hide_index=True)


def _mapping_preview(
    bundle: ReviewBundle, attempts: list[ParsedCIAttempt], key: str,
    uploads: list[tuple[BytesIO, bytes]], *, prior_links: dict[str, list[str]] | None = None,
) -> tuple[dict[str, list[str]], bytes | None]:
    st.markdown("**2 · Match tests to confirmed requirements**")
    suggestions = [attempt.suggested_mappings for attempt in attempts]
    template = None
    conflicts = {}
    if st.checkbox("Reuse mappings from a prepared manifest", key=f"{key}_reuse"):
        source = st.file_uploader(
            "Previous mappings", type=["json"], max_upload_size=1, key=f"{key}_mapping_file",
        )
        if source is None:
            raise ValueError("Choose a prepared manifest or turn off mapping reuse.")
        template = source.getvalue()
        uploads.append((source, template))
        try:
            previous = load_ci_status_manifest(template)
            criterion_ci_statuses(bundle, previous)
        except ValueError:
            raise ValueError("Use a manifest for the same PR and confirmed criteria.") from None
        key += sha256(template).hexdigest()
        st.caption("Only mappings are suggested. Previous outcomes and decisions are excluded.")
        differences = review_mapping_reuse(previous, attempts)
        changed = {item.test_id for item in differences if item.changed}
        suggestions = [{
            cid: [test for test in tests if test not in changed]
            for cid, tests in previous.expected_tests.items()
        }]
        if changed:
            st.warning(
                f"Test IDs with conflicting assignments · {len(changed)}. "
                "Choose the correct requirements for those tests before confirming."
            )
        if differences:
            st.markdown("**Check changes before reusing mappings**")
            st.caption(
                "New or reassigned tests need a selection. Missing and skipped checks stay "
                "visible. A new ID cannot replace an earlier test automatically."
            )
            observations = {
                "missing": "No result", "skipped": "Explicitly skipped", "reported": "Reported",
            }
            st.dataframe([
                {
                    "Test ID": item.test_id,
                    "Mapping": (
                        "New" if not item.previous else "Changed" if item.changed else "Same"
                    ),
                    "Results in uploads": observations[item.observation],
                    "Previous requirements": ", ".join(item.previous) or "None",
                    **_assignment_columns(item.assignments),
                }
                for item in differences
            ], hide_index=True)
    elif prior_links:
        suggestions = [prior_links]
        st.caption(
            "Kept your test links for the unchanged JUnit reports. Check the assignments "
            "and map any new tests before confirming."
        )
    elif len(suggestions) > 1 and (conflicts := conflicting_assignments(*suggestions)):
        st.markdown("**Check conflicting requirement links**")
        st.dataframe([
            {"Test ID": test, **_assignment_columns(assignments)}
            for test, assignments in conflicts.items()
        ], hide_index=True)
    tests = sorted(
        {test for attempt in attempts for test in attempt.outcomes}
        | {test for a in attempts for ids in a.suggested_mappings.values() for test in ids}
        | {test for suggestion in suggestions for ids in suggestion.values() for test in ids}
    )
    rows = []
    for test in tests:
        row = {"Test": test}
        for position, attempt in enumerate(attempts):
            label = _attempt_label(position)
            row[label] = CI_STATUS_LABELS.get(attempt.outcomes.get(test, ""), "No result")
        rows.append(row)
    case_labels = render_mapping_results(rows, attempts)
    for attempt in attempts:
        for test, detail in attempt.failure_details.items():
            st.text(f"{attempt.run_id} · {test}\n{detail}")
    group = st.container()
    mapping = {}
    for criterion in bundle.criteria:
        cid = criterion.criterion_id
        st.text(f"{cid} · {criterion.text}")
        # A partial run may omit a test entirely. Only disputed links need a fresh choice.
        candidates = {test for mapping in suggestions for test in mapping.get(cid, ())}
        default = sorted(candidates.difference(conflicts))
        if candidates.intersection(conflicts):
            st.warning(f"Mappings for {cid} differ. Choose the disputed tests explicitly.")
        selected = st.multiselect(
            f"Tests for {cid}", tests, default=default,
            format_func=lambda test: case_labels.get(test, test),
            key=f"{key}_map_{cid}",
        )
        if selected:
            mapping[cid] = sorted(selected)
    if all(attempt.format == "junit" for attempt in attempts):
        with group:
            reported = {test for attempt in attempts for test in attempt.outcomes}
            group_junit_tests(
                bundle, key, reported, mapping, attempts=attempts,
                template=previous.expected_tests if template is not None else None,
            )
        render_assigned_name_cautions(bundle, mapping, attempts)
    return mapping, template


def render_ci_preparation(
    bundle: ReviewBundle, *, widget_suffix: str,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool, draft: JUnitMappingDraft | None = None,
) -> CIStatusView | None:
    """Keep uploads in this session. Each rerun must revoke old download leases first."""
    # Keep attempt widgets mounted while a reviewer edits a note. Hiding them on a
    # transient draft destroys Streamlit upload state. Exports still require fresh authority.
    archives = ArchiveReview.for_review(
        bundle, widget_suffix, discover=prepare_download is not None,
    )
    key = f"guide_{widget_suffix}_{bundle.criteria_revision_number}"
    st.markdown("**1 · Choose the original results and any targeted rerun**")
    st.caption(
        "Use JUnit XML or single-run JSON up to 1 MiB per report. For a ZIP containing "
        "only reports, select one file per job or attempt (32 entries and 4 MiB total at most). "
        "For the constructed Build B walkthrough use B-ci.json and B-targeted-ci.json. "
        "Keep the original files. Downloads contain normalized results, not the raw logs."
    )
    uploads: list[tuple[BytesIO, bytes]] = []
    try:
        first = read_attempt("Initial", key + "_first", uploads, archives, bundle, initial=True)
        if first is None:
            return None
        selected = [first]

        def keep_pending_links() -> None:
            # The mapping widgets unmount while the new report or its source is incomplete.
            if draft and len(selected) == len(draft.sources) and (
                _junit_sources(key, selected) == draft.sources
            ):
                st.session_state["ci_junit_mapping_draft"] = draft

        if st.checkbox("Include a targeted rerun", key=f"{key}_retry"):
            keep_pending_links()
            second = read_attempt("Rerun", key + "_second", uploads, archives, bundle)
            if second is None:
                return None
            selected.append(second)
            extra = st.number_input(
                "Additional reruns", min_value=0, max_value=MAX_GUIDED_ATTEMPTS - 2,
                value=0, key=f"{key}_extra_count",
                help="Include more attempts for the same commit, in order. "
                     "Changing the selection requires fresh confirmation.",
            )
            for position in range(2, 2 + extra):
                keep_pending_links()
                attempt = read_attempt(
                    f"Rerun {position}", f"{key}_extra_{position}",
                    uploads, archives, bundle,
                )
                if attempt is None:
                    return None
                selected.append(attempt)
            if extra:
                st.caption(
                    f"Compare the initial upload with all {len(selected)} supplied reports. "
                    "Parallel jobs can share an attempt. A later pass cannot erase a failure."
                )
        attempts = [item[1] for item in selected]
        mapping_key = key + "".join(item[2] for item in selected)
        sources = _junit_sources(key, selected)
        pending = st.session_state.pop("ci_junit_mapping_draft", None)
        # Cancelling an incomplete rerun remounts the original mapping widgets.
        # Restore suggestions only for the exact selection, never over live edits.
        if draft and sources == draft.sources and not any(
            f"{mapping_key}_map_{criterion.criterion_id}" in st.session_state
            for criterion in bundle.criteria
        ):
            pending = draft
        junit_only = all(attempt.format == "junit" for attempt in attempts)
        mapping, template = _mapping_preview(
            bundle, attempts, mapping_key, uploads,
            prior_links=pending.links if pending and junit_only else None,
        )
        reports = [raw for raw, _, _ in selected if raw is not None]
        if len(reports) != len(selected):
            # XML may be present while the new attempt still lacks provenance.
            if pending and junit_only and template is None:
                st.session_state["ci_junit_mapping_draft"] = pending
            return None
        if sources and mapping:
            source_key = mapping_key + (sha256(template).hexdigest() if template else "")
            render_linked_test_source(bundle, source_key, selected, mapping)
            if template is None:
                st.session_state["ci_junit_mapping_draft"] = JUnitMappingDraft(sources, mapping)
        prepared = prepare_ci_inputs(
            bundle, reports[0], reports[1] if len(reports) > 1 else None,
            expected_tests=mapping, mapping_source=template,
            additional_reruns=tuple(reports[2:]),
        )
        return confirm_preparation(
            bundle, prepared, uploads, mapping_key=mapping_key, prepare_download=prepare_download,
            review_saved=review_saved, archives=archives, attempts=attempts,
        )
    except ValidationError:
        st.error("Check the file size, source information and selected mappings.")
        return None
    except JobSummaryHeadMismatch as error:
        st.error(archives.source_error(error))
        return None
    except (OSError, ValueError) as error:
        st.error(str(error))
        return None


def _archive_confirmation_key(
    base: str, archives: ArchiveReview, *, discovery_hidden: bool,
) -> str:
    """Bind the preview to live ZIP matches without retaining the uploads or GitHub data."""
    # Opening a note hides discovery. Preserve the last key only for the same
    # files, mappings, review and reviewer while the note is being edited.
    if discovery_hidden and not archives.historical:
        prior = st.session_state.get("ci_archive_confirmation")
        return prior[1] if prior and prior[0] == base else base
    if not discovery_hidden:
        st.session_state.pop("ci_archive_confirmation", None)
    if archives.preview is None or not (
        archives.matches or archives.unmatched or archives.zip_notices
    ):
        return base
    run = archives.preview.attempt
    identity = (
        run.repository.full_name.casefold(), run.repository.id, run.head_repository_id,
        run.checked_repository_id, run.checked_head_repository_id,
        run.id, run.run_attempt, run.head_sha, run.workflow_id, run.run_number, run.event,
    )
    # Reinspection can report a different repository even for byte-identical ZIPs.
    # Ignore timestamps, transient run status and artifacts outside this comparison.
    compared = {artifact for _, artifact, _, _ in archives.matches}
    compared.update(artifact for _, rows in archives.unmatched for artifact, _ in rows)
    # A reported ID may supply a merge warning even without a GitHub digest.
    compared.update(
        artifact for _, artifact, run_id, _ in archives.summary_artifacts if run_id == str(run.id)
    )
    files = archives.preview.files
    sources = sorted(
        (item.id, item.workflow_run.model_dump_json())
        for item in files.artifacts if not item.expired and item.id in compared
        and item.workflow_run is not None
    ) if files is not None else []
    attribution = (
        base, identity, sources, archives.matches, archives.unmatched, archives.zip_notices,
    )
    key = sha256(repr(attribution).encode()).hexdigest()
    if not discovery_hidden:
        digest = sha256(archives.preview.model_dump_json().encode()).hexdigest()
        st.session_state["ci_archive_confirmation"] = (base, key, digest)
    return key


def confirm_preparation(
    bundle: ReviewBundle, prepared: CIPreparation, uploads: list[tuple[BytesIO, bytes]], *,
    mapping_key: str, prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool, archives: ArchiveReview, attempts: list[ParsedCIAttempt],
    retained_run_ids: frozenset[str] = frozenset(),
    retained_cases: tuple[UploadedCase, ...] = (),
    before_note: AbstractContextManager | None = None, inbox_recovery: bool = False,
) -> CIStatusView | None:
    """Confirm the exact preview and bind downloads to every input, including a resumed file."""
    manifest = load_ci_status_manifest(prepared.combined)
    statuses = criterion_ci_statuses(bundle, manifest)
    # Saved runs can have checked reports of their own. Every new run needs a report.
    fresh = {run.run_id for run in manifest.runs} - retained_run_ids
    digests = prepared.report_fingerprints.checked_digests(
        manifest, sha256(prepared.combined).hexdigest(), prepared.mapping_changes,
    )
    if fresh - digests.keys():
        raise ValueError("Recheck the supplied reports and their run identifiers.")
    uploaded_cases = mapped_source_cases(bundle, manifest.expected_tests, attempts)
    if retained_cases:
        by_test = {row.test_id: row for row in retained_cases}
        by_test.update((row.test_id, row) for row in uploaded_cases)
        uploaded_cases = tuple(by_test[key] for key in sorted(by_test))
    st.markdown("**3 · Confirm the preview**")
    if archives.selected:
        st.caption(
            "ZIP SHA-256 identifies the uploaded archive. Reported artifact IDs come "
            "from pasted summaries. Check each archive against the original job."
        )
    st.caption(
        "Check each tested commit against the original job before confirming. "
        "Report hashes identify the selected XML or JSON. When preparing opaque IDs, "
        "they identify the prepared XML."
    )
    st.dataframe([
        {
            "Report row": number, "Run or attempt": run.run_id,
            **actions_link_column(run.source_url),
            "Supplied tested commit": run.head_sha,
            "Source": run.source_url,
            "Report SHA-256": digests.get(run.run_id, "Saved manifest only"),
            **archive_columns(archives.selected, run.run_id),
        }
        for number, run in enumerate(manifest.runs, 1)
    ], hide_index=True)
    for warning in prepared.warnings:
        st.warning(warning)
    shared = archives.shared_sources(manifest)
    disputed_zips = shared.keys() | {digest for digest, _ in archives.zip_notices}
    archive_checks = frozenset(a.run_id for a in archives.selected if a.sha256 in disputed_zips)
    if shared:
        archives.warnings.extend(shared.values())
        for notice in shared.values():
            st.warning(notice)
        st.caption("The HTML report identifies shared ZIPs by report row.")
    # Reattached baseline differences are already visible above the new attempt.
    new_changes = tuple(
        row for row in prepared.mapping_changes
        if not retained_run_ids or (row.run_id is not None and row.run_id not in retained_run_ids)
    )
    render_mapping_changes(new_changes)
    if new_changes:
        st.caption(
            "Keep the HTML report with the JSON. Only the HTML retains the original links "
            "from this preparation and the fingerprints of the inputs that supplied them."
        )
    st.caption(
        "Attempt outcomes refer to the numbered report rows above. A skip or omission cannot "
        "replace a pass or failure on this commit. Conflicting results stay unknown."
    )
    sources = render_attempt_source_context(bundle, uploaded_cases)
    outcomes = format_attempt_outcomes(
        {test.test_id for item in statuses for test in item.tests},
        bundle.review.head_sha, [(run.head_sha, run.outcomes) for run in manifest.runs],
    )
    st.dataframe([
        {
            "Requirement": item.criterion_id, "Preview": CI_STATUS_LABELS[item.status],
            "Mapping position": f"{item.criterion_id} #{position}" if test else "",
            "Mapped test": test.test_id if test else "No test mapped",
            "Result": CI_STATUS_LABELS[test.status] if test else "Unknown",
            "Attempt outcomes": outcomes[test.test_id] if test else "",
            "Supplying attempts": ", ".join(test.run_ids) if test and test.run_ids else "No result",
            "Why": test.reason if test else "Map a test to this requirement.",
            **attempt_source_columns(sources, test.test_id if test else None, item.criterion_id),
        }
        for item in statuses for position, test in enumerate(item.tests or (None,), 1)
    ], hide_index=True)
    missing = [item.criterion_id for item in statuses if not item.tests]
    if missing:
        st.warning("No test mapping for " + ", ".join(missing) + ". These remain unknown.")
    # Keep the proposed links visible, but a different reviewer must confirm them again.
    reviewer = st.session_state.get("decision_reviewer", "Local reviewer").strip()
    inputs = (
        mapping_key, prepared.fingerprint, reviewer, archives.expected_digests,
        archives.summary_artifacts, sorted(archives.xml_checks),
    )
    base = sha256(repr(inputs).encode()).hexdigest()
    # An inspected job already has the attempt preview needed to check its reports.
    # Discovery for other preparations remains hidden while a decision is being drafted.
    inspected = archives.recovery_job is not None
    binding = _archive_confirmation_key(
        base, archives, discovery_hidden=prepare_download is None and not inspected,
    )
    if not st.checkbox(
        "I confirm the tested commit, selected attempts and test mappings for this review",
        key=f"ci_confirm_{binding}",
        on_change=invalidate_note_evidence,
    ):
        return None

    if st.session_state.get("ci_note_origin") != "saved":
        st.session_state["ci_note_origin"] = f"prepared:{binding}"
    if prepare_download is None:
        st.info("Resolve pending review changes before downloading a report.")
        keep_visible = (
            inspected or inbox_recovery or st.session_state.get("final_acceptance_note_context")
        )
        if not keep_visible or st.session_state.get("ci_note_display") == "visible":
            return None
        # Discovery is hidden during editing. Never refresh away a ZIP attribution
        # warning that cannot be recomputed from the supplied reports alone.
        if (
            not inspected and not archives.historical
            and "ci_archive_confirmation" in st.session_state
            and (archives.zip_by_label or any(
                getattr(upload, "name", "").lower().endswith(".zip") for upload, _ in uploads
            ))
        ):
            st.caption(
                "GitHub ZIP attribution needs another inspection. Finish or clear your draft "
                "before checking the artifact against the original attempt again."
            )
            return None

    def current(authoritative: ReviewBundle) -> None:
        if authoritative != bundle or any(file.getvalue() != raw for file, raw in uploads):
            raise ValueError(_EXPIRED)

    lease = Event()
    if prepare_download is not None:
        st.session_state["ci_snapshot_download_expired"] = lease

    def download(label: str, name: str, renderer: Callable[[ReviewBundle], str]) -> None:
        if prepare_download is None:
            return
        st.download_button(
            label, data=deferred_ci_export(
                prepare_download, renderer, require_inputs=current, lease=lease, message=_EXPIRED,
            ),
            file_name=f"scopeproof-pr-{bundle.review.pr_number}-{prepared.fingerprint[:12]}-{name}",
            key=f"{mapping_key}_{name}", mime="application/octet-stream", on_click="ignore",
        )

    zip_warnings = None
    if prepare_download and (shared or archives.zip_notices):
        preview = archives.preview if archives.zip_notices else None
        zip_warnings = ZipSourceWarnings(
            review_id=bundle.review.review_id,
            repository=(
                preview.attempt.repository.full_name if preview else bundle.review.repository
            ),
            head_sha=preview.attempt.head_sha if preview else bundle.review.head_sha,
            checked_at=preview.retrieved_at if preview else None,
            report_zips=tuple(
                (a.run_id, a.sha256) for a in archives.selected if a.run_id in archive_checks
            ),
            reports_sha256=sha256(
                prepared.report_fingerprints.model_dump_json().encode(),
            ).hexdigest(),
            notices=tuple(archives.zip_notices),
        )
        st.caption(
            "The HTML report includes these historical ZIP warnings. The manifest stores "
            "normalized results only. Keep the HTML with the original reports."
        )
    checked = CheckedArchives(
        archives.selected, tuple(archives.warnings), archive_checks, zip_warnings,
    )
    if prepared.initial != prepared.combined:
        comparison = compare_ci_status(bundle, prepared.initial, prepared.combined)
        view = render_prepared_comparison(
            comparison, current, prepare_download, review_saved=review_saved,
            before_note=before_note, mapping_audit=prepared.mapping_audit,
            report_fingerprints=prepared.report_fingerprints, uploaded_cases=uploaded_cases,
            archives=checked,
        )
    else:
        view = CIStatusView.from_manifest(
            bundle, manifest, statuses, sha256(prepared.combined).hexdigest(),
            mapping_changes=prepared.mapping_changes,
            report_fingerprints=prepared.report_fingerprints, archives=checked,
            uploaded_cases=uploaded_cases,
        )

        def snapshot(authoritative: ReviewBundle) -> str:
            value = build_ci_status_snapshot(
                authoritative, manifest, manifest_payload=prepared.combined, source="manual-upload",
            )
            return export_ci_status_snapshot_html(
                value, mapping_audit=prepared.mapping_audit,
                report_fingerprints=prepared.report_fingerprints, zip_warnings=zip_warnings,
            )
        download("Download CI snapshot", "snapshot.html", snapshot)
    download("Download prepared manifest", "manifest.json", lambda _: prepared.combined.decode())
    return view
