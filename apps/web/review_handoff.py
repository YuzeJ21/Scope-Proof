"""Explicit local selection, offline follow-up and guarded navigation from the inbox."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from hashlib import sha256
from threading import Event

import streamlit as st

from apps.web.decision_search import render_decision_search
from apps.web.deferred_exports import DeferredExportUnavailable, _leased_download
from apps.web.issue_assignments import render_issue_assignments
from apps.web.replan_wording import offer_wording_leads
from apps.web.report_candidates import render_candidates, render_rule_reports, render_scan
from apps.web.requirement_links import render_test_links
from apps.web.session_capture import (
    choose_rerun_sheets,
    render_rerun_details,
    render_shared_ci_rows,
)
from apps.web.source_attachment import block_source_context, source_authority_guard
from scopeproof_core.github.attempt_check import inspect_selected_attempts
from scopeproof_core.github.client import GitHubIngestionError, PrivateOrInaccessibleRepository
from scopeproof_core.github.discovery import (
    ChangedPullRequest,
    RunPreview,
    can_discover,
    saved_issue_number,
)
from scopeproof_core.github.job_citations import (
    CitedJobs,
    cited_job_attempts,
    inspect_cited_jobs,
    trace_job,
    unnumbered_jobs,
)
from scopeproof_core.github.public_sources import check_issue_source, inspect_public_sources
from scopeproof_core.github.run_artifacts import CitedArtifacts, inspect_run_artifacts
from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
from scopeproof_core.presentation import FINAL_ACCEPTANCE_BLOCKER_GUIDANCE
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES
from scopeproof_core.reviews.ci_history import saved_actions_runs
from scopeproof_core.reviews.ci_shared_sources import SourceUse
from scopeproof_core.reviews.ci_status import load_ci_status_manifest
from scopeproof_core.reviews.saved_comparison import SavedComparisonSelection
from scopeproof_core.schemas.models import ReviewState
from scopeproof_core.storage.ci_queue import CIQueue, SelectedRecovery, ci_queue
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.evidence_reuse import shared_evidence
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.reassessment_queue import DecisionPair, DecisionQueue, decision_queue
from scopeproof_core.storage.requirement_trace import (
    EvidencePair,
    EvidenceSide,
    compare_selected_checks,
    trace_anchors,
    trace_requirement,
)
from scopeproof_core.storage.review_handoff import (
    MAX_HANDOFF_BYTES,
    HandoffDifferences,
    HandoffRecord,
    RecordComparison,
    ReportIssue,
    ReviewHandoff,
    locked_handoff_sources,
    locked_review_handoff,
)
from scopeproof_core.storage.shared_issues import SharedIssue, issue_rewrites, shared_issues
from scopeproof_core.verification.assignment_changes import compare_progress, compare_responses
from scopeproof_core.verification.assignment_progress import (
    AssignmentProgress,
    AssignmentResume,
    AssignmentUpdate,
    AssignmentUpdateReview,
    TrackedCheck,
    assignment_progress,
    follow_up_plan,
    inspect_assignment_update,
    resume_assignment,
)
from scopeproof_core.verification.check_ideas import MAX_REPLY_BYTES
from scopeproof_core.verification.ci_files import (
    check_upload_sizes,
    match_ci_files,
    restored_ci_files,
)
from scopeproof_core.verification.decision_brief import decision_brief
from scopeproof_core.verification.handoff_returns import compare_returns, reconcile_returns
from scopeproof_core.verification.interaction_guide import QUESTIONS
from scopeproof_core.verification.issue_assignments import (
    IssueAssignments,
    compare_issued,
    plan_unassigned,
)
from scopeproof_core.verification.plan import verification_plans
from scopeproof_core.verification.reassessment import compare_for_rechecks, distinct_recheck_target
from scopeproof_core.verification.replan_returns import ReturnOptions, return_options
from scopeproof_core.verification.report_candidates import ReportArchive
from scopeproof_core.verification.rule_pairs import RuleComparison, RuleSearch, SentencePair
from scopeproof_core.verification.session import (
    MAX_CHECKS,
    MAX_SESSION_BYTES,
    read_sheet,
    session_context,
)
from scopeproof_core.verification.session_ideas import compare_question
from scopeproof_core.verification.sheet_pack import (
    MAX_PLAN_BYTES,
    SheetPlan,
    compare_sheet_plan,
    restore_sheet_plan,
    rule_sheet_plan,
    sheet_plan,
)
from scopeproof_core.verification.worksheet_archive import (
    MAX_WORKBOOK_BYTES,
    WorksheetArchive,
    returned_files,
)
from scopeproof_core.verification.worksheet_ci import workbook_inputs

_CI_UPLOAD_MB = (MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20
_EXPIRED = "Review handoff expired. Reload saved details and choose the records again."


@dataclass(frozen=True)
class RecheckLaunch:
    """One navigation action. Only local records may supply check IDs on reopen."""

    selection: SavedComparisonSelection
    requirements_only: bool


@dataclass(frozen=True)
class ReturnLaunch:
    """Only the explicitly opened sheet is carried into the active review."""

    fingerprint: str
    reviewer: str = field(repr=False)
    payload: bytes = field(repr=False)
    manifests: tuple[bytes, ...] = field(default=(), repr=False)
    reference_notes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CIInspection:
    """Only the reports opened for one explicitly selected review live in this session."""

    fingerprint: str
    reviewer: str = field(repr=False)
    criterion_id: str | None
    manifests: tuple[bytes, ...] = field(repr=False)
    lookup_id: str = ""
    listing: RunPreview | None = field(default=None, repr=False)
    opened_fingerprint: str = ""
    shared_rows: tuple[SourceUse, ...] = ()
    peers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    comparison_expired: bool = False
    job_check: CitedJobs | None = field(default=None, repr=False)
    job_trace: tuple[tuple[str, ...], str] | None = None
    assignment_warnings: tuple[tuple[str, str], ...] = ()
    candidate_notice: tuple[str, str] | None = None
    recovery: SelectedRecovery | None = field(default=None, repr=False)

    @classmethod
    def from_queue(
        cls, queue: CIQueue, rid: str, reviewer: str, cid: str | None, files: list[bytes],
        *, lookup_id: str = "", listing: RunPreview | None = None,
    ) -> "CIInspection":
        """Keep the selected citations and peer record pins. Drop every other report."""
        entry = next(item for item in queue.reviews if item.review_id == rid)
        if entry.inputs != tuple(sha256(f).hexdigest() for f in files):
            raise ValueError("Reopen the original CI inputs before inspecting this check.")
        active = []
        related = set()
        for group in queue.shared_sources:
            uses = [use for use in group.uses if use.review_id == rid]
            if uses:
                active.extend(uses)
                related.update(use.review_id for use in group.uses if use.review_id != rid)
        candidate = None
        if queue.candidate and cid:
            result = next(r for r in queue.candidate.reviews if r.review_id == rid)
            check = next((c for c in result.scan.checks if c.criterion_id == cid), None)
            if check and (notice := result.notice(check)):
                candidate = (cid, notice)
        return cls(
            entry.fingerprint, reviewer, cid, tuple(files), lookup_id=lookup_id, listing=listing,
            candidate_notice=candidate,
            shared_rows=tuple(active),
            peers=tuple(
                (r.review_id, r.fingerprint) for r in queue.reviews if r.review_id in related
            ),
        )

    def revalidate_comparison(self, store: JsonReviewStore) -> "CIInspection":
        if not self.peers:
            return self
        expected = dict(self.peers)
        try:
            with locked_handoff_sources(store, tuple(expected), expected=expected) as (_, peers):
                if all(source_authority_guard().allows(state) for state in peers.values()):
                    return self
        except (OSError, ValueError):
            pass
        # Do not discard the local draft or bring back an old comparison after a restore.
        return replace(
            self, shared_rows=(), peers=(), assignment_warnings=(), comparison_expired=True,
        )

    def reminder(self, cid: str | None = None) -> str:
        shared = self._shared_reminder(cid)
        notice = _job_notice(self.job_check, cid) if self.job_check else ""
        trace = ""
        if self.job_trace and (cid is None or cid in self.job_trace[0]):
            trace = self.job_trace[1]
        alerts = [message for check, message in self.assignment_warnings if cid in (None, check)]
        if len(alerts) > 3:
            alerts = [*alerts[:3], f"Revisit {len(alerts) - 3} more checks in the assignment."]
        candidate = ""
        if self.candidate_notice and cid in (None, self.candidate_notice[0]):
            candidate = self.candidate_notice[1]
        return " ".join(filter(None, (shared, notice, trace, candidate, *alerts)))

    def _shared_reminder(self, cid: str | None) -> str:
        if self.comparison_expired:
            return (
                "Inbox comparison expired. A related review changed or became unavailable. "
                "Compare the reviews again before relying on these results."
            )
        uses = [u for u in self.shared_rows if cid is None or cid in u.criterion_ids]
        if not uses:
            return ""
        affected = sorted({ac for u in uses for ac in u.criterion_ids if cid is None or ac == cid})
        opposing = sorted({
            ac for u in uses for ac in u.opposed_criteria if cid is None or ac == cid
        })
        same = sorted({
            ac for u in uses for ac in u.same_build_opposed_criteria if cid is None or ac == cid
        })
        rows = ", ".join(f"{u.role} row {u.report_row}" for u in uses[:4])
        if len(uses) > 4:
            rows += f" and {len(uses) - 4} more"
        result = ""
        if same:
            result += "Opposing results on the same build for " + ", ".join(same) + ". "
        if opposing:
            result += "Opposing results across builds for " + ", ".join(opposing) + ". "
        return (
            f"Inbox comparison · {', '.join(affected)} · {result}Another review cited the "
            f"same CI source as {rows}. Recheck the tested commit and mapping. "
            "This warning describes the original inbox files only. Compare new reruns separately."
        )


def _clear_run_checks() -> None:
    st.session_state.pop("inbox_run_artifacts", None)
    st.session_state.pop("inbox_job_citations", None)


def detach_ci_inspection() -> None:
    st.session_state.pop("inbox_job_trace", None)
    _clear_run_checks()
    st.session_state.pop("inbox_actions_check", None)
    st.session_state.pop("handoff_inspection", None)


@dataclass(frozen=True)
class ResponseNotice:
    """Carry only a redacted reminder from an explicitly opened comparison."""

    fingerprint: str
    reviewer: str = field(repr=False)
    criterion_id: str
    message: str
    pin: str


@dataclass(frozen=True)
class InboxTarget:
    review_id: str
    criterion_id: str | None
    launch: RecheckLaunch | None = None
    returned: ReturnLaunch | None = None
    finish: bool = False
    inspection: CIInspection | None = None
    response: ResponseNotice | None = None


def continue_inbox_after_decision(
    previous: str, updated: ReviewState, cid: str, reviewer: str,
) -> None:
    """Bind only a local decision on this review to the next expected save.

    The active review must still match the saved fingerprint on rerun. External updates,
    failed saves and reviewer changes retire the inputs. Each remaining plan is checked again.
    """
    inspection = st.session_state.get("handoff_inspection")
    if inspection and (
        updated.bundle and inspection.fingerprint == previous
        and inspection.reviewer == reviewer.strip() and not updated.review.final_acceptance
    ):
        key = updated.review.review_id
        try:
            ci_queue({key: updated}, {key: inspection.manifests})
        except ValueError:
            detach_ci_inspection()
        else:
            # The opened input identity keeps the same wizard controls. Only the
            # new fingerprint may authorize the next render or its downloads.
            st.session_state["handoff_inspection"] = replace(
                inspection, fingerprint=JsonReviewStore.state_fingerprint(updated),
                opened_fingerprint=inspection.opened_fingerprint or previous, listing=None,
            )
    launch = st.session_state.get("handoff_return")
    if (
        not launch or not updated.bundle or launch.fingerprint != previous
        or launch.reviewer != reviewer.strip()
    ):
        return
    try:
        sheet = read_sheet(launch.payload)
        if (
            sheet.context == session_context(updated.bundle, reviewer)
            and any(row.criterion_id == cid for row in sheet.checks)
        ):
            st.session_state["handoff_return"] = replace(
                launch, fingerprint=JsonReviewStore.state_fingerprint(updated),
            )
    except ValueError:
        st.session_state.pop("handoff_return", None)


def retire_handoff_download() -> None:
    for name in (
        "file_comparison_lease", "history_comparison_lease", "history_file_lease",
        "saved_test_links_lease", "inbox_test_links_lease", "decision_inputs_lease",
        "shared_issue_lease", "issue_pack_lease", "rule_pack_lease", "handoff_differences_lease",
        "requirement_trace_lease", "ci_pack_lease", "reuse_lease", "reassessment_pack_lease",
        "replan_pack_lease", "follow_up_pack_lease", "selected_evidence_lease", "resume_pack_lease",
        "review_handoff_lease", "overlap_repeat_lease", "sheet_pack_lease", "missing_pack_lease",
        "assignment_progress_lease", "issue_assignment_lease", "unassigned_pack_lease",
        "response_changes_lease", "inbox_decision_search_lease",
    ):
        lease = st.session_state.pop(name, None)
        if lease is not None:
            lease.set()


def _report(issue: ReportIssue) -> str:
    checks = []
    if issue.counts_differ:
        checks.append("Check totals")
    if issue.check_assertions:
        checks.append("Check assertion counts")
    return " · ".join((
        f"JUnit {issue.import_id}", f"{issue.failures} failures",
        f"{issue.errors} errors", f"{issue.skipped} skipped", *checks,
    ))


def _show_difference(diff: RecordComparison) -> None:
    if diff.status == "matches_saved_record":
        st.text("Matches saved record")
    elif diff.status == "scope_changed":
        st.warning("PR, source or criteria differ. Inspect the whole review again.")
        if diff.recorded_acceptance_differs:
            st.text("Recorded final acceptance differs across scopes. Inspect both histories.")
    else:
        st.warning("Saved record differs from the handoff. Reopen it before relying on decisions.")
        if diff.recorded_acceptance_differs:
            st.text("Recorded final acceptance differs")
        if diff.changed_checks:
            st.text("Changed requirement summaries · " + ", ".join(diff.changed_checks))


def _review(record: HandoffRecord, diff: RecordComparison | None) -> str | None:
    st.text(
        f"{record.repository} #{record.pr_number} · Revision {record.criteria_revision_number}"
        f" · {record.review_id}\n{record.head_sha} · {record.input_origin.value}"
    )
    if diff:
        _show_difference(diff)
    st.text(
        f"Final acceptance recorded · {'Yes' if record.recorded_final_acceptance else 'No'}"
        f" · Saved CI status · {record.saved_check_state.value}"
    )
    st.text(f"{record.work.action.value} · {record.work.reason}")
    for caution in record.cautions:
        st.text(caution)
    for blocker in record.prerequisites:
        st.text(FINAL_ACCEPTANCE_BLOCKER_GUIDANCE.get(blocker, blocker.value.replace("_", " ")))
    for issue in record.unassigned_reports:
        st.text("Unassigned · " + _report(issue))
    if not record.criteria:
        return None
    for row in record.criteria:
        label = row.decision.value.replace("_", " ") if row.decision else "undecided"
        st.text(" · ".join((
            row.criterion_id, f"Requires {row.required_level.value}", label, *row.follow_up,
        )))
        for issue in row.report_issues:
            st.text(_report(issue))
    target = st.selectbox(
        "Requirement to inspect", [row.criterion_id for row in record.criteria],
        key=f"handoff_check_{record.state_fingerprint}",
    )
    if st.button(
        f"Inspect #{record.pr_number} · {target}", key=f"handoff_open_{record.state_fingerprint}",
    ):
        return target
    return None


def _matched_ci(
    sources: dict[str, ReviewState], choices: list[tuple[str, str]] | None, reviewer: str,
    *, input_key: str | None = None, restore: bool = False,
) -> dict[str, list[bytes]] | None:
    triage = choices is None
    subject = "review" if triage else "worksheet"
    detach = detach_ci_inspection if triage else None
    upload_key = input_key or ("triage_ci_inputs" if triage else "plan_ci_inputs")
    label = "Match CI manifests to selected worksheets (optional)"
    if triage:
        label = "CI reports for shared issues" if input_key else "Check CI manifests across reviews"
    elif restore:
        label = "Restore original CI manifests for the selected checks"
    uploads = st.file_uploader(
        label,
        key=upload_key, on_change=detach,
        type=["json"], accept_multiple_files=True, max_upload_size=_CI_UPLOAD_MB,
        help=f"Use one saved CI comparison or up to two 1 MiB manifests per {subject}.",
    )
    if not uploads:
        return {}
    selected = sources if choices is None else {key: sources[key] for key, _ in choices}
    check_upload_sizes([f.size for f in uploads], len(selected))
    payloads = [f.getvalue() for f in uploads]
    matches = match_ci_files(selected, payloads)
    digests = [sha256(data).hexdigest() for data in payloads]
    context = sha256(repr((
        reviewer, choices, digests, upload_key,
        [JsonReviewStore.state_fingerprint(s) for s in selected.values()],
    )).encode()).hexdigest()
    indexes = {key: i for i, key in enumerate(sources, 1)}
    grouped: dict[str, list[int]] = {}
    pending = False
    for n, match in enumerate(matches, 1):
        candidates = match.targets
        st.text(f"File {n} · SHA-256 {digests[n - 1]}")
        key = candidates[0] if len(candidates) == 1 else st.selectbox(
            f"{subject.title()} for file {n}", candidates, index=None, on_change=detach,
            format_func=lambda k: f"{subject.title()} {indexes[k]} · {k}",
            key=f"assign_ci_{context}_{n}",
        )
        if key is None:
            pending = True
        else:
            grouped.setdefault(key, []).append(n)
    ordered = {}
    for key, numbers in grouped.items():
        index = indexes[key]
        reports = matches[numbers[0] - 1].reports
        if sum(len(matches[n - 1].reports) for n in numbers) > 2:
            raise ValueError(f"Use one comparison or two manifests for {subject} {index}.")
        if len(reports) == 2:
            st.text(f"{subject.title()} {index} · Saved comparison file {numbers[0]}")
            for role, data in zip(("Previous", "Current"), reports, strict=True):
                st.text(f"{role} · SHA-256 {sha256(data).hexdigest()}")
            ordered[key] = list(reports)
            continue
        if len(numbers) == 2:
            current = st.selectbox(
                f"Current report for {subject} {index}", numbers, index=None, on_change=detach,
                format_func=lambda n: f"File {n} · {digests[n - 1][:12]}",
                key=f"order_ci_{context}_{index}_{numbers}",
            )
            if current is None:
                pending = True
                continue
            numbers = [n for n in numbers if n != current] + [current]
        roles = ("Previous", "Current") if len(numbers) == 2 else ("Current",)
        st.text(f"{subject.title()} {index} · " + " · ".join(
            f"{role} file {n}" for role, n in zip(roles, numbers, strict=True)
        ))
        ordered[key] = [payloads[n - 1] for n in numbers]
    if pending:
        st.info(f"Choose a {subject} for each file and mark the current report.")
        return None
    return ordered


def _inspect_run_archive(
    report: CitedArtifacts, files: list[bytes], widget: str,
) -> str | None:
    run = report.run
    criteria = ", ".join(run.reported_criteria) or "No mapped result on this run"
    st.text(
        f"Run {run.run_id} · Saved through {run.saved_attempt} · "
        f"Listed through {run.listed_attempt} · {criteria}"
    )
    st.caption(f"Checked {report.checked_at.isoformat(timespec='seconds')} · {report.guidance}")
    st.text(f"PR head · {report.head_sha}")
    if report.test_merge_sha:
        st.text(f"Possible test merge · {report.test_merge_sha}")
    for gap in report.missing:
        st.warning(gap.describe())
    if report.partial:
        st.warning(f"Partial listing · {len(report.artifacts)} of {report.total_artifacts} files.")
    if report.artifacts:
        st.dataframe([{
            "Artifact ID": str(a.artifact_id), "Bytes": a.size_bytes,
            "Expired": a.expired, "Over ZIP limit": a.exceeds_zip_limit,
            "Attempt hint": "Conflicting" if a.conflicting_hint else str(a.attempt_hint or ""),
            "Names head": a.mentions_head, "Names merge": a.mentions_merge,
            "Has SHA-256": bool(a.sha256),
        } for a in report.artifacts], hide_index=True)
    else:
        st.info("No artifacts on this page. Check the original run and job logs.")
    focus = next(iter(run.reported_criteria), None)
    if not any(
        a.sha256 and not a.expired and not a.exceeds_zip_limit for a in report.artifacts
    ):
        st.caption("No live digest within the ZIP size limit on this page.")
        return focus
    upload = st.file_uploader(
        "Compare a local artifact ZIP", type=["zip"], key=f"checked_zip_{widget}",
        max_upload_size=MAX_CI_ARTIFACT_BYTES // 2**20,
        help="Optional local inspection. No file or digest is sent to GitHub.",
    )
    if upload is None:
        return focus
    try:
        match = report.compare(files, upload.getvalue()).candidate
    except ValueError:
        st.warning("Choose a valid, bounded report ZIP and the original CI inputs.")
        return focus
    if match.expired_ids:
        st.caption("Expired digest matches · " + ", ".join(map(str, match.expired_ids)))
    if match.size_conflicts:
        st.warning("Size conflicts · " + ", ".join(map(str, match.size_conflicts)))
    if not match.matching_ids:
        st.warning("No live size and SHA-256 match on this page. No test positions linked.")
        return focus
    st.text("Matching live artifact IDs · " + ", ".join(map(str, match.matching_ids)))
    if len(match.matching_ids) > 1:
        st.warning("Multiple artifacts have identical bytes. Check the source of each copy.")
    if match.scan:
        checks = match.scan.checks
        first = min(checks, key=lambda check: (
            not check.current.opposes_original, not check.current.conflicts,
            not check.current.failures, not check.current.members, check.criterion_id != focus,
        ))
        return render_scan(match.scan, focus=first.criterion_id, key=f"run_scan_{widget}")
    return focus


def _job_notice(report: CitedJobs, cid: str | None = None) -> str:
    disputes = [
        c for c in report.citations if c.status == "Skipped job reports execution"
        and (cid is None or cid in c.execution)
    ]
    if not disputes:
        return ""
    first = disputes[0]
    checks = ", ".join(first.execution[:5]) if cid is None else cid
    if cid is None and len(first.execution) > 5:
        checks += f" and {len(first.execution) - 5} more"
    other = f" {len(disputes) - 1} other disputed rows." if len(disputes) > 1 else ""
    return (
        f"Skipped job {first.job} · Run {report.run_id} attempt {report.attempt} · "
        f"{first.role} inbox row {first.row} reports execution for {checks}.{other} "
        f"Checked {report.checked_at.isoformat()}. Recheck the original reports and job links."
    )


def _check_cited_jobs(
    queue: CIQueue, sources: dict[str, ReviewState], files: dict[str, list[bytes]],
    reviewer: str, token: str, expected: dict[str, str], key: str, run_id: str,
    prior: RunPreview | None,
) -> InboxTarget | None:
    state = sources[key]
    attempts = cited_job_attempts(
        load_ci_status_manifest(files[key][-1]), state.review.head_sha, run_id,
    )
    if not attempts:
        return None
    widget = f"{token}_{key}_{run_id}"
    slot = "inbox_job_citations"
    st.caption(
        "Compare numbered job links with up to 20 public jobs. GitHub receives the PR, "
        "run and attempt numbers. Job IDs and test results from your reports stay local."
    )
    attempt = st.selectbox(
        "Cited job attempt", attempts, key=f"job_attempt_{widget}",
        on_change=lambda: st.session_state.pop(slot, None),
    )
    binding = (token, expected, key, run_id, attempt)
    if st.button("Check job citations", key=f"job_check_{widget}"):
        st.session_state.pop(slot, None)
        try:
            report = inspect_cited_jobs(sources, files, key, run_id, attempt, prior=prior)
        except (ChangedPullRequest, PrivateOrInaccessibleRepository) as error:
            if isinstance(error, ChangedPullRequest) or error.observed_non_public:
                detach_ci_inspection()
                _flag_source(state, "The PR source changed or became non-public.")
                st.rerun()
            st.warning("The public PR or attempt could not be read. Check its availability.")
            return None
        except (GitHubIngestionError, ValueError):
            st.warning("Could not match the attempt and jobs. Check the cited run first.")
            return None
        st.session_state[slot] = (binding, report)
        st.rerun()
    current, report = st.session_state.get(slot, (None, None))
    if current != binding or report is None:
        return None
    st.caption(report.guidance)
    if report.partial:
        st.info(f"Partial list of {report.total_jobs} jobs. Check later pages on GitHub.")
    if report.uncited_jobs:
        st.text("Uncited job IDs on this page · " + ", ".join(map(str, report.uncited_jobs)))
    st.dataframe([{
        "Job citation": c.status, "Job": str(c.job), "Report": c.role, "Row": c.row,
        "Reported pass or failure": ", ".join(c.execution),
        "Only skips": ", ".join(c.skip_only),
    } for c in report.citations], hide_index=True)
    if notice := _job_notice(report):
        st.warning(notice)
        affected = sorted({
            cid for c in report.citations if c.status == "Skipped job reports execution"
            for cid in c.execution
        })
        cid = st.selectbox("Disputed requirement", affected, key=f"disputed_{widget}_{attempt}")
        if st.button("Inspect disputed execution", key=f"open_job_{widget}_{attempt}"):
            inspection = CIInspection.from_queue(queue, key, reviewer, cid, files[key])
            return InboxTarget(key, cid, inspection=replace(inspection, job_check=report))
    return None


def _cited_run(
    queue: CIQueue, sources: dict[str, ReviewState], files: dict[str, list[bytes]],
    numbers: dict[str, int], reviewer: str, token: str, expected: dict[str, str],
    choices: dict[tuple[str, str], str], previews: dict[str, RunPreview],
) -> InboxTarget | None:
    st.caption(
        "Check one numbered run directly, even outside the first page. This sends the "
        "public repository, PR number and cited run number to GitHub. Only the first "
        "20 artifact records are requested. Local reports stay here."
    )
    selected = st.selectbox(
        "Cited Actions run", list(choices), format_func=choices.get, key=f"cite_{token}",
        on_change=_clear_run_checks,
    )
    key, run_id = selected
    state = sources[key]
    binding = (token, expected, selected)
    current, report = st.session_state.get("inbox_run_artifacts", (None, None))
    if current != binding:
        report = None
    if st.button("Check cited run and artifacts", key=f"lookup_{token}_{numbers[key]}_{run_id}"):
        prior = report.listing if report else previews.get(key)
        _clear_run_checks()
        try:
            result = inspect_run_artifacts(sources, files, key, run_id, prior=prior)
        except (ChangedPullRequest, PrivateOrInaccessibleRepository) as error:
            if isinstance(error, ChangedPullRequest) or error.observed_non_public:
                detach_ci_inspection()
                _flag_source(state, "The PR source changed or became non-public.")
                st.rerun()
            st.warning("The public PR or run could not be read. Check its availability.")
            return None
        except (GitHubIngestionError, ValueError):
            st.warning("Could not match the run and artifacts. Recheck the PR and its CI inputs.")
            return None
        st.session_state["inbox_run_artifacts"] = (binding, result)
        # Reopen the saved selection after the network read before showing any metadata.
        st.rerun()
    if target := _check_cited_jobs(
        queue, sources, files, reviewer, token, expected, key, run_id,
        report.listing if report else previews.get(key),
    ):
        return target
    if report is None:
        return None
    stamp = f"{run_id}_{report.checked_at.isoformat()}"
    st.link_button(
        "Open cited run on GitHub",
        f"https://github.com/{state.review.repository}/actions/runs/{run_id}",
    )
    cid = _inspect_run_archive(report, files[key], f"{token}_{stamp}")
    if st.button("Open cited run in review", key=f"open_cited_{token}_{stamp}"):
        return InboxTarget(
            key, cid, inspection=CIInspection.from_queue(
                queue, key, reviewer, cid, files[key], lookup_id=stamp, listing=report.listing,
            ),
        )
    return None


def _trace_unresolved_job(
    queue: CIQueue, sources: dict[str, ReviewState], files: dict[str, list[bytes]],
    reviewer: str, token: str, expected: dict[str, str], choices: dict[tuple[str, int], str],
    previews: dict[str, RunPreview],
) -> InboxTarget | None:
    slot = "inbox_job_trace"
    st.caption(
        "These current job links omit the attempt. Look up one job by sending the public "
        "repository, PR, run and job numbers to GitHub. Reports stay local."
    )
    key, row = st.selectbox(
        "Job without a cited attempt", list(choices), format_func=choices.get,
        key=f"plain_job_{token}", on_change=lambda: st.session_state.pop(slot, None),
    )
    binding = (token, expected, key, row)
    state = sources[key]
    if st.button("Look up job attempt", key=f"trace_{token}_{key}_{row}"):
        st.session_state.pop(slot, None)
        try:
            result = trace_job(sources, files, key, row, prior=previews.get(key))
        except (ChangedPullRequest, PrivateOrInaccessibleRepository) as error:
            if isinstance(error, ChangedPullRequest) or error.observed_non_public:
                detach_ci_inspection()
                _flag_source(state, "The PR source changed or became non-public.")
                st.rerun()
            st.warning("The public PR or job could not be read. Check its availability.")
            return None
        except (GitHubIngestionError, ValueError):
            st.warning("Could not match this job to the public run and reviewed commit.")
            return None
        st.session_state[slot] = (binding, result)
        st.rerun()
    current, result = st.session_state.get(slot, (None, None))
    if current != binding or result is None:
        return None
    later = result.later_attempts
    status = (
        f"Attempt {result.attempt} · {later} later attempt{'s' if later != 1 else ''} listed"
        if later is not None else "Attempt unavailable · Later attempts unknown"
    )
    summary = (
        f"Job {result.job} · {status} · Run {result.run_id} · Latest listed {result.latest}"
        f" · Current inbox row {row} · Checked {result.checked_at.isoformat()}"
    )
    st.text(summary)
    st.caption(result.guidance)
    st.link_button(
        "Open original job on GitHub",
        f"https://github.com/{state.review.repository}/actions/runs/{result.run_id}/job/{result.job}",
    )
    affected = result.execution + result.skip_only
    if result.skipped and result.execution:
        warning = (
            f"Skipped job {result.job} · The report claims execution for "
            f"{', '.join(result.execution)}. Check the original job and mapping."
        )
        st.warning(warning)
        summary += ". " + warning
    elif result.skipped:
        st.text("GitHub lists this job as skipped.")
    if result.skip_only:
        st.text("Only skips reported · " + ", ".join(result.skip_only))
    if not affected:
        st.info("This row has no mapped results. Check its original report.")
        return None
    cid = st.selectbox("Requirement from job report", affected, key=f"job_ac_{token}_{key}_{row}")
    if st.button("Inspect job report", key=f"inspect_job_{token}_{key}_{row}"):
        inspection = CIInspection.from_queue(
            queue, key, reviewer, cid, files[key],
            lookup_id=result.checked_at.isoformat(), listing=result.listing,
        )
        return InboxTarget(key, cid, inspection=replace(inspection, job_trace=(affected, summary)))
    return None


def _check_attempts(
    queue: CIQueue, sources: dict[str, ReviewState], files: dict[str, list[bytes]],
    numbers: dict[str, int], reviewer: str, token: str, expected: dict[str, str],
) -> InboxTarget | None:
    choices, unresolved = {}, {}
    for key, inputs in files.items():
        review = sources[key].review
        if can_discover(review):
            manifest = load_ci_status_manifest(inputs[-1])
            for row, (run, job) in unnumbered_jobs(manifest, review.head_sha).items():
                unresolved[key, row] = (
                    f"Review {numbers[key]} · Current row {row} · Run {run} · Job {job}"
                )
            for saved in saved_actions_runs(manifest, review.head_sha):
                checks = ", ".join(saved.reported_criteria) or "No mapped result"
                choices[key, saved.run_id] = (
                    f"Review {numbers[key]} · Run {saved.run_id} · {checks}"
                )
    binding, fingerprints, report = st.session_state.get("inbox_actions_check", (None, None, None))
    valid = binding == token and fingerprints == expected and report is not None
    previews = {r.review_id: r.preview for r in report.reviews if r.preview} if valid else {}
    if unresolved and (target := _trace_unresolved_job(
        queue, sources, files, reviewer, token, expected, unresolved, previews,
    )):
        return target
    if not choices:
        return None
    eligible = dict.fromkeys(key for key, _ in choices)
    st.caption(
        "Optional public lookup for reviews " + ", ".join(str(numbers[k]) for k in eligible)
        + ". Request PR metadata and up to 20 runs per reviewed head. Only the public "
        "repository, PR number and commit go to GitHub. No reports are uploaded."
    )
    if st.button("Check for later Actions attempts", key=f"check_actions_{token}"):
        detach_ci_inspection()
        try:
            report = inspect_selected_attempts(sources, files)
        except ValueError:
            st.warning("Reload the saved reviews and recheck the selected reports.")
            return None
        for row in report.reviews:
            if row.status in {"Source changed", "Visibility conflict"}:
                _flag_source(sources[row.review_id], "The PR source changed or became non-public.")
        st.session_state["inbox_actions_check"] = (token, expected, report)
        # The lookup runs outside the store lock. Revalidate the selection before navigation.
        st.rerun()
    if request := _cited_run(
        queue, sources, files, numbers, reviewer, token, expected, choices, previews,
    ):
        return request
    if not valid:
        return None
    st.caption(f"Checked {report.checked_at.isoformat(timespec='seconds')} · {report.guidance}")
    for row in report.reviews:
        key = row.review_id
        number = numbers[key]
        suffix = " · Partial listing" if row.partial else ""
        st.text(f"Review {number} · {row.status}{suffix}")
        later = []
        for run in row.runs:
            status = run.status
            if status == "Later attempts":
                later.append(run)
                first, last = run.saved_attempt + 1, run.listed_attempt
                span = f"attempt {first}" if first == last else f"attempts {first} through {last}"
                status = f"Later {span}"
            elif status == "Fewer attempts listed":
                status += f" · GitHub lists {run.listed_attempt}"
            criteria = ", ".join(run.reported_criteria) or "No mapped requirement"
            rows = ", ".join(map(str, run.rows))
            st.text(
                f"Run {run.run_id} · {status} · Last supplied attempt {run.saved_attempt}"
                f" · Current rows {rows} · {criteria}"
            )
        if later and st.button(
            f"Inspect later attempts · Review {number}", key=f"open_actions_{token}_{number}",
            help="Open the current reports and inspect the listed attempts before adding results.",
        ):
            cid = next((c for run in later for c in run.reported_criteria), None)
            return InboxTarget(
                key, cid, inspection=CIInspection.from_queue(
                    queue, key, reviewer, cid, files[key],
                    lookup_id=report.checked_at.isoformat(), listing=row.preview,
                ),
            )
    return None


def _shared_ci_citations(
    queue: CIQueue, sources: dict[str, ReviewState], reports: dict[str, list[bytes]],
    reviewer: str, token: str,
) -> InboxTarget | None:
    if not queue.shared_sources:
        return None
    groups = queue.shared_sources
    st.warning(
        f"{len(groups)} CI sources cited across reviews. Check the tested commit and "
        "mapping on each side before relying on a result."
    )
    index = 0
    if len(groups) > 1:
        index = st.selectbox(
            "Shared CI source", range(len(groups)), key=f"group_{token}",
            format_func=lambda i: f"{i + 1} · {groups[i].kind} · {len(groups[i].uses)} rows"
            + (" · Opposing results" if groups[i].opposing_results else ""),
        )
    group = groups[index]
    st.caption(f"{group.kind} · {len(group.uses)} citations · Rows count from one in each input")
    if group.different_heads:
        st.warning("Reports cite this source for different commits.")
    if group.same_build_conflict:
        st.warning("Same test reported passing and failing on the same build. Check both reports.")
    if group.cross_build_conflict:
        st.warning("Same test reported passing and failing across builds. Inspect both citations.")
    key = f"{token}_{index}"
    offset = 0
    if len(group.uses) > 10:
        page = st.selectbox(
            "Citation page", range(1, (len(group.uses) + 9) // 10 + 1), key=f"uses_{key}",
        )
        offset = (page - 1) * 10
    choices = []
    for use in group.uses[offset:offset + 10]:
        rid = use.review_id
        review = sources[rid].review
        st.text(
            f"PR #{review.pr_number} · {review.head_sha[:12]} · "
            f"{rid} · {use.role} row {use.report_row} · " + ", ".join(use.criterion_ids)
        )
        if use.same_build_opposed_criteria:
            st.text("Opposing results on the same build · " + ", ".join(
                use.same_build_opposed_criteria,
            ))
        if use.opposed_criteria:
            st.text("Opposing results across builds · " + ", ".join(use.opposed_criteria))
        choices.extend((rid, cid) for cid in use.criterion_ids)
    targets = list(dict.fromkeys(choices))
    target = st.selectbox(
        "Shared CI citation to inspect", range(len(targets)),
        format_func=lambda i: " · ".join(targets[i]), key=f"target_{key}_{offset}",
    )
    if st.button("Inspect shared CI citation", key=f"inspect_{key}_{offset}_{target}"):
        rid, cid = targets[target]
        return InboxTarget(
            rid, cid, inspection=CIInspection.from_queue(queue, rid, reviewer, cid, reports[rid]),
        )
    return None


def _inspect_queue_zip(
    queue: CIQueue, archive: ReportArchive, payload: bytes, files: dict[str, list[bytes]],
    numbers: dict[str, int], reviewer: str, token: str,
) -> InboxTarget | None:
    result = queue.candidate
    if not result or archive.digest != result.archive_sha256:
        return None
    st.caption(result.guidance)
    if result.multiple_reviews:
        st.warning(
            "Members match multiple reviews · " + ", ".join(map(str, result.multiple_reviews))
            + ". Inspect each build separately."
        )
    accepted = {r.review_id for r in queue.reviews if r.final_acceptance}
    options = []
    for review in result.reviews:
        number = numbers[review.review_id]
        for check in review.scan.checks:
            mappings = [m for m in (check.current, check.previous) if m and m.members]
            if not mappings:
                continue
            if any(m.opposes_original for m in mappings):
                status = "Disagrees with original"
            elif any(m.conflicts for m in mappings):
                status = "ZIP conflict"
            elif any(m.failures for m in mappings):
                status = "Reported failure"
            elif any(m.skipped_only for m in mappings):
                status = "Skipped tests"
            else:
                status = "Inspect matches"
            closed = review.review_id in accepted
            label = f"Review {number} · {check.criterion_id} · {status}"
            if closed:
                label += " · Acceptance recorded"
            if not check.current.members:
                label += " · Previous mapping only"
            options.append((status, closed, label, review, check))
    if not options:
        st.info("No mapped test IDs found in compatible reports. Check the ZIP and test names.")
        return None
    order = (
        "Disagrees with original", "ZIP conflict", "Reported failure", "Skipped tests",
        "Inspect matches",
    )
    options.sort(key=lambda o: (order.index(o[0]), not o[1]))
    index = st.selectbox(
        "Inspect ZIP matches across reviews", range(len(options)),
        format_func=lambda i: options[i][2], key=f"inbox_candidates_{token}",
    )
    _, _, _, review, check = options[index]
    rid, cid = review.review_id, check.criterion_id
    for role, hits in (("Current", check.current), ("Previous", check.previous)):
        if hits and hits.opposes_original:
            st.warning(
                f"{cid} · {role} · ZIP and original file disagree at test positions "
                + ", ".join(map(str, hits.opposes_original)) + ". Inspect both sources."
            )
    for lead in review.recovery:
        if lead.member in check.current.members:
            st.text(f"Possible recovery · Member {lead.member} · {lead.label()}")
    head = next(r.head_sha for r in queue.reviews if r.review_id == rid)
    current = load_ci_status_manifest(files[rid][-1])
    previous = load_ci_status_manifest(files[rid][0]) if len(files[rid]) == 2 else None
    render_candidates(archive.detail(cid, head, current, previous))
    eligible = {
        lead.member: f"Member {lead.member} · {lead.label()}" for lead in review.recovery
        if lead.member in check.current.members
    }
    unbound = {
        n: f"Member {n} · Unverified JUnit" for n in review.unbound_junit
        if n in check.current.members
    }
    for junit, members in ((False, eligible), (True, unbound)):
        if not members:
            continue
        if junit:
            st.caption(
                "A JUnit match does not identify its build. Supply the tested commit and job "
                "before confirming. Only the selected XML enters this session."
            )
        selector = f"{token}_{index}_{junit}"
        chosen = st.selectbox(
            "JUnit report to check" if junit else "Report to prepare from this ZIP",
            list(members), index=None, format_func=members.__getitem__,
            key=f"queue_member_{selector}",
        )
        if st.button(
            "Provide source for selected JUnit" if junit else "Prepare selected ZIP report",
            key=f"prepare_member_{selector}_{chosen}", disabled=chosen is None,
            help="Keep just this report in the session. Review its source and mappings next.",
        ) and chosen is not None:
            try:
                recovery = queue.choose_member(rid, cid, chosen, archive, payload, junit=junit)
                inspection = CIInspection.from_queue(
                    queue, rid, reviewer, cid, files[rid],
                    lookup_id=f"{archive.digest}_{chosen}",
                )
            except ValueError as error:
                st.warning(str(error))
                return None
            return InboxTarget(rid, cid, inspection=replace(inspection, recovery=recovery))
    if st.button(
        "Inspect original CI for this ZIP match", key=f"inspect_inbox_zip_{token}_{index}",
        help="Open the original files with a positional reminder. The ZIP stays out of the review.",
    ):
        return InboxTarget(
            rid, cid, inspection=CIInspection.from_queue(queue, rid, reviewer, cid, files[rid]),
        )
    return None


def _triage_ci(
    store: JsonReviewStore, sources: dict[str, ReviewState], labels: dict[str, str],
    expected: dict[str, str],
) -> InboxTarget | None:
    if not st.toggle(
        "Check new CI across reviews", key="batch_ci_review", on_change=detach_ci_inspection,
    ):
        return None
    reviewer = st.text_input(
        "Reviewer for CI inspection", value="Local reviewer", key="triage_reviewer",
        on_change=detach_ci_inspection,
    ).strip()
    if not reviewer:
        st.info("Enter a reviewer to inspect reports.")
        return None
    numbers = {key: n for n, key in enumerate(sources, 1)}
    for key in sources:
        st.text(f"Review {numbers[key]} · {labels[key]}")
    try:
        files = _matched_ci(sources, None, reviewer)
        if not files:
            return None
        context = sha256(repr((reviewer, sorted(expected.items()), [
            (rid, [sha256(raw).digest() for raw in data]) for rid, data in files.items()
        ])).encode()).hexdigest()
        upload = st.file_uploader(
            "Search one ZIP across reviews", type=["zip"], key=f"queue_search_{context}",
            max_upload_size=MAX_CI_ARTIFACT_BYTES // 2**20, on_change=detach_ci_inspection,
            help="Optional. Search current and previous mappings, including accepted requirements.",
        )
        payload = upload.getvalue() if upload is not None else None
        archive = ReportArchive.read(payload) if payload is not None else None
        queue = ci_queue(sources, files, archive=archive)
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(queue.guidance)
    for key in queue.without_reports:
        st.text(f"Review {numbers[key]} · No CI supplied for this review")
    token = sha256((queue.model_dump_json() + reviewer).encode()).hexdigest()
    for entry in queue.reviews:
        number = numbers[entry.review_id]
        acceptance = "Acceptance recorded" if entry.final_acceptance else "No final acceptance"
        st.text(
            f"Review {number} · {entry.checked} requirements · {acceptance} · "
            f"Final decision input comparison · {entry.note_inputs}"
        )
        if entry.note_inputs == "different":
            st.warning("These inputs differ from the latest final decision reference.")
            key = entry.review_id
            if st.button(f"Compare review {number} with its note", key=f"ci_note_{token}_{number}"):
                cid = sources[key].bundle.criteria[0].criterion_id
                return InboxTarget(
                    key, cid,
                    inspection=CIInspection.from_queue(queue, key, reviewer, cid, files[key]),
                )
    if archive and payload and (
        request := _inspect_queue_zip(queue, archive, payload, files, numbers, reviewer, token)
    ):
        return request
    if request := _shared_ci_citations(queue, sources, files, reviewer, f"queue_{token}"):
        return request
    if request := _check_attempts(queue, sources, files, numbers, reviewer, token, expected):
        return request
    if not queue.items:
        if archive:
            st.caption("No follow-ups in the original CI queue. Inspect ZIP leads separately.")
        else:
            st.info("No criterion follow-ups flagged. Review report provenance and final notes.")
        return None
    start = 0
    if len(queue.items) > 10:
        page = st.selectbox(
            "CI follow-up page", range(1, (len(queue.items) + 9) // 10 + 1),
            key=f"ci_queue_page_{token}",
        )
        start = 10 * (page - 1)
    for row in queue.items[start:start + 10]:
        key, cid = row.review_id, row.criterion_id
        number = numbers[key]
        with st.container(border=True):
            st.text(f"{row.action} · Review {number} · {cid} · {row.reported}")
            st.text(" · ".join(row.reasons))
            if row.test_positions:
                st.text("Current test positions · " + ", ".join(map(str, row.test_positions)))
            if row.lost_report_rows:
                st.text("Previous report rows · " + ", ".join(map(str, row.lost_report_rows)))
            if st.button(
                f"Inspect review {number} · {cid}", key=f"ci_queue_{token}_{number}_{cid}",
                help="Open this requirement with only its selected reports. No decision is saved.",
            ):
                return InboxTarget(
                    key, cid,
                    inspection=CIInspection.from_queue(queue, key, reviewer, cid, files[key]),
                )
    options = queue.worksheet_options()
    count = sum(len(ids) for ids in options.values())
    if not count:
        st.caption("No open CI follow-ups to assign. Inspect the saved decisions separately.")
    elif st.toggle("Prepare checks from CI follow-ups", key=f"checks_from_queue_{token}"):
        st.caption(
            f"{count} checks across all pages can be assigned to {reviewer}. "
            "Recorded acceptances stay with the original review. Only eligible open checks "
            "with follow-ups are proposed. Edit these selections before downloading."
        )
        choices = []
        for key, ids in options.items():
            defaults = ids
            if len(ids) > MAX_CHECKS:
                defaults = []
                st.warning(f"Choose up to {MAX_CHECKS} of the {len(ids)} checks for this review.")
            selected = st.multiselect(
                f"CI checks for review {numbers[key]}", ids, default=defaults,
                key=f"queue_choices_{token}_{numbers[key]}", max_selections=MAX_CHECKS,
            )
            choices.extend((key, cid) for cid in selected)
        if choices:
            try:
                plan = sheet_plan(
                    sources, reviewer, choices, manifests={key: files[key] for key, _ in choices},
                )
            except ValueError as error:
                st.warning(str(error))
            else:
                _offer_sheets(store, sources, expected, reviewer, plan, batch=token)
    return None


def _plan_sheets(
    store: JsonReviewStore, sources: dict[str, ReviewState], expected: dict[str, str],
) -> None:
    if not st.toggle("Prepare blank worksheets", key="plan_sheets"):
        return
    reviewer = st.text_input("Decision reviewer for worksheets", key="pack_reviewer").strip()
    if not reviewer:
        st.caption("Use the same decision reviewer when returning these worksheets.")
        return
    choices = []
    try:
        menu = sheet_plan(sources, reviewer, [])
        st.caption(menu.guidance)
        for index, row in enumerate(menu.reviews, 1):
            review = sources[row.review_id].review
            st.text(
                f"{review.repository} #{review.pr_number} · {row.review_id} · {review.head_sha}"
            )
            if not row.available:
                st.caption("No eligible open checks in this saved record.")
                continue
            selected = st.multiselect(
                f"Checks for worksheet {index}", list(row.available),
                key=f"choose_{row.state_fingerprint}", max_selections=MAX_CHECKS,
                help="Leave empty to omit this review. Inspect wording below before downloading.",
            )
            choices.extend((row.review_id, cid) for cid in selected)
        if not choices:
            return
        manifests = _matched_ci(sources, choices, reviewer)
        if manifests is None:
            return
        plan = sheet_plan(sources, reviewer, choices, manifests=manifests)
    except ValueError as error:
        st.warning(str(error))
        return
    _offer_sheets(store, sources, expected, reviewer, plan)


def _suggest_worksheet_pair(
    plan: SheetPlan, sources: dict[str, ReviewState], key: str, token: str,
) -> tuple[str, str, str, str] | None:
    st.caption(
        "Review the wording for sensitive details before copying to a local assistant with "
        "tools disabled. ScopeProof sends nothing. The reply can suggest an order and focus "
        "only. Turn off suggestions to choose manually."
    )
    request = plan.pair_request(key)
    st.code(request.prompt(), language=None, wrap_lines=True)
    raw = st.text_area(
        f"Suggested pairs for {key} (JSON)", max_chars=MAX_REPLY_BYTES + 1,
        key=f"worksheet_pair_reply_{token}_{key}",
    )
    if not raw.strip():
        return None
    menu = plan.pair_menu(sources, key, raw)
    if not menu.options:
        st.info("No interactions suggested. Choose manually or continue without a pair.")
        return None
    labels = {
        i: f"{o.checks[0]} then {o.checks[1]} · {o.focus}"
        for i, o in enumerate(menu.options, 1)
    }
    pin = f"{token}_{key}_{menu.preview_sha256}"
    number = st.selectbox(
        f"Suggested interaction for {key}", list(labels), format_func=labels.get,
        index=None, key=f"worksheet_pair_option_{pin}",
    )
    if number is None:
        return None
    st.text(menu.options[number - 1].guide)
    if not st.checkbox(f"Add this interaction to {key}", key=f"add_pair_{pin}_{number}"):
        return None
    guide = menu.select(number, menu.preview_sha256)
    return key, *guide.checks, guide.focus


def _worksheet_interactions(
    sources: dict[str, ReviewState], reviewer: str, plan: SheetPlan, batch: str,
) -> SheetPlan:
    eligible = [s for s in plan.sheets if len(s.criteria) >= 2]
    pin = plan.preview_sha256 + batch
    if not eligible or not st.toggle("Check requirements together", key=f"together_{pin}"):
        return plan
    st.caption(
        "Choose two checks in the order to investigate. Leave other worksheets empty here. "
        "Both checks keep separate observations."
    )
    selections = []
    pending = False
    for row in eligible:
        rid = row.review_id
        if st.toggle(f"Consider local AI pairs for {rid}", key=f"pack_pair_{pin}_{rid}"):
            chosen = _suggest_worksheet_pair(plan, sources, rid, pin)
            if chosen:
                selections.append(chosen)
            else:
                pending = True
            continue
        labels = {c.criterion_id: f"{c.criterion_id} · {c.requirement}" for c in row.sheet.checks}
        ids = st.multiselect(
            f"Checks to combine for {rid}", list(row.criteria), format_func=labels.__getitem__,
            max_selections=2, key=f"pair_ids_{pin}_{rid}",
        )
        if len(ids) != 2:
            pending = pending or bool(ids)
            continue
        first, second = ids
        focus = st.selectbox(
            f"Interaction for {rid}", list(QUESTIONS), index=None,
            key=f"pair_focus_{pin}_{rid}_{first}_{second}",
        )
        if focus is None:
            pending = True
        else:
            selections.append((rid, first, second, focus))
    if pending or not selections:
        raise ValueError("Choose both checks and their focus or turn off the interaction.")
    return plan.with_interactions(sources, reviewer, selections)


def _combined_worksheet_ideas(
    sources: dict[str, ReviewState], reviewer: str, plan: SheetPlan, targets: list[str],
    batch: str,
) -> SheetPlan:
    request = plan.batch_idea_request(targets)
    rows = {s.review_id: s for s in plan.sheets}
    token = request.context + batch
    st.caption(
        "Copy only the request. The worksheet and check numbers below stay local. "
        "Review each proposal against its own evidence."
    )
    positions = [(rid, cid) for rid in targets for cid in rows[rid].criteria]
    st.text(" · ".join(f"{i} → {rid} / {cid}" for i, (rid, cid) in enumerate(positions, 1)))
    st.code(request.prompt(independent=True), language=None, wrap_lines=True)
    raw = st.text_area(
        "Combined suggestions (JSON)", max_chars=MAX_REPLY_BYTES + 1,
        key=f"combined_reply_{token}",
    )
    if not raw.strip():
        return plan
    try:
        ideas = plan.read_batch_ideas(targets, raw)
    except ValueError as error:
        st.error(str(error))
        st.caption("No suggestions applied. The original checks remain available.")
        return plan
    digest = sha256(raw.encode()).hexdigest()
    choices = []
    for rid in targets:
        with st.container(border=True):
            st.text(f"Worksheet · {rid}")
            plans = verification_plans(sources[rid].bundle)
            for cid in rows[rid].criteria:
                idea = ideas.get((rid, cid))
                st.text(compare_question(plans[cid], idea))
                if idea and st.checkbox(
                    f"Add question to {rid} · {cid}", key=f"combined_{token}_{digest}_{rid}_{cid}",
                ):
                    choices.append((rid, cid))
    if not choices:
        return plan
    return plan.with_batch_questions(sources, reviewer, targets, raw, choices)


def _worksheet_ideas(
    sources: dict[str, ReviewState], reviewer: str, plan: SheetPlan, batch: str,
) -> SheetPlan:
    token = plan.preview_sha256 + batch
    if not st.toggle("Consider local AI questions", key=f"pack_ideas_{token}"):
        return plan
    st.caption(
        "Each request includes only the selected wording, instructions and an "
        "opaque fingerprint. Review it for sensitive details before copying to a local "
        "assistant with tools disabled. ScopeProof sends nothing."
    )
    rows = {s.review_id: s for s in plan.sheets}
    targets = st.multiselect(
        "Worksheets for suggestions", list(rows), key=f"pack_targets_{token}",
        format_func=lambda k: f"{k} · {', '.join(rows[k].criteria)}",
    )
    if len(targets) > 1 and st.toggle(
        "Use one request for these worksheets", key=f"combine_requests_{token}",
        help="Up to 50 checks and 32 KiB. Each proposed question is optional.",
    ):
        return _combined_worksheet_ideas(sources, reviewer, plan, targets, batch)
    selected = {}
    for key in targets:
        with st.container(border=True):
            st.text(f"Worksheet · {key}")
            try:
                request = plan.idea_request(key)
            except ValueError as error:
                st.info(str(error))
                continue
            st.code(request.prompt(), language=None, wrap_lines=True)
            raw = st.text_area(
                f"Suggested questions for {key} (JSON)", max_chars=MAX_REPLY_BYTES + 1,
                key=f"pack_reply_{token}_{key}",
            )
            if not raw.strip():
                continue
            try:
                ideas = plan.read_ideas(key, raw)
            except ValueError as error:
                st.error(str(error))
                st.caption("No suggestions applied to this worksheet. Original checks remain.")
                continue
            digest = sha256(raw.encode()).hexdigest()
            plans = verification_plans(sources[key].bundle)
            chosen = []
            for cid in rows[key].criteria:
                idea = ideas.get(cid)
                st.text(compare_question(plans[cid], idea))
                if idea and st.checkbox(
                    f"Add question to {key} · {cid}", key=f"pack_add_{token}_{digest}_{key}_{cid}",
                ):
                    chosen.append(cid)
            if chosen:
                selected[key] = raw, chosen
    if selected:
        st.caption(
            "Questions add no evidence. The plan records only their topics and sentence "
            "positions. Keep the original plan for returns."
        )
    return plan.with_questions(sources, reviewer, selected)


def _worksheet_scenarios(
    sources: dict[str, ReviewState], reviewer: str, plan: SheetPlan, batch: str,
) -> SheetPlan:
    if not st.toggle(
        "Choose worksheet scenarios", key=f"pack_cases_{plan.preview_sha256}{batch}",
        help="Choose cases from confirmed wording. The local assistant is optional.",
    ):
        return plan
    st.caption(
        "Choose one or more guides for each worksheet. Each requirement keeps one blank "
        "observation. Record what happened for each selected case during verification."
    )
    choices = []
    for sheet in plan.sheets:
        menu = plan.scenario_menu(sheet.review_id)
        if not menu.options:
            st.caption(f"{sheet.review_id} · No supported scenarios in the selected wording.")
            continue
        labels = {o.key: f"{o.key} · {o.guide.label()}" for o in menu.options}
        selected = st.multiselect(
            f"Scenarios for {sheet.review_id}", list(labels), format_func=labels.__getitem__,
            key=f"select_cases_{menu.preview_sha256}{batch}",
        )
        choices.extend((sheet.review_id, case, menu.preview_sha256) for case in selected)
    return plan.with_scenarios(sources, reviewer, choices)


def _repeat_instructions(
    sources: dict[str, ReviewState], reviewer: str, plan: SheetPlan, menu: ReturnOptions,
) -> SheetPlan:
    targets = []
    for row in plan.sheets:
        origin = row.from_return
        if not origin:
            continue
        key = row.review_id
        refs = menu.instructions_for(origin, row.sheet)
        if not refs:
            continue
        if row.interaction or row.scenarios or row.questions:
            st.caption(f"{key} · Clear new instructions first to choose earlier ones.")
            continue
        if len(refs.interactions) > 1:
            st.caption(f"{key} · Choose one complete pair per worksheet.")
            continue
        st.text(f"Earlier file {origin.file_number} · Available for {key}")
        if refs.scenarios:
            st.text("Case guides · " + ", ".join(refs.scenarios))
        if refs.questions:
            plans = verification_plans(sources[key].bundle)
            for ref in refs.questions:
                current = plans[ref.criterion_id]
                st.text(compare_question(current, ref.resolve(current.requirement)))
        for guide in refs.interactions:
            st.text(guide.question)
        if st.checkbox(
            f"Repeat instructions from file {origin.file_number} on {key}",
            key=f"repeat_instructions_{plan.preview_sha256}_{key}",
            help="Review the full instructions below before downloading. Observations start blank.",
        ):
            targets.append(key)
    return plan.with_return_instructions(sources, reviewer, menu, targets)


def _offer_sheets(
    store: JsonReviewStore, sources: dict[str, ReviewState], expected: dict[str, str],
    reviewer: str, plan: SheetPlan,
    *, batch: str = "", repeat_menu: ReturnOptions | None = None,
) -> None:
    try:
        if plan.assignment_sha256 is None and plan.rule is None:
            plan = _worksheet_interactions(sources, reviewer, plan, batch)
            plan = _worksheet_ideas(sources, reviewer, plan, batch)
            plan = _worksheet_scenarios(sources, reviewer, plan, batch)
            if repeat_menu:
                plan = _repeat_instructions(sources, reviewer, plan, repeat_menu)
    except ValueError as error:
        st.warning(str(error))
        return
    render_rule_reports(plan, batch)
    reassessment = any(row.reassessment for row in plan.sheets)
    manifests = any(row.planned_ci for row in plan.sheets)
    if manifests:
        st.caption(
            "The ZIP and plan include ordered CI fingerprints only. Keep the exact files for "
            "return. Review these evidence gaps before assigning checks. No result is inferred."
        )
    for entry in plan.sheets:
        st.caption(entry.filename)
        if entry.interaction:
            st.text(entry.interaction.instruction(set(entry.criteria)))
        if entry.reassessment:
            st.text(f"{entry.reassessment.baseline} → {entry.review_id}")
        if entry.from_return:
            st.text(f"Earlier file {entry.from_return.file_number} → {entry.review_id}")
        if entry.recovery is not None:
            for line in entry.recovery.lines():
                st.text(line)
        elif manifests:
            st.caption("No CI manifest selected for this worksheet.")
        st.code("\n\n".join(
            f"{c.criterion_id} · {c.required_level.value} · {c.requirement}\n{c.question}"
            + (f"\nOptional question · {c.extra.text()}" if c.extra else "")
            + "".join(f"\n{guide.text()}" for guide in c.scenarios)
            for c in entry.sheet.checks
        ), language=None, wrap_lines=True)
    pin = plan.preview_sha256
    if not st.checkbox(
        "Include the selected wording and review identifiers in a private ZIP",
        key=f"pack_consent_{pin}{batch}",
    ):
        return
    ids = tuple(r.review_id for r in plan.reviews)
    # Deferred callbacks retain only a redacted receipt. Never capture report bytes.
    plan_bytes = plan.model_dump_json().encode()

    def render() -> bytes:
        try:
            with locked_handoff_sources(store, ids, expected=expected) as (_, saved):
                return restore_sheet_plan(saved, reviewer, plan_bytes).archive(pin)
        except (OSError, ValueError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    def receipt() -> str:
        try:
            with locked_handoff_sources(store, ids, expected=expected) as (_, saved):
                current = restore_sheet_plan(saved, reviewer, plan_bytes)
                if current.preview_sha256 != pin:
                    raise ValueError
                return current.model_dump_json(indent=2)
        except (OSError, ValueError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = Event()
    if plan.rule:
        lease_key, title, receipt_label = "rule_pack_lease", "rule", "rule"
    elif batch.startswith("unassigned_"):
        lease_key, title, receipt_label = "unassigned_pack_lease", "unassigned", "unassigned"
    elif plan.assignment_sha256:
        lease_key, title, receipt_label = "follow_up_pack_lease", "follow-up", "follow-up"
    elif any(row.from_return for row in plan.sheets):
        lease_key, title, receipt_label = "replan_pack_lease", "replanned", "replanned"
    elif reassessment:
        lease_key, title, receipt_label = "reassessment_pack_lease", "reassessment", "reassessment"
    elif batch.startswith("shared_issue_"):
        lease_key, title, receipt_label = "issue_pack_lease", "shared issue", "shared issue"
    elif batch:
        lease_key, title, receipt_label = "ci_pack_lease", "CI follow-up", "CI follow-up"
    else:
        lease_key, title, receipt_label = "sheet_pack_lease", "blank", "worksheet"
    st.session_state[lease_key] = lease
    st.download_button(
        f"Download {title} worksheets",
        data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-worksheets.zip", mime="application/zip",
        key=f"download_sheets_{pin}{batch}", on_click="ignore",
    )
    st.download_button(
        f"Download {receipt_label} plan",
        data=_leased_download(receipt, lease, _EXPIRED),
        file_name="scopeproof-worksheet-plan.json", mime="application/json",
        key=f"download_plan_{pin}{batch}", on_click="ignore",
    )
    st.caption(
        "Keep the plan separately to find missing returns. It includes review and check IDs, "
        "file names and fingerprints. It omits wording, reviewer names and observations."
    )
    st.caption(
        "Open the ZIP with Fill a verification file. Under Returned verification sheets, "
        "choose one return ZIP or the separate JSON files."
    )


def _issue_ci_text(ci: CIQueue, rid: str, cid: str) -> str:
    if rid in ci.without_reports:
        return "No CI supplied for this review"
    entry = next(r for r in ci.reviews if r.review_id == rid)
    status = f"Final decision input comparison · {entry.note_inputs}"
    item = next((i for i in ci.items if (i.review_id, i.criterion_id) == (rid, cid)), None)
    if item is None:
        return f"No CI follow-up flagged for this check · {status}"
    lines = [f"{item.action} · {item.reported} · " + " · ".join(item.reasons), status]
    if item.test_positions:
        lines.append("Current test positions · " + ", ".join(map(str, item.test_positions)))
    if item.lost_report_rows:
        lines.append("Previous report rows · " + ", ".join(map(str, item.lost_report_rows)))
    return "\n".join(lines)


def _issue_checks(
    issue: SharedIssue, sources: dict[str, ReviewState], key: str, ci: CIQueue | None,
) -> dict[str, tuple[str, str]]:
    builds = {b.review_id: b for b in issue.builds}
    if len({b.issue_revision for b in issue.builds}) > 1:
        st.warning("Saved issue timestamps differ. Check the live issue before relying on them.")
    if len({b.criteria_group for b in issue.builds}) > 1:
        st.warning("Confirmed criteria differ. Check for local edits or a split in scope.")
    st.dataframe([{
        "PR": f"#{b.pr_number}", "Review": b.review_id, "Saved issue date": b.issue_revision,
        "Source group": b.source_group, "Criteria group": b.criteria_group,
        "Revision": b.revision, "Recorded final acceptance": b.recorded_final_acceptance,
        "Unassigned JUnit warnings": b.unassigned_report_issues, "Cautions": b.has_cautions,
        "Commit": b.head_sha,
    } for b in issue.builds], hide_index=True)
    # Keep the full wording local. It never enters the summary or the widget identity.
    wording = {
        (rid, c.criterion_id): c.text for rid in builds for c in sources[rid].bundle.criteria
    }
    labels = []
    flagged = {(i.review_id, i.criterion_id) for i in ci.items} if ci else set()
    for i, rule in enumerate(issue.rules, 1):
        first = rule.matches[0]
        text = wording[first.review_id, first.check.criterion_id]
        label = f"{i} · {text[:90]}"
        count = sum((m.review_id, m.check.criterion_id) in flagged for m in rule.matches)
        if count:
            label += f" · CI follow-ups {count}"
        if rule.missing_verbatim:
            label += f" · Missing exact match in {len(rule.missing_verbatim)}"
        waiting = sum(m.check.decision is None for m in rule.matches)
        if waiting:
            label += f" · {waiting} undecided"
        if rule.decisions_differ:
            label += " · Decisions differ"
        if rule.definitions_differ:
            label += " · Definitions differ"
        labels.append(label)
    index = st.selectbox(
        "Confirmed wording", range(len(labels)), key=f"issue_rule_{key}",
        format_func=labels.__getitem__,
    )
    rule = issue.rules[index]
    first = rule.matches[0]
    st.code(wording[first.review_id, first.check.criterion_id], language=None, wrap_lines=True)
    if rule.decisions_differ:
        st.warning("Recorded decisions differ. Review each rationale independently.")
    if rule.definitions_differ:
        st.warning("Compare the priority, requirement type and required evidence on each PR.")
    if len({m.review_id for m in rule.matches}) < len(rule.matches):
        st.warning("A review uses this wording more than once. Inspect each ID separately.")
    for rid in rule.missing_verbatim:
        st.text(f"PR #{builds[rid].pr_number} · {rid} · No verbatim match")
    choices = {}
    for match in rule.matches:
        rid, check = match.review_id, match.check
        title = f"PR #{builds[rid].pr_number} · {rid} · {check.criterion_id}"
        choices[title] = rid, check.criterion_id
        decision = check.decision.value.replace("_", " ") if check.decision else "No decision"
        st.text(
            f"{title} · {decision}\n{match.priority.value} · {match.criterion_type.value} · "
            f"Requires {check.required_level.value}"
            + "".join(f"\n{reason}" for reason in check.follow_up)
            + "".join(f"\n{_report(report)}" for report in check.report_issues)
            + ("\n" + _issue_ci_text(ci, rid, check.criterion_id) if ci else "")
        )
    return choices


def _inspect_issue_rewrites(
    packet: ReviewHandoff, sources: dict[str, ReviewState], origin: tuple[str, str],
    reviewer: str, key: str,
) -> tuple[dict[str, tuple[str, str]], str]:
    anchor, cid = origin
    try:
        search, positions = issue_rewrites(packet, sources, anchor, cid, reviewer)
    except ValueError:
        st.caption("Select fewer reviews or inspect the original requirements individually.")
        return {}, key
    suggestions = ()
    raw = ""
    if st.toggle("Ask about shared issue rewrites", key=f"issue_ai_{key}"):
        if not reviewer:
            st.caption("Enter the worksheet reviewer before preparing a local request.")
        else:
            st.caption(
                "Includes the chosen wording and all confirmed requirements on the other "
                "selected PRs missing it. Inspect for sensitive text before copying to a local "
                "assistant with tools disabled. ScopeProof sends nothing."
            )
            st.code(search.prompt(), language=None, wrap_lines=True)
            raw = st.text_area(
                "Proposed issue rewrites", max_chars=MAX_REPLY_BYTES,
                key=f"issue_reply_{search.context}",
            )
            if raw:
                try:
                    suggestions = search.read(raw)
                except ValueError as error:
                    st.warning(str(error))
                    return {}, key
    leads = search.leads(suggestions)
    if not leads:
        st.caption("No leads found. Inspect the complete requirements separately.")
        return {}, key
    st.caption(
        "Look for changed limits, conditions or exceptions. A lead leaves the missing match "
        "open. Review the full requirements before choosing which checks to verify."
    )
    options = [search.describe(p, reason).replace("\n", " · ") for p, reason in leads.items()]
    pin = search.context + sha256(raw.encode()).hexdigest()
    chosen = st.multiselect(
        "Possible rewrites to inspect", range(len(options)), key=f"issue_leads_{pin}",
        format_func=options.__getitem__,
    )
    checks = {}
    if chosen:
        pointers = list(leads)
        text = next(c.text for c in sources[anchor].bundle.criteria if c.criterion_id == cid)
        for index in chosen:
            pointer = pointers[index]
            offset = pointer.requirement - 1
            label = search.ids[offset]
            rid, other = positions[offset]
            target = next(c.text for c in sources[rid].bundle.criteria if c.criterion_id == other)
            st.text(f"Possible rewrite · {label}")
            if label not in checks:
                st.code(target, language=None, wrap_lines=True)
                checks[label] = (rid, other)
            pair = RuleComparison.for_selection(text, target, selection=pin, reviewer=reviewer)
            st.text(pair.guide(pointer.sentences(), text, target))
        if st.toggle("Inspect evidence for these issue checks", key=f"issue_facts_{pin}"):
            for rid, check in (origin, *checks.values()):
                state = sources[rid]
                st.text(f"PR #{state.review.pr_number} · {rid}")
                try:
                    st.text(decision_brief(state.bundle, check).text())
                except ValueError:
                    st.warning("Reopen this saved review to inspect its incomplete analysis.")
    return checks, sha256(repr((pin, chosen)).encode()).hexdigest()


def _shared_issues(
    store: JsonReviewStore, packet: ReviewHandoff, sources: dict[str, ReviewState],
    expected: dict[str, str], *, blocked: bool,
) -> InboxTarget | None:
    if sum(bool(saved_issue_number(s.review)) for s in sources.values()) < 2 or not st.toggle(
        "Compare saved issue requirements across PRs", key="inspect_shared_issues",
        on_change=detach_ci_inspection,
    ):
        return None
    try:
        comparison = shared_issues(packet, sources)
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(comparison.scope)
    if not comparison.issues:
        st.info("Choose confirmed analyses from distinct PRs for the same dated issue.")
        return None
    if comparison.excluded:
        st.caption("Outside the shared issue groups · " + ", ".join(comparison.excluded))

    reports = {}
    reviewer = ""
    try:
        if not blocked and st.toggle(
            "Compare CI for shared issues", key="compare_issue_ci", on_change=detach_ci_inspection,
        ):
            reviewer = st.text_input(
                "Reviewer for shared issue CI and worksheets", value="Local reviewer",
                key="issue_ci_reviewer", on_change=detach_ci_inspection,
            ).strip()
            if not reviewer:
                st.info("Enter a reviewer to inspect reports.")
                return None
            included = {k: s for k, s in sources.items() if k not in comparison.excluded}
            for i, (rid, state) in enumerate(included.items(), 1):
                st.text(f"Review {i} · PR #{state.review.pr_number} · {rid}")
            files = _matched_ci(included, None, reviewer, input_key="issue_ci_inputs")
            if not files:
                st.info("Add CI files or switch off CI comparison to inspect saved records alone.")
                return None
            reports = files
            comparison = comparison.with_ci(sources, reports)
            st.caption(comparison.ci.guidance)
        raw = comparison.export()
    except ValueError as error:
        st.warning(str(error))
        return None
    pin = sha256(repr((raw, reviewer)).encode()).hexdigest()
    if comparison.ci and (request := _shared_ci_citations(
        comparison.ci, sources, reports, reviewer, f"issue_{pin}",
    )):
        return request

    def render() -> str:
        try:
            # Only retain the redacted summary. Expire it on selection or source changes.
            with locked_handoff_sources(store, tuple(expected), expected=expected):
                return raw + "\n"
        except (OSError, ValueError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = Event()
    st.session_state["shared_issue_lease"] = lease
    st.download_button(
        "Download shared issues", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-shared-issues.json", mime="application/json",
        key=f"issue_summary_{pin}", on_click="ignore",
        help="All groups and saved IDs. Omits wording, reviewer names and notes.",
    )
    issues = {f"{i.repository} #{i.issue_number}": i for i in comparison.issues}
    title = st.selectbox("Shared issue", list(issues), key=f"issue_choice_{pin}")
    key = f"{pin}_{title}"
    choices = _issue_checks(issues[title], sources, key, comparison.ci)
    selection = sha256(repr((key, choices)).encode()).hexdigest()
    target = st.selectbox(
        "Issue check to inspect", list(choices), key=f"issue_target_{selection}",
    )
    if st.button("Open issue check", key=f"open_issue_{selection}_{target}"):
        rid, cid = choices[target]
        inspection = CIInspection.from_queue(
            comparison.ci, rid, reviewer, cid, reports[rid],
        ) if rid in reports else None
        return InboxTarget(rid, cid, inspection=inspection)
    if blocked:
        return None
    origin = choices[target]
    matches = {rid for rid, _ in choices.values()}
    missing = any(
        b.review_id not in matches and b.pr_number != sources[origin[0]].review.pr_number
        for b in issues[title].builds
    )
    explore = missing and st.toggle(
        "Look for rewritten checks", key=f"issue_rewrites_{selection}_{target}",
        help="Use the selected issue check to search other PRs missing this exact wording.",
    )
    available = {rid: verification_plans(sources[rid].bundle) for rid in matches}
    eligible = [label for label, (rid, cid) in choices.items() if cid in available[rid]]
    if not eligible and not explore:
        st.caption("No open checks for this wording in the selected reviews.")
        return None
    if not reviewer:
        reviewer = st.text_input(
            "Shared issue worksheet reviewer", key=f"issue_actor_{pin}",
        ).strip()
    alternatives = {}
    if explore:
        alternatives, selection = _inspect_issue_rewrites(
            packet, sources, origin, reviewer, f"{selection}_{target}",
        )
        for label, (rid, cid) in alternatives.items():
            if comparison.ci:
                st.text(f"{label}\n" + _issue_ci_text(comparison.ci, rid, cid))
            if rid not in available:
                available[rid] = verification_plans(sources[rid].bundle)
            if cid in available[rid]:
                eligible.append(label)
        choices.update(alternatives)
        if not eligible:
            st.caption("None of these checks are open for verification.")
            return None
    if reviewer:
        picked = st.multiselect(
            "Open checks to verify separately" if alternatives else "Open checks for this wording",
            eligible, key=f"issue_checks_{selection}",
            help="Choose the checks to verify independently. Each build gets its own blank sheet.",
        )
        if picked:
            try:
                selected = [choices[t] for t in picked]
                plan = sheet_plan(
                    sources, reviewer, selected,
                    manifests={rid: reports[rid] for rid, _ in selected if rid in reports},
                )
            except ValueError as error:
                st.warning(str(error))
                return None
            _offer_sheets(
                store, sources, expected, reviewer, plan, batch=f"shared_issue_{selection}",
            )
    return None


def _reuse(
    store: JsonReviewStore, packet: ReviewHandoff, sources: dict[str, ReviewState],
    expected: dict[str, str],
) -> InboxTarget | None:
    if len(sources) < 2 or not st.toggle(
        "Check evidence shared across builds", key="inspect_reuse",
    ):
        return None
    try:
        comparison = shared_evidence(packet, sources)
        pin = sha256(comparison.export().encode()).hexdigest()
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(comparison.scope)
    if comparison.excluded:
        st.caption("Missing confirmed analysis or full commit · " + ", ".join(comparison.excluded))
    builds = {b.review_id: b for b in comparison.builds}
    if not comparison.matches:
        st.info("No shared evidence found within this scope. Verify provenance independently.")
        return None
    choices = []
    for i, group in enumerate(comparison.matches, 1):
        kind = "Same reference text" if group.kind == "reference" else "Same JUnit file digest"
        count = len({builds[u.review_id].identity for u in group.uses})
        choices.append(f"{i} · {kind} · {count} builds")
    index = st.selectbox(
        "Shared evidence", range(len(choices)), key=f"reuse_{pin}", format_func=choices.__getitem__,
    )
    match = comparison.matches[index]
    if match.result_text_differs:
        st.warning("Result text differs. Compare each observation and its original artifact.")
    options = []
    details = []
    for use in match.uses:
        build = builds[use.review_id]
        label = f"{use.review_id} · {use.criterion_id or 'Unassigned'}"
        if report := use.report:
            label += f" · Report {report.import_position}"
        options.append(label)
        status = "Final acceptance recorded" if build.recorded_final_acceptance else (
            "No final acceptance"
        )
        if use.decision:
            status += " · " + use.decision.value.replace("_", " ")
        if report:
            status += (
                f"\n{report.passed} passed · {report.failures} failed · "
                f"{report.errors} errors · {report.skipped} skipped"
            )
            if report.counts_differ:
                status += " · Check report totals"
            if report.check_assertions:
                status += " · Check assertions"
        details.append(
            f"{label} · {build.repository} #{build.pr_number} · Revision {build.revision}\n"
            f"{build.input_origin.value} · {build.head_sha}\n{status}"
        )
    st.text("\n\n".join(details))
    selected = st.selectbox(
        "Saved evidence to inspect", range(len(options)), key=f"reuse_target_{pin}_{index}",
        format_func=options.__getitem__,
    )
    if st.button("Inspect saved evidence", key=f"reuse_open_{pin}_{index}_{selected}"):
        use = match.uses[selected]
        return InboxTarget(use.review_id, use.criterion_id)

    def render() -> str:
        try:
            with locked_handoff_sources(store, tuple(expected), expected=expected) as (p, saved):
                return shared_evidence(p, saved).export() + "\n"
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = Event()
    st.session_state["reuse_lease"] = lease
    st.caption("Includes all matches and saved build IDs. Omits artifact links, names and notes.")
    st.download_button(
        "Download shared evidence comparison", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-shared-evidence.json", mime="application/json",
        key=f"reuse_download_{pin}", on_click="ignore",
    )
    return None


def _show_evidence_side(side: EvidenceSide, show_excerpts: bool) -> None:
    brief = side.local
    if brief is None:
        st.warning("Reopen the saved analysis to inspect these citations.")
        return
    st.text(f"{side.review_id} · {side.check.criterion_id} · Revision {side.revision}")
    st.code(brief.requirement, language=None, wrap_lines=True)
    decision = brief.decision.value.replace("_", " ") if brief.decision else "Undecided"
    st.text(
        f"{brief.head}\n{decision} · {side.decision_at.isoformat() if side.decision_at else '—'}"
        f"\nFinding · {brief.status.value} · {brief.found.value} · Requires {brief.required.value}"
    )
    st.caption("Final acceptance recorded" if brief.accepted else "No final acceptance recorded")
    for message in (*brief.missing, *brief.contradictions, *brief.follow_up):
        st.text(message)
    if not brief.leads:
        st.caption("No eligible finding citation for this saved check.")
    for item, lead in zip(side.citations, (*brief.leads, *brief.selected), strict=True):
        role = "Reviewer-selected context" if item.reviewer_selected else "Finding citation"
        match = f" · Other side #{item.other_position}" if item.other_position else ""
        st.text(
            f"{role} #{item.position} · {item.comparison}{match}\n{lead.label()}"
        )
        if show_excerpts and item.excerpt:
            st.code(item.excerpt, language=None, wrap_lines=True)
        for caution in lead.cautions:
            st.text(caution)
    for detail in (*brief.junit, *brief.observations):
        st.text(detail)
    if brief.unassigned:
        st.caption("Unassigned JUnit issues in this review. Check mappings separately.")
    if not brief.junit and not brief.observations:
        st.caption("No linked saved JUnit result or human observation shown.")


def _compare_rules(pair: EvidencePair, digest: str) -> tuple[SentencePair, str, str] | None:
    if not st.toggle("Compare individual rules", key=f"compare_rules_{digest}"):
        return
    assistant = st.toggle("Suggest sentence pairs locally", key=f"suggest_rules_{digest}")
    reviewer = ""
    if assistant:
        reviewer = st.text_input("Reviewer comparing rules", key=f"rules_actor_{digest}").strip()
        if not reviewer:
            st.info("Enter a reviewer for suggestions or switch them off for manual selection.")
            return
    anchor, other = pair.anchor.local.requirement, pair.other.local.requirement
    try:
        rules = RuleComparison.for_selection(anchor, other, selection=digest, reviewer=reviewer)
    except ValueError:
        st.warning("Read the full wording above. This selection exceeds the rule preview limits.")
        return
    raw = ""
    suggestions = ()
    if assistant:
        st.caption(
            "Inspect both texts before copying to a local assistant with tools disabled. "
            "Only the selected wording and an opaque reference are included. Nothing is sent."
        )
        st.code(rules.prompt(), language=None, wrap_lines=True)
        raw = st.text_area(
            "Local sentence suggestions", key=f"rules_reply_{rules.context}",
            max_chars=MAX_REPLY_BYTES,
        )
        if raw:
            try:
                suggestions = rules.read(raw)
            except ValueError as error:
                st.warning(str(error))
            else:
                if not suggestions:
                    st.caption("No suggestions. Choose sentences manually below.")
    token = rules.context + sha256(raw.encode()).hexdigest()
    first_key, second_key = f"rule_first_{token}", f"rule_second_{token}"
    for suggestion in suggestions:
        st.text(rules.label(suggestion))
        if st.button(
            f"Compare sentences {suggestion.anchor} and {suggestion.other}",
            key=f"choose_rule_{token}_{suggestion.anchor}_{suggestion.other}",
        ):
            st.session_state[first_key] = suggestion.anchor
            st.session_state[second_key] = suggestion.other
    first = st.selectbox(
        "Anchor sentence", range(1, len(rules.anchor) + 1), key=first_key, index=None,
        format_func=lambda n: f"{n} · {rules.anchor[n - 1]}",
    )
    second = st.selectbox(
        "Other sentence", range(1, len(rules.other) + 1), key=second_key, index=None,
        format_func=lambda n: f"{n} · {rules.other[n - 1]}",
    )
    if first and second:
        item = SentencePair(anchor=first, other=second)
        st.code(rules.guide(item, anchor, other), language=None, wrap_lines=True)
        return item, reviewer, f"{token}_{first}_{second}"
    return None


def _plan_rule(
    store: JsonReviewStore, sources: dict[str, ReviewState], expected: dict[str, str],
    pair: EvidencePair, sentences: SentencePair, reviewer: str, token: str,
) -> None:
    if any(not source_authority_guard().allows(s) for s in sources.values()):
        st.caption("Resolve source conflicts before preparing a rule worksheet.")
        return
    choices = {
        role: f"{role.title()} · {row.review_id} · {row.head[:12]} · {row.check.criterion_id}"
        for role, row in (("anchor", pair.anchor), ("other", pair.other))
        if row.check.criterion_id in verification_plans(sources[row.review_id].bundle)
    }
    if not choices:
        st.caption("Neither check is open for a fresh worksheet.")
        return
    side = st.selectbox(
        "Build for this rule", list(choices), index=None, key=f"rule_side_{token}",
        format_func=choices.__getitem__,
        help="Choose one open check. Only the chosen requirement and its own cases travel.",
    )
    if not side:
        return
    if not reviewer:
        reviewer = st.text_input("Rule worksheet reviewer", key=f"rule_actor_{token}").strip()
    if not reviewer:
        return
    try:
        plan = rule_sheet_plan(sources, reviewer, pair, sentences, side)
    except ValueError as error:
        st.warning(str(error))
        return
    st.text(f"Blank worksheet · {choices[side]} · Reviewer {reviewer}")
    if not plan.sheets[0].scenarios:
        st.caption("No cases suggested for this sentence. Use the worksheet for the full check.")
    st.caption(
        "Inspect the entire requirement. Checking one rule may leave others unverified. "
        "No prior observation or decision carries over."
    )
    _offer_sheets(store, sources, expected, reviewer, plan, batch=token)


def _find_rules(
    anchor: str, wording: dict[str, str], pin: str, other: str,
) -> tuple[str, SentencePair, str, str] | None:
    token = f"{pin}_{other}"
    assistant = st.toggle("Ask a local assistant about rewrites", key=f"rewrite_{token}")
    reviewer = ""
    if assistant:
        reviewer = st.text_input("Reviewer looking for rewrites", key=f"rewrite_by_{token}").strip()
    try:
        search = RuleSearch.for_build(
            anchor, wording, selection=pin, other=other, reviewer=reviewer,
        )
    except ValueError:
        st.caption("This selection exceeds the search limits. Choose a requirement manually.")
        return None
    raw = ""
    suggestions = ()
    if assistant and reviewer:
        st.caption(
            "Inspect the wording before copying. This includes the anchor and every confirmed "
            "requirement on the other build. Use a local assistant with tools disabled. "
            "ScopeProof sends nothing."
        )
        st.code(search.prompt(), language=None, wrap_lines=True)
        raw = st.text_area(
            "Local rewrite suggestions", key=f"rewrite_reply_{search.context}",
            max_chars=MAX_REPLY_BYTES,
        )
        if raw:
            try:
                suggestions = search.read(raw)
            except ValueError as error:
                st.warning(str(error))
    elif assistant:
        st.caption("Enter a reviewer to prepare the optional local request.")
    leads = search.leads(suggestions)
    if not leads:
        st.caption("No leads found. Compare the full requirements manually.")
        return None
    st.caption(
        "Up to 20 leads from identical sentences, shared words or optional suggestions. "
        "One rule may appear in several places. Check the full wording and evidence yourself."
    )
    options = [search.describe(p, reason).replace("\n", " · ") for p, reason in leads.items()]
    selection = search.context + sha256(raw.encode()).hexdigest()
    index = st.selectbox(
        "Inspect a possible rule match", range(len(options)), index=None,
        key=f"inspect_rewrite_{selection}", format_func=options.__getitem__,
    )
    if index is None:
        return None
    pointer = list(leads)[index]
    return (
        search.ids[pointer.requirement - 1], pointer.sentences(), reviewer, f"{selection}_{index}",
    )


def _compare_checks(
    store: JsonReviewStore, packet: ReviewHandoff, sources: dict[str, ReviewState],
    labels: dict[str, str], expected: dict[str, str], anchor: str, cid: str,
    builds: list[str], pin: str,
) -> InboxTarget | None:
    other = st.selectbox(
        "Other build to inspect", builds, index=None, key=f"other_build_{pin}",
        format_func=labels.__getitem__,
        help="Compare any two checks explicitly, including rewrites with different IDs.",
    )
    if not other:
        return None
    wording = {c.criterion_id: c.text for c in sources[other].bundle.criteria}
    lead = None
    if st.toggle("Find related rules across this build", key=f"find_rules_{pin}_{other}"):
        text = next(c.text for c in sources[anchor].bundle.criteria if c.criterion_id == cid)
        lead = _find_rules(text, wording, pin, other)
    other_id = lead[0] if lead else st.selectbox(
        "Compare evidence with this requirement", list(wording), index=None,
        key=f"other_check_{pin}_{other}", format_func=lambda c: f"{c} · {wording[c][:88]}",
    )
    if not other_id:
        return None
    choice = (anchor, cid, other, other_id)
    try:
        pair = compare_selected_checks(packet, sources, *choice)
        digest = sha256(pair.export().encode()).hexdigest()
    except ValueError:
        st.warning("Choose two requirements from complete saved analyses of the same PR.")
        return None
    st.caption(pair.guidance)
    st.text("Different fields · " + (", ".join(pair.changed_fields) or "None"))
    show_excerpts = st.toggle(
        "Show saved source excerpts", key=f"pair_excerpts_{digest}",
        help="Read the saved static citations locally. This does not fetch files or run code.",
    )
    for column, side in zip(st.columns(2), (pair.anchor, pair.other), strict=True):
        with column:
            _show_evidence_side(side, show_excerpts)
            if st.button(
                f"Open {side.check.criterion_id} in {side.review_id}",
                key=f"pair_open_{digest}_{side.review_id}",
            ):
                return InboxTarget(side.review_id, side.check.criterion_id)

    render_test_links(
        sources[anchor].bundle, sources[other].bundle, context=digest,
        lease_key="inbox_test_links_lease", pair=(cid, other_id),
        locked=lambda: locked_handoff_sources(store, tuple(expected), expected=expected),
    )
    if lead:
        _, sentences, reviewer, context = lead
        first, second = pair.anchor.local.requirement, pair.other.local.requirement
        comparison = RuleComparison.for_selection(
            first, second, selection=digest, reviewer=reviewer,
        )
        st.code(comparison.guide(sentences, first, second), language=None, wrap_lines=True)
        _plan_rule(store, sources, expected, pair, sentences, reviewer, context)
    elif selection := _compare_rules(pair, digest):
        _plan_rule(store, sources, expected, pair, *selection)

    def render() -> str:
        try:
            with locked_handoff_sources(store, tuple(expected), expected=expected) as (p, states):
                return compare_selected_checks(p, states, *choice).export() + "\n"
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = Event()
    st.session_state["selected_evidence_lease"] = lease
    st.caption("Summary omits wording, source paths, excerpts, names and notes.")
    st.download_button(
        "Download selected evidence comparison", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-selected-evidence.json", mime="application/json",
        key=f"pair_export_{digest}", on_click="ignore",
    )
    return None


def _trace(
    store: JsonReviewStore, packet: ReviewHandoff, sources: dict[str, ReviewState],
    labels: dict[str, str], expected: dict[str, str],
) -> InboxTarget | None:
    anchors = {r.review_id: r for r in trace_anchors(packet)}
    if not anchors or not st.toggle("Follow one requirement across builds", key="trace_selected"):
        return None
    anchor = st.selectbox(
        "Compare with this saved build", list(anchors), key="trace_anchor",
        index=None, format_func=labels.__getitem__,
    )
    if anchor not in anchors:
        return None
    options = {c.criterion_id: c.text for c in sources[anchor].bundle.criteria}
    cid = st.selectbox(
        "Requirement to follow", list(options), index=None,
        key=f"trace_id_{expected[anchor]}", format_func=lambda c: f"{c} · {options[c][:88]}",
    )
    if cid not in options:
        return None
    try:
        trace = trace_requirement(packet, sources, anchor, cid)
        pin = sha256(trace.export().encode()).hexdigest()
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(trace.guidance)
    if request := _compare_checks(
        store, packet, sources, labels, expected, anchor, cid,
        [row.review_id for row in trace.builds if row.review_id != anchor], pin,
    ):
        return request
    if trace.excluded:
        st.caption("Outside this PR, origin or confirmed analysis · " + ", ".join(trace.excluded))
    for row in trace.builds:
        key = row.review_id
        kind = row.comparison.replace("_", " ").capitalize()
        acceptance = "Recorded final acceptance" if row.recorded_final_acceptance else (
            "No final acceptance"
        )
        st.text(f"{key} · {kind} · Revision {row.revision} · {acceptance}\n{row.head_sha}")
        if row.same_id is None:
            st.text(f"{cid} · ID absent")
        elif row.changed_fields:
            st.text("Changed fields · " + ", ".join(row.changed_fields))
        if row.changes:
            st.text("Changes toward anchor · " + " · ".join(row.changes))
        elif row.comparison == "unavailable":
            st.warning("Comparison unavailable. Inspect the saved builds independently.")
        criteria = {c.criterion_id: c for c in sources[key].bundle.criteria}
        for item in (row.same_id, *row.other_wording_matches):
            if not item:
                continue
            selected = item.criterion_id
            label = "Same ID" if selected == cid else "Other ID with identical wording"
            decision = item.decision.value.replace("_", " ") if item.decision else "Undecided"
            if selected == cid and row.decision_at:
                decision += f" · {row.decision_at.isoformat()}"
            st.text(
                f"{label} · {selected} · Requires {item.required_level.value} · {decision}\n"
                f"{criteria[selected].text}"
            )
            if item.follow_up:
                st.caption(" · ".join(item.follow_up))
            for report in item.report_issues:
                st.text(f"{_report(report)} · {report.artifact_sha256}")
            if st.button(
                f"Inspect {selected} in {key}", key=f"trace_open_{pin}_{key}_{selected}",
            ):
                return InboxTarget(key, selected)

    def render() -> str:
        try:
            with locked_handoff_sources(store, tuple(expected), expected=expected) as (p, states):
                return trace_requirement(p, states, anchor, cid).export() + "\n"
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = Event()
    st.session_state["requirement_trace_lease"] = lease
    st.caption("Private saved comparison. Excludes wording, reviewer identities and notes.")
    st.download_button(
        "Download requirement comparison", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-requirement-comparison.json", mime="application/json",
        key=f"trace_download_{pin}", on_click="ignore",
    )
    return None


def _recheck_links(
    pair: DecisionPair, sources: dict[str, ReviewState], token: str, reviewer: str,
) -> list[tuple[str, str, str]]:
    if pair.scope != "requirements_only" or not pair.affected:
        return []
    before = {c.criterion_id: c for c in sources[pair.baseline].bundle.criteria}
    target = sources[pair.target].bundle
    plans = verification_plans(target)
    current = {c.criterion_id: c for c in target.criteria if c.criterion_id in plans}
    decisions = {r.criterion_id: r.previous_decision for r in pair.affected}
    options = [
        cid for cid in decisions if any(c.text != before[cid].text for c in current.values())
    ]
    if not options:
        return []
    chosen = st.multiselect(
        f"Earlier decisions to trace in {pair.target}", options,
        key=f"rewrite_origins_{token}", max_selections=MAX_CHECKS,
        format_func=lambda cid: f"{cid} · {before[cid].text[:100]}",
        help="For a split or rewrite, choose each earlier decision and the open checks to revisit.",
    )
    links = []
    for origin in chosen:
        old = before[origin]
        st.text(
            f"Baseline {origin} · {decisions[origin].value.replace('_', ' ')} · "
            f"{old.required_evidence_level.value} · {old.text}"
        )
        wording = {cid: c.text for cid, c in current.items() if c.text != old.text}
        hints = {}
        try:
            search = RuleSearch.for_build(
                old.text, wording, selection=f"{token}_{origin}", other=pair.target,
                reviewer=reviewer,
            )
        except ValueError:
            st.caption("Compare these definitions manually. The wording exceeds search limits.")
        else:
            for pointer, reason in search.leads().items():
                hints.setdefault(search.ids[pointer.requirement - 1], reason)
        labels = {
            cid: f"{cid} · {hints.get(cid, 'Other open check')} · {text[:100]}"
            for cid, text in wording.items()
        }
        selected = st.multiselect(
            f"Rewritten checks in {pair.target} for {origin}",
            list(dict.fromkeys([*hints, *labels])),
            format_func=labels.__getitem__, key=f"rewrite_checks_{token}_{origin}",
            max_selections=MAX_CHECKS,
            help="Shared words are leads only. Select every target that needs independent review.",
        )
        for cid in selected:
            c = current[cid]
            st.text(f"Target {cid} · {c.required_evidence_level.value} · {c.text}")
            links.append((pair.target, origin, cid))
    if links:
        st.caption(
            "Each linked check will appear once. Earlier results and decisions stay with the "
            "baseline. Choose any additional checks separately."
        )
    return links


def _reassessment_pack(
    store: JsonReviewStore, sources: dict[str, ReviewState], queue: DecisionQueue, pin: str,
) -> None:
    options = []
    labels = []
    for pair in queue.comparisons:
        checks = [row for row in pair.affected if row.criterion_id in pair.open_checks]
        if pair.target_accepted or pair.scope == "unavailable":
            continue
        if not (
            checks or any(lead.open_ids for lead in pair.wording_leads)
            or (
                pair.scope == "requirements_only" and pair.affected
                and verification_plans(sources[pair.target].bundle)
            )
        ):
            continue
        target = sources[pair.target].review
        options.append((pair, checks))
        labels.append(
            f"{target.repository} #{target.pr_number} · {pair.baseline} → {pair.target}"
        )
    if not options or not st.toggle("Prepare reassessment worksheets", key="reassessment_pack"):
        return
    st.caption(
        "Choose one baseline per target. Only affected earlier decisions with an open check "
        "on the target are proposed. Other open work stays separate."
    )
    selected = st.multiselect(
        "Comparisons to assign", range(len(options)), key=f"recheck_pairs_{pin}",
        format_func=labels.__getitem__,
    )
    if not selected:
        return
    if len({options[i][0].target for i in selected}) != len(selected):
        st.warning("Choose one comparison per target.")
        return
    reviewer = st.text_input("Reassessment reviewer", key="reassessment_reviewer").strip()
    choices = []
    pairs = []
    links = []
    for i in selected:
        pair, rows = options[i]
        st.text(labels[i])
        st.caption(pair.guidance)
        for key in (pair.baseline, pair.target):
            state = sources[key]
            st.text(f"{key} · {state.review.head_sha} · Revision {state.criteria_revision.number}")
        for row in rows:
            st.text(" · ".join((row.criterion_id, *row.reasons)))
        proposed = [row.criterion_id for row in rows]
        ids = list(proposed)
        if pair.wording_leads:
            st.caption(
                "Check the definitions before selecting a different ID. Matching words alone "
                "do not transfer evidence or decisions."
            )
            for lead in pair.wording_leads:
                st.text(lead.summary())
                ids.extend(lead.open_ids)
            ids = list(dict.fromkeys(ids))
            with st.expander("Compare confirmed wording and required evidence"):
                for label, rid, selected_ids in (
                    ("Baseline", pair.baseline, {m.baseline_id for m in pair.wording_leads}),
                    ("Target", pair.target, set(ids)),
                ):
                    for criterion in sources[rid].bundle.criteria:
                        if criterion.criterion_id in selected_ids:
                            st.text(
                                f"{label} · {criterion.criterion_id} · "
                                f"{criterion.required_evidence_level.value} · {criterion.text}"
                            )
        context = sha256(f"{pin}_{i}_{reviewer}".encode()).hexdigest()
        selected_links = _recheck_links(pair, sources, context, reviewer)
        links.extend(selected_links)
        linked = list(dict.fromkeys(cid for _, _, cid in selected_links))
        ids = [cid for cid in ids if cid not in linked]
        chosen = []
        if ids:
            chosen = st.multiselect(
                f"Recheck in {pair.target}", ids,
                default=proposed if not linked and len(proposed) <= MAX_CHECKS else [],
                max_selections=MAX_CHECKS, key=f"recheck_rows_{pin}_{i}_{bool(linked)}",
                help="Clear all selections, including rewrite links, to omit this comparison.",
            )
        chosen = [*chosen, *linked]
        if chosen:
            pairs.append((pair.baseline, pair.target))
            choices.extend((pair.target, cid) for cid in chosen)
    if not choices or not reviewer:
        return
    try:
        reports = _matched_ci(sources, choices, reviewer, input_key="recheck_ci_inputs")
        if reports is None:
            return
        plan = sheet_plan(
            sources, reviewer, choices, manifests=reports, reassessments=pairs,
            recheck_links=links,
        )
    except ValueError as error:
        st.warning(str(error))
        return
    st.caption("The plan includes baseline IDs, decision types and reasons for reassessment.")
    expected = {r.review_id: r.state_fingerprint for r in queue.records}
    _offer_sheets(store, sources, expected, reviewer, plan, batch=pin)


def _reassess(
    store: JsonReviewStore, packet: ReviewHandoff, sources: dict[str, ReviewState],
    routes: set[tuple[str, str]] | None,
) -> InboxTarget | None:
    if len(packet.records) < 2 or not st.toggle(
        "Find decisions to reassess", key="handoff_reassess",
    ):
        return None
    try:
        queue = decision_queue(packet, sources)
        pin = sha256(queue.export().encode()).hexdigest()
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(queue.guidance)
    records = {r.review_id: r for r in queue.records}
    for key, reason in queue.unpaired.items():
        st.text(f"{key} · {reason}")
    choices = {}
    summary = []
    for index, pair in enumerate(queue.comparisons):
        if routes is not None and (pair.baseline, pair.target) not in routes:
            continue
        target = records[pair.target]
        title = f"{target.repository} #{target.pr_number} · {pair.baseline} → {pair.target}"
        if pair.scope == "unavailable":
            summary.append(f"{title} · {pair.guidance}")
        elif not pair.affected:
            summary.append(f"{title} · No recorded decision flagged · {pair.guidance}")
        else:
            choices[index] = title
            action = "Inspect" if not pair.open_checks else "Checks open"
            summary.append(f"{title} · {len(pair.affected)} decisions to revisit · {action}")
    if summary:
        st.code("\n".join(summary), language=None, wrap_lines=True)
    if not choices:
        return None
    if routes is None:
        _reassessment_pack(store, sources, queue, pin)
    selected = st.selectbox(
        "Decision baseline → review target", list(choices), key=f"queue_pair_{pin}",
        format_func=choices.__getitem__,
    )
    if selected not in choices:
        return None
    pair = queue.comparisons[selected]
    baseline, target = records[pair.baseline], records[pair.target]
    for side, record in (("Baseline", baseline), ("Target", target)):
        status = (
            "Final acceptance recorded" if record.recorded_final_acceptance
            else "No final acceptance"
        )
        st.text(
            f"{side} · {record.head_sha} · Revision {record.criteria_revision_number} · {status}"
            f" · Saved CI metadata {record.saved_check_state.value}"
        )
    st.caption(pair.guidance)
    for row in pair.affected:
        label = row.previous_decision.value.replace("_", " ").capitalize()
        st.text(" · ".join((row.criterion_id, label, row.disposition, *row.reasons)))
        for report in pair.target_reports.get(row.criterion_id, ()):
            st.text(f"Target · {_report(report)} · {report.artifact_sha256}")
    if pair.wording_leads:
        st.caption("Matching wording is a lead only. Check each target definition separately.")
        for lead in pair.wording_leads:
            st.text(lead.summary())
    if 0 < len(pair.open_checks) <= MAX_CHECKS:
        st.caption("Fresh checks on the target · " + ", ".join(pair.open_checks))
        if st.button("Start fresh checks on target", key=f"queue_start_{pin}_{selected}"):
            selection = SavedComparisonSelection(
                current_review_id=pair.target, baseline_review_id=pair.baseline,
                current_fingerprint=target.state_fingerprint,
                baseline_fingerprint=baseline.state_fingerprint,
            )
            return InboxTarget(
                pair.target, pair.open_checks[0],
                RecheckLaunch(selection, pair.scope == "requirements_only"),
            )
    elif pair.open_checks:
        st.caption("Open the target and choose a smaller group for verification.")
    cid = st.selectbox(
        "Affected decision to inspect", [row.criterion_id for row in pair.affected],
        key=f"queue_inspect_{pin}_{selected}",
    )
    if st.button("Inspect baseline decision", key=f"queue_before_{pin}_{selected}_{cid}"):
        return InboxTarget(pair.baseline, cid)
    for lead in pair.wording_leads:
        if lead.baseline_id != cid:
            continue
        match = st.selectbox(
            "Target with the same wording", list(lead.target_ids),
            index=None if len(lead.target_ids) > 1 else 0, key=f"moved_{pin}_{selected}_{cid}",
        )
        if match and st.button("Inspect matching wording", key=f"match_{pin}_{selected}_{match}"):
            return InboxTarget(pair.target, match)
    if any(item.criterion_id == cid for item in target.criteria) and st.button(
        "Inspect target requirement", key=f"queue_after_{pin}_{selected}_{cid}",
    ):
        return InboxTarget(pair.target, cid)
    return None


def _plan_from_heads(
    records: tuple[HandoffRecord, ...], sources: dict[str, ReviewState], labels: dict[str, str],
    routes: set[tuple[str, str]] | None, report: HandoffDifferences | None = None,
) -> InboxTarget | None:
    candidates = {
        r.review_id: r for r in records if r.has_active_analysis and r.criteria_confirmed
    }
    pairs = {
        key: [
            other_id for other_id in candidates
            if other_id != key and (routes is None or (other_id, key) in routes)
            and distinct_recheck_target(
                sources[key].bundle, sources[other_id].bundle,
            )
        ]
        for key, target in candidates.items() if not target.recorded_final_acceptance
    }
    if report is not None:
        matched = {
            row.review_id for row in report.retained if row.status == "matches_saved_record"
        }
        options = {
            (old, target): f"{labels[old]} → {labels[target]}"
            for target, choices in pairs.items() for old in choices
            if old in matched and target in report.possible_builds.get(old, ())
        }
        if not options:
            return None
        pin = report.previous_sha256 + report.current_sha256
        selected = st.selectbox(
            "Earlier review and new build", list(options), index=None,
            key=f"handoff_compare_pair_{pin}", format_func=options.__getitem__,
        )
        if selected not in options:
            return None
        return _plan_selected_builds(sources, candidates, *selected, pin=pin)
    targets = [key for key, choices in pairs.items() if choices]
    if not targets:
        return None
    st.markdown("**Verify changes between builds**")
    st.caption(
        "Choose the saved review to verify. Requirements may change on the same commit. "
        "Selection order does not establish chronology."
    )
    target_id = st.selectbox(
        "Build to verify", targets, index=None, key="handoff_target",
        format_func=labels.__getitem__,
    )
    if target_id not in targets:
        return None
    choices = pairs[target_id]
    baseline_id = st.selectbox(
        "Compare against", choices, index=0 if len(choices) == 1 else None,
        key=f"handoff_base_{target_id}", format_func=labels.__getitem__,
    )
    if baseline_id not in choices:
        return None
    return _plan_selected_builds(sources, candidates, baseline_id, target_id)


def _plan_selected_builds(
    sources: dict[str, ReviewState], candidates: dict[str, HandoffRecord],
    baseline_id: str, target_id: str, *, pin: str = "",
) -> InboxTarget | None:
    current = sources[target_id].bundle
    baseline = sources[baseline_id].bundle
    if current is None or baseline is None:
        return None
    try:
        brief = compare_for_rechecks(baseline, current)
    except ValueError:
        st.warning("These saved analyses cannot be compared. Inspect each review separately.")
        return None
    st.text(f"Baseline · {brief.previous_head}\nTarget · {brief.current_head}")
    if baseline.review.base_sha != current.review.base_sha:
        st.text(f"PR base · {baseline.review.base_sha} → {current.review.base_sha}")
    if brief.current_head == brief.previous_head:
        st.caption(
            f"Same commit · Baseline {baseline_id} revision {brief.previous_revision} · "
            f"Target {target_id} revision {brief.current_revision}"
        )
    st.caption(brief.guidance)
    for lead in brief.wording_leads:
        st.text(lead.summary())
    before = {c.criterion_id: c for c in baseline.criteria}
    after = {c.criterion_id: c for c in current.criteria}
    for row in brief.changes:
        cid = row.criterion_id
        st.text(f"{cid} · {row.disposition} · " + " · ".join(row.reasons))
        if brief.scope == "requirements_only":
            if row.previous_decision:
                label = row.previous_decision.value.replace("_", " ").capitalize()
                st.text(f"Earlier definition only · {label}")
            for title, source in (("Earlier", before), ("Current", after)):
                if item := source.get(cid):
                    st.text(f"{title} · {item.required_evidence_level.value} · {item.text}")
    if brief.other_open_checks:
        st.caption("Other open checks · " + ", ".join(brief.other_open_checks))
    if not brief.open_checks:
        st.caption("No affected open checks. Inspect the saved decisions separately.")
        return None
    st.text("Affected open checks · " + ", ".join(brief.open_checks))
    if len(brief.open_checks) > MAX_CHECKS:
        st.info("Open the target review and choose a smaller group of checks.")
        return None
    selection = SavedComparisonSelection(
        current_review_id=target_id, baseline_review_id=baseline_id,
        current_fingerprint=candidates[target_id].state_fingerprint,
        baseline_fingerprint=candidates[baseline_id].state_fingerprint,
    )
    if st.button(
        "Open affected checks",
        key=f"plan_{selection.current_fingerprint}_{selection.baseline_fingerprint}" + pin,
        help="Reopen the target, compare the saved builds and select the affected open checks.",
    ):
        return InboxTarget(
            target_id, brief.open_checks[0],
            RecheckLaunch(selection, brief.scope == "requirements_only"),
        )
    return None


def _review_overlap(
    store: JsonReviewStore, state: ReviewState, expected: dict[str, str], reviewer: str,
    payloads: tuple[bytes, ...], manifests: tuple[bytes, ...],
) -> None:
    try:
        preview = compare_returns(state, reviewer, payloads, manifests=manifests)
    except ValueError as error:
        st.warning(str(error))
        return
    st.caption(preview.guidance)
    choices = {row.criterion_id: row for row in preview.overlaps}
    cid = st.selectbox("Repeated check", list(choices), key=f"repeated_{preview.preview_sha256}")
    row = choices[cid]
    fields = ", ".join(row.differing_fields) or "None"
    st.text(f"Files {', '.join(map(str, row.files))} · Differing fields · {fields}")
    key = f"{preview.preview_sha256}_{cid}"
    if st.checkbox(f"Show observations for {cid}", key=f"show_returns_{key}"):
        check = row.blank.checks[0]
        st.text(f"{cid} · {check.requirement}\n{check.question}")
        if check.extra:
            st.text(check.extra.text())
        for guide in check.scenarios:
            st.text(guide.text())
        for i, (file, draft) in enumerate(zip(row.files, row.observations, strict=True)):
            if i % 2 == 0:
                columns = st.columns(2)
            with columns[i % 2]:
                st.text(f"File {file}")
                for name, value in draft.model_dump().items():
                    diff = " · Differs" if name in row.differing_fields else ""
                    st.caption(name.replace("_", " ").capitalize() + diff)
                    st.text(value or "—")

    lease = Event()
    st.session_state["overlap_repeat_lease"] = lease
    # Keep private observations out of the deferred download, even in its closure.
    raw = preview.repeat(cid, preview.preview_sha256)

    def render() -> str:
        try:
            with locked_review_handoff(store, tuple(expected), expected=expected):
                return raw
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    st.download_button(
        "Download blank recheck", data=_leased_download(render, lease, _EXPIRED),
        file_name=f"repeat-{cid}.json", mime="application/json",
        key=f"overlap_repeat_{key}", on_click="ignore",
    )


def _check_assignments(
    store: JsonReviewStore, sources: dict[str, ReviewState], expected: dict[str, str],
    reviewer: str, payloads: tuple[bytes, ...],
) -> bool:
    """Keep disputed results separate from opening an exact return."""
    receipt = st.file_uploader(
        "Compare with worksheet plan", type=["json"], key="worksheet_plan", max_upload_size=1,
        help="Optional. Choose the original plan and select the same local reviews in any order.",
    )
    if receipt is None:
        return True
    if receipt.size > MAX_PLAN_BYTES:
        st.warning("Choose a worksheet plan up to 1 MiB.")
        return False
    raw = receipt.getvalue()
    try:
        diff = compare_sheet_plan(sources, reviewer, raw, payloads)
    except ValueError as error:
        st.warning(str(error))
        return False
    missing = sum(c.status == "Missing" for c in diff.checks)
    st.caption(f"{missing} missing · {diff.guidance}")
    st.dataframe([{
        "Review": c.review_id, "Check": c.criterion_id, "Worksheet status": c.status,
        "Files": ", ".join(str(i) for i in c.files) or "—",
    } for c in diff.checks], hide_index=True)
    pin = diff.preview_sha256
    if missing and st.checkbox(
        "Prepare missing checks only, including wording and review IDs in a private ZIP",
        key=f"missing_consent_{pin}",
    ):
        ids = tuple(sources)

        def render() -> bytes:
            try:
                with locked_handoff_sources(store, ids, expected=expected) as (_, saved):
                    updated = compare_sheet_plan(saved, reviewer, raw, payloads)
                    return updated.missing_archive(pin)
            except (ValueError, OSError):
                raise DeferredExportUnavailable(_EXPIRED) from None

        lease = st.session_state["missing_pack_lease"] = Event()
        st.download_button(
            "Download missing worksheets", data=_leased_download(render, lease, _EXPIRED),
            file_name="scopeproof-missing-checks.zip", mime="application/zip",
            key=f"download_missing_{pin}", on_click="ignore",
        )
        st.caption("Keep the original plan. Compare all returns together when these come back.")
    if any(c.status in {"Repeated", "Unrequested", "Changed plan"} for c in diff.checks):
        st.warning(
            "Some returned checks differ from the plan or appear more than once. "
            "Separate the affected files or clear the plan to inspect the original returns."
        )
        return False
    return True


def _replan_returns(
    store: JsonReviewStore, sources: dict[str, ReviewState], expected: dict[str, str],
    reviewer: str, payloads: tuple[bytes, ...],
) -> None:
    menu = return_options(sources, reviewer, payloads)
    st.caption(menu.guidance)
    for n in menu.unpaired_files:
        st.text(f"File {n} · No different open review selected for this PR.")
    if not menu.options:
        return
    token = sha256((menu.model_dump_json() + repr(expected)).encode()).hexdigest()
    labels = []
    for row in menu.options:
        review = sources[row.target].review
        labels.append(
            f"File {row.file_number} · {review.repository} #{review.pr_number} · "
            f"{row.earlier_head[:10]} → {row.target_head[:10]} · {row.target}"
        )
    selected = st.multiselect(
        "Earlier file and target build", range(len(labels)), format_func=labels.__getitem__,
        key=f"repeat_on_{token}", help="Choose each file and target only once.",
    )
    if not selected:
        return
    unfinished = st.toggle("Only matching unfinished checks", key="replan_unfinished")
    pairs = []
    choices = []
    for i in selected:
        row = menu.options[i]
        n = row.file_number
        st.text(
            f"{labels[i]}\nEarlier · Revision {row.earlier_revision} · {row.earlier_head}\n"
            f"Target · Revision {row.target_revision} · {row.target_head}"
        )
        prior = read_sheet(payloads[n - 1])
        for status, check in zip(row.checks, prior.checks, strict=True):
            st.text(f"{status.criterion_id} · {status.status} · {status.observation_status}")
            if status.status == "Wording changed":
                st.text(f"Earlier wording · {check.requirement}")
        bundle = sources[row.target].bundle
        assert bundle
        wording = {c.criterion_id: c.text for c in bundle.criteria}
        ids = row.unfinished_matches if unfinished else (*row.matches, *row.other_open)
        if not ids:
            st.caption("No eligible checks for this selection.")
            continue
        key = f"repeat_checks_{token}_{i}_{unfinished}"
        if not unfinished and any(c.same_wording for c in row.checks):
            offer_wording_leads(
                prior, row.checks, verification_plans(bundle),
                selection_key=key, defaults=row.matches,
            )
        chosen = st.multiselect(
            f"Fresh checks for file {n} in {row.target}", ids,
            default=row.unfinished_matches if unfinished else row.matches,
            format_func=lambda c, texts=wording: f"{c} · {texts[c][:112]}",
            key=key, max_selections=MAX_CHECKS,
            help="Choose additional current checks explicitly. Clear all to omit this file.",
        )
        if chosen:
            pairs.append((n, row.target))
            choices.extend((row.target, cid) for cid in chosen)
    if not choices:
        return
    checks, origins = menu.select(pairs, choices)
    reports = _matched_ci(sources, checks, reviewer, input_key=f"repeat_ci_{token}")
    if reports is None:
        return
    plan = sheet_plan(sources, reviewer, checks, origins=origins, manifests=reports)
    _offer_sheets(store, sources, expected, reviewer, plan, batch=token, repeat_menu=menu)


def _assignment_reruns(
    progress: AssignmentProgress, private: TrackedCheck | None = None,
) -> None:
    reports = progress.reruns
    if not reports:
        return
    pin = sha256(progress.model_dump_json().encode()).hexdigest()
    st.caption(reports.guidance)
    st.caption(
        "Compare against the issued checks, even for missing or disputed returns. "
        "These files stay separate from staging and follow-up worksheets. "
        "Historical assignments describe only the earlier context."
    )
    render_shared_ci_rows(reports.shared_sources, f"tracking_{pin}")
    linked = [c for c in progress.checks if c.rerun]
    for action in ("Revisit recorded acceptance", "Revisit saved decision"):
        flagged = [c for c in linked if c.rerun.action == action]
        if flagged:
            first = flagged[0]
            st.warning(
                f"{action} · {len(flagged)} checks · {first.review_id} · {first.criterion_id} · "
                + " · ".join(first.rerun.signals) + ". No decision changed."
            )
    if private is None:
        options = sorted(
            (c for c in linked if c.rerun.file_number),
            key=lambda c: (not c.rerun.action.startswith("Revisit"), not c.rerun.signals),
        )
        index = st.selectbox(
            "Inspect proposed CI by assignment", range(len(options)),
            key=f"tracking_rerun_{pin}", format_func=lambda i: (
                f"{options[i].review_id} · {options[i].criterion_id} · {options[i].rerun.action}"
            ),
        )
        row = options[index]
    else:
        row = private
    link = row.rerun
    if link is None:
        return
    st.text(f"Worksheet {link.sheet_number} · {row.criterion_id} · {link.label()}")
    if link.file_number is None:
        return
    st.text(f"Proposed file {link.file_number} · Return status · {row.response}")
    report = next(m.report for m in reports.matches if m.sheet_number == link.sheet_number)
    index = next(i for i, r in enumerate(report.checks) if r.criterion_id == row.criterion_id)
    render_rerun_details(report, index, focused=True)


def _inspect_decided_returns(
    progress: AssignmentProgress, payloads: tuple[bytes, ...],
) -> InboxTarget | None:
    comparisons = [row for row in progress.checks if row.observation_review]
    if not comparisons:
        _assignment_reruns(progress)
        return None
    if any(
        info.final_acceptance_recorded and (
            info.different_fields or info.missing_fields or info.saved is None
        )
        for row in comparisons if (info := row.observation_review)
    ):
        st.warning(
            "Revisit recorded acceptance. A returned observation differs, is incomplete or "
            "has no linked observation for comparison. The saved decision is unchanged."
        )
    # Even a second return with identical difference labels needs fresh disclosure.
    selection = sha256(progress.model_dump_json().encode())
    for raw in payloads:
        selection.update(sha256(raw).digest())
    pin = selection.hexdigest()
    labels = [
        f"File {row.files[0]} · {row.review_id} · {row.criterion_id} · "
        f"{row.observation_review.label()}" for row in comparisons
    ]
    picker = f"returned_decision_{pin}"
    previous = st.session_state.get(picker)
    # Clear the private comparison before rendering the destination, even if opening is blocked.
    if previous is not None and st.session_state.get(f"open_decision_{pin}_{previous}"):
        st.session_state[picker] = None
        row = comparisons[previous]
        return InboxTarget(row.review_id, row.criterion_id)
    index = st.selectbox(
        "Compare a return with a saved decision", range(len(labels)), index=None,
        key=picker, format_func=labels.__getitem__,
        help="Choosing a check reveals private observation fields locally. Nothing is staged.",
    )
    if index is None:
        _assignment_reruns(progress)
        return None
    row = comparisons[index]
    _assignment_reruns(progress, row)
    info = row.observation_review
    st.text(
        f"{row.criterion_id} · {row.decision.value.replace('_', ' ')} · "
        f"{info.recorded_at.isoformat()} · {info.linked_to}"
    )
    st.caption(
        "The supplied return matches the issued worksheet. Its origin and timing are unknown. "
        "Differences can reflect a different scenario or environment. Matching fields cannot "
        "prove a repeat execution. A change request gives no verification credit."
    )
    if info.planned_ci_inputs and not (row.rerun and row.rerun.file_number):
        st.caption("Restore and check the original CI separately before revisiting the decision.")
    if info.missing_fields:
        st.text("Missing on return · " + ", ".join(info.missing_fields))
    left, right = st.columns(2)
    left.markdown("**Saved observation**")
    right.markdown("**Returned observation**")
    if info.saved is None:
        left.text("No observation linked to this decision.")
    for name, value in info.submitted.model_dump().items():
        label = name.replace("_", " ").capitalize()
        marker = " · Different" if name in info.different_fields else ""
        if info.saved is not None:
            left.text(f"{label} · {info.saved[name] or '—'}")
        right.text(f"{label}{marker} · {value or '—'}")
    st.button("Open saved decision without staging", key=f"open_decision_{pin}_{index}")
    return None


def _offer_private_return(
    store: JsonReviewStore, expected: dict[str, str], resume: AssignmentResume | AssignmentUpdate,
) -> None:
    st.caption(resume.guidance)
    pin = resume.preview_sha256
    if isinstance(resume, AssignmentUpdate):
        consent = "Include private observations, wording and review identifiers in this return"
        label, name = "Download reconciled return ZIP", "scopeproof-reconciled.zip"
        st.dataframe([{
            "Review": row.review_id, "Check": row.criterion_id, "Source": row.source,
            "Earlier file": str(row.earlier_file or "—"),
            "Updated file": str(row.updated_file or "—"),
            "Earlier answer retained": row.retained_after_conflict,
            "Added fields": ", ".join(row.added_fields),
            "Missing fields": ", ".join(row.missing_fields),
        } for row in resume.checks], hide_index=True)
        if resume.excluded_closed:
            st.caption(f"Closed checks left in the original files · {resume.excluded_closed}")
    else:
        consent = "Include private draft fields, wording and review identifiers in this working ZIP"
        label, name = "Download private resume ZIP", "scopeproof-resume.zip"
    if not st.checkbox(consent, key=f"resume_consent_{pin}"):
        return
    # Retain only the selected worksheets. No CI uploads or excluded responses in the callback.
    def render() -> bytes:
        try:
            with locked_handoff_sources(store, tuple(expected), expected=expected):
                return resume.archive(pin)
        except (OSError, ValueError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = st.session_state["resume_pack_lease"] = Event()
    st.download_button(
        label, data=_leased_download(render, lease, _EXPIRED),
        file_name=name, mime="application/zip",
        key=f"resume_package_{pin}", on_click="ignore",
    )


def _resolve_return_conflicts(review: AssignmentUpdateReview) -> AssignmentUpdate | None:
    if not review.conflicts:
        return review.confirm()
    st.warning(review.conflicts[0].label())
    st.caption(review.guidance)
    st.caption(
        f"{len(review.conflicts)} responses to review · "
        f"{review.independent_additions} other checks with new fields"
    )
    pin = review.preview_sha256
    rows = {f"{c.review_id} · {c.criterion_id}": c for c in review.conflicts}
    st.dataframe([{
        "Check": key, "Earlier file": c.earlier_file, "Updated file": c.updated_file,
        "Earlier complete": c.earlier_complete, "Changed": ", ".join(c.changed_fields),
        "Cleared": ", ".join(c.cleared_fields), "Set aside": ", ".join(c.set_aside_fields),
    } for key, c in rows.items()], hide_index=True)
    if st.toggle("Inspect private conflicting fields", key=f"private_conflicts_{pin}"):
        name = st.selectbox("Conflicting check", list(rows), key=f"conflicting_{pin}")
        row = rows[name]
        for label, draft in (("Earlier", row.earlier), ("Updated", row.updated)):
            st.text(label)
            for field, value in draft.model_dump().items():
                st.text(f"{field} · {value or '—'}")
    if not review.independent_additions:
        st.info("No independent additions to combine. Keep both original files.")
        return None
    retained = st.multiselect(
        "Keep earlier responses intact", list(rows), key=f"retain_{pin}",
        help="Select each conflict to retain its entire earlier response and omit its update.",
    )
    if len(retained) != len(rows):
        st.caption("Review every conflict before preparing a separate return.")
        return None
    return review.confirm([(rows[k].review_id, rows[k].criterion_id, pin) for k in retained])


def _response_changes(
    store: JsonReviewStore, expected: dict[str, str], sources: dict[str, ReviewState],
    reviewer: str, issued: bytes, latest: tuple[bytes, ...],
) -> InboxTarget | None:
    if not latest or not st.toggle(
        "Compare earlier responses", key="compare_responses",
        help="Compare two sets of responses for the same assignment, including closed checks.",
    ):
        return None
    st.caption(
        "The returns selected above are the latest set. Choose earlier files separately. "
        "The summary includes local IDs, fingerprints, field names and status. "
        "It omits private values. No answers are staged."
    )
    uploads = st.file_uploader(
        "Earlier response files", type=["json", "zip"], accept_multiple_files=True,
        key=f"prior_responses_{sha256(issued).hexdigest()}", max_upload_size=6,
    )
    if not uploads:
        return None
    limit = MAX_WORKBOOK_BYTES if len(uploads) == 1 else MAX_SESSION_BYTES
    if len(uploads) > DISCOVERY_PAGE_SIZE or any(f.size > limit for f in uploads):
        st.warning("Choose up to ten earlier sheets or one original return ZIP.")
        return None
    earlier = returned_files([f.getvalue() for f in uploads])
    report = compare_responses(sources, reviewer, issued, earlier, latest)
    st.caption(report.guidance)
    st.text(
        f"{len(report.changes)} to inspect · {report.unchanged} unchanged · "
        f"{report.absent_from_both} missing from both sets · "
        f"Unrequested {report.earlier_unrequested} → {report.latest_unrequested}"
    )
    text = report.export() + "\n"
    # Identical field names can mask entirely new values. Bind private visibility to both sets.
    scope = sha256(text.encode())
    for files in (earlier, latest):
        scope.update(bytes([len(files)]))
        for raw in files:
            scope.update(sha256(raw).digest())
    pin = scope.hexdigest()

    def render() -> str:
        try:
            with locked_review_handoff(store, tuple(expected), expected=expected):
                return text
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    st.session_state["response_comparison_pin"] = pin
    lease = st.session_state["response_changes_lease"] = Event()
    st.download_button(
        "Download response changes", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-response-changes.json", mime="application/json",
        key=f"response_summary_{pin}", on_click="ignore",
    )
    if not report.changes:
        return None
    order = ("Revisit decision", "Inspect separately", "Inspect response")
    rows = sorted(report.changes, key=lambda row: order.index(row.action))
    decisions = sum(row.action == "Revisit decision" for row in rows)
    if decisions:
        st.warning(f"Revisit decision · {decisions} affected checks. No decision changed.")
    st.dataframe([{
        "Review": row.review_id, "Check": row.criterion_id, "Follow-up": row.action,
        "Earlier": row.earlier, "Latest": row.latest,
        "Earlier files": ", ".join(map(str, row.earlier_files)),
        "Latest files": ", ".join(map(str, row.latest_files)),
        "Added fields": ", ".join(row.added_fields),
        "Changed fields": ", ".join(row.changed_fields),
        "Cleared fields": ", ".join(row.cleared_fields),
        "Matches saved observation": ", ".join(
            f"{k.replace('_', ' ')} ({v})" for k, v in row.matches_saved.items()
        ) or "Not compared",
    } for row in rows], hide_index=True)
    i = st.selectbox(
        "Response change to inspect", range(len(rows)), key=f"response_choice_{pin}",
        format_func=lambda n: f"{rows[n].review_id} · {rows[n].criterion_id} · {rows[n].action}",
    )
    row = rows[i]
    if row.action == "Inspect separately":
        st.warning("Check repeated returns, the original plan and review context separately.")
        return None
    reveal = f"show_changes_{pin}_{i}"
    open_key = f"open_response_{pin}_{i}"
    if st.session_state.get(open_key):
        st.session_state[reveal] = False
        notice = ResponseNotice(
            expected[row.review_id], reviewer.strip(), row.criterion_id, row.reminder(), pin,
        )
        return InboxTarget(row.review_id, row.criterion_id, response=notice)
    if row.before and row.after and st.toggle("Show changed values privately", key=reveal):
        for name in (*row.changed_fields, *row.cleared_fields, *row.added_fields):
            st.text(name.replace("_", " ").capitalize())
            if row.saved:
                st.caption("Saved observation")
                st.code(row.saved[name] or "(empty)", language=None, wrap_lines=True)
            for label, draft in (("Earlier", row.before), ("Latest", row.after)):
                st.caption(label)
                st.code(getattr(draft, name) or "(empty)", language=None, wrap_lines=True)
    st.button(
        "Open affected decision" if row.action == "Revisit decision" else "Open affected check",
        key=open_key, help="Open the saved requirement without staging a return.",
    )
    return None


def _progress_history(
    store: JsonReviewStore, expected: dict[str, str], progress: AssignmentProgress,
) -> InboxTarget | None:
    if not st.toggle(
        "Save or compare assignment progress", key="progress_history",
        help="Compare an earlier status report for this same blank ZIP without staging returns.",
    ):
        return None
    st.caption(
        "Includes local IDs, fingerprints, response and decision status, differing field names "
        "and CI positions. Excludes private observations, notes, test names and uploaded files."
    )
    # Keep only the redacted bytes in the deferred callback, never the live observation objects.
    text = progress.model_dump_json(indent=2) + "\n"
    pin = sha256(text.encode()).hexdigest()
    if len(text.encode()) <= MAX_HANDOFF_BYTES:
        def render() -> str:
            try:
                with locked_review_handoff(store, tuple(expected), expected=expected):
                    return text
            except (ValueError, OSError):
                raise DeferredExportUnavailable(_EXPIRED) from None

        lease = st.session_state["assignment_progress_lease"] = Event()
        st.download_button(
            "Download assignment progress", data=_leased_download(render, lease, _EXPIRED),
            file_name="scopeproof-assignment-progress.json", mime="application/json",
            key=f"assignment_snapshot_{pin}", on_click="ignore",
        )
    else:
        st.warning("Progress exceeds 1 MiB. Omit the CI comparison for a smaller status report.")
    prior = st.file_uploader(
        "Earlier assignment progress", type=["json"], max_upload_size=1,
        key="prior_assignment_progress",
    )
    if prior is None:
        return None
    try:
        changes = compare_progress(progress, prior.getvalue())
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(changes.guidance)
    st.text(
        f"{len(changes.changes)} changed checks · {changes.unchanged} unchanged · "
        f"Unrequested checks {changes.previous_unrequested} → {changes.current_unrequested}"
    )
    if changes.changed_records:
        st.text("Changed saved records · " + ", ".join(changes.changed_records))
    if not changes.changes:
        return None
    st.dataframe([{
        "Review": c.review_id, "Check": c.criterion_id,
        "Progress change": " · ".join(c.reasons), "Earlier report": c.previous.label(),
        "Current status": c.current.label(),
    } for c in changes.changes], hide_index=True)
    options = [
        (c.review_id, c.criterion_id) for c in changes.changes
        if c.current.check not in ("Different review context", "Outside assignment")
    ]
    if options:
        key = f"{pin}_{sha256(prior.getvalue()).hexdigest()}"
        choice = st.selectbox(
            "Changed assignment to inspect", options, key=f"changed_assignment_{key}",
            format_func=" · ".join,
        )
        if st.button("Open changed requirement", key=f"open_changed_{key}_{choice}"):
            return InboxTarget(*choice)
    return None


def _trace_decisions(progress: AssignmentProgress) -> InboxTarget | None:
    trace = progress.reassessment
    if trace is None:
        return None
    st.markdown("**Follow earlier decisions across the returned checks**")
    st.caption(trace.guidance)
    statuses = {(c.review_id, c.criterion_id): c for c in progress.checks}
    rows, options = [], {}
    for group in trace.decisions:
        baseline = f"{group.baseline} · {group.criterion_id}"
        origin = f"{baseline} · {group.decision.value.replace('_', ' ')}"
        for cid, relation in group.targets.items():
            item = statuses[group.target, cid]
            rows.append({
                "Earlier decision": origin, "Target": group.target, "Target check": cid,
                "Link": relation, "Returned work": item.response, "Current check": item.current,
                "Current decision": item.decision.value.replace("_", " ") if item.decision else "—",
                "Files": ", ".join(map(str, item.files)) or "—",
                "CI follow-up": item.rerun.label() if item.rerun else "—",
            })
            label = f"{baseline} → {group.target} · {cid} · {item.response} · {item.current}"
            options[label] = (group, item)
        if not group.targets:
            st.warning(f"{origin} · No assigned check linked in {group.target}")
    if not rows:
        return None
    st.dataframe(rows, hide_index=True)
    ordered = sorted(options, key=lambda label: (
        options[label][1].current not in {"Open", "Restore CI inputs"},
        options[label][1].response not in {"Missing", "Blank", "Incomplete"},
    ))
    token = sha256(progress.model_dump_json().encode()).hexdigest()
    selected = st.selectbox("Earlier decision and linked check", ordered, key=f"link_{token}")
    group, item = options[selected]
    if st.button("Inspect linked target", key=f"target_{token}_{selected}"):
        return InboxTarget(group.target, item.criterion_id)
    if st.button("Inspect earlier decision", key=f"before_{token}_{selected}"):
        return InboxTarget(group.baseline, group.criterion_id)
    return None


def _revisit_assigned_ci(
    sources: dict[str, ReviewState], expected: dict[str, str], reviewer: str,
    progress: AssignmentProgress, issued: bytes, others: list[bytes], originals: list[bytes],
    *, comparison: IssueAssignments | None = None,
) -> InboxTarget | None:
    """Reopen only the selected original files. Never install a proposal as current CI."""
    if comparison and comparison.ci_inputs:
        rows = [c for group in comparison.issues for rule in group.rules for c in rule.checks]
        locations = {
            item.sheet_number: (item.zip_number, item.review_id, item.proposed_sha256)
            for item in comparison.ci_inputs if item.planned_ci and not item.missing_originals
        }
        body = comparison.model_dump_json()
    elif progress.reruns:
        rows = progress.checks
        reports = progress.reruns
        proposed = {m.sheet_number: m.report.proposed_sha256 for m in reports.matches}
        locations = {
            i: (1, key, proposed.get(i))
            for i, key in enumerate(progress.saved_fingerprints, 1)
            if i not in reports.no_ci_planned and i not in reports.missing_originals
        }
        body = progress.model_dump_json()
    else:
        return None
    notices = {}
    for row in rows:
        link = row.rerun
        if not link or link.sheet_number not in locations or link.action == "Historical assignment":
            continue
        number, key, digest = locations[link.sheet_number]
        if key != row.review_id:
            raise ValueError("Check the assigned worksheet order again.")
        citation = (
            f"Proposed file {link.file_number} · SHA-256 {digest}" if digest
            else "No proposed file for this review"
        )
        notices[key, row.criterion_id] = (
            f"ZIP {number} · Sheet {link.sheet_number} · {row.criterion_id} · "
            f"{link.label()}. {citation}. Only original assignment CI is open."
        )
    if not notices:
        return None
    binding = sha256(body.encode())
    binding.update(sha256(reviewer.encode()).digest())
    for rid in sorted(expected):
        binding.update(bytes.fromhex(expected[rid]))
    pin = binding.hexdigest()
    chosen = st.selectbox(
        "Assigned CI to revisit", list(notices), index=None, key=f"assigned_review_{pin}",
        format_func=lambda k: f"{k[0]} · {notices[k].split('. ')[0]}",
        help="Open the assigned reports with the comparison warning. No new CI is attached.",
    )
    if not chosen:
        return None
    st.text(notices[chosen])
    key, cid = chosen
    if not st.button("Open original assignment CI", key=f"open_assigned_{pin}_{key}_{cid}"):
        return None
    book = WorksheetArchive(sheets=tuple(
        sheet for data in (issued, *others) for sheet in WorksheetArchive.read(
            data, issued_only=True,
        ).sheets
    ))
    inputs = workbook_inputs(book, originals)
    index = next(i for i, s in enumerate(book.sheets) if s.context.review_id == key)
    sheet = book.sheets[index]
    files = list(inputs.files[index])
    if (
        not sheet.for_reviewer(reviewer) or not files
        or sheet.planned_ci != tuple(sha256(raw).hexdigest() for raw in files)
    ):
        raise ValueError("Restore the exact original reports for this worksheet.")
    queue = ci_queue({key: sources[key]}, {key: files})
    inspection = CIInspection.from_queue(queue, key, reviewer, cid, files)
    return InboxTarget(key, cid, inspection=replace(
        inspection,
        peers=tuple(
            (s.context.review_id, expected[s.context.review_id]) for s in book.sheets
            if s.context.review_id != key
        ),
        assignment_warnings=tuple((c, msg) for (rid, c), msg in notices.items() if rid == key),
    ))


def _track_assignments(
    store: JsonReviewStore, expected: dict[str, str],
    sources: dict[str, ReviewState], reviewer: str, issued: bytes, payloads: tuple[bytes, ...],
) -> InboxTarget | None:
    across_issues = len(sources) > 1 and st.toggle(
        "Check assignments across shared issues", key="issue_assignments",
        help="Find open checks outside this ZIP on PRs citing the same dated GitHub issue.",
    )
    others = []
    if across_issues:
        uploads = st.file_uploader(
            "Other issued worksheet ZIPs", type=["zip"], accept_multiple_files=True,
            key=f"other_assignments_{sha256(issued).hexdigest()}", max_upload_size=6,
            help="Optional. Same reviewer, up to ten blank sheets total across all ZIPs.",
        )
        if (
            len(uploads) >= DISCOVERY_PAGE_SIZE
            or sum(item.size for item in uploads) + len(issued) > MAX_WORKBOOK_BYTES
        ):
            st.warning("Choose up to ten worksheets within the original ZIP size limit.")
            return None
        others = [item.getvalue() for item in uploads]
    originals, proposals = [], []
    if st.toggle(
        "Compare CI reruns with assignments", key="track_assignment_ci",
        help="Compare reports with the original ZIP, including checks already decided.",
    ):
        key = sha256(issued).hexdigest()
        if others:
            st.caption(
                "Match original files and proposals across all selected ZIPs. Choose a single "
                "worksheet per saved review for this comparison."
            )
        originals = st.file_uploader(
            "Original assignment CI files", type=["json"], accept_multiple_files=True,
            key=f"tracked_inputs_{key}", max_upload_size=_CI_UPLOAD_MB,
            help="Use the exact manifests or saved comparisons bound to the blank ZIP.",
        )
        proposals = st.file_uploader(
            "Proposed assignment reruns", type=["json"], accept_multiple_files=True,
            key=f"tracked_updates_{key}", max_upload_size=_CI_UPLOAD_MB,
            help="One new manifest or continued comparison per affected worksheet.",
        )
        if not originals or not proposals:
            st.caption("Choose both sets of files or turn off comparison to continue tracking.")
            return None
        if len(proposals) > len(sources):
            raise ValueError("Choose up to one proposed report per review.")
        for uploads in (originals, proposals):
            check_upload_sizes([f.size for f in uploads], len(sources))
    reference = st.file_uploader(
        "Trace earlier decisions with the reassessment plan", type=["json"],
        key="trace_reassessment", max_upload_size=1,
        help="Optional. Keep the original baselines selected. The plan is for inspection only.",
    )
    if reference is not None and reference.size > MAX_PLAN_BYTES:
        raise ValueError("Choose a reassessment plan up to 1 MiB.")
    reports = [f.getvalue() for f in originals]
    updates = [f.getvalue() for f in proposals]
    scope = sha256(repr(sorted(expected.items())).encode())
    for data in (issued, *others, *payloads):
        scope.update(sha256(data).digest())
    progress = choose_rerun_sheets(
        lambda routes: assignment_progress(
            sources, reviewer, issued, payloads,
            manifests=() if others else reports, reruns=() if others else updates,
            reassessment_plan=reference.getvalue() if reference is not None else None,
            choices=routes,
        ),
        scope.hexdigest(),
    )
    if progress is None:
        return None
    st.caption(progress.guidance)
    if request := _trace_decisions(progress):
        return request
    open_checks = [r for r in progress.checks if r.current in ("Open", "Restore CI inputs")]
    missing = sum(r.response == "Missing" for r in open_checks)
    incomplete = sum(r.response in ("Blank", "Incomplete") for r in open_checks)
    needs_ci = sum(r.current == "Restore CI inputs" for r in open_checks)
    st.text(
        f"{len(open_checks)} still open · {missing} missing responses · "
        f"{incomplete} blank or incomplete · {needs_ci} need original CI"
    )
    if any(
        r.current in ("Context changed", "Different review context")
        or r.response in ("Repeated", "Changed plan", "Unrequested") for r in progress.checks
    ):
        st.warning("Check changed or disputed entries separately against the original records.")
    if across_issues:
        comparison = choose_rerun_sheets(
            lambda routes: compare_issued(
                sources, reviewer, issued, payloads, progress, others,
                manifests=reports if others else (), reruns=updates if others else (),
                choices=routes,
            ),
            scope.hexdigest(),
        )
        if comparison is None:
            return None
        selection = sha256(progress.model_dump_json().encode())
        selection.update(comparison.model_dump_json().encode())
        for raw in (*payloads, *others, *reports, *updates):
            selection.update(sha256(raw).digest())
        token = selection.hexdigest()
        target, choices = render_issue_assignments(comparison, store, expected, sources, token)
        if target:
            return InboxTarget(*target)
        if choices:
            try:
                fresh = plan_unassigned(
                    sources, reviewer, issued, payloads, choices, others=others,
                )
            except ValueError as error:
                st.warning(str(error))
            else:
                _offer_sheets(
                    store, sources, expected, reviewer, fresh, batch=f"unassigned_{token}",
                )
        if others:
            if request := _revisit_assigned_ci(
                sources, expected, reviewer, progress, issued, others, reports,
                comparison=comparison,
            ):
                return request
            st.caption(
                "The counts above the issue comparison refer to ZIP 1. Remove additional ZIPs "
                "to resume, reissue or compare progress for that assignment alone."
            )
            return None
    if request := _revisit_assigned_ci(
        sources, expected, reviewer, progress, issued, others, reports,
    ):
        return request
    if request := _response_changes(store, expected, sources, reviewer, issued, payloads):
        return request
    if request := _progress_history(store, expected, progress):
        return request
    if request := _inspect_decided_returns(progress, payloads):
        return request
    rows = progress.checks
    if st.toggle("Show only still-open assignments", key="track_open"):
        rows = open_checks
    if not rows:
        st.caption("No matching assignments in this view.")
        return None
    st.dataframe([{
        "Review": row.review_id, "Check": row.criterion_id, "Response": row.response,
        "Files": ", ".join(map(str, row.files)) or "—", "Current check": row.current,
        "Saved decision": row.decision.value.replace("_", " ") if row.decision else "—",
        "Observation comparison": (
            row.observation_review.label() if row.observation_review else "—"
        ),
        **({"CI follow-up": row.rerun.label() if row.rerun else "—"} if progress.reruns else {}),
    } for row in rows], hide_index=True)
    if payloads and st.toggle(
        "Reconcile a resumed return", key="reconcile_assignments",
        help="Keep the earlier returns above. Check one working copy without overwriting answers.",
    ):
        update = st.file_uploader(
            "Updated working copy", type=["json", "zip"], max_upload_size=6, key="updated_return",
        )
        if update is None:
            return None
        if update.size > MAX_WORKBOOK_BYTES:
            raise ValueError("Use a single worksheet or a return ZIP of up to ten worksheets.")
        updated = returned_files([update.getvalue()])
        # Restore reports for retained answers as well as newly filled checks.
        needed = [
            (r.review_id, r.criterion_id) for r in open_checks if r.current == "Restore CI inputs"
        ]
        manifests = _matched_ci(
            sources, needed, reviewer, input_key="reconcile_assignment_ci", restore=True,
        ) if needed else {}
        if manifests is not None:
            review = inspect_assignment_update(
                sources, reviewer, issued, payloads, updated, manifests=manifests,
            )
            if reconciled := _resolve_return_conflicts(review):
                _offer_private_return(store, expected, reconciled)
        return None
    resume = incomplete > 0 and st.toggle(
        "Resume unfinished assignments privately", key="resume_assignments",
        help="Continue partial drafts alongside missing and blank checks on these builds.",
    )
    pending = {(r.review_id, r.criterion_id): r.response for r in progress.resumable()}
    eligible = list(pending) if resume else progress.missing_open()
    if eligible and (resume or st.toggle(
        "Plan still-missing checks", key="follow_up_assignments",
        help="Prepare a new private ZIP from the original checks still awaiting any response.",
    )):
        if resume:
            st.caption(
                "Include all returns so far. Unfinished drafts stay with their original checks. "
                "Completed, changed and disputed responses are excluded. Restore the original "
                "CI inputs in order or omit those checks."
            )
        else:
            st.caption(
                "Include all returns received so far. Only absent checks still open on this build "
                "can be assigned. Existing questions and scenarios are preserved. "
                "Restore any original CI inputs in order or omit the affected checks."
            )
        binding = sha256(progress.model_dump_json().encode())
        if resume:
            binding.update(b"private-resume")
        for raw in payloads:
            binding.update(sha256(raw).digest())
        token = binding.hexdigest()
        selected_indices = st.multiselect(
            "Unfinished checks to resume" if resume else "Missing checks to assign",
            range(len(eligible)), default=list(range(len(eligible))),
            format_func=lambda n: " · ".join(eligible[n]) + (
                f" · {pending[eligible[n]]}" if resume else ""
            ),
            key=f"follow_up_checks_{token}",
        )
        choices = [eligible[n] for n in selected_indices]
        needs_reports = {
            (c.review_id, c.criterion_id) for c in open_checks if c.current == "Restore CI inputs"
        }
        needed = [pair for pair in choices if pair in needs_reports]
        manifests = _matched_ci(
            sources, needed, reviewer, input_key=f"follow_up_ci_{token}", restore=True,
        ) if needed else {}
        if choices and manifests is not None:
            try:
                if resume:
                    private = resume_assignment(
                        sources, reviewer, issued, payloads, choices=choices, manifests=manifests,
                    )
                    _offer_private_return(store, expected, private)
                else:
                    plan = follow_up_plan(
                        sources, reviewer, issued, payloads, choices=choices, manifests=manifests,
                    )
                    _offer_sheets(store, sources, expected, reviewer, plan, batch=token)
            except ValueError as error:
                st.warning(str(error))
    options = {
        (r.review_id, r.criterion_id): f"{r.review_id} · {r.criterion_id} · {r.current}"
        for r in rows if r.current not in ("Different review context", "Outside assignment")
    }
    if options:
        pin = sha256(progress.model_dump_json().encode()).hexdigest()
        selected = st.selectbox(
            "Current saved requirement", list(options), format_func=options.__getitem__,
            key=f"track_check_{pin}",
        )
        if st.button("Inspect current requirement", key=f"track_go_{pin}_{selected}"):
            return InboxTarget(*selected)
    return None


def _returned_sheets(
    store: JsonReviewStore, sources: dict[str, ReviewState],
    labels: dict[str, str], expected: dict[str, str],
) -> InboxTarget | None:
    uploads = st.file_uploader(
        "Returned verification sheets", type=["json", "zip"], accept_multiple_files=True,
        max_upload_size=6, key="handoff_sheets",
        help="Choose up to 10 sheets, 512 KiB each, or one ScopeProof return ZIP.",
    )
    tracking = st.toggle(
        "Track progress after decisions", key="track_worksheets",
        help="Compare against the original blank ZIP, even if some returns are still missing.",
    )
    issued = None
    if tracking:
        issued = st.file_uploader(
            "Original blank worksheet ZIP", type=["zip"], max_upload_size=6,
            key="issued_worksheets",
        )
        if not issued:
            return None
        if issued.size > MAX_WORKBOOK_BYTES:
            st.warning("Choose the original worksheet ZIP with up to ten reviews.")
            return None
    elif not uploads:
        return None
    limit = MAX_WORKBOOK_BYTES if len(uploads) == 1 else MAX_SESSION_BYTES
    if len(uploads) > DISCOVERY_PAGE_SIZE or any(f.size > limit for f in uploads):
        st.warning("Choose up to ten individual sheets or one ScopeProof return ZIP.")
        return None
    reviewer = st.text_input(
        "Decision reviewer for returned sheets", key="handoff_reviewer",
        help="Opening a return uses this name as the decision reviewer in that review.",
    ).strip()
    if not reviewer:
        st.caption("Enter the name used when preparing the sheets.")
        return None
    try:
        payloads = returned_files([f.getvalue() for f in uploads])
        if issued is not None:
            return _track_assignments(
                store, expected, sources, reviewer, issued.getvalue(), payloads,
            )
        if st.toggle(
            "Plan fresh checks from earlier returns", key="replan_returns",
            help="Compare earlier files with different selected builds without opening old notes.",
        ):
            _replan_returns(store, sources, expected, reviewer, payloads)
            return None
    except ValueError as error:
        st.warning(str(error))
        return None
    if not _check_assignments(store, sources, expected, reviewer, payloads):
        return None
    reports = st.file_uploader(
        "Match original CI manifests", type=["json"], accept_multiple_files=True,
        max_upload_size=_CI_UPLOAD_MB, key="handoff_return_ci",
        help="Optional. Use a saved comparison or up to two original 1 MiB manifests per sheet.",
    )
    try:
        check_upload_sizes([f.size for f in reports], len(payloads))
        manifests = restored_ci_files(sources, payloads, [f.getvalue() for f in reports])
    except ValueError as error:
        st.warning(str(error))
        return None
    if len(sources) == 1 and len(payloads) > 1 and st.toggle(
        "Compare overlapping checks",
        help="Inspect conflicting drafts without selecting a result. Repeat one with blank fields.",
    ):
        _review_overlap(
            store, next(iter(sources.values())), expected, reviewer, payloads, manifests,
        )
        return None
    try:
        summary = reconcile_returns(sources, reviewer, payloads, manifests=manifests)
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(summary.guidance)
    references = {}
    for index, group in enumerate(summary.shared_references, 1):
        message = group.message()
        if index <= 3:
            st.warning(message)
        for use in group.checks:
            references[use.file_number, use.criterion_id] = index, message
    if len(summary.shared_references) > 3:
        st.caption("Other shared references are listed by group beside the affected checks.")
    if manifests:
        st.caption(
            "Manifest numbers follow upload order. Each saved comparison counts as two, "
            "previous then current. Compare each hash with the original source. "
            "Opening with CI uses the matched bytes in this session. Check mappings and provenance."
        )
    if summary.unmatched_manifests:
        unused = ", ".join(str(n) for n in summary.unmatched_manifests)
        st.warning(f"Unused manifests · {unused}. No matching input for an eligible return.")
    for row in summary.reviews:
        key = row.review_id
        prefix = f"File {row.file_number} · " if row.file_number else ""
        if row.combined:
            numbers = ", ".join(str(n) for n in dict.fromkeys(row.check_files))
            prefix = f"Files {numbers} · "
        st.text(f"{prefix}{labels[key]} · {row.status}")
        if not row.file_number:
            continue
        payload = payloads[row.file_number - 1]
        if row.combined:
            st.caption(
                "Open these separate checks together in file order. Each observation stays "
                "with its original check. Review and stage each one individually."
            )
            payload = row.combined.export().encode()
        for n, item in enumerate(row.planned_inputs, 1):
            source = f"Manifest {item.file_number}" if item.file_number else "Missing"
            st.text(f"Planned input {n} · {source} · SHA-256 {item.sha256}")
        matched = row.original_files(manifests)
        action = "Open combined return" if row.combined else "Open return"
        if matched:
            action += " with CI"
        notes = {}
        for index, check in enumerate(row.checks):
            number = row.check_files[index] if row.check_files else row.file_number
            if group := references.get((number, check.criterion_id)):
                notes[check.criterion_id] = group
        for index, check in enumerate(row.checks):
            cid = check.criterion_id
            origin = f"File {row.check_files[index]} · " if row.check_files else ""
            st.text(f"{origin}{cid} · {check.status}")
            if reminders := check.case_reminders():
                st.caption("Review the case notes separately. Labels cannot establish execution.")
                st.text(reminders)
            if cid in notes:
                st.caption(f"Check shared artifact reference · Group {notes[cid][0]}")
            if check.missing:
                st.caption("Missing fields · " + ", ".join(check.missing))
            finish = check.status in {"Open", "Incomplete"}
            if finish:
                if "observation_editor" in st.session_state:
                    st.caption("Close the open worksheet before resuming another return.")
                    continue
                label = "Finish return with CI" if matched else "Finish return"
            elif check.status in {"Inspect observation", "Restore CI inputs"}:
                label = action
            else:
                continue
            receipt = sha256(payload).hexdigest()
            if st.button(
                f"{label} #{sources[key].review.pr_number} · {cid}",
                key=f"open_return_{expected[key]}_{receipt}_{cid}_{bool(matched)}_{finish}",
                help=(
                    "Resume this check. The private worksheet keeps other matching entries."
                    if finish else "Reopen the exact review. Restore planned CI before staging."
                ),
            ):
                return InboxTarget(
                    key, cid, returned=ReturnLaunch(
                        expected[key], reviewer, payload, matched,
                        tuple((check_id, text) for check_id, (_, text) in notes.items()),
                    ),
                    finish=finish,
                )
    return None


def _flag_source(state: ReviewState, detail: str) -> None:
    active = st.session_state.get("review_state")
    if active is not None and active.review == state.review:
        block_source_context(state, detail=detail)
    else:
        source_authority_guard().block(state, detail=detail)


def _issue_changes(
    sources: dict[str, ReviewState], expected: dict[str, str],
) -> InboxTarget | None:
    labels = {
        key: f"{s.review.repository} #{s.review.pr_number} · Issue #{number} · {key}"
        for key, s in sources.items() if (number := saved_issue_number(s.review))
    }
    if not labels:
        return None
    selected = st.selectbox(
        "Check a linked issue through this PR", list(labels), index=None,
        format_func=labels.__getitem__, key="issue_origin",
        help="Check the PR reference and compare that issue with matching selected records.",
    )
    if selected not in labels:
        return None
    if st.button("Compare linked issue with saved requirements", key="check_issue_source"):
        st.session_state.pop("inbox_issue_check", None)
        try:
            report = check_issue_source(sources, selected)
        except (GitHubIngestionError, ValueError) as error:
            if isinstance(error, ChangedPullRequest) or (
                isinstance(error, PrivateOrInaccessibleRepository) and error.observed_non_public
            ):
                _flag_source(sources[selected], "The PR source changed or became non-public.")
            report = None
        if report:
            for row in report.reviews:
                if row.needs_review:
                    state = sources[row.review_id]
                    _flag_source(state, "Recheck the linked issue.")
                    source_authority_guard().require_issue_review(
                        state, report.issue_number, report.updated_at,
                    )
        st.session_state["inbox_issue_check"] = (expected, selected, report)
        st.rerun()
    binding, anchor, report = st.session_state.get("inbox_issue_check", (None, None, None))
    if binding != expected or selected != anchor:
        return None
    if report is None:
        st.warning(
            "Could not verify this public issue against the selected PR. Check the current PR "
            "and its closing references before reviewing the original requirements."
        )
        return None
    st.caption(report.guidance)
    status = " · ".join(s for s in (report.state, report.state_reason) if s) or "State unavailable"
    st.text(
        f"Issue #{report.issue_number} · {status} · Updated {report.updated_at}\n"
        f"Checked {report.checked_at.isoformat(timespec='seconds')}"
    )
    for row in report.reviews:
        lines = [
            f"#{row.pr_number} · {row.review_id} · {row.revision} · Saved {row.saved_revision}",
            "Wording differs from saved source" if row.wording_differs else "Saved source matches",
        ]
        if row.not_found_verbatim:
            lines.append("Not found verbatim · " + ", ".join(row.not_found_verbatim))
        if row.needs_review and row.recorded_decisions:
            lines.append("Review recorded decisions · " + ", ".join(row.recorded_decisions))
        if row.needs_review and row.final_acceptance_recorded:
            lines.append("Earlier final acceptance stays with the saved requirements.")
        st.text("\n".join(lines))
        if row.needs_review and st.button(
            f"Reopen #{row.pr_number} to revisit requirements",
            key=f"issue_reopen_{row.state_fingerprint}",
        ):
            return InboxTarget(row.review_id, next(iter(row.recorded_decisions), None))
    return None


def _public_changes(
    sources: dict[str, ReviewState], expected: dict[str, str],
) -> InboxTarget | None:
    eligible = {
        (s.review.repository.casefold(), s.review.pr_number) for s in sources.values()
        if can_discover(s.review)
    }
    if not eligible:
        return None
    st.caption(
        f"Optional · {len(eligible)} distinct public PR(s). Check current head, base and tracked "
        "PR descriptions once. Only the public repository names and PR numbers are requested."
    )
    if st.button("Check selected public PRs", key="handoff_check_public"):
        # No network activity during selection or while the store holds any record lock.
        report = inspect_public_sources(sources)
        for row in report.reviews:
            if row.conflicts:
                detail = ", ".join(row.changes) or "GitHub reported non-public visibility."
                _flag_source(sources[row.review_id], detail)
        st.session_state["inbox_public_check"] = (expected, report)
        # Revalidate the full saved selection and any open review before offering actions.
        st.rerun()
    binding, report = st.session_state.get("inbox_public_check", (None, None))
    if binding != expected:
        return None
    st.caption(f"Checked {report.checked_at.isoformat(timespec='seconds')} · {report.guidance}")
    for row in report.reviews:
        facts = [
            f"{row.repository} #{row.pr_number} · {row.review_id} · {row.status}",
            *row.changes, f"PR description · {row.description}",
        ]
        if row.observed_head:
            facts.append(f"Head · {row.saved_head} → {row.observed_head}")
            facts.append(f"Base · {row.saved_base} → {row.observed_base}")
        if row.conflicts:
            if row.recorded_decisions:
                facts.append("Revisit recorded decisions · " + ", ".join(row.recorded_decisions))
            if row.final_acceptance_recorded:
                facts.append("Earlier final acceptance remains recorded on the saved review.")
        st.text("\n".join(facts))
        if row.conflicts and st.button(
            f"Reopen #{row.pr_number} for source review",
            key=f"source_open_{row.state_fingerprint}",
        ):
            return InboxTarget(row.review_id, next(iter(row.recorded_decisions), None))
    return None


def _show_reconciliation(
    store: JsonReviewStore, expected: dict[str, str], report: HandoffDifferences,
    read_upload: Callable[[], bytes],
) -> None:
    st.caption(report.guidance)
    st.text(
        f"Retained {len(report.retained)} · Added {len(report.added)} · "
        f"Earlier selection only {len(report.omitted)}"
    )
    for title, group in (("Earlier selection only", report.omitted), ("Added", report.added)):
        for ref in group:
            st.text(
                f"{title} · {ref.repository} #{ref.pr_number} · {ref.review_id}\n"
                f"{ref.head_sha} · Revision {ref.revision} · {ref.input_origin.value}"
            )
    for key, decisions in report.local_decisions.items():
        for cid, decision in decisions.items():
            status = decision.value.replace("_", " ") if decision else "undecided"
            st.text(f"Changed summary · {key} · {cid} · Local decision · {status}")
    for key, builds in report.possible_builds.items():
        st.text(f"Possible builds for {key} · " + ", ".join(builds))
    if report.possible_builds:
        st.caption(
            "To start fresh checks, select the earlier record and the intended build above. "
            "The earlier summary must still match. Inspect changed records separately."
        )

    def render() -> str:
        try:
            previous = read_upload()
            if sha256(previous).hexdigest() != report.previous_sha256:
                raise ValueError
            with locked_review_handoff(store, tuple(expected), expected=expected) as packet:
                checked = packet.reconcile(previous)
                if checked != report:
                    raise ValueError
                return checked.export()
        except (OSError, ValueError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = Event()
    st.session_state["handoff_differences_lease"] = lease
    st.download_button(
        "Download handoff differences", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-handoff-differences.json", mime="application/json",
        key=f"handoff_differences_{report.current_sha256}_{report.previous_sha256}",
        on_click="ignore",
    )


def render_handoff(
    store: JsonReviewStore, labels: dict[str, str], fingerprints: dict[str, str],
) -> InboxTarget | None:
    if not labels:
        return None
    st.markdown("**Review handoff**")
    selected = st.multiselect(
        "Saved reviews to hand off", list(labels), key="handoff_ids",
        on_change=detach_ci_inspection,
        format_func=labels.__getitem__,
        help="Choose records from the visible inbox. Different heads of one PR stay separate.",
    )
    if not selected or any(key not in labels for key in selected):
        return None
    ids = tuple(selected)
    expected = {key: fingerprints[key] for key in ids}
    try:
        with locked_handoff_sources(store, ids, expected=expected) as (packet, sources):
            packet.export()
    except (OSError, ValueError):
        st.warning("Reload saved details or choose fewer records. No partial handoff was prepared.")
        return None

    st.caption(packet.scope)
    st.caption(
        "Includes repository, PR, head, review and requirement IDs, recorded decisions, "
        "follow-ups and fingerprints. Excludes wording, actors, notes and uploaded files."
    )
    upload = st.file_uploader(
        "Check a previous handoff", type=["json"], max_upload_size=1,
        key="previous_review_handoff",
        help="Compare the same IDs or reconcile a changed selection. Only local records act.",
    )
    differences = None
    diffs = {}
    if upload is not None:
        try:
            if upload.size > MAX_HANDOFF_BYTES:
                raise ValueError("Handoff exceeds 1 MiB.")
            if st.toggle("Reconcile a changed selection", key="reconcile_handoff"):
                result = packet.reconcile(upload.getvalue())
                result.export()
                differences = result
                _show_reconciliation(store, expected, result, upload.getvalue)
                diffs = {row.review_id: row for row in result.retained}
            else:
                comparison = packet.compare(upload.getvalue())
                st.caption(comparison.scope)
                diffs = {row.review_id: row for row in comparison.comparisons}
        except ValueError as error:
            st.warning(str(error))

    render_decision_search(store, sources, labels, expected)
    request = _public_changes(sources, expected)
    request = _issue_changes(sources, expected) or request
    request = _reuse(store, packet, sources, expected) or request
    request = _trace(store, packet, sources, labels, expected) or request
    guard = source_authority_guard()
    conflicts = {k for k, state in sources.items() if not guard.allows(state)}
    request = _shared_issues(store, packet, sources, expected, blocked=bool(conflicts)) or request
    routes = None
    if conflicts:
        # Only use the latest check for this exact saved selection. A second check may
        # withdraw a candidate, but matching metadata cannot restore a blocked target.
        binding, report = st.session_state.get("inbox_public_check", (None, None))
        routes = {
            (old, target) for old, matches in report.matching_targets.items()
            for target in matches if old in conflicts and target not in conflicts
            and not guard.pending_issue(sources[old])
        } if binding == expected and report is not None else set()
        st.warning(
            "Source conflicts prevent bulk worksheets and returns for this selection. "
            "Reopen the affected records for source review or select unaffected records. "
            "The saved handoff below describes the earlier records only."
        )
        for key in sources:
            if key in conflicts:
                st.text(labels[key])
        if routes:
            st.caption(
                "Use a flagged record as a historical baseline only. Targets match the checked "
                "PR head, base and any tracked description. Verify issue wording and CI separately."
            )
    else:
        request = _triage_ci(store, sources, labels, expected) or request
        _plan_sheets(store, sources, expected)
        request = _returned_sheets(store, sources, labels, expected) or request
    if routes is None or routes:
        request = _reassess(store, packet, sources, routes) or request
        request = _plan_from_heads(packet.records, sources, labels, routes, differences) or request
    for record in packet.records:
        with st.container(border=True):
            if target := _review(record, diffs.get(record.review_id)):
                request = InboxTarget(record.review_id, target)

    def render() -> str:
        try:
            with locked_review_handoff(store, ids, expected=expected) as current:
                return current.export()
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = Event()
    st.session_state["review_handoff_lease"] = lease
    st.download_button(
        "Download review handoff", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-review-handoff.json", mime="application/json",
        key="download_review_handoff", on_click="ignore",
    )
    return request
