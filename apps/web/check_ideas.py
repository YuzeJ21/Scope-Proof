"""Optional, session-only assistant input beside the existing verification plan."""

from hashlib import sha256

import streamlit as st

from apps.web.ci_comparison import CIStatusView
from scopeproof_core.reporting.ci_comparison import (
    WorksheetCautions,
    WorksheetReports,
    WorksheetSourceChecks,
    worksheet_ci_rechecks,
)
from scopeproof_core.verification.check_ideas import (
    MAX_REPLY_BYTES,
    WORKSHEET_FOCUSES,
    IdeaRequest,
    check_worksheet,
    manual_worksheet,
    sentence_choices,
)
from scopeproof_core.verification.plan import (
    VerificationPlan,
    boundary_choices,
)


def ci_rechecks(view: CIStatusView, cid: str, head: str) -> str:
    return worksheet_ci_rechecks(
        cid, tuple((item.digest, item.criteria) for item in view.inputs),
        view.disagreements, view.missing_retests, report_fingerprints=view.report_fingerprints,
        sources=WorksheetSourceChecks.for_requirement(
            cid, view.reviews, *(item.digest for item in view.inputs),
        ),
        cautions=WorksheetCautions(
            manifest_sha256=view.inputs[-1].digest,
            wording=frozenset(
                (cid, test)
                for test, _ in view.wording_checks.get(cid, ())
            ),
            markers=frozenset(
                (cid, test)
                for test, _ in view.marker_checks.get(cid, ())
            ),
        ),
        attempts=WorksheetReports(
            reviewed_head_sha=head,
            reports={item.digest: item.report_rows() for item in view.inputs},
        ),
    )


def _show_worksheet(
    plan: VerificationPlan, context: str, sheet: str, view: CIStatusView | None,
) -> None:
    if (
        view and view.inputs and view.inputs[-1].covers(plan.head_sha)
        and not (view.source_check_pending or view.previous_warning or view.pending_rerun)
        and st.checkbox(
            "Include CI rechecks in worksheet",
            key=f"worksheet_ci_{context}_{sha256(sheet.encode()).hexdigest()}",
            help="Include manifest hashes, test positions and report rows in this copy only. "
                 "This adds nothing to the assistant request or saved review.",
        )
    ):
        sheet += "\n\n" + ci_rechecks(view, plan.criterion_id, plan.head_sha)
    st.code(sheet, language=None, wrap_lines=True)


def _manual_plan(plan: VerificationPlan, context: str, view: CIStatusView | None) -> None:
    focus = st.selectbox(
        "Choose a worksheet focus", options=WORKSHEET_FOCUSES, index=None,
        placeholder="Compare cases without an assistant", format_func=str.title,
        key=f"manual_worksheet_{context}_{plan.criterion_id}",
        help="Choose a question for the whole requirement. No evidence will be recorded.",
    )
    if focus is not None:
        number = None
        if focus == "boundary" and (limits := boundary_choices(plan.requirement)):
            number = st.selectbox(
                "Choose a limit to check", range(1, len(limits) + 1), index=None,
                placeholder="Keep generic cases or choose one limit",
                format_func=lambda n: f"{n} · {limits[n - 1][0]}",
                key=f"worksheet_limit_{context}_{plan.criterion_id}",
            )
        sentence = None
        if options := sentence_choices(plan.requirement, focus):
            sentence = st.selectbox(
                f"Choose a {focus} to check", list(options), index=None,
                placeholder="Keep generic cases or choose a sentence",
                format_func=lambda n: f"Sentence {n} · {options[n][0]}",
                key=f"worksheet_{focus}_{context}_{plan.criterion_id}",
            )
        sheet = manual_worksheet(plan, focus, limit_number=number, sentence_number=sentence)
        _show_worksheet(plan, context, sheet, view)


def render_check_ideas(plan: VerificationPlan, context: str, view: CIStatusView | None) -> None:
    request = IdeaRequest.for_plan(plan, context)
    if request is None:
        st.info("This requirement is too long for a single request. Plan from the full wording.")
        _manual_plan(plan, context, view)
        return
    if not st.toggle(
        "Explore test ideas with a local AI assistant",
        key=f"check_ideas_{context}_{plan.criterion_id}",
        help="Preview one requirement and copy the request yourself. ScopeProof sends nothing.",
    ):
        _manual_plan(plan, context, view)
        return
    st.caption(
        "Inspect the confirmed wording for sensitive details before copying. Use a local "
        "assistant with tools disabled. ScopeProof opens no connection and saves no reply."
    )
    st.code(request.prompt(), language=None, wrap_lines=True)
    raw = st.text_area(
        "Assistant reply (JSON)", key=f"idea_reply_{request.context}",
        max_chars=MAX_REPLY_BYTES + 1, help="Paste only the JSON. Omit logs and explanations.",
    )
    if not raw.strip():
        return
    # A changed reply must clear even a manual selection made while correcting it.
    selection = f"{request.context}_{sha256(raw.encode(errors='surrogatepass')).hexdigest()}"
    try:
        ideas = request.read(raw)
    except ValueError as error:
        st.error(str(error))
        if st.checkbox(
            "Plan manually without using this reply", key=f"manual_recovery_{selection}",
            help="Use only the confirmed requirement. Editing the reply clears this worksheet.",
        ):
            _manual_plan(plan, selection, view)
        return
    if not ideas:
        st.info("No ideas proposed. Choose a focus to plan your own check.")
        _manual_plan(plan, selection, view)
        return
    st.caption(
        "The assistant selected these phrases and topics. ScopeProof supplies the questions. "
        "Check each against the full requirement. No test ran and no evidence was added."
    )
    st.text(plan.requirement)
    if guidance := request.unquoted_guidance(ideas):
        st.info(guidance)
    for idea in ideas:
        st.text(idea.text())
    choices = {
        number: f"{number} · {idea.focus.title()} · {idea.quote}"
        for number, idea in enumerate(ideas, start=1)
    }
    checks = request.manual_checks(ideas)
    # Reserve the original negative sentence keys before adding a second focus.
    extra = -max((check.number for check in checks), default=0)
    manual = {}
    for check in checks:
        key = -check.number
        if key in manual:
            extra -= 1
            key = extra
        manual[key] = check
        choices[key] = f"Manual · Sentence {check.number} · {check.focus.title()}"
    if alternatives := request.other_focus_checks(ideas):
        st.caption(
            "Other checks for quoted wording · A question can quote a rule without testing it. "
            "Select Also check to plan a separate manual check."
        )
        for check in alternatives:
            key = min(manual, default=0) - 1
            manual[key] = check
            choices[key] = f"Also check · Sentence {check.number} · {check.focus.title()}"
    choices[0] = "Choose my own focus"
    position = st.selectbox(
        "Prepare a test worksheet", options=list(choices), index=None,
        placeholder="Choose a question to plan", format_func=choices.__getitem__,
        key=f"worksheet_{selection}",
        help="Copy proposed cases with blank fields. This keeps your observation unchanged.",
    )
    if position == 0:
        _manual_plan(plan, selection, view)
    elif position in manual:
        _show_worksheet(plan, selection, manual[position].worksheet(plan), view)
    elif position in choices:
        _show_worksheet(plan, selection, check_worksheet(plan, context, raw, position), view)
