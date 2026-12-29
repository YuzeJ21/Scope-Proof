"""Keep source comparison separate from the reviewer's editable selection."""

import streamlit as st

from scopeproof_core.criteria.checklist import ChecklistPreview
from scopeproof_core.criteria.scope_questions import compare_lines, scope_request
from scopeproof_core.criteria.service import has_crossed_out_wording
from scopeproof_core.schemas.models import source_text_sha256


def render_scope_questions(preview: ChecklistPreview) -> None:
    key = preview.source_text_sha256
    if not st.toggle("Check for overlooked requirements", key=f"scope_compare_{key}"):
        return
    st.caption(
        "Compare possible limits, conditions and shared words with the list. "
        "Matches are prompts for review. Check the full ticket even if no match appears."
    )
    report = compare_lines(preview)
    listed = {c.criterion_id: c for c in preview.listed if not has_crossed_out_wording(c.text)}
    lines = {line.number: line for line in preview.other_lines}
    if listed:
        with st.expander("Optional comparison with a local AI assistant"):
            st.caption(
                "ScopeProof sends nothing. Select only wording safe to copy to an offline "
                "assistant. Inspect the request for sensitive text before copying."
            )
            against = st.selectbox(
                "Compare against", list(listed), key=f"scope_target_{key}",
                format_func=lambda cid: f"{cid} · {listed[cid].text}",
            )
            selected = st.multiselect(
                "Lines for a local assistant", list(lines), key=f"scope_input_{key}",
                format_func=lambda n: lines[n].label(), max_selections=20,
            )
            if selected:
                try:
                    request = scope_request(preview, against, selected)
                    st.code(request.prompt(), language=None, wrap_lines=True)
                    raw = st.text_area(
                        "Local scope reply", key=f"scope_reply_{request.context}", max_chars=8193,
                    )
                    if raw:
                        report = compare_lines(
                            preview, against=against, selected=selected, reply=raw,
                        )
                except ValueError as error:
                    st.warning(str(error))
    rows = report.questions
    basis = "Assistant choices" if report.basis == "assistant" else "Local wording cues"
    st.caption(f"{basis} · {len(rows)} lines to compare. Additions remain unconfirmed.")
    pin = source_text_sha256(report.model_dump_json())
    start = 0
    if len(rows) > 5:
        start = st.selectbox(
            "Lines to compare", list(range(0, len(rows), 5)), key=f"scope_page_{pin}",
            format_func=lambda i: f"{i + 1}-{min(i + 5, len(rows))} of {len(rows)}",
        )
    picker = f"ticket_lines_{key}"
    chosen = st.session_state.get(picker, [])
    for question in rows[start:start + 5]:
        line, item = question.line, question.related
        target = (
            f"{item.source_span} · {item.criterion_id} · {item.text}"
            if item else "Compare with the whole checklist"
        )
        st.code(f"{line.label()}\n{target}", language=None, wrap_lines=True)
        st.caption(question.question)
        if line.number in chosen:
            st.caption(f"L{line.number} selected. Remove it below in Include other source lines.")
        elif st.button(
            f"Include L{line.number} from the comparison", key=f"scope_add_{pin}_{line.number}",
            disabled=len(chosen) + len(preview.listed) >= 100,
        ):
            st.session_state[picker] = [*chosen, line.number]
