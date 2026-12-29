"""Explicit multi-criterion JUnit draft controls; saved imports remain immutable."""

from __future__ import annotations

import json
from hashlib import sha256

import streamlit as st

from apps.web.junit_audit import (
    junit_result_columns,
    junit_result_counts,
    render_cross_import_outcomes,
    render_mixed_junit_labels,
)
from apps.web.junit_guidance import render_import_guidance
from scopeproof_core.importers.junit import JUnitMappingSelection, ParsedJUnitArtifact
from scopeproof_core.importers.junit_draft import (
    JUnitMappingDraft,
    build_drafted_junit_import,
    edit_junit_mapping_cases,
    extend_junit_mapping_draft,
    new_junit_mapping_draft,
    remove_junit_mapping_cases,
    remove_junit_mapping_criterion,
)
from scopeproof_core.reviews.junit_audit import junit_result_groups
from scopeproof_core.schemas.models import JUnitEvidenceImport, ReviewState


def _reset_controls() -> None:
    st.session_state.pop("junit_suggested_scopes", None)
    st.session_state["junit_mapping_target"] = None
    st.session_state["junit_mapping_scopes"] = []
    st.session_state["junit_mapping_remove_criterion"] = None
    st.session_state["junit_mapping_remove_cases"] = []


def clear_junit_mapping_draft() -> None:
    st.session_state.pop("junit_import_preview", None)
    st.session_state.pop("junit_draft_preview", None)
    st.session_state["junit_mapping_draft"] = None
    st.session_state["junit_mapping_controls_reset_pending"] = False
    _reset_controls()


def _select_unassigned(
    draft: JUnitMappingDraft, parsed: ParsedJUnitArtifact, target: str,
    selected: list[str], actor: str,
) -> list[str] | None:
    """Offer only unlinked cases within the exact scopes the reviewer chose."""
    scopes = set(selected)
    staged = {item.scope_id for item in draft.selections}
    available = []
    linked = 0
    for suite in parsed.suites:
        for case in suite.test_cases:
            if suite.suite_id not in scopes and case.test_case_id not in scopes:
                continue
            if suite.suite_id in staged or case.test_case_id in staged:
                linked += 1
            else:
                available.append(case.test_case_id)
    if not linked or not available:
        return None
    identity = (draft.model_dump_json(), actor, target, selected)
    token = sha256(json.dumps(identity).encode()).hexdigest()
    count = len(available)
    shortcut = st.empty()
    if shortcut.button(
        f"Select only {count} unassigned {'case' if count == 1 else 'cases'}",
        key=f"junit_unassigned_{token}",
        help="Keep staged links and review only the unassigned cases in your selection.",
    ):
        shortcut.empty()
        return available
    return None


def render_junit_mapping_draft(
    state: ReviewState | None,
    artifact_bytes: bytes | None,
    parsed: ParsedJUnitArtifact | None,
    *,
    scope_ids: list[str],
    scope_labels: dict[str, str],
    importer: str,
    limitations: list[str],
) -> JUnitEvidenceImport | None:
    if st.session_state.pop("junit_mapping_controls_reset_pending", False):
        _reset_controls()
    draft = st.session_state.get("junit_mapping_draft")
    fresh = None
    if state is not None and artifact_bytes is not None and parsed is not None:
        try:
            fresh = new_junit_mapping_draft(state, artifact_bytes)
            if fresh.artifact_sha256 != parsed.artifact_sha256:
                raise ValueError("parsed artifact changed")
            if draft is not None:
                draft = JUnitMappingDraft.model_validate(draft.model_dump(mode="python"))
        except (AttributeError, TypeError, ValueError):
            fresh = None
    if fresh is None:
        clear_junit_mapping_draft()
        draft = None
    elif draft is None or (
        draft.state_fingerprint, draft.artifact_sha256
    ) != (fresh.state_fingerprint, fresh.artifact_sha256):
        if draft is not None:
            st.info("JUnit artifact or review changed. Previous mapping choices were cleared.")
        clear_junit_mapping_draft()
        draft = fresh
        st.session_state["junit_mapping_draft"] = draft

    notice = st.session_state.pop("junit_mapping_notice", None)
    if notice is not None:
        st.info(notice)
    criteria = {} if state is None else {
        item.criterion_id: item.text for item in state.criteria_revision.criteria
    }
    target = st.selectbox(
        "JUnit mapping target criterion", options=list(criteria), index=None,
        placeholder="Explicitly choose a confirmed criterion", key="junit_mapping_target",
        disabled=draft is None,
    )
    if target is not None:
        st.text(criteria[target])
    reviewer = st.session_state.get("decision_reviewer", "").strip()
    actor = sha256(json.dumps((reviewer, importer.strip())).encode()).hexdigest()
    if draft is not None:
        assert state is not None and state.bundle is not None
        assert artifact_bytes is not None and parsed is not None
        # Only expire an unchanged shortcut selection. Staged links and manual edits
        # remain visible for explicit review, even when attribution is corrected.
        selected = st.session_state.get("junit_mapping_scopes", [])
        shortcut = st.session_state.get("junit_suggested_scopes")
        if shortcut is not None:
            owner, destination, cases = shortcut
            if cases != tuple(selected):
                del st.session_state["junit_suggested_scopes"]
            elif (owner, destination) != (actor, target):
                del st.session_state["junit_suggested_scopes"]
                selected = []
                st.session_state["junit_mapping_scopes"] = selected
                st.info(
                    "The reviewer, importer or target changed. The suggested selection was "
                    "cleared. Review the cases again before staging."
                )
        remaining = None
        if target and selected and draft.selections:
            remaining = _select_unassigned(draft, parsed, target, selected, actor)
        suggested = render_import_guidance(
            state, draft, artifact_bytes, parsed, target, remaining or selected, actor=actor,
            can_search=bool(reviewer and importer.strip()),
        )
        requested = remaining or suggested
        if requested and set(requested).issubset(scope_ids):
            st.session_state["junit_suggested_scopes"] = (actor, target, tuple(requested))
            st.session_state["junit_mapping_scopes"] = requested
            st.info("Cases selected for review. Edit the selection before staging the mapping.")
    scopes = st.multiselect(
        "Map JUnit scopes to the selected criterion", options=scope_ids,
        format_func=lambda scope: scope_labels.get(scope, scope), key="junit_mapping_scopes",
        disabled=draft is None,
    )
    st.caption(
        "Choose a mapping target here, add its scopes to the draft, then repeat for another "
        "criterion before one import. To move existing links, select individual staged cases "
        "and a different target. Test names never establish this relationship. "
        "Changing the main inspected criterion clears unsaved criterion-detail inputs."
    )
    can_stage = draft is not None and target is not None and bool(scopes) and bool(importer.strip())

    candidate = None
    if draft is not None and draft.selections:
        try:
            assert state is not None and artifact_bytes is not None
            candidate = build_drafted_junit_import(
                state, artifact_bytes, draft, importer=importer, limitations=limitations,
            )
        except (TypeError, ValueError):
            st.info(
                "Staged mappings are not importable. Check the importer, limitations and artifact."
            )
    moving = {}
    if candidate is not None and can_stage:
        owners = {
            case: m.criterion_id for m in candidate.criterion_mappings for case in m.test_case_ids
        }
        if all(case in owners and owners[case] != target for case in scopes):
            moving = {case: owners[case] for case in scopes}
    if moving:
        assert candidate is not None
        st.dataframe([
            {
                "Case to move": case.test_case_id, **junit_result_columns(case),
                "From": moving[case.test_case_id], "To": target,
            }
            for case in candidate.test_cases if case.test_case_id in moving
        ], hide_index=True)
        stage = st.button(f"Move selected case links to {target}", key="move_junit_mapping")
    else:
        stage = st.button(
            "Add selected scopes to mapping draft", key="stage_junit_mapping",
            disabled=not can_stage,
        )
    with st.container(key="junit_mapping_preview"):
        st.caption("Staged JUnit mappings (not imported)")
        if candidate is not None:
            assert state is not None and state.bundle is not None
            render_mixed_junit_labels(candidate.test_cases, candidate.criterion_mappings)
            render_cross_import_outcomes(state.bundle, proposed=candidate)
        elif parsed and draft and not draft.selections:
            render_mixed_junit_labels(
                (case for suite in parsed.suites for case in suite.test_cases), [],
            )
        if draft is None or not draft.selections:
            st.caption("No mappings staged. Nothing will be inferred or imported.")
        elif candidate is not None:
            groups = junit_result_groups(candidate, candidate.criterion_mappings)
            st.dataframe([{
                "Draft requirement": row.criterion_id or "Unassigned", **junit_result_counts(row),
            } for row in groups], hide_index=True)
            if any(row.criterion_id is None for row in groups):
                st.caption(
                    "Unassigned cases stay in this report without a requirement link. "
                    "Inspect their outcomes before saving."
                )
            for mapping in candidate.criterion_mappings:
                st.text(
                    f"Criterion: {mapping.criterion_id} · "
                    f"{len(mapping.test_case_ids)} mapped test case(s)"
                )
                st.text(criteria[mapping.criterion_id])
                st.code(
                    "\n".join(scope_labels.get(key, key) for key in mapping.test_case_ids),
                    language=None, wrap_lines=True,
                )
        else:
            for selection in draft.selections:
                st.text(f"Criterion: {selection.criterion_id}")
                st.code(selection.scope_id, language=None, wrap_lines=True)
    staged_criteria = sorted({item.criterion_id for item in draft.selections}) if draft else []
    removal = st.selectbox(
        "Staged criterion to edit", options=staged_criteria, index=None,
        key="junit_mapping_remove_criterion", disabled=not staged_criteria,
    )
    selected_cases = []
    if removal and candidate is not None:
        linked = next(
            m.test_case_ids for m in candidate.criterion_mappings if m.criterion_id == removal
        )
        if len(linked) > 1:
            key = "junit_mapping_remove_cases"
            if not set(st.session_state.get(key, [])).issubset(linked):
                st.session_state[key] = []
            selected_cases = st.multiselect(
                "Case links to remove", linked, key=key,
                format_func=lambda case: scope_labels.get(case, case),
                help="Removed cases stay in the report. You can link them to another requirement.",
            )
    remove = st.button(
        "Remove selected case links from draft" if selected_cases
        else "Remove entire criterion mapping from draft",
        key="remove_junit_mapping", disabled=removal is None,
    )
    can_clear = draft is not None and bool(draft.selections or target is not None or scopes)
    clear = st.button(
        "Clear staged JUnit mappings", key="clear_junit_mappings", disabled=not can_clear,
    )
    # Streamlit can deliver a changed selection and the old button click together.
    shown = st.session_state.pop("junit_draft_preview", None)
    if draft is not None:
        identity = (
            draft.model_dump_json(), actor, importer, target, scopes,
            moving, removal, selected_cases,
        )
        preview = sha256(json.dumps(identity).encode()).hexdigest()
        st.session_state["junit_draft_preview"] = preview
        if any((stage, remove, clear)) and (shown != preview or sum((stage, remove, clear)) > 1):
            st.warning("Mapping choices changed. Review the selections and try again.")
            return None
    if stage and can_stage:
        try:
            assert state is not None and artifact_bytes is not None and draft is not None
            if moving:
                staged = edit_junit_mapping_cases(
                    state, artifact_bytes, draft, moving, destination=target, importer=importer,
                )
            else:
                staged = extend_junit_mapping_draft(
                    state, artifact_bytes, draft,
                    [JUnitMappingSelection(scope_id=s, criterion_id=target) for s in scopes],
                    importer=importer,
                )
        except (TypeError, ValueError):
            st.error(
                "Mapping could not be staged. Check the target, selected scopes and existing "
                "artifact imports. One test case cannot belong to multiple criteria. "
                "Previous staged mappings were preserved."
            )
        else:
            st.session_state["junit_mapping_draft"] = staged
            st.session_state["junit_mapping_controls_reset_pending"] = True
            st.session_state["junit_mapping_notice"] = (
                f"Case links moved to {target} in the draft. Saved imports are unchanged."
                if moving else "Mapping staged only; no import was recorded."
            )
            st.rerun()

    if remove and removal is not None:
        try:
            assert state is not None and artifact_bytes is not None and draft is not None
            if selected_cases:
                revised = remove_junit_mapping_cases(
                    state, artifact_bytes, draft, removal, selected_cases, importer=importer,
                )
            else:
                revised = remove_junit_mapping_criterion(state, artifact_bytes, draft, removal)
        except (TypeError, ValueError):
            st.error("Staged mapping changed. Refresh and explicitly choose the mappings again.")
        else:
            st.session_state["junit_mapping_draft"] = revised
            st.session_state["junit_mapping_controls_reset_pending"] = True
            st.session_state["junit_mapping_notice"] = (
                "Case links removed from draft. Saved imports are unchanged." if selected_cases
                else "Criterion removed from draft. Saved imports are unchanged."
            )
            st.rerun()
    if clear and can_clear:
        assert fresh is not None
        st.session_state["junit_mapping_draft"] = fresh
        st.session_state["junit_mapping_controls_reset_pending"] = True
        st.session_state["junit_mapping_notice"] = "Draft cleared; saved imports unchanged."
        st.rerun()
    if target is not None or scopes or removal is not None:
        st.caption("Stage or clear pending mapping choices before saving the import.")
        return None
    return candidate


def save_junit_import_requested(candidate: JUnitEvidenceImport | None, *, disabled: bool) -> bool:
    """An old Save click cannot approve changed attribution, links or limitations."""
    shown = st.session_state.pop("junit_import_preview", None)
    draft = st.session_state.get("junit_mapping_draft")
    preview = None
    if not disabled and candidate is not None and draft is not None:
        # The validated draft binds the full review, exact artifact and selections.
        # The candidate's generated import ID and timestamp vary on every render.
        reviewer = st.session_state.get("decision_reviewer", "").strip()
        identity = (draft.model_dump_json(), reviewer, candidate.imported_by, candidate.limitations)
        preview = sha256(json.dumps(identity).encode()).hexdigest()
        st.session_state["junit_import_preview"] = preview
    if not st.button(
        "Save imported JUnit results", key="save_junit_import", disabled=preview is None,
    ) or preview is None:
        return False
    if preview != shown:
        st.warning("The inputs changed. Check the JUnit import details before saving again.")
        return False
    return True
