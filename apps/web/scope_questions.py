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
            against = st.multiselect(
                "Compare against", list(listed), default=list(listed)[:1],
                key=f"scope_targets_{key}", max_selections=10,
                format_func=lambda cid: f"{cid} · {listed[cid].text}",
                help="Choose up to ten listed items. Only selected wording enters the request.",
            )
            selected = st.multiselect(
                "Lines for a local assistant", list(lines), key=f"scope_input_{key}",
                format_func=lambda n: lines[n].label(), max_selections=20,
            )
            if selected:
                try:
                    request = scope_request(preview, against, selected)
                    if len(against) > 1:
                        st.text(" · ".join(
                            f"Target {i} → {cid}" for i, cid in enumerate(against, 1)
                        ))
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
    rows = report.rows()
    if report.basis == "assistant":
        st.caption(
            f"{len(report.questions)} assistant suggestions · Local questions remain visible. "
            "A line without a suggestion can still contain a requirement."
        )
    st.caption(f"{len(rows)} lines to compare. Additions remain unconfirmed.")
    pin = source_text_sha256(report.model_dump_json())
    start = 0
    if len(rows) > 5:
        start = st.selectbox(
            "Lines to compare", list(range(0, len(rows), 5)), key=f"scope_page_{pin}",
            format_func=lambda i: f"{i + 1}-{min(i + 5, len(rows))} of {len(rows)}",
        )
    picker = f"ticket_lines_{key}"
    chosen = st.session_state.get(picker, [])
    labels = {"wording": "Local wording", "assistant": "Assistant", "both": "Local and assistant"}
    for row in rows[start:start + 5]:
        line = lines[row.number]
        targets = []
        for prompt in row.prompts:
            item = listed.get(prompt.related_id)
            label = (
                f"{item.source_span} · {item.criterion_id} · {item.text}"
                if item else "Compare with the whole checklist"
            )
            if label not in targets:
                targets.append(label)
        st.code("\n".join([line.label(), *targets]), language=None, wrap_lines=True)
        if report.basis == "assistant" and not row.requested:
            st.caption("Local comparison only · Line outside the request")
        elif row.requested and all(p.basis == "wording" for p in row.prompts):
            st.caption("Requested line · No assistant suggestion. Check the original wording.")
        for prompt in row.prompts:
            target = prompt.related_id or "Whole checklist"
            st.caption(f"{labels[prompt.basis]} · {target} · {prompt.question}")
        if line.number in chosen:
            st.caption(f"L{line.number} selected. Remove it below in Include other source lines.")
        elif st.button(
            f"Include L{line.number} from the comparison", key=f"scope_add_{pin}_{line.number}",
            disabled=len(chosen) + len(preview.listed) >= 100,
        ):
            st.session_state[picker] = [*chosen, line.number]
