"""Source-free whole-import mapping drafts and explicit correction requests."""

import json
from hashlib import sha256
from typing import Literal

import streamlit as st

from apps.web.junit_audit import (
    junit_case_title,
    junit_result_columns,
    render_mixed_junit_labels,
)
from scopeproof_core.reviews.junit_audit import cross_import_outcomes, effective_junit_mappings
from scopeproof_core.reviews.junit_correction import (
    new_junit_correction_draft,
    remove_junit_correction_group,
    replace_junit_correction_group,
    unassign_junit_correction_cases,
)
from scopeproof_core.schemas.models import JUnitCaseResult, ReviewBundle, ReviewState
from scopeproof_core.storage.json_store import JsonReviewStore

_DEFAULTS = {
    "junit_correction_target": None, "junit_correction_draft": None,
    "junit_correction_criterion": None, "junit_correction_cases": [],
    "junit_correction_remove": None, "junit_correction_reviewer": "",
    "junit_correction_reason": "", "junit_correction_confirm": False,
    "junit_correction_dirty": False, "junit_correction_error": None,
}


def clear_junit_correction_draft() -> None:
    st.session_state.pop("junit_correction_preview", None)
    for key, value in _DEFAULTS.items():
        st.session_state[key] = [] if isinstance(value, list) else value


def prepare_junit_correction_context(state: ReviewState | None, criterion_id: str | None) -> None:
    context = (
        (JsonReviewStore.state_fingerprint(state), criterion_id) if state is not None else None
    )
    if st.session_state.get("junit_correction_context") != context:
        clear_junit_correction_draft()
        st.session_state["junit_correction_context"] = context


def junit_correction_draft_pending() -> bool:
    return any(bool(st.session_state.get(key)) for key in (
        "junit_correction_dirty", "junit_correction_criterion", "junit_correction_cases",
        "junit_correction_remove", "junit_correction_reviewer", "junit_correction_reason",
        "junit_correction_confirm",
    ))


def _invalidate_confirmation() -> None:
    st.session_state["junit_correction_confirm"] = False


def _select_target(state: ReviewState) -> None:
    target = st.session_state.get("junit_correction_target")
    clear_junit_correction_draft()
    st.session_state["junit_correction_target"] = target
    if target is not None:
        try:
            st.session_state["junit_correction_draft"] = new_junit_correction_draft(state, target)
        except ValueError:
            st.session_state["junit_correction_error"] = "Reopen a current active import to edit."


def _displayed_mapping() -> tuple:
    return (
        st.session_state.get("junit_correction_target"),
        st.session_state.get("junit_correction_draft"),
        st.session_state.get("junit_correction_remove"),
        st.session_state.get("junit_correction_criterion"),
        tuple(st.session_state.get("junit_correction_cases", ())),
    )


def _stage_group(
    state: ReviewState, action: Literal["remove", "unassign", "replace", "add"], displayed: tuple,
) -> None:
    _invalidate_confirmation()
    if displayed != _displayed_mapping():
        st.session_state["junit_correction_error"] = (
            "The selection changed. Check the current assignments and stage again."
        )
        return
    draft = st.session_state.get("junit_correction_draft")
    if draft is None:
        return
    try:
        if action == "remove":
            updated = remove_junit_correction_group(
                state, draft, st.session_state.get("junit_correction_remove"),
            )
        elif action == "unassign":
            _, _, _, criterion, selected_cases = displayed
            held = _held_links(_assignments(draft.criterion_mappings), criterion, selected_cases)
            updated = unassign_junit_correction_cases(state, draft, list(held))
        else:
            criterion = st.session_state.get("junit_correction_criterion")
            selected = set(st.session_state.get("junit_correction_cases", []))
            if action == "add":
                for mapping in draft.criterion_mappings:
                    if mapping.criterion_id == criterion:
                        selected.update(mapping.test_case_ids)
            updated = replace_junit_correction_group(state, draft, criterion, sorted(selected))
    except ValueError:
        st.session_state["junit_correction_error"] = (
            "Mapping could not be staged. Choose retained cases and confirmed criteria. "
            "Remove conflicting links before assigning cases elsewhere."
        )
        return
    st.session_state["junit_correction_draft"] = updated
    st.session_state["junit_correction_dirty"] = list(updated.criterion_mappings) != (
        effective_junit_mappings(state.bundle, updated.import_id)
    )
    if action != "unassign":
        st.session_state["junit_correction_criterion"] = None
        st.session_state["junit_correction_cases"] = []
    st.session_state["junit_correction_remove"] = None
    st.session_state["junit_correction_error"] = None


def _preview(label, mappings) -> None:
    st.caption(label)
    st.code(json.dumps([x.model_dump(mode="json") for x in mappings], indent=2),
            language="json", wrap_lines=True)


def _assignments(mappings) -> dict[str, str]:
    return {case: row.criterion_id for row in mappings for case in row.test_case_ids}


def _held_links(staged, criterion, selected) -> dict[str, str]:
    return {key: staged[key] for key in selected if key in staged and staged[key] != criterion}


def _case_columns(label: str, case: JUnitCaseResult) -> dict[str, str]:
    return {
        label: case.test_case_id, "Test": junit_case_title(case),
        **junit_result_columns(case),
    }


def _preview_replacement(cases, staged, criterion, selected, *, disabled: bool, state) -> bool:
    """Make case loss visible before staging a replacement. Never move a case implicitly."""
    selected_ids = set(selected)
    held = _held_links(staged, criterion, selected)
    if held:
        sources = sorted(set(held.values()))
        source = sources[0] if len(sources) == 1 else f"{len(sources)} requirements"
        st.warning(
            f"Some cases are already assigned to {source}. "
            f"Remove those links first, then stage the assignment to {criterion} separately."
        )
        st.button(
            f"Unassign {len(held)} selected from {source} in draft",
            key="unassign_selected_junit_cases",
            disabled=disabled or bool(st.session_state.get("junit_correction_remove")),
            on_click=_stage_group, args=(state, "unassign", _displayed_mapping()),
        )
        return False
    existing = {case for case, cid in staged.items() if cid == criterion}
    dropped = sorted(existing - selected_ids)
    if dropped:
        st.warning(
            f"Stage criterion mapping replaces the entire group. It would unassign "
            f"{len(dropped)} case{'s' if len(dropped) != 1 else ''} from {criterion}."
        )
        st.dataframe([
            _case_columns("Case removed by replacement", cases[case]) for case in dropped
        ], hide_index=True)
        if selected_ids - existing:
            st.button(
                f"Keep existing cases and add to {criterion}", key="add_junit_correction_cases",
                disabled=disabled, on_click=_stage_group,
                args=(state, "add", _displayed_mapping()),
            )
    return True


def _preview_other_imports(bundle: ReviewBundle, target: str, staged: dict[str, str]) -> None:
    rows = []
    for number, group in enumerate(cross_import_outcomes(bundle), 1):
        if not any(
            row.import_id == target and row.criterion_id != staged.get(row.case_id)
            for row in group
        ):
            continue
        for row in group:
            after = staged.get(row.case_id) if row.import_id == target else row.criterion_id
            rows.append({
                "Correction group": number, "Import ID": row.import_id, "Case ID": row.case_id,
                **junit_result_columns(row),
                "Saved requirement": row.criterion_id or "Unassigned",
                "After correction": after or "Unassigned",
            })
    if rows:
        st.warning(
            "These changed cases share a label with different results across active imports. "
            "Check both import and case IDs. This correction affects only the selected import."
        )
        st.dataframe(rows, hide_index=True)


def render_junit_correction(state: ReviewState, *, disabled: bool) -> dict | None:
    with st.expander("Correct saved JUnit mappings", key="junit_correction_panel"):
        st.caption(
            "Correct the whole import's organizational mappings while retaining original results "
            "and mapping history. This changes no gate or reviewer decision. "
            "Attribution is asserted, not authenticated."
        )
        active = state.bundle.active_junit_import_ids if state.bundle is not None else []
        target = st.selectbox(
            "JUnit import to correct", active, index=None, key="junit_correction_target",
            on_change=_select_target, args=(state,), placeholder="Choose one active saved import",
        )
        draft = st.session_state.get("junit_correction_draft")
        cases, staged = {}, {}
        if target is not None and draft is not None:
            item = next(x for x in state.bundle.junit_evidence_imports if x.import_id == target)
            cases = {x.test_case_id: x for x in item.test_cases}
            current = effective_junit_mappings(state.bundle, target)
            _preview("Original mappings (retained)", item.criterion_mappings)
            _preview("Current effective mappings", current)
            _preview("Staged corrected mappings", draft.criterion_mappings)
            saved, staged = _assignments(current), _assignments(draft.criterion_mappings)
            st.caption("Affected criteria across current and staged mappings")
            st.text(", ".join(sorted(set(saved.values()) | set(staged.values()))))
            if saved != staged:
                st.dataframe([{
                    **_case_columns("Changed JUnit case", cases[case]),
                    "Saved requirement": saved.get(case, "Unassigned"),
                    "Staged requirement": staged.get(case, "Unassigned"),
                } for case in sorted(saved.keys() | staged.keys())
                    if saved.get(case) != staged.get(case)], hide_index=True)
                render_mixed_junit_labels(item.test_cases, list(draft.criterion_mappings))
                _preview_other_imports(state.bundle, target, staged)
        criteria = {c.criterion_id: c.text for c in state.bundle.criteria} if state.bundle else {}
        groups = [x.criterion_id for x in draft.criterion_mappings] if draft else []
        remove = st.selectbox(
            "Remove mapped criterion", groups, index=None, key="junit_correction_remove",
            on_change=_invalidate_confirmation,
        )
        if remove:
            st.text(f"Remove from {remove} · {criteria[remove]}")
            st.dataframe([
                _case_columns("Case to unassign", cases[key])
                for key, cid in staged.items() if cid == remove
            ], hide_index=True)
        st.button("Remove criterion mapping", key="remove_junit_correction_group",
                  disabled=disabled or draft is None or remove is None,
                  on_click=_stage_group, args=(state, "remove", _displayed_mapping()))
        criterion = st.selectbox(
            "Correction criterion", list(criteria), index=None, key="junit_correction_criterion",
            on_change=_invalidate_confirmation,
        )
        if criterion:
            st.text(f"Assign to {criterion} · {criteria[criterion]}")
        selected_cases = st.multiselect(
            "Correction test cases", list(cases), key="junit_correction_cases",
            format_func=lambda case_id: f"{case_id} · {junit_case_title(cases[case_id])}",
            on_change=_invalidate_confirmation,
        )
        if selected_cases:
            st.dataframe([{
                **_case_columns("Selected JUnit case", cases[key]),
                "Staged requirement": staged.get(key, "Unassigned"),
            } for key in selected_cases], hide_index=True)
        allowed = bool(draft and criterion and selected_cases) and _preview_replacement(
            cases, staged, criterion, selected_cases, disabled=disabled, state=state,
        )
        st.button("Stage criterion mapping", key="stage_junit_correction_group",
                  disabled=disabled or not allowed,
                  on_click=_stage_group, args=(state, "replace", _displayed_mapping()))
        reviewer = st.text_input(
            "Correction reviewer", key="junit_correction_reviewer",
            on_change=_invalidate_confirmation,
        )
        reason = st.text_area(
            "Correction reason", key="junit_correction_reason", on_change=_invalidate_confirmation,
        )
        confirmed = st.checkbox(
            "I confirm these mappings for the whole import", key="junit_correction_confirm",
        )
        error = st.session_state.get("junit_correction_error")
        if error:
            st.error(error)
        if disabled:
            st.info("Clear other drafts and reopen a current saved review before correction.")
        unstaged = bool(criterion is not None or selected_cases or remove is not None)
        context = st.session_state.get("junit_correction_context")
        shown = st.session_state.pop("junit_correction_preview", None)
        preview = None
        if (
            not disabled and context and draft and draft.import_id == target
            and draft.state_fingerprint == context[0] and draft.criterion_mappings
            and st.session_state.get("junit_correction_dirty") and not unstaged
            and confirmed and reviewer.strip() and reason.strip()
        ):
            identity = (context, draft.model_dump_json(), reviewer, reason)
            preview = sha256(json.dumps(identity).encode()).hexdigest()
            st.session_state["junit_correction_preview"] = preview
        clicked = st.button(
            "Save corrected JUnit mappings", key="save_junit_correction", disabled=preview is None,
        )
        if clicked and preview is not None:
            if shown != preview:
                st.warning("The draft changed. Check the corrected mappings before saving again.")
                return None
            return dict(
                import_id=target, criterion_mappings=list(draft.criterion_mappings),
                reviewer=reviewer, reason=reason,
                expected_state_fingerprint=draft.state_fingerprint,
                confirm_whole_import=True,
            )
    return None
