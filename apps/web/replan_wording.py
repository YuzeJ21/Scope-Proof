"""Review possible ID changes without using a returned check as a current result."""

import streamlit as st

from scopeproof_core.verification.plan import VerificationPlan
from scopeproof_core.verification.session import MAX_CHECKS, RepeatCheck, VerificationSheet


def offer_wording_leads(
    sheet: VerificationSheet, checks: tuple[RepeatCheck, ...], plans: dict[str, VerificationPlan],
    *, selection_key: str, defaults: tuple[str, ...],
) -> None:
    pairs = [
        (old, lead) for old, check in zip(sheet.checks, checks, strict=True)
        for lead in check.same_wording
    ]
    if not pairs:
        return
    labels = [f"{old.criterion_id} → {lead.criterion_id}" for old, lead in pairs]
    st.caption(
        "Another open ID has identical wording. Compare the scope, evidence level and question. "
        "Choosing a blank check leaves the earlier observations and instructions behind."
    )
    index = 0
    if len(pairs) > 1:
        index = st.selectbox(
            "Compare identical wording under different IDs", range(len(pairs)), index=None,
            format_func=labels.__getitem__, key=f"wording_{selection_key}",
        )
        if index is None:
            return
    old, lead = pairs[index]
    cid = lead.criterion_id
    plan = plans[cid]
    st.text(
        f"Same wording · {labels[index]}\n{plan.requirement}\n"
        f"Earlier · {old.required_level.value} · {old.question}\n"
        f"Current · {plan.level.value} · {plan.question}"
    )
    if lead.level_changed or lead.question_changed:
        st.warning("The required evidence level or verification question changed. Check both.")
    selected = st.session_state.get(selection_key, defaults)
    if st.button(
        f"Add {cid} as a blank check", key=f"add_wording_{selection_key}_{index}",
        disabled=cid in selected or len(selected) >= MAX_CHECKS,
    ):
        st.session_state[selection_key] = [*selected, cid]
