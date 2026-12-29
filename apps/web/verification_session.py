"""A guarded handoff between an open check and the existing manual observation form."""

from collections.abc import Callable
from hashlib import sha256
from threading import Event

import streamlit as st

from apps.web.ci_comparison import CIStatusView
from apps.web.ci_discovery import render_recovery_lookup
from apps.web.criteria_comparison import DefinitionBaseline
from apps.web.deferred_exports import DeferredExportUnavailable, ExportRenderer, _leased_download
from apps.web.replan_wording import offer_wording_leads
from apps.web.review_queue import render_plan_attempts
from apps.web.session_capture import prepared_observations, start_capture
from apps.web.view_models import EXTERNAL_VERIFICATION_LABEL
from scopeproof_core.reviews.comparison import ReviewComparison
from scopeproof_core.schemas.models import ReviewBundle
from scopeproof_core.verification.check_ideas import MAX_REPLY_BYTES, CheckIdea
from scopeproof_core.verification.decision_questions import ChallengeCases
from scopeproof_core.verification.interaction_guide import InteractionGuide
from scopeproof_core.verification.interactions import (
    QUESTIONS,
    Pair,
    interaction_menu,
    interaction_request,
)
from scopeproof_core.verification.plan import VerificationPlan, verification_plans
from scopeproof_core.verification.reassessment import recheck_brief
from scopeproof_core.verification.recovery import recovery_checklist
from scopeproof_core.verification.related_checks import related_checks
from scopeproof_core.verification.session import (
    MAX_CHECKS,
    MAX_SESSION_BYTES,
    ObservationDraft,
    ScenarioMenu,
    SessionContextChanged,
    export_session,
    read_sheet,
    replan_session,
    review_session,
    session_context,
)
from scopeproof_core.verification.session_ideas import SessionIdeaRequest, compare_question


def retire_session_download() -> None:
    if "ci_recovery_lease" not in st.session_state:
        st.session_state.pop("recovery_attempt", None)
    for name in (
        "verification_session_lease", "fresh_session_lease", "observation_download",
        "ci_recovery_lease", "unfinished_session_lease", "interaction_lease",
        "question_sheet_lease", "workbook_receipt_lease", "sheet_receipt_lease",
    ):
        lease = st.session_state.pop(name, None)
        if lease is not None:
            lease.set()


def _offer_rechecks(
    bundle: ReviewBundle, comparisons: tuple[ReviewComparison | DefinitionBaseline, ...],
    context: str, start_from: ReviewComparison | DefinitionBaseline | None,
) -> None:
    for index, comparison in enumerate(comparisons):
        try:
            brief = (
                recheck_brief(
                    bundle, comparison.diff, earlier_decisions=comparison.historical_decisions,
                )
                if isinstance(comparison, DefinitionBaseline)
                else recheck_brief(bundle, comparison)
            )
        except ValueError:
            st.warning("Reopen the selected comparison before planning checks from changes.")
            continue
        st.markdown("**Plan from changes**")
        st.text(
            f"Baseline {brief.previous_review_id} · Revision {brief.previous_revision} · "
            f"{brief.previous_head}"
        )
        st.caption(brief.guidance)
        for lead in brief.wording_leads:
            st.text(lead.summary())
        if not brief.changes:
            st.caption("No changed requirements identified in this comparison.")
        for row in brief.changes:
            decision = ""
            if row.previous_decision:
                label = row.previous_decision.value.replace("_", " ").capitalize()
                source = (
                    "Earlier definition only" if brief.scope == "requirements_only"
                    else "Baseline decision"
                )
                decision = f" · {source} · {label}"
            if row.current_decision:
                label = row.current_decision.value.replace("_", " ").capitalize()
                decision += f" · Current decision · {label}"
            st.text(
                f"{row.criterion_id} · {row.disposition}{decision}\n" + " · ".join(row.reasons)
            )
        if brief.other_open_checks:
            st.caption("Other open checks · " + ", ".join(brief.other_open_checks))
        if not brief.open_checks:
            continue
        key = f"session_checks_{context}"
        if comparison is start_from and len(brief.open_checks) <= MAX_CHECKS:
            st.session_state[key] = list(brief.open_checks)
        selected = st.session_state.get(key, [])
        combined = list(dict.fromkeys((*selected, *brief.open_checks)))
        if len(combined) > MAX_CHECKS:
            st.caption("Choose a smaller set of affected checks below.")
            continue
        if st.button(
            "Add affected open checks", key=f"add_affected_{context}_{index}",
            disabled=combined == selected,
            help="Use only current confirmed checks. No prior observations or decisions transfer.",
        ):
            st.session_state[key] = combined


def _suggest_setup(
    plans: dict[str, VerificationPlan], view: CIStatusView | None, context: str,
) -> None:
    suggestions = related_checks(plans, view.statuses if view else ())
    groups = suggestions.groups
    if not groups:
        return
    st.markdown("**Checks that may share a setup**")
    st.caption(suggestions.guidance)
    index = 0
    if len(groups) > 1:
        index = st.selectbox(
            "Compare related checks", range(len(groups)),
            format_func=lambda n: ", ".join(groups[n].criterion_ids),
            key=f"setup_group_{context}",
        )
    group = groups[index]
    for reason in group.reasons[:3]:
        st.text(reason)
    if len(group.reasons) > 3:
        with st.expander(f"See {len(group.reasons) - 3} more shared citations"):
            for reason in group.reasons[3:]:
                st.text(reason)
    for cid in group.criterion_ids:
        plan = plans[cid]
        st.text(f"{cid} · {plan.level.value} · {plan.requirement}")
    key = f"session_checks_{context}"
    selected = st.session_state.get(key, [])
    combined = list(dict.fromkeys((*selected, *group.criterion_ids)))
    if len(combined) > MAX_CHECKS:
        st.caption("Choose individual checks below to stay within the session limit.")
        return
    label = (
        " and ".join(group.criterion_ids) if len(group.criterion_ids) == 2
        else f"this group of {len(group.criterion_ids)} checks"
    )
    if st.button(
        f"Add {label}", key=f"add_group_{context}_{index}", disabled=combined == selected,
    ):
        st.session_state[key] = combined


def _interaction_checks(
    sheet: str, plans: dict[str, VerificationPlan], view: CIStatusView | None,
    prepare: Callable[[ExportRenderer], Callable[[], str]], context: str,
) -> InteractionGuide | None:
    key = f"{context}_{sha256(sheet.encode()).hexdigest()}"
    if not st.toggle("Explore interactions", key=f"interact_{key}"):
        return None
    blank = read_sheet(sheet.encode())
    manual = reply = None
    try:
        if st.toggle("Ask a local assistant to pair checks", key=f"pair_request_{key}"):
            st.caption(
                "Review selected wording for sensitive details before copying. Use a local "
                "assistant with tools off. ScopeProof sends nothing. Suggestions select "
                "check numbers and a question type only."
            )
            st.code(interaction_request(blank).prompt(), language=None, wrap_lines=True)
            reply = st.text_area(
                "Proposed pairs (JSON)", key=f"pair_reply_{key}", max_chars=MAX_REPLY_BYTES,
            )
            if not reply.strip():
                return None
        else:
            ids = [check.criterion_id for check in blank.checks]
            left = st.selectbox("First check", ids, key=f"pair_left_{key}")
            right = st.selectbox(
                "Second check", [c for c in ids if c != left], key=f"pair_right_{key}_{left}",
            )
            focus = st.selectbox(
                "Interaction to explore", list(QUESTIONS), key=f"pair_focus_{key}",
            )
            manual = Pair(first=ids.index(left) + 1, second=ids.index(right) + 1, focus=focus)
        menu = interaction_menu(
            blank, plans, view.statuses if view else (), manual=manual, reply=reply,
        )
    except ValueError as error:
        st.warning(str(error))
        return None
    if not menu.options:
        st.caption("No pairs suggested. Choose two checks manually or keep the full selection.")
        return None
    pin = menu.preview_sha256
    index = 0
    if len(menu.options) > 1:
        labels = [f"{' and '.join(row.checks)} · {row.focus}" for row in menu.options]
        index = st.selectbox(
            "Review a pair", range(len(labels)), format_func=labels.__getitem__, key=f"pair_{pin}",
        )
    option = menu.options[index]
    st.text(option.guide)
    st.caption(
        "The private guide includes both requirements and available source and test references. "
        "Choosing the pair puts the interaction question in both checks on a version 3 "
        "worksheet. Download the guide separately if you need the references."
    )
    lease = st.session_state["interaction_lease"] = Event()
    st.download_button(
        "Download interaction guide",
        _leased_download(prepare(lambda _: option.guide), lease, "Interaction guide expired."),
        file_name="scopeproof-interaction.txt", mime="text/plain",
        key=f"guide_{pin}_{index}", on_click="ignore",
    )
    if st.checkbox(
        "Use only this pair for the session", key=f"only_pair_{pin}_{index}",
        help="Keep separate questions for both requirements. The original selection stays above.",
    ):
        return menu.select(index + 1, pin)
    return None


def _session_questions(
    sheet: str, plans: dict[str, VerificationPlan], context: str, view: CIStatusView | None,
) -> dict[str, CheckIdea]:
    blank = read_sheet(sheet.encode())
    key = f"{context}_{sha256(sheet.encode()).hexdigest()}"
    if not st.toggle("Plan these checks with a local AI assistant", key=f"planner_{key}"):
        return {}
    try:
        request = SessionIdeaRequest.from_sheet(blank)
    except ValueError as error:
        st.info(str(error))
        return {}
    st.caption(
        "Review every requirement for sensitive details before copying. Use a local assistant "
        "with tools disabled. ScopeProof sends nothing. The request contains only the selected "
        "wording, instructions and a context fingerprint."
    )
    st.code(request.prompt(), language=None, wrap_lines=True)
    raw = st.text_area(
        "Session suggestions (JSON)", key=f"planner_reply_{key}", max_chars=MAX_REPLY_BYTES + 1,
    )
    if not raw.strip():
        return {}
    try:
        suggestions = request.read(raw)
    except ValueError as error:
        st.error(str(error))
        st.caption("All suggestions were ignored. You can still use the original checks.")
        return {}
    st.caption(
        "Each question is optional. ScopeProof supplies its wording. Compare the proposal "
        "with the original check, cited candidates and missing evidence. All checks stay open."
    )
    by_id = {row.criterion_id: row for row in view.local_reviews} if view else {}
    receipt = sha256(raw.encode()).hexdigest()
    chosen = {}
    for number, check in enumerate(blank.checks, 1):
        cid = check.criterion_id
        idea = suggestions.get(number)
        with st.container(border=True):
            st.text(compare_question(plans[cid], idea))
            if row := by_id.get(cid):
                st.text(row.input_transition or row.reported_ci)
                st.text(row.next_action)
            if idea and st.checkbox(
                f"Include this question for {cid}", key=f"include_{key}_{receipt}_{cid}",
            ):
                chosen[cid] = idea
    return chosen


def _offer_recovery(
    bundle: ReviewBundle, sheet: str, view: CIStatusView, context: str,
    prepare: Callable[[ExportRenderer], Callable[[], str]],
) -> None:
    if not view.recovery_sources or not st.toggle("Plan CI recovery", key=f"recovery_{context}"):
        return
    plan = recovery_checklist(
        read_sheet(sheet.encode()), view.recovery_sources, tuple(view.statuses), view.disagreements,
    )
    st.caption(plan.guidance)
    for line in plan.lines():
        st.text(line)
    if not plan.missing_attempts:
        st.caption("No current numbered gaps linked to the selected checks.")
    st.caption(
        "Private checklist with PR, commit, check IDs, run numbers and input fingerprints. "
        "Excludes test names, raw links, notes and observations."
    )
    lease = Event()
    st.session_state["ci_recovery_lease"] = lease
    raw = plan.model_dump_json(indent=2)
    live = _leased_download(
        prepare(lambda _: raw), lease, "The recovery checklist expired. Check the selection.",
    )
    render_recovery_lookup(
        bundle.review, plan, context + sha256(raw.encode()).hexdigest(), live,
        preparation_pin=view.recovery_pin, blocker=view.recovery_blocker,
    )
    st.download_button(
        "Download CI recovery checklist", live,
        file_name="ci-recovery.json", mime="application/json",
        key=f"ci_recovery_{sha256(raw.encode()).hexdigest()}", on_click="ignore",
    )


def _offer_sheet(
    sheet: str, context: str, prepare: Callable[[ExportRenderer], Callable[[], str]], *,
    returned: Callable[[], bytes] | None = None, expected: str | None = None,
    remaining: bool = False, unfinished: bool = False, question: bool = False,
) -> None:
    lease = Event()
    fresh = returned is not None
    prefix = "remaining_" if remaining else "fresh_" if fresh else ""
    receipt = sha256(sheet.encode()).hexdigest()
    if question:
        prefix = "question_"
        st.session_state["question_sheet_lease"] = lease
    elif unfinished:
        prefix = "unfinished_"
        st.session_state["unfinished_session_lease"] = lease
    else:
        st.session_state["fresh_session_lease" if fresh else "verification_session_lease"] = lease
    message = "This verification session expired. Check the current selection."

    def render(_) -> str:
        if returned is not None:
            try:
                if sha256(returned()).hexdigest() != expected:
                    raise DeferredExportUnavailable(message)
            except (ValueError, OSError):
                raise DeferredExportUnavailable(message) from None
        return sheet

    st.download_button(
        "Download question worksheet" if question else
        "Download unfinished checks" if unfinished else
        "Download remaining checks" if remaining else
        "Download fresh verification session" if fresh else "Download verification session",
        _leased_download(prepare(render), lease, message),
        file_name=prefix + "verification-session.json", mime="application/json",
        key=f"{prefix}session_download_{receipt}", on_click="ignore",
    )
    if not unfinished and "observation_editor" not in st.session_state and st.button(
        "Fill question worksheet here" if question else
        "Continue remaining checks here" if remaining else
        "Fill fresh checks here" if fresh else "Fill these checks here",
        key=f"{prefix}capture_here_{context}_{receipt}",
    ):
        start_capture(read_sheet(sheet.encode()))


def offer_question_worksheet(
    bundle: ReviewBundle, reviewer: str, cid: str, digests: tuple[str, ...], menu: ChallengeCases,
    prepare: Callable[[ExportRenderer], Callable[[], str]],
) -> None:
    guides = {item.key: item.guide for item in (*menu.options, *menu.additional_options)}
    choices = st.multiselect(
        "Cases from this question", [o.key for o in menu.options],
        key=f"decision_cases_{menu.preview_sha256}",
        format_func=lambda key: guides[key].label(), max_selections=20,
        help="Select unrun cases. A private worksheet includes the full confirmed requirement.",
    ) if menu.options else []
    extra = st.multiselect(
        "Cases outside the reply", [o.key for o in menu.additional_options],
        key=f"decision_extra_{menu.preview_sha256}",
        format_func=lambda key: guides[key].label(), max_selections=20,
        help="Review local scenarios for sentences the assistant left out. None run automatically.",
    ) if menu.additional_options else []
    selected = set(choices + extra)
    if menu.sentences:
        st.caption(
            "Compare the reply with every confirmed sentence. A question or a selected case "
            "cannot establish coverage. Plan checks separately where no local case is available."
        )
        st.dataframe([{
            "Sentence": row.number,
            "Confirmed wording": row.wording,
            "Reply questions": ", ".join(map(str, row.questions)) or "Omitted",
            "Local cases": ", ".join(row.cases) or "Plan manually",
            "Selected cases": ", ".join(k for k in row.cases if k in selected) or "—",
        } for row in menu.sentences], hide_index=True)
    if not selected:
        return
    if len(selected) > 20:
        st.warning("Choose up to 20 cases in total across both lists.")
        return
    chosen = menu.select_cases(menu.preview_sha256, choices, extra)
    for guide in chosen[cid]:
        st.text(guide.text())
    sheet = export_session(
        bundle, reviewer, [cid], planned_ci=digests, guides=chosen,
    )
    _offer_sheet(sheet, menu.preview_sha256, prepare, question=True)


def _replan(
    bundle: ReviewBundle, reviewer: str, payload: bytes, returned: Callable[[], bytes],
    plans: dict[str, VerificationPlan], digests: tuple[str, ...], context: str,
    prepare: Callable[[ExportRenderer], Callable[[], str]],
) -> None:
    try:
        preview = replan_session(bundle, reviewer, payload, supplied_ci=digests)
    except ValueError as error:
        st.error(str(error))
        return
    st.markdown("**Plan fresh checks for this build**")
    st.warning(preview.guidance)
    st.text(
        f"Supplied file · Revision {preview.previous.revision} · {preview.previous.head_sha}\n"
        f"Current review · Revision {preview.current.revision} · {preview.current.head_sha}"
    )
    previous = read_sheet(payload)
    for row, old in zip(preview.checks, previous.checks, strict=True):
        st.text(f"{row.criterion_id} · {row.status} · {row.observation_status}")
        if row.prior_case_count:
            eligible = any(
                o.key.startswith(row.criterion_id + ".") for o in preview.repeatable_cases
            )
            st.caption(
                f"{row.prior_case_count} earlier case guide(s) · "
                + ("Available to select again" if eligible else
                   "Unavailable after changes to the criteria or check")
            )
        plan = plans.get(row.criterion_id)
        if plan:
            if row.status != "Matching open check":
                st.text(f"Supplied wording · {old.required_level.value} · {old.requirement}")
            st.text(f"Current · {plan.level.value} · {plan.requirement}\n{plan.question}")
    if not plans:
        st.info("No eligible checks in this review.")
        return
    if preview.other_open:
        st.caption("Other open checks · " + ", ".join(preview.other_open))
    st.caption(
        "Only matching open checks are selected initially. Choose changed requirements "
        "individually after reviewing the current wording. Keep the original file."
    )
    key = f"repeat_{context}_{preview.preview_sha256}"
    offer_wording_leads(
        previous, preview.checks, plans, selection_key=key, defaults=preview.matches,
    )
    if (
        preview.unfinished_matches and preview.unfinished_matches != preview.matches
        and st.button("Select unfinished matches", key=f"unfinished_{key}")
    ):
        st.session_state[key] = list(preview.unfinished_matches)
    selected = st.multiselect(
        "Checks for a fresh session", list(plans), default=list(preview.matches),
        key=key, max_selections=MAX_CHECKS,
        format_func=lambda cid: f"{cid} · {plans[cid].level.value} · {plans[cid].requirement[:88]}",
    )
    if not selected:
        return
    selection = f"{key}_{'_'.join(selected)}"
    questions = []
    for ref in preview.repeatable_questions:
        cid = ref.criterion_id
        if cid in selected:
            plan = plans[cid]
            st.text(compare_question(plan, ref.resolve(plan.requirement)))
            if st.checkbox(f"Repeat question for {cid}", key=f"repeat_question_{selection}_{cid}"):
                questions.append(cid)
    interaction = None
    for number, guide in enumerate(preview.repeatable_interactions, 1):
        direction = " then ".join(guide.checks)
        if tuple(selected) != guide.checks:
            st.caption(f"To repeat the interaction, select only {direction} in that order.")
            continue
        st.text(guide.question)
        if st.checkbox(f"Repeat interaction {direction}", key=f"repeat_pair_{selection}"):
            interaction = number
    options = {
        o.key: o.guide for o in preview.repeatable_cases if o.key.split(".")[0] in selected
    }
    cases = []
    if options:
        cases = st.multiselect(
            "Cases to repeat on this build", list(options),
            format_func=lambda k: f"{k} · {options[k].label()}",
            key=f"cases_{selection}",
            help="Recreate selected instructions from current requirements on a blank sheet.",
        )
        for option in cases:
            st.text(options[option].text())
    try:
        sheet = preview.fresh_session(
            bundle, reviewer, preview.preview_sha256, selected, cases=cases, questions=questions,
            interaction=interaction,
        )
    except ValueError:
        st.warning("Choose fewer checks or refresh the current review.")
        return
    _offer_sheet(
        sheet, context + preview.preview_sha256, prepare,
        returned=returned, expected=sha256(payload).hexdigest(),
    )


def render_verification_session(
    bundle: ReviewBundle, *, selected_id: str, reviewer: str, context: str,
    pending: bool, view: CIStatusView | None, inspect: Callable[[str], None],
    comparisons: tuple[ReviewComparison | DefinitionBaseline, ...],
    prepare: Callable[[ExportRenderer], Callable[[], str]],
    start_from: ReviewComparison | DefinitionBaseline | None = None,
    inbox_sheet: bytes | None = None, finish_inbox: bool = False,
    reference_notes: tuple[tuple[str, str], ...] = (),
) -> ObservationDraft | None:
    if start_from is not None:
        st.session_state["show_verification_session"] = True
    if not st.checkbox(
        "Plan or resume a verification session", key="show_verification_session",
        help="Choose several open requirements or inspect your returned observations.",
    ):
        return None
    try:
        identity = session_context(bundle, reviewer)
    except ValueError:
        st.info("Choose a reviewer and a confirmed review with a complete source commit.")
        return None
    key = sha256(identity.model_dump_json().encode()).hexdigest()
    st.caption(
        "Local JSON · Includes selected requirement text and check questions. "
        "Excludes temporary CI uploads, reviewer notes and source excerpts. Keep it private."
    )
    plans = verification_plans(bundle)
    digests = tuple(i.digest for i in view.inputs) if view else ()
    partial_ci = view is not None and (
        view.source_check_pending or view.previous_warning or view.pending_rerun
        or not digests or any(not i.covers(bundle.review.head_sha) for i in view.inputs)
    )
    if partial_ci:
        st.warning(
            "Finish checking the CI inputs under Verification or remove the pending files. "
            "Session downloads and staging are paused."
        )
    elif digests:
        st.caption(
            "The sheet includes the SHA-256 of each supplied manifest in order. "
            "Keep the original files. For a single input, compare it as Previous against "
            "the next report when you return."
        )
    if pending:
        st.info("Finish or clear the current draft before opening or staging another check.")
    elif not partial_ci:
        _offer_rechecks(bundle, comparisons, context, start_from)
    if plans and not pending and not partial_ci:
        _suggest_setup(plans, view, context)
        selected = st.multiselect(
            "Checks to take offline", list(plans), max_selections=MAX_CHECKS,
            key=f"session_checks_{context}",
            format_func=lambda cid: (
                f"{cid} · {plans[cid].level.value} · {plans[cid].requirement[:88]}"
            ),
        )
        if selected:
            try:
                sheet = export_session(bundle, reviewer, selected, planned_ci=digests)
                pair = None
                if len(selected) >= 2:
                    pair = _interaction_checks(sheet, plans, view, prepare, context)
                if pair:
                    selected = list(pair.checks)
                    sheet = export_session(
                        bundle, reviewer, selected, planned_ci=digests, interaction=pair,
                    )
                if view is not None:
                    _offer_recovery(bundle, sheet, view, context, prepare)
                if choices := _session_questions(sheet, plans, context, view):
                    sheet = export_session(
                        bundle, reviewer, selected, planned_ci=digests, extras=choices,
                        interaction=pair,
                    )
                if st.toggle("Add scenario guides", key=f"guides_{context}"):
                    menu = ScenarioMenu.for_sheet(read_sheet(sheet.encode()))
                    options = {o.key: o.guide for o in menu.options}
                    if options:
                        st.caption(
                            "Optional, unrun cases from the first five supported rule reminders "
                            "per requirement. Review the full wording and define expected results. "
                            "Guides use version 2, or version 3 for a pair."
                        )
                        keys = st.multiselect(
                            "Cases to include", list(options),
                            format_func=lambda k: f"{k} · {options[k].label()}",
                            key=f"cases_{context}_{menu.preview_sha256}",
                        )
                        if keys:
                            guides = menu.select(menu.preview_sha256, keys)
                            for cid, group in guides.items():
                                st.text(f"{cid} · {plans[cid].requirement}")
                                for guide in group:
                                    st.text(guide.text())
                            sheet = export_session(
                                bundle, reviewer, selected, planned_ci=digests,
                                extras=choices, guides=guides, interaction=pair,
                            )
                    else:
                        st.caption("No supported rule prompts. Keep the original checks.")
            except ValueError:
                st.warning("Select fewer checks or refresh the current review.")
            else:
                _offer_sheet(sheet, context, prepare)
    st.caption(
        "Use Fill a verification file under Start Review or enter these checks here. "
        "Use local references without credentials. Return the file with the same decision "
        "reviewer. A matching sheet does not authenticate the author or verify a result."
    )
    upload = None
    raw = prepared_observations(bundle, reviewer)
    if raw is not None:
        st.caption("Reviewing the prepared observations from this workbench.")
    elif inbox_sheet is not None:
        raw = inbox_sheet
        st.caption("Inspecting the selected inbox return. Other sheets remain separate.")
        if notice := dict(reference_notes).get(selected_id):
            st.warning(f"When opened · {notice}")
        if st.button("Close this inbox return", key=f"close_return_{key}"):
            st.session_state.pop("handoff_return", None)
            st.rerun()
    else:
        upload = st.file_uploader(
            "Return a verification session", type=["json"], key=f"session_upload_{key}",
            max_upload_size=1, help="Up to 512 KiB. The upload does not change the saved review.",
        )
        if upload is None:
            return None
        if upload.size > MAX_SESSION_BYTES:
            st.error("The verification session exceeds 512 KiB.")
            return None
        raw = upload.getvalue()
    try:
        session = review_session(
            bundle, reviewer, raw, supplied_ci=() if partial_ci else digests,
        )
    except SessionContextChanged as error:
        if upload is not None and not partial_ci and not pending:
            _replan(bundle, reviewer, raw, upload.getvalue, plans, digests, context, prepare)
        else:
            st.error(str(error))
        return None
    except ValueError as error:
        st.error(str(error))
        return None
    if partial_ci:
        return None
    if any(item.status == "Restore CI inputs" for item in session.checks):
        st.warning(
            f"{session.ci_alignment}. Use the matching file or pair under Verification. "
            "For a rerun, put the original single file in the previous input."
        )
        for i, digest in enumerate(session.planned_ci, 1):
            st.text(f"Planned input {i} · SHA-256 {digest}")
    elif digests:
        st.caption(f"{session.ci_alignment}. Reported tests cannot complete a manual check.")
    if view and view.review_advisory:
        st.warning(view.review_advisory)
    by_id = {row.criterion_id: row for row in view.local_reviews} if view else {}
    receipt = sha256(raw).hexdigest()
    order = [c.criterion_id for c in session.checks]
    ready = {c.criterion_id for c in session.checks if c.draft is not None}
    if len(order) > 1:
        index = order.index(selected_id) + 1 if selected_id in order else 0
        following = order[index:] + order[:index]
        target = next((cid for cid in following if cid != selected_id and cid in ready), None)
        incomplete = sum(item.status in {"Open", "Incomplete"} for item in session.checks)
        st.caption(
            f"Returned observations to inspect · {len(ready)} · Unfinished checks · {incomplete}"
        )
        if target and st.button(
            f"Next returned observation · {target}", disabled=pending,
            key=f"next_return_{context}_{receipt}_{selected_id}_{target}",
            help="Skip unfinished and changed checks. Inspect the observation before staging.",
        ) and not pending:
            inspect(target)
            st.rerun()
    if session.resumable and session.unfinished_sha256 and not pending:
        unfinished = [
            item.criterion_id for item in session.checks if item.status in {"Open", "Incomplete"}
        ]
        can_finish = selected_id in unfinished and "observation_editor" not in st.session_state
        if can_finish and ((finish_inbox and raw == inbox_sheet) or st.button(
            f"Finish {selected_id} in worksheet",
            key=f"finish_{context}_{session.unfinished_sha256}_{selected_id}",
            help="Keep all eligible entries. Completed observations stay read-only.",
        )):
            start_capture(session.resumable, resume_at=selected_id)
        if st.checkbox(
            "Prepare unfinished checks only",
            key=f"unfinished_{context}_{session.unfinished_sha256}",
            help="Keep private partial drafts and omit completed observations.",
        ):
            try:
                sheet = session.export_unfinished(session.unfinished_sha256)
            except ValueError as error:
                st.warning(str(error))
            else:
                st.caption("Private partial entries · " + ", ".join(unfinished))
                _offer_sheet(
                    sheet, context, prepare, unfinished=True, expected=receipt,
                    returned=upload.getvalue if upload is not None else lambda: raw,
                )
    if session.remaining and session.remaining_sha256 and not pending:
        ids = ", ".join(row.criterion_id for row in session.remaining.checks)
        st.caption(f"Remaining checks · {ids}. Keep the original file for earlier entries.")
        if st.checkbox(
            "Prepare remaining checks", key=f"remaining_{context}_{session.remaining_sha256}",
            help="Includes matching checks and private drafts in their original order.",
        ):
            try:
                sheet = session.export_remaining(session.remaining_sha256)
            except ValueError as error:
                st.warning(str(error))
            else:
                st.caption("Private file. Includes partial and complete drafts for these checks.")
                _offer_sheet(
                    sheet, context, prepare, remaining=True, expected=receipt,
                    returned=upload.getvalue if upload is not None else lambda: raw,
                )
    st.caption(
        "Inspect each returned note before staging. Changed or closed checks stay out of "
        "the form. A closed check does not imply a passing result."
    )
    for item in session.checks:
        cid = item.criterion_id
        st.text(f"{cid} · {item.status}")
        if reminders := item.case_reminders():
            st.caption("Check the editable case labels against the observations and limitations.")
            st.text(reminders)
        if item.missing:
            st.caption("Missing fields · " + ", ".join(item.missing))
        if item.status in {"Context changed", "No longer open", "Restore CI inputs"}:
            continue
        action = f"{context}_{receipt}_{cid}"
        if view and (row := by_id.get(cid)):
            with st.expander(f"CI for returned check · {cid}", expanded=cid == selected_id):
                st.text(row.input_transition or row.reported_ci)
                if row.test_changes:
                    st.text(row.test_changes)
                st.text(row.evidence)
                if cid == selected_id:
                    render_plan_attempts(view, plans[cid], bundle, f"session_{action}")
                else:
                    st.text(row.next_action)
        if cid != selected_id:
            if st.button(
                f"Inspect {cid}", key=f"session_inspect_{action}", disabled=pending,
            ) and not pending:
                inspect(cid)
                st.rerun()
            continue
        st.text(plans[cid].requirement)
        if item.additional_question:
            st.text(plans[cid].question)
            st.text(item.additional_question)
        if item.draft:
            for name, value in item.draft.model_dump().items():
                st.text(f"{name.replace('_', ' ').capitalize()} · {value or '—'}")
            st.caption(
                f"Review the draft under {EXTERNAL_VERIFICATION_LABEL}. Save or request "
                "changes there. Staging keeps E3 selected and leaves acceptance unchanged."
            )
            if st.button(
                f"Stage {cid} observation", key=f"stage_session_{action}", disabled=pending,
            ) and not pending:
                return item.draft
    return None
