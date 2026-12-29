"""Historical CI context for a pending acceptance or revocation note."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

import streamlit as st

from apps.web.ci_source import (
    SourceMatch,
    UploadedCase,
    attempt_source_columns,
    inspect_test_source,
    render_attempt_source_context,
)
from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.presentation import (
    CriterionCoverageRow,
    criterion_coverage_rows,
    linked_verification_level,
    verification_level_label,
)
from scopeproof_core.reporting.ci_comparison import RequirementReview
from scopeproof_core.reporting.ci_snapshot import (
    attempt_outcome_label,
    checked_report_details,
    format_attempt_outcomes,
)
from scopeproof_core.reviews.ci_history import github_actions_link_label
from scopeproof_core.reviews.ci_note import (
    NoteReference,
    attachment_changes,
    check_decision_note,
    check_draft_requirements,
    final_decision_labels,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    CIStatusManifest,
    CITestStatus,
    CriterionCIStatus,
    MappingChange,
    ReportFingerprints,
    changed_links_sha256,
)
from scopeproof_core.reviews.junit_audit import junit_case_mentions, locate_junit_cases
from scopeproof_core.reviews.reference_audit import active_references
from scopeproof_core.reviews.related_source import saved_test_cautions
from scopeproof_core.reviews.resolution_history import (
    MISSING_CANDIDATES,
    OUTSIDE_REVISION,
    SAVED_CASES,
    draft_candidate_changes,
    draft_case_changes,
    resolution_history_rows,
)
from scopeproof_core.schemas.models import (
    EvidenceItem,
    ReviewBundle,
    ReviewState,
    normalized_criteria_sha256,
)

if TYPE_CHECKING:
    from apps.web.ci_comparison import CIStatusView


CHECKED_REPORT_GUIDANCE = (
    "Report SHA-256 identifies the checked XML or JSON for this input. "
    "For opaque IDs, compare the prepared XML. A hash cannot verify the job "
    "or prove a separate execution. Manifest-only rows have no checked report."
)


@dataclass(frozen=True)
class SelectedArchive:
    """Local ZIP digest and summary checks without retaining paths or original XML."""

    run_id: str
    sha256: str
    reported_id: int | None
    xml_checked: bool = False


def archive_columns(archives: tuple[SelectedArchive, ...], run_id: str) -> dict[str, str]:
    if not archives:
        return {}
    selected = next((item for item in archives if item.run_id == run_id), None)
    return {
        "ZIP SHA-256": selected.sha256 if selected else "",
        **({"Job summary XML": "Original XML matches" if selected and selected.xml_checked else ""}
           if any(item.xml_checked for item in archives) else {}),
        "Reported artifact ID": (
            f"#{selected.reported_id}" if selected and selected.reported_id else ""
        ),
    }


@dataclass(frozen=True)
class NoteInput:
    """Only normalized display values, never upload handles, logs or download callbacks."""

    digest: str
    criteria: tuple[CriterionCIStatus, ...]
    runs: tuple[tuple[str, str, str, str], ...]
    checked_reports: tuple[tuple[str, str, str], ...] = ()
    archives: tuple[SelectedArchive, ...] = ()

    @property
    def selection(self) -> tuple[str, tuple[tuple[str, str, int | None, bool], ...]]:
        """Bind session controls to ZIP choices without adding them to saved notes."""
        return self.digest, tuple(
            (a.run_id, a.sha256, a.reported_id, a.xml_checked) for a in self.archives
        )

    def report_columns(self, run_id: str) -> dict[str, str]:
        for run, label, digest in self.checked_reports:
            if run == run_id:
                return {
                    "Checked report": label, "Report SHA-256": digest,
                    **archive_columns(self.archives, run),
                }
        return {"Checked report": "Manifest only", "Report SHA-256": ""}

    def report_rows(self) -> tuple[tuple[str, dict[str, str]], ...]:
        return tuple((commit, json.loads(outcomes)) for _, commit, _, outcomes in self.runs)

    def covers(self, head: str) -> bool:
        return any(commit == head for _, commit, _, _ in self.runs)

    @classmethod
    def capture(
        cls, statuses: list[CriterionCIStatus], manifest: CIStatusManifest, digest: str,
        *, fingerprints: ReportFingerprints | None = None, changes: tuple[MappingChange, ...] = (),
        archives: tuple[SelectedArchive, ...] = (),
    ) -> NoteInput:
        reports = (
            checked_report_details(manifest, digest, fingerprints, changes) if fingerprints else ()
        )
        runs = tuple(
            (run.run_id, run.head_sha, run.source_url, json.dumps(run.outcomes, sort_keys=True))
            for run in manifest.runs
        )
        return cls(digest, tuple(statuses), runs, reports, archives)


@dataclass(frozen=True)
class NoteSnapshot:
    context: tuple[str, str]
    origin: str
    inputs: tuple[NoteInput, ...]
    advisory: str
    notices: tuple[str, ...]
    cross_input_conflicts: frozenset[str]
    reviews: tuple[RequirementReview, ...]
    pending_rerun: bool
    previous_rejected: bool
    refreshed: bool
    mapping_changes: tuple[MappingChange, ...]
    report_context: str | None
    uploaded_cases: tuple[UploadedCase, ...] = ()
    requested_trace: str | None = None

    def reference(self, bundle: ReviewBundle) -> NoteReference:
        return NoteReference.for_inputs(
            bundle, tuple(item.digest for item in self.inputs),
            links_sha256=changed_links_sha256(self.mapping_changes),
        )

    def can_cite(self, head: str) -> bool:
        """An older file can be inspected but cannot stand in for the current input."""
        return bool(self.inputs) and self.inputs[-1].covers(head)


def render_decision_checks(state: ReviewState, view: CIStatusView, context: str) -> None:
    """An explicit historical comparison never displaces feedback on the latest decision."""
    labels = final_decision_labels(state)
    positions = tuple(labels)
    if not positions or view.source_check_pending:
        return
    if view.previous_warning:
        if any(
            NoteReference.from_comment(state.resolution_events[number - 1].comment)
            for number in positions
        ):
            st.caption(
                "Decision note comparison paused. Replace or remove the rejected previous file "
                "to compare saved CI fingerprints."
            )
        return
    inputs = tuple(item.digest for item in view.inputs)
    covers = any(item.covers(state.review.head_sha) for item in view.inputs)
    links = changed_links_sha256(view.mapping_changes)
    latest = check_decision_note(state, inputs, covers_commit=covers, links_sha256=links)
    earlier = {
        number: f"Event {number} · {labels[number].capitalize()}"
        for number in positions[1:]
        if NoteReference.from_comment(state.resolution_events[number - 1].comment)
    }
    latest_comment = state.resolution_events[positions[0] - 1].comment
    if latest.status != "unavailable" or earlier or NoteReference.has_marker(latest_comment):
        st.caption(latest.message)
    if not earlier:
        return
    selected = st.selectbox(
        "Compare an earlier decision note", options=list(earlier), index=None,
        format_func=earlier.__getitem__, key=f"previous_ci_decision_{context}",
        placeholder="Choose a superseded event from this criteria revision",
        help="Only earlier final decisions with one intact fingerprint paragraph are listed.",
    )
    if selected is not None:
        check = check_decision_note(
            state, inputs, covers_commit=covers, decision_event=selected, links_sha256=links,
        )
        st.caption(check.message)


def input_labels(inputs: tuple[NoteInput, ...], *, pending_rerun: bool) -> tuple[str, ...]:
    """A pending attempt is excluded. The last saved input remains the baseline."""
    last = "Baseline" if pending_rerun else "Current"
    return ("Previous", last) if len(inputs) == 2 else (last,)


def insert_note_reference(snapshot: NoteSnapshot, bundle: ReviewBundle) -> None:
    """Stage text only after the current run has revalidated the displayed evidence."""
    if not snapshot.can_cite(bundle.review.head_sha):
        st.warning("No fingerprints were added. Check the tested commit in the current report.")
        return
    reference = snapshot.reference(bundle)
    draft = st.session_state["final_acceptance_note"]
    if NoteReference.from_comment(draft.strip()) == reference:
        st.caption("The draft already contains these CI fingerprints.")
        return
    # Use the same parser as saved history. An older or edited paragraph must
    # stay under reviewer control, even when the new text would be valid alone.
    text = reference.text()
    if snapshot.pending_rerun:
        # Keep the fingerprint paragraph readable by earlier versions.
        text = "Saved CI baseline only. Pending rerun excluded.\n\n" + text
    elif snapshot.previous_rejected:
        text = "Current CI input only. Rejected previous input excluded.\n\n" + text
    if NoteReference.from_comment(f"{draft}\n\n{text}") != reference:
        st.warning(
            "No fingerprints were added. The draft already mentions historical CI inputs. "
            "Keep the existing text or remove its fingerprint paragraph before inserting "
            "the displayed inputs."
        )
        return
    updated = f"{draft}\n\n{text}" if draft else text
    _stage_note_edit(snapshot, draft, updated, text)


def _stage_note_edit(snapshot: NoteSnapshot, draft: str, updated: str, block: str) -> None:
    # The editor has already rendered. Apply once, to the exact submitted draft only.
    st.session_state["ci_note_insert"] = (
        snapshot.context, draft, updated, sha256(block.encode()).hexdigest(),
    )
    st.rerun()


def offer_note_replacement(snapshot: NoteSnapshot, bundle: ReviewBundle) -> None:
    """Replace only an intact, unqualified paragraph generated for this same draft."""
    if (
        not snapshot.refreshed or snapshot.pending_rerun or snapshot.previous_rejected
        or not snapshot.can_cite(bundle.review.head_sha)
    ):
        return
    draft = st.session_state["final_acceptance_note"]
    prior = NoteReference.from_comment(draft.strip())
    if prior is None:
        return
    block = prior.text()
    token = sha256(block.encode()).hexdigest()
    # A pending or rejected input qualifier is part of the original insertion.
    # Its digest cannot match a bare paragraph. Leave those notes to the reviewer.
    if token != st.session_state.get("ci_note_block_digest") or block not in draft:
        return
    current = snapshot.reference(bundle)
    if prior == current or prior != NoteReference.for_inputs(
        bundle, prior.inputs, links_sha256=prior.links_sha256,
    ):
        return
    if prior.links_sha256 and not current.links_sha256:
        st.caption("Check the original test links before removing their fingerprint manually.")
        return
    identity = json.dumps((snapshot.context, snapshot.origin, token, current.text()))
    if st.form_submit_button(
        "Replace draft fingerprints with refreshed inputs",
        key=f"replace_ci_note_{sha256(identity.encode()).hexdigest()}",
        help="Replace only the previous fingerprint paragraph. Review your note before saving.",
    ):
        updated = draft.replace(block, current.text(), 1)
        _stage_note_edit(snapshot, draft, updated, current.text())


def apply_note_reference(context: tuple[str, str]) -> None:
    pending = st.session_state.pop("ci_note_insert", None)
    if pending is None:
        return
    expected, original, updated, token = pending
    if expected == context and original == st.session_state.get("final_acceptance_note"):
        st.session_state["final_acceptance_note"] = updated
        st.session_state["ci_note_block_digest"] = token


def invalidate_note_evidence() -> None:
    """Drop the prior projection before a simultaneous note click can hide its inputs."""
    st.session_state.pop("ci_note_snapshot", None)


def ci_input_identity(view: CIStatusView | None) -> tuple[object, ...] | None:
    """Keep queue navigation, note opening and refresh bound to the same displayed evidence."""
    if view is None:
        return None
    return (
        tuple(item.selection for item in view.inputs), view.report_context,
        changed_links_sha256(view.mapping_changes), view.archive_warnings,
        view.pending_rerun, view.previous_warning,
        view.pending_sources.mismatches if view.pending_sources else None,
        tuple((case.test_id, case.evidence_ids, case.function_only, case.cautions, case.markers)
              for case in view.uploaded_cases),
    )


def decision_input_fingerprint(view: CIStatusView | None) -> str:
    """Bind a pending click to the CI context visible beside the decision."""
    origin = st.session_state.get("ci_note_origin")
    return sha256(json.dumps((origin, ci_input_identity(view))).encode()).hexdigest()


def evidence_for_note(
    view: CIStatusView | None, *, context: tuple[str, str], editing: bool, available: bool,
    requested_trace: str | None = None,
) -> NoteSnapshot | None:
    """Keep the last explicitly opened or refreshed projection for this exact note."""
    prior = st.session_state.pop("ci_note_snapshot", None)
    origin = st.session_state.get("ci_note_origin")
    if not available or not origin or (view and view.source_check_pending):
        return None
    if editing:
        if prior is None or prior.context != context or prior.origin != origin:
            return None
        # Resume hides the uploader and preparation retains its confirmation fingerprint.
        # Direct inputs remain mounted, including configured files that may change on disk.
        if view is None:
            if origin != "saved" and not origin.startswith("prepared:"):
                return None
        elif (
            view.mapping_changes != prior.mapping_changes
            or view.report_context != prior.report_context
            or view.uploaded_cases != prior.uploaded_cases
            or view.pending_rerun != prior.pending_rerun
            or bool(view.previous_warning) != prior.previous_rejected
            or tuple(i.selection for i in view.inputs) != tuple(i.selection for i in prior.inputs)
        ):
            return None
        st.session_state["ci_note_snapshot"] = prior
        return prior
    if view and view.inputs:
        st.session_state["ci_note_snapshot"] = _capture(
            view, context, origin, refreshed=False, requested_trace=requested_trace,
        )
    return None


def cross_input_conflicts(view: CIStatusView) -> frozenset[str]:
    """Only tests with disputed observations on both sides need a cross-input warning."""
    return (
        frozenset(item.test_id for item in view.disagreements if item.side == "previous")
        & frozenset(item.test_id for item in view.disagreements if item.side == "current")
    )


def reported_test_reason(test: CITestStatus | None, conflicts: frozenset[str]) -> str:
    if test is None:
        return "Check the missing mapping"
    if test.test_id in conflicts:
        return test.reason + " Conflicting results across inputs."
    return test.reason


def _capture(
    view: CIStatusView, context: tuple[str, str], origin: str, *, refreshed: bool,
    requested_trace: str | None = None,
) -> NoteSnapshot:
    notices = (
        *view.archive_warnings, *view.report_warnings,
        *view.history.source_warnings, *view.history.previous_sources,
        *view.history.job_changes, *view.history.gaps, view.history.guidance,
        view.mapping_warning,
        "Pending rerun excluded. Only saved inputs are shown." if view.pending_rerun else "",
        *(f"{row.test_id} · Earlier failure without a retest · {row.missing_retest}"
          for row in view.missing_retests),
    )
    return NoteSnapshot(
        context, origin, view.inputs, view.review_advisory,
        tuple(dict.fromkeys(filter(None, notices))),
        cross_input_conflicts(view),
        reviews=view.local_reviews, pending_rerun=view.pending_rerun,
        previous_rejected=bool(view.previous_warning), refreshed=refreshed,
        mapping_changes=view.mapping_changes, report_context=view.report_context,
        uploaded_cases=view.uploaded_cases, requested_trace=requested_trace,
    )


def offer_note_refresh(
    view: CIStatusView, context: tuple[str, str], head: str, *, initial: bool,
) -> None:
    """Submit the draft together with an explicit request for the displayed manifests."""
    origin = st.session_state.get("ci_note_origin", "")
    if (
        not (
            origin in {"manual", "local"}
            or origin.startswith(("prepared:", "draft-pair:", "returned:"))
        )
        or view.source_check_pending or view.pending_rerun or view.previous_warning
        or not view.inputs or not view.inputs[-1].covers(head)
    ):
        return
    # A delayed click cannot bind a replacement file or another reviewer's inputs.
    identity = json.dumps((context, origin, initial, ci_input_identity(view)))
    if st.form_submit_button(
        "Inspect CI evidence with this draft" if initial else "Refresh CI evidence for this draft",
        key=f"refresh_ci_note_{sha256(identity.encode()).hexdigest()}",
        help="Inspect the manifests now shown under Verification. Your text stays unchanged.",
    ):
        st.session_state["ci_note_snapshot"] = _capture(view, context, origin, refreshed=True)
        st.rerun()


def actions_link_column(url: str, prefix: str = "") -> dict[str, str]:
    """Keep the original source link and omit empty columns for non-Actions reports."""
    label = github_actions_link_label(url)
    return {prefix + "GitHub Actions link": label} if label else {}


def attempt_outcomes(
    source: NoteInput, head: str, *, criterion_id: str | None = None,
) -> dict[str, str]:
    """Show each supplied row, including skips and omissions outside the effective result."""
    test_ids = {
        test.test_id for row in source.criteria
        if criterion_id is None or row.criterion_id == criterion_id
        for test in row.tests
    }
    return format_attempt_outcomes(test_ids, head, source.report_rows())


def render_rechecks(
    rechecks: tuple[RequirementReview, ...], *, pending_rerun: bool,
) -> None:
    """Use the same recorded decision and supplied results in live and historical views."""
    rows = []
    for row in rechecks:
        values = {"Requirement": row.criterion_id, "Decision to recheck": row.decision}
        if row.previous_ci is not None:
            values["Previous input"] = row.previous_ci
        values["Baseline input" if pending_rerun else "Current input"] = row.reported_ci
        if row.previous_ci is not None:
            values["Test changes"] = row.test_changes
        values["Next action"] = row.next_action
        rows.append(values)
    st.dataframe(rows, hide_index=True)


def selected_locations(bundle: ReviewBundle) -> dict[str, list[str]]:
    """Show active static locations from the validated review without copying note text."""
    locations: dict[str, list[str]] = {}
    for item in active_references(bundle):
        locations.setdefault(item.criterion_id, []).append(
            f"{item.evidence_type.value.title()} · {item.file_path}:L{item.line_number} · "
            f"{item.reference_id}"
        )
    return locations


def _candidate_location(item: EvidenceItem) -> str:
    lines = f"L{item.line_start}"
    if item.line_end != item.line_start:
        lines += f"-L{item.line_end}"
    return f"{item.file_path}:{lines}"


def _render_note_requirements(
    snapshot: NoteSnapshot, bundle: ReviewBundle, coverage: list[CriterionCoverageRow],
) -> None:
    """Show each requirement once, even when many tests or both inputs cite it."""
    checks = {row.criterion_id: row.next_action for row in snapshot.reviews}
    show_contradictions = any(item.contradictions for item in bundle.findings)
    findings = {item.criterion_id: item for item in bundle.findings}
    required = {item.criterion_id: item.required_evidence_level for item in bundle.criteria}
    linked = {r.criterion_id: linked_verification_level(r) for r in bundle.resolutions}
    selected = selected_locations(bundle)
    citations = {}
    for item in bundle.evidence:
        citations[item.evidence_id] = (
            f"{item.evidence_type.value.title()} · {_candidate_location(item)} · {item.evidence_id}"
        )
    rows = []
    for criterion in coverage:
        cid = criterion.criterion_id
        finding = findings[cid]
        rows.append({
            "Criterion": cid,
            "Confirmed requirement": criterion.criterion_text,
            "Recorded decision": criterion.reviewer_decision,
            "Required evidence": required[cid].value,
            "Candidate evidence level": finding.evidence_level.value,
            "Recorded verification level": (
                verification_level_label(linked.get(cid), required[cid]) or "No linked verification"
            ),
            "Outstanding evidence": " · ".join(finding.missing_evidence) or "No gap listed",
            "Reviewer check": checks.get(cid, finding.recommended_action),
            "Candidate citations": "\n".join(
                citations[eid] for eid in finding.evidence_ids
            ) or "No candidate cited",
        })
        if show_contradictions:
            rows[-1]["Recorded contradictions"] = "\n".join(finding.contradictions)
        if bundle.reviewer_selected_references:
            rows[-1]["Reviewer-selected context"] = (
                "\n".join(selected.get(cid, ())) or "No active selection"
            )
    if selected:
        st.caption(
            "Active reviewer selections provide context only. They leave evidence gaps "
            "and the gate unchanged."
        )
    st.caption(
        "Confirmed requirements · Candidate citations are for inspection. "
        "Implementation and test source lines do not establish execution. "
        "Recorded verification comes from the current decision's linked runtime record. "
        "Reported CI results do not change that level."
    )
    st.dataframe(rows, hide_index=True)


def render_mapping_changes(changes: tuple[MappingChange, ...]) -> None:
    if not changes:
        return
    st.caption(
        "Changed test links · Compare each supplied assignment with the selected links. "
        "Prepared manifests use the selected links. Reassigning a test cannot change its result."
    )
    st.dataframe([
        {
            "Mapping source": change.run_id or "Mapping template",
            "Test": change.test_id,
            "Reported result": change.result_label,
            "Supplied links": ", ".join(change.declared),
            "Selected links": ", ".join(change.selected),
            "Link source SHA-256": change.source_sha256,
        }
        for change in changes
    ], hide_index=True)


def _note_view_key(snapshot: NoteSnapshot) -> str:
    identity = json.dumps((
        snapshot.context, snapshot.origin, [s.selection for s in snapshot.inputs],
        changed_links_sha256(snapshot.mapping_changes), snapshot.pending_rerun,
        snapshot.previous_rejected, snapshot.refreshed, snapshot.report_context,
        snapshot.requested_trace,
    ))
    return sha256(identity.encode()).hexdigest()


def render_local_decisions(bundle: ReviewBundle, criterion_id: str) -> None:
    """Keep local history off the shared CI comparison and out of the decision form."""
    state = st.session_state.get("review_state")
    if not isinstance(state, ReviewState) or not state.resolution_events:
        return
    try:
        validated = validated_review_state(state)
    except ValueError:
        return
    if validated.bundle != bundle:
        return
    rows = resolution_history_rows(validated, active_criterion_id=criterion_id)
    for index, (position, event, fields) in enumerate(rows):
        if index == 0:
            st.caption(
                "Local review history in recorded order. Decisions cannot establish CI results. "
                "Reviewer names and timestamps are self-reported."
            )
        details = dict(fields)
        with st.container(border=True):
            st.text(
                f"Event {position} · {details['Event status']} · {criterion_id} · "
                f"revision {event.criteria_revision_number} · {details['Recorded outcome']}"
            )
            st.text(f"{event.reviewer} · {details['Recorded at (as recorded)']}")
            st.text(f"Reviewer note · {details['Reviewer note']}")
            for label, value in fields:
                if label.startswith(("Changes since event", "Observation comparison")) or label in (
                    OUTSIDE_REVISION, MISSING_CANDIDATES, SAVED_CASES,
                ):
                    st.text(f"{label} · {value}")


def _show_draft_citations(bundle: ReviewBundle, criterion: str) -> None:
    finding = next(item for item in bundle.findings if item.criterion_id == criterion)
    if not finding.evidence_ids:
        st.caption(f"No candidate source cited for {criterion}. Check the outstanding evidence.")
        return
    st.caption(
        f"Static candidates for {criterion} · These lines cannot establish execution "
        "or confirm a test mapping."
    )
    evidence = {item.evidence_id: item for item in bundle.evidence}
    for eid in finding.evidence_ids:
        item = evidence[eid]
        with st.container(border=True):
            st.text(
                f"{item.evidence_type.value.title()} · {eid} · {item.file_path} · "
                f"lines {item.line_start}-{item.line_end} · {item.evidence_level.value}"
            )
            st.code(item.excerpt, language=None, wrap_lines=True)
            st.text(item.relevance_reason)
            for caution in saved_test_cautions(item):
                st.warning(caution)
            for limitation in item.limitations:
                st.text(f"Limitation · {limitation}")


def choose_note_test(snapshot: NoteSnapshot) -> str | None:
    """Submit the selection with the draft text, using only the validated note snapshot."""
    options = sorted({
        test.test_id for source in snapshot.inputs for row in source.criteria for test in row.tests
    })
    if not options:
        return None
    initial = snapshot.requested_trace
    selected = st.selectbox(
        "Trace a test in this draft", options,
        index=options.index(initial) if initial is not None and initial in options else None,
        placeholder="Optional · Choose a test, then use Keep draft in this session",
        key=f"trace_note_{_note_view_key(snapshot)}",
        help="See every supplied attempt for this test without recording a decision.",
    )
    return selected if selected in options else None


def render_reassigned_conflicts(
    inputs: tuple[NoteInput, ...], sides: tuple[str, ...], conflicts: frozenset[str],
    cid: str, head: str, *, key: str, show_reports: bool = True,
) -> None:
    """Keep both sides of a dispute visible without adding a test to the selected mapping."""
    if len(inputs) != 2 or not conflicts:
        return
    selected = [
        {test.test_id for row in source.criteria if row.criterion_id == cid for test in row.tests}
        for source in inputs
    ]
    changed = (selected[0] ^ selected[1]) & conflicts
    if not changed:
        return
    rows = []
    for side, source, linked in zip(sides, inputs, selected, strict=True):
        missing = changed - linked
        if not missing:
            continue
        positions: dict[str, list[str]] = {}
        for row in source.criteria:
            for n, test in enumerate(row.tests, 1):
                if test.test_id in missing:
                    positions.setdefault(test.test_id, []).append(f"{row.criterion_id} #{n}")
        for number, (run, commit, url, raw) in enumerate(source.runs, 1):
            if commit != head:
                continue
            outcomes = json.loads(raw)
            report = source.report_columns(run) if show_reports and source.checked_reports else {}
            for test_id, labels in positions.items():
                outcome = outcomes.get(test_id)
                if outcome not in {"passed", "failed"}:
                    continue
                rows.append({
                    "Reassigned test": test_id, "Input": side,
                    "Mapped elsewhere": ", ".join(labels),
                    "Reported result": CI_STATUS_LABELS[outcome], "Report row": number,
                    "Run ID": run, **actions_link_column(url), **report,
                    "Reported commit": commit, "Source": url,
                })
    if rows:
        st.caption(
            f"Conflicting reports for tests linked elsewhere in the indicated input. "
            f"These rows do not supply a mapping to {cid}. Check both assignments."
        )
        st.dataframe(rows, hide_index=True, key=f"reassigned_{key}")


def _render_note_test_trace(
    snapshot: NoteSnapshot, bundle: ReviewBundle, selected: str,
    coverage: list[CriterionCoverageRow], sources: dict[str, SourceMatch],
) -> None:
    st.text(f"Last submitted test · {selected}")
    st.caption(
        "Historical CI snapshot for this draft. Report rows are in file order. "
        "This trace includes every linked requirement regardless of the table filter."
    )
    rows = []
    positions: dict[str, dict[str, str]] = {}
    sides = input_labels(snapshot.inputs, pending_rerun=snapshot.pending_rerun)
    for side, source in zip(sides, snapshot.inputs, strict=True):
        links = {}
        # Links and their one-based positions exist independently of supplied runs.
        for row in source.criteria:
            cid = row.criterion_id
            for position, case in enumerate(row.tests, 1):
                if case.test_id == selected:
                    positions.setdefault(cid, {})[side] = f"{cid} #{position}"
                    links[cid] = case
                    break
        # Each criterion uses the same test projection for this input.
        test = next(iter(links.values()), None)
        if test:
            reason = reported_test_reason(test, snapshot.cross_input_conflicts)
            st.text(f"{side} · {CI_STATUS_LABELS[test.status]} · {reason}")
        else:
            st.text(f"{side} · Test not mapped in this input.")
        for number, (run, commit, url, outcomes) in enumerate(source.runs, 1):
            result = attempt_outcome_label(
                bundle.review.head_sha, commit, json.loads(outcomes).get(selected),
            ) if test else "Test not mapped"
            rows.append({
                "Input": side, "Report row": number, "Traced attempt": run,
                **source.report_columns(run),
                "Reported result": result, "Requirements": ", ".join(links) or "None",
                **actions_link_column(url), "Reported commit": commit, "Source": url,
            })
    if positions:
        checks = {item.criterion_id: item.recommended_action for item in bundle.findings}
        checks.update({item.criterion_id: item.next_action for item in snapshot.reviews})
        st.caption(
            "Each number shows the position of this test under the requirement in that input. "
            "A mapping alone cannot establish execution."
        )
        st.dataframe([
            {
                "Traced requirement": row.criterion_id,
                "Confirmed wording": row.criterion_text,
                **{
                    f"{side} mapping": positions[row.criterion_id].get(side, "Not mapped")
                    for side in sides
                },
                "Recorded decision": row.reviewer_decision,
                "Reviewer check": checks[row.criterion_id],
                **attempt_source_columns(sources, selected, row.criterion_id),
            }
            for row in coverage if row.criterion_id in positions
        ], hide_index=True)
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.caption("No run outcomes supplied.")
    inspect_test_source(
        bundle, [selected], uploaded=snapshot.uploaded_cases,
        trace_key=f"draft_{_note_view_key(snapshot)}",
    )


def _render_draft_cases(bundle: ReviewBundle, draft: str, state: ReviewState | None) -> None:
    mentions = junit_case_mentions(draft)
    found = locate_junit_cases(bundle, mentions[:20])
    if not found:
        return
    st.caption(
        "Saved JUnit case IDs are local to one import. Check the import ID, artifact "
        "and assignment before citing a result. These are externally reported outcomes."
    )
    if state is not None and state.bundle == bundle:
        for change in draft_case_changes(state, found):
            st.text(change)
    if len(mentions) > len(found):
        st.caption(f"Showing the first {len(found)} of {len(mentions)} distinct case IDs.")
    reused = [key for key, cases in found.items() if len(cases) > 1]
    missing = [key for key, cases in found.items() if not cases]
    if reused:
        st.text("Multiple imports contain these IDs · " + ", ".join(reused))
    if missing:
        st.text("No saved case in this revision · " + ", ".join(missing))
    rows = [
        {
            "JUnit case ID in draft": key,
            "Import ID": case.import_id,
            "Current link": (case.criterion_id or "Unassigned") if case.active
            else "Withdrawn · historical only",
            "Reported result": case.status.value,
            "Report check": case.report_check,
            "Artifact SHA-256": case.artifact_sha256,
        }
        for key, cases in found.items() for case in cases
    ]
    if rows:
        st.dataframe(rows, hide_index=True)


def render_draft_references(
    bundle: ReviewBundle, context: tuple[str, str], snapshot: NoteSnapshot | None,
    *, saved_checks: tuple[str, ...], state: ReviewState | None,
) -> str | None:
    """Return a session token only for an unresolved warning shown to this reviewer."""
    draft = st.session_state.get("final_acceptance_note", "")
    _render_draft_cases(bundle, draft, state)
    rechecks = tuple(
        row.criterion_id for row in snapshot.reviews if row.recheck
    ) if snapshot else ()
    check = check_draft_requirements(bundle, draft, (*rechecks, *saved_checks))
    if check.outside_revision or check.unnamed_rechecks:
        st.caption(
            "Draft reference check · Current session text. "
            "Naming a requirement leaves the recheck open."
        )
        if check.outside_revision:
            st.text("IDs outside this criteria revision · " + ", ".join(check.outside_revision))
        unnamed = set(check.unnamed_rechecks)
        if saved := [cid for cid in saved_checks if cid in unnamed]:
            st.text("Saved JUnit checks not named in the draft · " + ", ".join(saved))
            st.caption("Inspect Saved JUnit results above for the active assignments and outcomes.")
        supplied = [cid for cid in rechecks if cid in unnamed]
        if supplied and snapshot:
            moment = "at the last draft refresh" if snapshot.refreshed else "when this note opened"
            st.text("Rechecks not named in the draft · " + ", ".join(supplied))
            st.caption(f"See Rechecks {moment} below for the suggested checks.")
    if check.missing_candidates:
        missing = ", ".join(check.missing_candidates)
        st.text("Candidate IDs absent from current findings · " + missing)
    if check.candidate_ids:
        st.caption(
            "Candidate IDs can be reused across analyses. Check the current locations "
            "against the intended revision. These references cannot establish execution."
        )
        if state is not None and state.bundle == bundle:
            for change in draft_candidate_changes(state, check.candidate_ids):
                st.text(change)
        cited = {item.evidence_id: item for item in bundle.evidence}
        st.dataframe([
            {
                "Candidate ID in draft": item.evidence_id,
                "Current requirement": item.criterion_id,
                "Candidate type": item.evidence_type.value.title(),
                "Current location": _candidate_location(item),
                "Current commit": item.commit_sha,
            }
            for item in (cited[eid] for eid in check.candidate_ids)
        ], hide_index=True)
    if not NoteReference.has_marker(draft):
        return None
    prior = NoteReference.from_comment(draft.strip())
    if prior is None:
        st.warning(
            "Draft CI fingerprints could not be read. Check for a partial or repeated "
            "paragraph before saving."
        )
        identity = draft
    elif snapshot is None:
        changed = prior.review_differences(
            bundle.review.head_sha, bundle.criteria_revision_number,
            normalized_criteria_sha256(bundle.criteria),
        )
        detail = " Differing review fields · " + ", ".join(changed) + "." if changed else ""
        st.warning(
            "No CI snapshot is attached to this draft. The input hashes are unchecked."
            + detail + " Compare the original reports before relying on these references."
        )
        identity = prior.text()
    else:
        current = snapshot.reference(bundle)
        covers = snapshot.can_cite(bundle.review.head_sha)
        detail, action = attachment_changes(prior, current, covers_commit=covers)
        if detail:
            st.warning(
                f"Draft CI fingerprints differ from the displayed evidence · {detail}. "
                + (f"{action} " if action else "")
                + "Keep earlier inputs for history or update the paragraph before saving."
            )
        elif not covers:
            st.warning(
                "Draft CI fingerprints identify the attached files. The current input has "
                "no run for this commit. Keep these references only for historical context."
            )
        else:
            return None
        identity = prior.text()
    evidence = (
        snapshot.origin, snapshot.report_context, tuple(item.digest for item in snapshot.inputs),
        changed_links_sha256(snapshot.mapping_changes),
    ) if snapshot else None
    return sha256(json.dumps((context, evidence, identity)).encode()).hexdigest()


def render_note_evidence(
    snapshot: NoteSnapshot, bundle: ReviewBundle, *, traced_test: str | None = None,
) -> None:
    moment = "at the last draft refresh" if snapshot.refreshed else "when this note opened"
    if not snapshot.can_cite(bundle.review.head_sha):
        st.warning(
            "No supplied run covers the reviewed commit. Inspect this file for context. "
            "To insert fingerprints, supply a report for the reviewed commit and refresh the draft."
        )
    if snapshot.advisory:
        st.warning(f"CI shown {moment} · {snapshot.advisory}")
    rechecks = tuple(row for row in snapshot.reviews if row.recheck)
    heading = (
        "Inspect refreshed CI evidence for this draft" if snapshot.refreshed
        else "Inspect CI evidence from when this note opened"
    )
    with st.expander(heading):
        st.caption(
            "Historical CI evidence · Read-only results supplied for this review. "
            "These reports cannot verify runtime behavior or grant acceptance."
        )
        st.text(f"Reviewed commit · {bundle.review.head_sha}")
        st.text(f"Criteria revision · {bundle.criteria_revision_number} · "
                f"SHA-256 {normalized_criteria_sha256(bundle.criteria)}")
        for notice in snapshot.notices:
            st.text(notice)
        render_mapping_changes(snapshot.mapping_changes)
        if snapshot.mapping_changes:
            st.text(f"Changed links SHA-256 · {changed_links_sha256(snapshot.mapping_changes)}")
        if rechecks:
            st.caption(f"Rechecks {moment}")
            render_rechecks(rechecks, pending_rerun=snapshot.pending_rerun)
        coverage = criterion_coverage_rows(bundle)
        focus = st.selectbox(
            "Inspect a requirement in this draft", [row.criterion_id for row in coverage],
            index=None, placeholder="All requirements and mapped tests",
            key=f"draft_requirement_{_note_view_key(snapshot)}",
            help="Choose an ID to compare its test mappings, cited lines and local decision "
            "history. Clear the selection to restore all requirements.",
        )
        visible = coverage
        if focus:
            st.caption(
                f"Showing {focus} in the requirement and test tables. Rechecks, run details "
                "and any separate test trace still cover their original scope."
            )
            visible = [row for row in coverage if row.criterion_id == focus]
        _render_note_requirements(snapshot, bundle, visible)
        requirements = {item.criterion_id: item for item in bundle.criteria}
        decisions = {r.criterion_id: r.reviewer_decision for r in coverage}
        tests, runs = [], []
        sources = render_attempt_source_context(bundle, snapshot.uploaded_cases)
        sides = input_labels(snapshot.inputs, pending_rerun=snapshot.pending_rerun)
        for side, source in zip(sides, snapshot.inputs, strict=True):
            st.text(f"{side} input SHA-256 · {source.digest}")
            attempts = attempt_outcomes(source, bundle.review.head_sha)
            for row in source.criteria:
                cid = row.criterion_id
                if focus and cid != focus:
                    continue
                for position, test in enumerate(row.tests or (None,), 1):
                    tests.append({
                        "Criterion": cid,
                        "Input": side,
                        "Mapping position": f"{cid} #{position}" if test else "",
                        "Cited test": test.test_id if test else "No test mapped",
                        "Result": CI_STATUS_LABELS[test.status] if test else "Unknown",
                        "Review": reported_test_reason(test, snapshot.cross_input_conflicts),
                        "Attempts": ", ".join(test.run_ids) if test else "",
                        "Attempt outcomes": attempts[test.test_id] if test else "",
                        "Recorded decision": decisions[cid],
                        "Required evidence": requirements[cid].required_evidence_level.value,
                        **attempt_source_columns(sources, test.test_id if test else None, cid),
                    })
            for number, (run, commit, url, outcomes) in enumerate(source.runs, 1):
                runs.append({
                    "Input": side, "Report row": number, "Cited attempt": run,
                    **source.report_columns(run),
                    **actions_link_column(url),
                    "Reported commit": commit, "Source": url, "Reported outcomes": outcomes,
                })
        st.caption(
            "Result summarizes each supplied input. Attempt outcomes use the numbered report "
            "rows below, in file order. A missing result or skip cannot erase an earlier result."
        )
        st.dataframe(tests, hide_index=True)
        if focus:
            render_reassigned_conflicts(
                snapshot.inputs, sides, snapshot.cross_input_conflicts, focus,
                bundle.review.head_sha, key=f"draft_{_note_view_key(snapshot)}_{focus}",
            )
            render_local_decisions(bundle, focus)
            _show_draft_citations(bundle, focus)
        if runs:
            if any(item.checked_reports for item in snapshot.inputs):
                st.caption(CHECKED_REPORT_GUIDANCE)
            if any(item.archives for item in snapshot.inputs):
                st.caption(
                    "ZIP SHA-256 identifies the uploaded archive. Reported artifact IDs come "
                    "from pasted job summaries. Check the original job for the tested commit."
                )
            st.dataframe(runs, hide_index=True)
        else:
            st.caption("No run outcomes supplied.")
    if traced_test:
        _render_note_test_trace(snapshot, bundle, traced_test, coverage, sources)
