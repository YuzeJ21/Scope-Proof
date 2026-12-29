"""Compare explicit CI inputs using the same projection and export as the CLI."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from io import BytesIO
from threading import Event

import streamlit as st

from apps.web.ci_links import CheckedArchives, PendingSources, ReattachedLinks
from apps.web.ci_note import (
    NoteInput,
    actions_link_column,
    invalidate_note_evidence,
    render_local_decisions,
    render_rechecks,
)
from apps.web.ci_source import UploadedCase, inspect_test_source
from apps.web.deferred_exports import DeferredExportUnavailable, ExportRenderer, deferred_ci_export
from scopeproof_core.presentation import review_status_label
from scopeproof_core.reporting.ci_comparison import (
    CI_CHANGE_GUIDE,
    CONFLICT_GUIDANCE,
    RequirementReview,
    change_label,
    export_ci_comparison_html,
    manifest_requirement_reviews,
    removed_mapping_guidance,
    requirement_reviews,
    reviewed_attempt_history,
    summarize_ci_results,
)
from scopeproof_core.reporting.ci_snapshot import (
    attempt_outcome_label,
    supplementary_skip_runs,
)
from scopeproof_core.reviews.ci_comparison import (
    CIStatusComparison,
    CITestComparison,
    ConflictingObservation,
    compare_ci_status,
    comparison_boundary,
)
from scopeproof_core.reviews.ci_continuation import export_ci_continuation
from scopeproof_core.reviews.ci_history import (
    AttemptHistory,
    disputed_job_reports,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CITestStatus,
    CriterionCIStatus,
    MappingAudit,
    MappingChange,
    ReportFingerprints,
    criterion_ci_statuses,
    outcome_gaps,
)
from scopeproof_core.schemas.models import HumanDecision, ReviewBundle
from scopeproof_core.verification.recovery import RecoverySource

_NO_ARCHIVES = CheckedArchives()
_LEASE_KEY = "ci_comparison_download_expired"
_EXPIRED = (
    "CI comparison expired because the review or an input changed. "
    "Refresh CI status and use the current comparison download."
)
_CHANGES = {
    "added": "Introduced", "removed": "Removed", "changed": "Changed", "unchanged": "Retained",
}


class PreviousInputError(ValueError):
    """The reviewer supplied a previous file that cannot be compared."""


def _affected(ids: set[str] | frozenset[str]) -> str:
    visible = ", ".join(sorted(ids)[:5])
    return visible if len(ids) <= 5 else f"{visible} and {len(ids) - 5} more"


def _recheck_targets(bundle: ReviewBundle) -> frozenset[str]:
    return frozenset(
        row.criterion_id for row in bundle.resolutions
        if row.decision in (
            HumanDecision.ACCEPTED, HumanDecision.ACCEPTED_EXCEPTION,
            HumanDecision.MANUALLY_VERIFIED,
        )
    )


@dataclass(frozen=True)
class CIStatusView:
    # Rebuilt on each render. Comparing files must never rewrite the current input.
    statuses: list[CriterionCIStatus]
    disagreements: tuple[ConflictingObservation, ...] = ()
    missing_retests: tuple[CITestComparison, ...] = ()
    mapping_warning: str = ""
    pending_rerun: bool = False
    history: AttemptHistory = field(default_factory=AttemptHistory)
    inputs: tuple[NoteInput, ...] = ()
    reviews: tuple[RequirementReview, ...] = ()
    outcome_warnings: tuple[str, ...] = ()
    archive_warnings: tuple[str, ...] = ()
    report_fingerprints: ReportFingerprints | None = None
    previous_warning: str = ""
    mapping_changes: tuple[MappingChange, ...] = ()
    pending_sources: PendingSources | None = None
    uploaded_cases: tuple[UploadedCase, ...] = ()
    recheck_targets: frozenset[str] = frozenset()
    recovery_sources: tuple[RecoverySource, ...] = ()
    recovery_pin: str = ""
    recovery_blocker: str = ""

    @property
    def local_reviews(self) -> tuple[RequirementReview, ...]:
        """Add current, session-only mapping cautions without changing portable CI rows."""
        if not self.uploaded_cases or not self.recheck_targets:
            return self.reviews
        wording, markers = self.wording_checks, self.marker_checks
        rows = []
        for row in self.reviews:
            cid = row.criterion_id
            steps = []
            if cid in self.recheck_targets:
                if cid in wording:
                    steps.append("Check JUnit wording against the requirement and assertions.")
                if cid in markers:
                    steps.append("Check test markers against the reported execution.")
            if steps:
                row = row.model_copy(update={
                    "recheck": True, "next_action": " ".join((*steps, row.next_action)),
                })
            rows.append(row)
        return tuple(rows)

    @property
    def source_check_pending(self) -> bool:
        return self.pending_sources is not None

    def awaiting_sources(self, pending: PendingSources) -> CIStatusView:
        """Retain validated manifest results for inspection, without citing partial checks."""
        return replace(self, pending_sources=pending)

    @classmethod
    def from_manifest(
        cls, bundle: ReviewBundle, manifest: CIStatusManifest, statuses: list[CriterionCIStatus],
        digest: str, *, pending_rerun: bool = False, previous_rejected: bool = False,
        mapping_changes: tuple[MappingChange, ...] = (),
        report_fingerprints: ReportFingerprints | None = None,
        uploaded_cases: tuple[UploadedCase, ...] = (),
        archives: CheckedArchives = _NO_ARCHIVES,
    ) -> CIStatusView:
        return cls(
            statuses, inputs=(NoteInput.capture(
                statuses, manifest, digest, fingerprints=report_fingerprints,
                changes=mapping_changes, archives=archives.selected,
            ),),
            archive_warnings=archives.warnings,
            history=AttemptHistory.for_manifest(manifest, bundle.review.head_sha),
            recovery_sources=(RecoverySource.capture(manifest, digest, bundle.review.head_sha),),
            outcome_warnings=outcome_gaps(
                bundle.review.head_sha, manifest, pending_rerun=pending_rerun,
            ),
            recheck_targets=_recheck_targets(bundle),
            reviews=manifest_requirement_reviews(
                bundle, manifest, statuses, mapping_changes=mapping_changes,
                report_fingerprints=report_fingerprints, manifest_sha256=digest,
                archive_checks=archives.checks,
            ),
            mapping_changes=mapping_changes, report_fingerprints=report_fingerprints,
            pending_rerun=pending_rerun, uploaded_cases=uploaded_cases,
            previous_warning=(
                "Previous CI input rejected. Only current results are shown."
                if previous_rejected else ""
            ),
        )

    @property
    def report_warnings(self) -> tuple[str, ...]:
        return self.report_fingerprints.warnings if self.report_fingerprints else ()

    @property
    def report_context(self) -> str | None:
        if self.report_fingerprints is None:
            return None
        return sha256(self.report_fingerprints.model_dump_json().encode()).hexdigest()

    def _linked_checks(self, *, markers: bool) -> dict[str, tuple[tuple[str, str], ...]]:
        """Restrict checked names to the actual current test and requirement pair."""
        flagged = defaultdict(list)
        for case in self.uploaded_cases:
            for cid, detail in (case.markers if markers else case.cautions):
                flagged[case.test_id, cid].append(detail)
        checks = {}
        if flagged:
            for row in self.statuses:
                links = tuple(
                    (test.test_id, detail) for test in row.tests
                    for detail in flagged.get((test.test_id, row.criterion_id), ())
                )
                if links:
                    checks[row.criterion_id] = links
        return checks

    @property
    def wording_checks(self) -> dict[str, tuple[tuple[str, str], ...]]:
        return self._linked_checks(markers=False)

    @property
    def marker_checks(self) -> dict[str, tuple[tuple[str, str], ...]]:
        return self._linked_checks(markers=True)

    @property
    def zero_assertion_warning(self) -> str:
        ids = {row.criterion_id for row in self.reviews if row.zero_assertions}
        return f"JUnit passes with zero assertions affect {_affected(ids)}." if ids else ""

    @property
    def mapping_advisory(self) -> str:
        messages = []
        if warning := self.zero_assertion_warning:
            messages.append(warning)
        if ids := set(self.wording_checks):
            messages.append(
                f"Check JUnit wording for {_affected(ids)}. "
                "Compare the assertions with the requirements."
            )
        if ids := set(self.marker_checks):
            messages.append(
                f"Check test markers for {_affected(ids)}. "
                "Compare the cited declarations with the original cases and results."
            )
        return " ".join(messages)

    @property
    def review_advisory(self) -> str:
        """Point to the most urgent supplied context without changing acceptance eligibility."""
        changed = ""
        if self.mapping_changes:
            ids = {cid for row in self.mapping_changes for cid in row.affected}
            changed = f"Changed test links affect {_affected(ids)}. Check the original assignments."
        pending = ""
        if self.pending_sources:
            pending = "Source check incomplete. Showing manifest results only."
            if self.pending_sources.warning:
                pending += " " + self.pending_sources.warning
        return " ".join(filter(None, (
            pending, *self.outcome_warnings, self._result_advisory(), changed,
            self._source_advisory(), self.mapping_advisory, self.previous_warning,
        )))

    def _result_advisory(self) -> str:
        # A criterion can have several different problems. Keep each one
        # visible without counting the failed side of a dispute a second time.
        conflicts = {item.test_id for item in self.disagreements}
        disputed = {cid for item in self.disagreements for cid in item.criterion_ids}
        failed, skipped, gaps = set(), set(), set()
        for row in self.statuses:
            cid = row.criterion_id
            if not row.tests and row.status != "passed":
                gaps.add(cid)
            for test in row.tests:
                if test.status == "unknown" and test.run_ids:
                    disputed.add(cid)
                elif test.status == "failed" and test.test_id not in conflicts:
                    failed.add(cid)
                elif test.status == "skipped":
                    skipped.add(cid)
                elif test.status in {"unknown", "stale"}:
                    gaps.add(cid)
        messages = []
        if disputed:
            messages.append(f"Disputed results affect {_affected(disputed)}.")
        if failed:
            messages.append(f"Reported failures affect {_affected(failed)}.")
        if self.missing_retests:
            earlier = {cid for row in self.missing_retests for cid in row.previous_criterion_ids}
            messages.append(
                f"Earlier failures for {_affected(earlier)} have no current pass or failure."
            )
        if skipped:
            messages.append(f"Explicit skips affect {_affected(skipped)}.")
        if gaps:
            messages.append(f"Check test mappings and incomplete results for {_affected(gaps)}.")
        return " ".join(messages)

    def _source_advisory(self) -> str:
        messages = []
        if self.pending_rerun:
            messages.append("The new attempt is still awaiting confirmation.")
        if self.archive_warnings:
            messages.append("Check the ZIP source against the original job.")
        if self.report_warnings:
            messages.append("Check the identical reports against the original jobs.")
        if self.mapping_warning:
            messages.append(self.mapping_warning)
        if self.history.job_changes:
            messages.append(self.history.job_changes[0])
        # History guidance already covers gaps when a source is disputed.
        if self.history.source_warnings:
            messages.append(self.history.source_warnings[0])
            messages.append(self.history.guidance)
        elif self.history.recovery == "unconfirmed":
            messages.append(self.history.guidance)
        elif self.history.gaps and self.history.needs_review:
            messages.append("Check the missing results in the current attempt history.")
        return " ".join(messages)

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


def _comparison_input_changed() -> None:
    retire_ci_comparison_download()
    invalidate_note_evidence()


def read_ci_comparison(
    bundle: ReviewBundle, *, current_payload: bytes, widget_suffix: str,
) -> tuple[CIStatusComparison, BytesIO] | None:
    """Validate both inputs before checking the provenance of an attached report."""
    if not st.checkbox(
        "Compare with a previous CI manifest", key=f"ci_comparison_mode_{widget_suffix}",
        on_change=_comparison_input_changed,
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
        on_change=_comparison_input_changed,
    )
    if previous_upload is None:
        return
    if previous_upload.size > MAX_CI_STATUS_BYTES:
        raise PreviousInputError("The previous CI status manifest exceeds the 1 MiB limit.")
    try:
        previous_payload = previous_upload.getvalue()
        comparison = compare_ci_status(bundle, previous_payload, current_payload)
    except (OSError, ValueError):
        raise PreviousInputError(
            "The comparison inputs must be valid CI manifests for this review, "
            "its confirmed criteria and exact reviewed commit."
        ) from None

    return comparison, previous_upload


def render_ci_comparison(
    comparison: CIStatusComparison, previous_upload: BytesIO, *,
    require_current_manifest: Callable[[ReviewBundle], None],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool, links: ReattachedLinks,
) -> CIStatusView:
    def require_current_inputs(authoritative: ReviewBundle) -> None:
        require_current_manifest(authoritative)
        if previous_upload.getvalue() != comparison.previous_payload:
            raise DeferredExportUnavailable(_EXPIRED)

    return render_prepared_comparison(
        comparison, require_current_inputs, prepare_download, review_saved=review_saved,
        mapping_audit=links.audit, report_fingerprints=links.fingerprints,
        uploaded_cases=links.uploaded_cases, archives=links.archives,
    )


def _result_label(test: CITestStatus | None, other_skips: tuple[str, ...]) -> str:
    if test is None:
        return "Not mapped"
    label = CI_STATUS_LABELS[test.status]
    if test.status == "unknown":
        # The projection cites both sides of a conflict and no runs for a missing result.
        if other_skips and not test.run_ids:
            runs = ", ".join(f"`{run}`" for run in other_skips)
            return f"{label} · skipped only on another commit · {runs}"
        reason = "conflicting results" if test.run_ids else "no result supplied"
        return f"{label} · {reason}"
    return label


def _inspect_test_review(
    bundle: ReviewBundle, reviews: tuple[RequirementReview, ...], selected: str,
    test: str, uploaded_cases: tuple[UploadedCase, ...], *, trace_key: str,
) -> None:
    """Show the selected requirement without changing the active criterion or decision."""
    criterion = next(c for c in bundle.criteria if c.criterion_id == selected)
    finding = next(f for f in bundle.findings if f.criterion_id == selected)
    review = next(r for r in reviews if r.criterion_id == selected)
    st.text(f"{selected} · {criterion.text}")
    st.text(f"Recorded decision · {review.decision} · Gate · {review.gate_effect}")
    render_local_decisions(bundle, selected)
    inspect_test_source(
        bundle, [test], uploaded=uploaded_cases, trace_key=f"{trace_key}_{selected}",
    )
    st.text(review.evidence)
    for gap in finding.missing_evidence:
        st.text(f"Missing evidence · {gap}")
    if finding.evidence_ids:
        st.caption("Saved candidate references cannot establish execution.")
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


def _inspect_conflict(
    comparison: CIStatusComparison, conflicts: tuple[ConflictingObservation, ...],
    view: CIStatusView, last: str,
) -> None:
    """Inspect saved evidence in place without switching or editing an active decision form."""
    bundle = comparison.bundle
    tests = sorted({item.test_id for item in conflicts})
    with st.expander("Review evidence for a disputed test"):
        test = st.selectbox("Inspect disputed test", tests)
        observed = [item for item in conflicts if item.test_id == test]
        affected = {cid for item in observed for cid in item.criterion_ids}
        selected = st.selectbox("Affected requirement", sorted(affected))
        for item in observed:
            side = last if item.side == "current" else "Previous"
            st.text(
                f"{side} · {item.run_id} · {CI_STATUS_LABELS[item.outcome]} · "
                f"{', '.join(item.criterion_ids)}"
            )
        _inspect_test_review(
            bundle, view.local_reviews, selected, test, view.uploaded_cases,
            trace_key=f"dispute_{_trace_input_key(comparison, view, last)}",
        )


def _trace_input_key(comparison: CIStatusComparison, view: CIStatusView, last: str) -> str:
    bundle = comparison.bundle
    context = (
        bundle.review.review_id, bundle.review.head_sha, bundle.criteria_revision_number,
        comparison.previous_sha256, comparison.current_sha256, view.report_context, last,
        st.session_state.get("decision_reviewer", "Local reviewer").strip(),
    )
    return sha256(json.dumps(context).encode()).hexdigest()


def _inspect_missing_retest(
    comparison: CIStatusComparison, view: CIStatusView, last: str,
) -> None:
    bundle = comparison.bundle
    key = _trace_input_key(comparison, view, last)
    gaps = {row.test_id: row for row in view.missing_retests}
    with st.expander("Review evidence for an earlier failure"):
        test = st.selectbox(
            "Inspect earlier failing test", sorted(gaps), index=None, key=f"retest_{key}",
        )
        if test is None:
            return
        row = gaps[test]
        if row.previous is None:
            return
        affected = set(row.previous_criterion_ids).union(row.current_criterion_ids)
        selected = st.selectbox(
            "Requirement to recheck", sorted(affected), key=f"retest_target_{key}_{test}",
        )
        st.text(f"{last} evidence · {row.missing_retest}")
        records = []
        for side, manifest, citations in (
            ("Previous", comparison.previous_manifest, row.previous.run_ids),
            (last, comparison.current_manifest, row.retest_citations),
        ):
            tests = manifest.expected_tests.get(selected, [])
            link = (
                f"{selected} #{tests.index(test) + 1}" if test in tests
                else f"Not mapped to {selected}"
            )
            st.text(f"{side} · {link}")
            for run in manifest.runs:
                if run.run_id in citations:
                    records.append({
                        "Input": side, "Run": run.run_id,
                        "Retest evidence": attempt_outcome_label(
                            bundle.review.head_sha, run.head_sha, run.outcomes[test],
                        ),
                        "Reported commit": run.head_sha, "Source": run.source_url,
                    })
        st.dataframe(records, hide_index=True)
        st.caption(
            "These rows cite the earlier failure and any available follow-up for this test. "
            "Check the mapping for each input. A skip cannot establish recovery."
        )
        _inspect_test_review(
            bundle, view.local_reviews, selected, test, view.uploaded_cases,
            trace_key=f"retest_{key}",
        )


def render_ci_result_summary(
    comparison: CIStatusComparison, rows: tuple[CITestComparison, ...], *,
    pending_rerun: bool = False, mapping_changes: tuple[MappingChange, ...] = (),
    report_fingerprints: ReportFingerprints | None = None,
    uploaded_cases: tuple[UploadedCase, ...] = (),
    archives: CheckedArchives = _NO_ARCHIVES,
) -> CIStatusView:
    """Use the same inputs for the evidence summary and the dashboard."""
    conflicts = comparison.conflicting_observations()
    head = comparison.bundle.review.head_sha
    previous = criterion_ci_statuses(comparison.bundle, comparison.previous_manifest)
    current = criterion_ci_statuses(comparison.bundle, comparison.current_manifest)
    view = CIStatusView(
        statuses=current,
        inputs=(
            NoteInput.capture(previous, comparison.previous_manifest, comparison.previous_sha256),
            NoteInput.capture(
                current, comparison.current_manifest, comparison.current_sha256,
                fingerprints=report_fingerprints, changes=mapping_changes,
                archives=archives.selected,
            ),
        ),
        archive_warnings=archives.warnings,
        recovery_sources=RecoverySource.from_comparison(comparison),
        disagreements=conflicts, uploaded_cases=uploaded_cases,
        recheck_targets=_recheck_targets(comparison.bundle),
        reviews=requirement_reviews(
            comparison, mapping_changes=mapping_changes, report_fingerprints=report_fingerprints,
            archive_checks=archives.checks,
        ),
        mapping_changes=mapping_changes, report_fingerprints=report_fingerprints,
        missing_retests=tuple(row for row in rows if row.missing_retest),
        mapping_warning=removed_mapping_guidance(rows),
        pending_rerun=pending_rerun,
        history=reviewed_attempt_history(
            comparison, mapping_changes=mapping_changes, report_fingerprints=report_fingerprints,
            archive_checks=archives.checks,
        ),
        outcome_warnings=outcome_gaps(
            head, comparison.current_manifest, previous=comparison.previous_manifest,
            pending_rerun=pending_rerun,
        ),
    )
    last = "Baseline" if pending_rerun else "Current"
    summary = summarize_ci_results(
        rows, disagreements=conflicts, bundle=comparison.bundle, last=last, unmapped=tuple(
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
    rechecks = tuple(row for row in view.local_reviews if row.recheck)
    if rechecks:
        st.markdown("**Decisions to recheck**")
        st.caption(
            f"Previous and {last.lower()} refer to the two supplied inputs. Their order does "
            "not establish which result is correct. Recorded decisions remain unchanged."
        )
        if pending_rerun:
            st.caption("Saved comparison only. The unconfirmed rerun is excluded.")
        render_rechecks(rechecks, pending_rerun=pending_rerun)
        st.markdown(" · ".join(
            f"[Recheck {row.criterion_id}](#recheck-{row.criterion_id.lower()})"
            for row in rechecks
        ))
    for note in view.history.source_warnings:
        st.warning(f"Repeated source · {note}")
    if view.history.source_warnings and (reports := disputed_job_reports(
        comparison.previous_manifest, comparison.current_manifest, head,
    )):
        st.markdown("**Reports for disputed GitHub jobs**")
        st.caption(
            "Compare each report ID with the original job and tested commit. "
            "Requirements come from the mappings in that input."
        )
        st.dataframe([
            {
                "Disputed job": report.job_id,
                "Input": last if report.side == "current" else "Previous",
                "Report ID": report.run_id, "GitHub Actions link": report.link_label,
                "Reported commit": report.head_sha,
                "Requirements": ", ".join(report.criteria) or "No mapped results",
            }
            for report in reports
        ], hide_index=True)
    for note in view.history.job_changes:
        st.warning(note)
    for note in view.history.previous_sources:
        st.info(note)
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
                "Current runs": ", ".join(row.retest_citations),
            }
            for row in view.missing_retests if row.previous
        ], hide_index=True)
        _inspect_missing_retest(comparison, view, last)
    if conflicts:
        st.warning("Conflicting results on the reviewed commit")
        st.caption(CONFLICT_GUIDANCE)
        st.dataframe([
            {
                "Conflicting test": item.test_id,
                "Requirements": ", ".join(item.criterion_ids),
                "Input": last if item.side == "current" else "Previous",
                "Reported result": CI_STATUS_LABELS[item.outcome],
                "Run": item.run_id,
                "Source": item.source_url,
            }
            for item in conflicts
        ], hide_index=True)
        _inspect_conflict(comparison, conflicts, view, last)
    st.markdown("**What to check next**")
    if view.history.guidance:
        st.text(view.history.guidance)
    for step in summary.next_steps:
        st.text(step)
    st.caption(comparison_boundary(last))
    with st.expander("How to read changes and verify inputs"):
        if not conflicts:
            st.caption(CI_CHANGE_GUIDE)
        st.text(f"Reviewed commit · {comparison.bundle.review.head_sha}")
        st.text(f"Previous input SHA-256 · {comparison.previous_sha256}")
        st.text(f"{last} input SHA-256 · {comparison.current_sha256}")
    return view


def render_unchecked_comparison(
    comparison: CIStatusComparison, pending: PendingSources,
) -> CIStatusView:
    """Keep conflicts and missing retests visible without creating a download lease."""
    st.subheader("CI comparison from manifests only")
    return render_ci_result_summary(comparison, comparison.test_changes()).awaiting_sources(pending)


def render_prepared_comparison(
    comparison: CIStatusComparison,
    require_current_inputs: Callable[[ReviewBundle], None],
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    *,
    review_saved: bool, before_note: AbstractContextManager | None = None,
    mapping_audit: MappingAudit | None = None,
    report_fingerprints: ReportFingerprints | None = None,
    uploaded_cases: tuple[UploadedCase, ...] = (),
    archives: CheckedArchives = _NO_ARCHIVES,
) -> CIStatusView:
    zip_warnings = archives.export
    mapping_changes = mapping_audit.changes if mapping_audit else ()
    st.subheader("CI context comparison")
    changes = comparison.test_changes()
    view = render_ci_result_summary(
        comparison, changes, mapping_changes=mapping_changes,
        report_fingerprints=report_fingerprints, uploaded_cases=uploaded_cases,
        archives=archives,
    )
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
    head = comparison.bundle.review.head_sha
    prior_skips = supplementary_skip_runs(comparison.previous_manifest, head)
    current_skips = supplementary_skip_runs(comparison.current_manifest, head)

    def skip_detail(test: str) -> dict[str, str]:
        if not prior_skips and not current_skips:
            return {}
        runs = (("Previous", prior_skips.get(test, ())), ("Current", current_skips.get(test, ())))
        return {
            "Other skips on this commit": " · ".join(
                f"{side} {len(ids)}" for side, ids in runs if ids
            ),
            "Skipped runs": " · ".join(
                side + " " + ", ".join(f"`{run}`" for run in ids)
                for side, ids in runs if ids
            ),
        }

    st.table([
        {
            "Expected test": f"`{row.test_id}`",
            "Context change": (
                change_label(row) if row.change == "changed" else _CHANGES[row.change]
            ),
            "Previous criteria": ", ".join(row.previous_criterion_ids),
            "Current criteria": ", ".join(row.current_criterion_ids),
            "Previous result": _result_label(row.previous, row.previous_other_commit_skip_ids),
            "Current result": _result_label(row.current, row.other_commit_skip_ids),
            **skip_detail(row.test_id),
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
                **actions_link_column(row.previous.source_url if row.previous else "", "Previous "),
                **actions_link_column(row.current.source_url if row.current else "", "Current "),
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
        rows = view.reviews
        if view.local_reviews != rows:
            st.caption(
                "This HTML preview excludes local JUnit wording and marker checks. "
                "See Decisions to recheck above for those checks."
            )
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
        if mapping_audit or report_fingerprints or zip_warnings:
            return export_ci_comparison_html(
                value, group_by_requirement=group_by_requirement, mapping_audit=mapping_audit,
                report_fingerprints=report_fingerprints, zip_warnings=zip_warnings,
            )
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
    # Both buttons share the same input checks and expiry. Keep the callback out of note state.
    continuation = guarded(export_ci_continuation)
    st.download_button(
        "Download CI comparison file", data=continuation, file_name=f"{filename}.json",
        help="Keep this file with the saved review to reattach both manifests in a later session.",
        mime="application/octet-stream", key="download_ci_continuation", on_click="ignore",
    )
    if before_note is not None:
        with before_note:
            st.caption(
                "Opening a note closes this comparison and expires its downloads. "
                "Keep the updated file to resume with the new attempt. "
                "Your original comparison file stays unchanged."
            )
            st.download_button(
                "Download updated comparison file",
                data=continuation, file_name=f"{filename}.json", mime="application/octet-stream",
                key="download_updated_ci_before_note", on_click="ignore",
            )
    return view
