"""Keep the decision brief next to the human draft, with no write path."""

from collections.abc import Callable
from functools import partial
from threading import Event

import streamlit as st

from apps.web.check_ideas import ci_rechecks
from apps.web.ci_comparison import CIStatusView
from apps.web.deferred_exports import ExportRenderer, _leased_download
from apps.web.verification_session import offer_question_worksheet
from scopeproof_core.reporting.final_decision import export_final_decision, final_decision_brief
from scopeproof_core.reporting.requirement_timeline import export_requirement_timeline
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES
from scopeproof_core.reviews.decision_inputs import (
    MAX_DECISION_FILES,
    DecisionInputs,
    PreviousCheck,
    RequirementAtDecision,
    earlier_checks,
    earlier_wording,
    locate_decision_inputs,
    traceable_ids,
)
from scopeproof_core.reviews.history_catalog import build_decision_history
from scopeproof_core.schemas.models import ReviewBundle, ReviewState, source_text_sha256
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES
from scopeproof_core.verification.check_ideas import MAX_REPLY_BYTES
from scopeproof_core.verification.decision_brief import DecisionBrief, decision_brief
from scopeproof_core.verification.decision_questions import (
    ASSUMPTIONS,
    QuestionReports,
    challenge_cases,
    challenge_text,
)


def render_decision_brief(
    bundle: ReviewBundle, cid: str, context: str, view: CIStatusView | None, *,
    reviewer: str, prepare: Callable[[ExportRenderer], Callable[[], str]] | None,
) -> None:
    if not st.toggle(
        "Explain this requirement", key=f"decision_brief_{context}_{cid}",
        help="Inspect the saved finding, observations and supplied results beside your own note.",
    ):
        return
    if view and (
        view.source_check_pending or view.pending_rerun or view.previous_warning
        or not view.inputs or any(not item.covers(bundle.review.head_sha) for item in view.inputs)
    ):
        st.info("Finish checking the CI inputs for this commit before opening the brief.")
        return

    def recheck(selected: str) -> str:
        assert view is not None
        row = next((item for item in view.reviews if item.criterion_id == selected), None)
        if not row:
            raise ValueError("Missing CI row.")
        return "\n".join((
            row.input_transition or row.reported_ci, row.evidence,
            ci_rechecks(view, selected, bundle.review.head_sha),
        ))

    try:
        brief = decision_brief(bundle, cid, recheck=recheck if view else None)
    except ValueError:
        st.info("Check the saved analysis, confirmed revision, exact commit and supplied results.")
        return
    st.caption("Local inspection only. The brief excludes your draft and saved reviewer notes.")
    st.code(brief.text(), language=None, wrap_lines=True)
    def cases(*, manual: str | None = None, reply: str | None = None) -> None:
        if prepare is None:
            return
        digests = tuple(i.digest for i in view.inputs) if view else ()
        try:
            menu = challenge_cases(
                bundle, reviewer, brief, context, planned_ci=digests, manual=manual, reply=reply,
            )
        except ValueError:
            st.caption("Case planning requires a supported, open check in this review.")
            return
        if menu.without_cases:
            st.caption(
                "Plan separate checks for sentences without cases · "
                + ", ".join(map(str, menu.without_cases))
            )
        if menu.options or menu.sentences:
            st.caption(menu.guidance)
            offer_question_worksheet(bundle, reviewer, cid, digests, menu, prepare)

    _offer_questions(brief, context, view, cases)


def _offer_questions(
    brief: DecisionBrief, context: str, view: CIStatusView | None, cases: Callable[..., None],
) -> None:
    key = f"{context}_{brief.criterion_id}"
    reports = QuestionReports(
        view.inputs[-1].criteria, view.inputs[0].criteria if len(view.inputs) == 2 else (),
        view.disagreements,
    ) if view else QuestionReports()
    if not st.toggle(
        "Ask a local assistant which assumptions to question", key=f"challenge_{key}",
        help="Preview only the confirmed wording and a context code. ScopeProof sends nothing.",
    ):
        manual = st.selectbox(
            "Question the evidence", ASSUMPTIONS, index=None, key=f"manual_challenge_{key}",
            format_func=str.title, placeholder="Choose an assumption without an assistant",
        )
        if manual:
            st.code(challenge_text(brief, reports, manual=manual), language=None, wrap_lines=True)
            cases(manual=manual)
        return
    st.caption(
        "Check the wording for sensitive details before copying. Use a local assistant with "
        "tools disabled. It can select sentences and topics only. Keep your draft private."
    )
    try:
        prompt = challenge_text(brief, reports, context=context)
        st.code(prompt, language=None, wrap_lines=True)
        raw = st.text_area(
            "Decision questions (JSON)", key=f"challenge_reply_{key}",
            max_chars=MAX_REPLY_BYTES + 1,
        )
        if raw.strip():
            text = challenge_text(brief, reports, context=context, reply=raw)
            st.code(text, language=None, wrap_lines=True)
            cases(reply=raw)
    except ValueError as error:
        st.warning(str(error))


def _show_final_decision(
    state: ReviewState, number: int, reviewer: str, fingerprint: str,
    prepare: Callable[..., Callable[[], str]], review_expired: Event,
) -> None:
    try:
        brief = final_decision_brief(
            state, decision_event=number, expected_state_fingerprint=fingerprint,
        )
    except ValueError:
        st.caption("The original confirmed revision is unavailable for this decision.")
        return
    st.text(brief.heading())
    st.caption("Last decision per requirement before this event, by saved order in its revision.")
    for row in brief.basis:
        st.text(row.label())
    st.text(f"After event {number}")
    for line in brief.follow_up():
        st.text(line)
    st.caption(
        f"{brief.boundary} This private HTML includes requirement wording, recorded actions "
        "and timestamps. Check any selected note for sensitive content before sharing."
    )
    note = None
    if state.resolution_events[number - 1].comment.strip() and st.checkbox(
        f"Include the note for event {number}",
        key=f"final_note_{fingerprint}_{source_text_sha256(reviewer)}_{number}",
    ):
        note = number
    lease = st.session_state["timeline_download_lease"] = Event()
    prepared = prepare(
        partial(
            export_final_decision, decision_event=number,
            expected_state_fingerprint=fingerprint, include_note=note,
        ),
        expired_by_review_change=review_expired.is_set,
    )
    st.download_button(
        "Download final decision brief",
        _leased_download(prepared, lease, "Decision brief expired. Choose the current event."),
        file_name=f"scopeproof-pr-{state.review.pr_number}-decision-{number}.html",
        mime="application/octet-stream", on_click="ignore",
    )


def _show_decision_trace(trace: RequirementAtDecision) -> None:
    label = (
        f"Event {trace.decision_event} · {trace.decision.value.replace('_', ' ')}"
        if trace.decision else "No earlier decision recorded in this revision"
    )
    st.text(
        f"{trace.criterion_id} · {trace.definition.replace('_', ' ')} · {label}\n"
        f"Final event recorded {trace.recorded_at.isoformat()} · "
        f"Analysis commit {trace.head or 'unknown'}"
    )
    if trace.changed_fields:
        st.text("Changed fields · " + ", ".join(trace.changed_fields))
    for report in trace.reports:
        lines = []
        for n, test in enumerate(report.tests, 1):
            rows = [
                f"{name.replace('_', ' ')} rows " + ", ".join(map(str, numbers))
                for name in ("passed", "failed", "skipped", "other_head")
                if (numbers := getattr(test, name))
            ]
            lines.append(
                f"{report.role.title()} #{n} · {test.status.capitalize()} · "
                + (" · ".join(rows) or "No reported result")
            )
        st.text("\n".join(lines) or f"{report.role.title()} · No mapped tests")


def _search_earlier_wording(
    state: ReviewState, cid: str, reviewer: str, key: str, choices: dict[str, PreviousCheck],
) -> None:
    if not st.toggle("Search earlier wording", key=f"search_{key}"):
        return
    revision = st.selectbox(
        "Revision to search", sorted({c.revision for c in choices.values()}, reverse=True),
        key=f"revision_{key}",
    )
    try:
        rules = earlier_wording(state, cid, revision, reviewer)
    except ValueError:
        st.caption("Choose an earlier ID manually. This selection exceeds the search limits.")
        return
    raw = ""
    suggestions = ()
    if reviewer.strip() and st.toggle(
        "Prepare a local rewrite request", key=f"local_rules_{rules.context}",
    ):
        st.caption(
            "Review the current wording and all confirmed requirements in that revision "
            "before copying. Use a local assistant with tools disabled. ScopeProof sends nothing."
        )
        st.code(rules.prompt(), language=None, wrap_lines=True)
        raw = st.text_area(
            "Earlier wording reply", max_chars=MAX_REPLY_BYTES,
            key=f"earlier_reply_{rules.context}",
        )
        if raw:
            try:
                suggestions = rules.read(raw)
            except ValueError as error:
                st.warning(str(error))
    leads = rules.leads(suggestions)
    if not leads:
        st.caption("No sentence leads. Choose an earlier ID manually to inspect the full text.")
        return
    st.caption(
        "Compare complete wording before relying on a sentence match. "
        "Opening a lead replaces only the earlier ID selected for that revision."
    )
    grouped = {}
    for pointer, reason in leads.items():
        other = rules.ids[pointer.requirement - 1]
        grouped.setdefault(other, []).append(rules.describe(pointer, reason))
    for other, descriptions in grouped.items():
        st.text("\n\n".join(descriptions))
        if other == cid:
            st.caption("Already present in the same-ID trace.")
        elif st.button(
            f"Compare revision {revision} · {other}",
            key=f"compare_lead_{rules.context}_{source_text_sha256(raw)}_{other}",
        ):
            keep = [
                label for label in st.session_state.get(key, ())
                if label in choices and choices[label].revision != revision
            ]
            label = next(
                name for name, item in choices.items()
                if item.revision == revision and item.criterion_id == other
            )
            st.session_state[key] = [*keep, label]


def choose_earlier_ids(
    state: ReviewState, key: str, cid: str, reviewer: str,
) -> tuple[tuple[int, str], ...]:
    choices = {item.label(): item for item in earlier_checks(state, cid)}
    if not choices:
        return ()
    matches = [label for label, item in choices.items() if "text" not in item.changed_fields]
    if matches:
        st.caption(
            f"{len(matches)} earlier checks use the same wording under another ID. "
            "Choose one to inspect the earlier decision."
        )
    picker = f"previous_ids_{key}_{cid}"
    _search_earlier_wording(state, cid, reviewer, picker, choices)
    picked = st.multiselect(
        "Compare earlier requirement IDs", list(choices), key=picker,
        help="Choose one other ID per revision. Matching wording cannot establish continuity. "
        "Both decision histories stay separate.",
    )
    rows = [choices[label] for label in picked]
    if len({row.revision for row in rows}) != len(rows):
        raise ValueError("Choose at most one earlier ID per revision.")
    if rows:
        active = {c.criterion_id: c for c in state.criteria_revision.criteria}
        level = active[cid].required_evidence_level.value
        st.text(f"Current · {cid} · {level} · {active[cid].text}")
        prior = {
            b.criteria_revision_number: b for b in state.analysis_history
            if b.review.review_id == state.review.review_id and b.review.can_analyze
        }
        for row in rows:
            old = next(
                c for c in prior[row.revision].criteria if c.criterion_id == row.criterion_id
            )
            st.text(
                f"Revision {row.revision} · {old.criterion_id} · "
                f"{old.required_evidence_level.value} · {old.text}"
            )
            if old.criterion_id in active:
                st.text(f"Current use of {old.criterion_id} · {active[old.criterion_id].text}")
        st.caption(
            "The second trace shows the selected earlier check against the current wording. "
            "Its reports, exceptions and decisions apply only to its original revision."
        )
    return tuple((item.revision, item.criterion_id) for item in rows)


def render_decision_events(result: DecisionInputs, key: str) -> None:
    """Keep the same role, revocation and conflict details in either history view."""
    descriptions = {
        "located": "Cited inputs located",
        "missing_inputs": "Missing original inputs",
        "mapping_sources_required": "Find the original reports or template for changed links",
        "context_mismatch": "Note differs from the saved revision or commit",
        "invalid_reports": "Cited files failed the review or exact commit checks",
        "no_analysis": "No confirmed analysis retained for this decision",
        "no_reference": "No CI fingerprints recorded",
        "edited_reference": "Check the incomplete or repeated fingerprints in the original note",
    }
    events = result.events[::-1]
    if len(events) > 10:
        page = st.selectbox(
            "Final decisions page", range(1, (len(events) + 9) // 10 + 1),
            key=f"decision_files_page_{key}",
        )
        events = events[(page - 1) * 10:page * 10]
    for row in events:
        st.text(
            f"Event {row.event_number} · {row.action} · revision {row.revision} · "
            f"{row.status.value.replace('_', ' ')} · {descriptions[row.lookup]}"
        )
        if row.order_notice:
            st.warning(row.order_notice)
        if row.comparisons:
            st.text("Saved pair · " + ", ".join(f"File {n}" for n in row.comparisons))
        if row.inputs:
            missing = "Use saved pair" if row.comparisons else "Missing"
            st.text("\n".join(
                f"{item.role.title()} · " + (", ".join(f"File {n}" for n in item.files) or missing)
                for item in row.inputs
            ))
        if row.trace:
            _show_decision_trace(row.trace)
        if row.compared:
            st.caption(
                f"Selected historical comparison with current {row.trace.criterion_id}"
            )
            _show_decision_trace(row.compared)
        for warning in row.warnings:
            st.warning(warning)


def _locate_files(
    state: ReviewState, key: str, prepare: Callable[..., Callable[[], str]], review_expired: Event,
    reviewer: str,
) -> None:
    if not any(e.criterion_id is None for e in state.resolution_events) or not st.toggle(
        "Locate files cited by final decisions", key=f"find_decision_files_{key}",
        help="Look across active and retained revisions without attaching files to this review.",
    ):
        return
    uploads = st.file_uploader(
        "Decision CI files", type=["json"], accept_multiple_files=True,
        key=f"decision_inputs_{key}",
        max_upload_size=(MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20,
        help="Choose up to ten original manifests or saved comparisons in any order.",
    )
    if not uploads:
        st.caption(
            "Start with a current requirement to see prior decisions and missing files. "
            "Upload original reports when available. No CI results are assumed."
        )
    if len(uploads) > MAX_DECISION_FILES or any(
        f.size > MAX_CI_CONTINUATION_BYTES for f in uploads
    ):
        st.warning("Choose up to ten original manifests or saved comparisons within their limits.")
        return
    cid = st.selectbox(
        "Trace a requirement across decisions", traceable_ids(state), index=None,
        placeholder="Optional · Select a recorded ID", key=f"decision_trace_{key}",
        help="Compare each revision with the confirmed current definition. Test positions "
        "restart in each file. Missing files or unresolved links hide the affected report rows.",
    )
    if not uploads:
        if not cid:
            return
        if not state.bundle or not state.criteria_revision.confirmed or not any(
            c.criterion_id == cid for c in state.criteria_revision.criteria
        ):
            st.caption("Choose a confirmed current requirement or supply the original files.")
            return
    try:
        checks = choose_earlier_ids(state, key, cid, reviewer) if cid else ()
    except ValueError:
        st.warning("Choose at most one earlier ID per revision.")
        return
    try:
        result = locate_decision_inputs(
            state, tuple(f.getvalue() for f in uploads), criterion_id=cid,
            revision_checks=checks,
        )
        raw = result.export()
    except ValueError:
        st.warning("Check the original files and saved record or inspect individual decisions.")
        return
    st.caption(result.guidance)
    for n, upload in enumerate(uploads, 1):
        st.text(f"File {n} · {upload.name}")
    if result.unreadable:
        st.warning("Invalid or incompatible files · " + ", ".join(map(str, result.unreadable)))
    if result.unreferenced:
        st.text("No matching citation · " + ", ".join(map(str, result.unreferenced)))
    render_decision_events(result, key)
    lease = st.session_state["decision_inputs_lease"] = Event()
    download = prepare(lambda _: raw, expired_by_review_change=review_expired.is_set)
    st.download_button(
        "Download decision file index",
        _leased_download(download, lease, "Decision files changed. Inspect the selection again."),
        file_name="scopeproof-decision-inputs.json", mime="application/json", on_click="ignore",
        help="File positions only. Omits filenames, test IDs, input hashes and note text.",
    )


def render_requirement_timeline(
    state: ReviewState, visible: set[int] | None, reviewer: str, fingerprint: str,
    prepare: Callable[..., Callable[[], str]], review_expired: Event,
) -> None:
    """Offer complete JSON or a focused HTML brief, bound to the current saved view."""
    if visible is None:
        context = f"{fingerprint}_{source_text_sha256(reviewer)}"
        _locate_files(state, context, prepare, review_expired, reviewer)

        def complete(current: ReviewState) -> str:
            catalog = build_decision_history(current, expected_state_fingerprint=fingerprint)
            raw = catalog.model_dump_json() + "\n"
            if len(raw.encode()) > MAX_HANDOFF_BYTES:
                raise ValueError("History exceeds the 1 MiB offline comparison limit.")
            return raw

        lease = st.session_state["history_file_lease"] = Event()
        download = prepare(complete, expired_by_review_change=review_expired.is_set)
        st.download_button(
            "Download decision history JSON",
            _leased_download(download, lease, "History expired. Show all events again."),
            file_name=f"scopeproof-pr-{state.review.pr_number}-decisions.json",
            mime="application/json", on_click="ignore",
            help="Compare two complete exports offline. Includes IDs, dates and evidence "
            "comparisons. Omits reviewer notes. Inspect before sharing. Limit 1 MiB.",
        )
    events = state.resolution_events
    ids = {
        event.criterion_id for i, event in enumerate(events, 1)
        if visible is None or i in visible
    }
    if ids == {None} and len(visible if visible is not None else events) == 1:
        number = next(iter(visible)) if visible else 1
        _show_final_decision(state, number, reviewer, fingerprint, prepare, review_expired)
        return
    if len(ids) != 1 or None in ids:
        st.caption("Filter to one requirement or one final decision event for offline HTML.")
        return
    cid = ids.pop()
    notes = {
        f"Event {i}": i for i, event in enumerate(events, 1)
        if event.criterion_id == cid and event.comment.strip() and (visible is None or i in visible)
    }
    st.caption(
        f"Offline HTML includes all saved decisions for {cid} across revisions, requirement "
        "text and available current evidence, including file paths and test references. "
        "A note may contain private information. Check it before sharing."
    )
    note = None
    if notes:
        selection = st.selectbox(
            "Include one saved note", ["Omit notes", *notes],
            key=f"timeline_{fingerprint}_{source_text_sha256(reviewer)}_{cid}",
        )
        note = notes.get(selection)
    lease = st.session_state["timeline_download_lease"] = Event()
    prepared = prepare(
        partial(
            export_requirement_timeline, criterion_id=cid,
            expected_state_fingerprint=fingerprint, include_note=note,
        ),
        expired_by_review_change=review_expired.is_set,
    )
    st.download_button(
        "Download requirement timeline",
        _leased_download(prepared, lease, "Timeline expired. Use the current selection."),
        file_name=f"scopeproof-pr-{state.review.pr_number}-{cid}-timeline.html",
        mime="application/octet-stream", on_click="ignore",
    )
