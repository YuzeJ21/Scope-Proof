"""ScopeProof's six-section local Streamlit review workbench."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from functools import partial
from os import getenv
from pathlib import Path
from threading import Event
from uuid import uuid4

import streamlit as st

from apps.pilot.storage import workbench_store
from apps.web.check_ideas import render_check_ideas
from apps.web.ci_attempt_search import render_attempt_search
from apps.web.ci_discovery import (
    IssueBaseline,
    changed_issue_number,
    continue_recovery_after_decision,
    criterion_editor_values,
    keep_saved_issue_wording,
    render_linked_requirements,
    render_pr_requirements,
    review_description_update,
    stage_description,
)
from apps.web.ci_note import (
    apply_note_reference,
    choose_note_test,
    decision_input_fingerprint,
    evidence_for_note,
    insert_note_reference,
    offer_note_refresh,
    offer_note_replacement,
    render_decision_checks,
    render_draft_references,
    render_note_evidence,
)
from apps.web.ci_status import render_criterion_ci_status, retire_ci_snapshot_download
from apps.web.dashboard import (
    CI_REVIEW_LINK,
    RECHECK_LINK,
    render_dashboard,
    render_intake_guide,
)
from apps.web.decision_brief import render_decision_brief, render_requirement_timeline
from apps.web.decision_context_comparison import render_decision_context_comparison
from apps.web.deferred_exports import (
    deferred_reanalysis_export,
    deferred_review_export,
    deferred_saved_comparison_export,
)
from apps.web.final_acceptance_comparison import render_final_acceptance_comparison
from apps.web.handoff_files import render_handoff_files
from apps.web.historical_analysis import (
    clear_historical_analysis_selection,
    render_historical_analysis_selector,
)
from apps.web.junit_audit import (
    clear_junit_withdrawal_draft,
    junit_case_label,
    junit_withdrawal_draft_pending,
    prepare_junit_withdrawal_context,
    render_junit_import_audit,
    render_junit_withdrawal,
    render_saved_junit_results,
)
from apps.web.junit_correction import (
    clear_junit_correction_draft,
    junit_correction_draft_pending,
    prepare_junit_correction_context,
    render_junit_correction,
)
from apps.web.junit_mapping import (
    clear_junit_mapping_draft,
    render_junit_mapping_draft,
    save_junit_import_requested,
)
from apps.web.launcher import WORKBENCH_STORAGE_ENV
from apps.web.repeat_build import RepeatDraft, render_failure_setup
from apps.web.reverification import render_reverification_guide
from apps.web.review_handoff import (
    continue_inbox_after_decision,
    detach_ci_inspection,
    retire_handoff_download,
)
from apps.web.review_queue import (
    queue_context,
    render_plan_attempts,
    render_plan_changes,
    render_review_queue,
)
from apps.web.review_transfer import render_review_transfer
from apps.web.saved_comparison import (
    RefreshSource,
    clear_saved_comparison_selection,
    offer_refreshed_requirements,
    render_saved_comparison_selector,
)
from apps.web.saved_discovery import (
    capture_saved_delete_confirmation,
    clear_saved_delete_confirmation,
    render_review_inbox,
    render_saved_discovery,
    render_saved_review_summary,
    saved_review_target_changed,
)
from apps.web.scope_comparison import render_file_scope_comparison
from apps.web.scope_file_preview import (
    discard_scope_decision_draft,
    prepare_scope_draft_context,
    reconcile_scope_file_selection,
    render_scope_file_preview,
    render_scope_overview,
    reset_scope_file_selection,
    scope_draft_pending,
    scope_file_selection,
)
from apps.web.scope_questions import render_scope_questions
from apps.web.selected_reference_comparison import render_selected_reference_comparison
from apps.web.selected_references import (
    clear_selected_reference_draft,
    render_decision_markers,
    render_plan_sources,
    render_selected_reference_records,
    render_selected_references,
    selected_reference_draft_pending,
)
from apps.web.session_capture import render_session_capture
from apps.web.source_attachment import (
    clear_source_attachment,
    observe_current_head,
    observe_repository_visibility,
    render_source_attachment,
    source_authority_check,
    source_authority_guard,
    validate_current_source_attachment,
)
from apps.web.verification_session import render_verification_session, retire_session_download
from apps.web.view_models import (
    EXTERNAL_VERIFICATION_LABEL,
    criterion_next_actions,
    default_criterion_detail_id,
    group_candidate_evidence,
    prioritize_unresolved_criterion_ids,
)
from scopeproof_core.alpha.models import (
    AlphaFrictionStage,
    AlphaOutcome,
    AlphaQualification,
    AlphaQualificationInput,
    ParticipantRole,
)
from scopeproof_core.alpha.service import ensure_alpha_case, record_alpha_outcome
from scopeproof_core.alpha.storage import (
    JsonAlphaCaseStore,
    default_alpha_case_directory,
)
from scopeproof_core.build_identity import current_core_source_identity
from scopeproof_core.criteria.checklist import preview_checklist
from scopeproof_core.criteria.confirmation import (
    build_criteria_source_provenance,
    canonical_criteria_sha256,
    pr_description_changed,
    source_text_sha256,
)
from scopeproof_core.criteria.reconciliation import complete_anchors
from scopeproof_core.criteria.service import (
    add_criterion,
    has_crossed_out_wording,
    parse_criteria,
    remove_criterion,
    reorder_criteria,
    split_criterion,
    validate_criteria,
)
from scopeproof_core.demo import load_demo_labels, load_demo_snapshot
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.gates.guidance import decision_guidance, gate_guidance
from scopeproof_core.github.client import (
    GitHubClient,
    GitHubClientSetupError,
    GitHubIngestionError,
    InvalidPullRequestUrl,
    PrivateOrInaccessibleRepository,
    parse_pr_url,
)
from scopeproof_core.importers.junit import (
    MAX_JUNIT_BYTES,
    JUnitImportError,
    JUnitRetryError,
    parse_junit_artifact,
)
from scopeproof_core.presentation import (
    FINAL_ACCEPTANCE_BLOCKER_GUIDANCE,
    EvidenceStatus,
    candidate_selection_text,
    comparison_candidate_label,
    criterion_coverage_rows,
    evidence_status_text,
    linked_verification_level,
    review_status_label,
    verification_level_label,
)
from scopeproof_core.reporting.exporters import (
    export_comparison_json,
    export_comparison_markdown,
    export_csv,
    export_html,
    export_json,
    export_markdown,
)
from scopeproof_core.reporting.references import render_artifact_reference_markdown
from scopeproof_core.retrieval.engine import (
    eligible_unchanged_candidate_paths,
    retrieve_evidence_with_diagnostics,
)
from scopeproof_core.reviews.comparison import (
    CITED_LEVEL_GUIDE,
    GATE_REASON_COMPARISON_BOUNDARY,
    GATE_REASON_COMPARISON_UNAVAILABLE,
    EvidenceReference,
    ReviewComparison,
    compare_reviews,
)
from scopeproof_core.reviews.junit_audit import (
    effective_junit_mappings,
    junit_correction_fields,
    junit_mapping_criterion_ids,
    junit_withdrawal_fields,
    withdraw_junit_evidence_import,
)
from scopeproof_core.reviews.junit_correction import correct_junit_mappings
from scopeproof_core.reviews.lifecycle import (
    REVOKE_BEFORE_CRITERION_WRITE,
    FinalAcceptanceBlocker,
    acceptance_requires_comment,
    append_external_verification,
    append_file_scope_decision,
    append_junit_evidence_import,
    append_resolution,
    append_runtime_change_request,
    attach_analysis,
    below_required_manual_verification_ids,
    confirm_criteria,
    final_acceptance_blockers,
    new_review_state,
    revise_criteria,
)
from scopeproof_core.reviews.reference_audit import active_references
from scopeproof_core.reviews.related_source import (
    automatic_implementation_gaps,
    automatic_test_gaps,
    uncited_identifiers,
)
from scopeproof_core.reviews.resolution_history import (
    LEGACY_RUNTIME_LINK,
    RESOLUTION_HISTORY_BOUNDARY,
    RESOLUTION_HISTORY_EMPTY,
    acceptance_order_warning,
    current_change_observation,
    current_recheck_warnings,
    recheck_cautions,
    resolution_history_rows,
)
from scopeproof_core.reviews.source_attachment import (
    attach_saved_pending_analysis,
    prepare_saved_source_attachment,
    required_source_candidate_paths,
)
from scopeproof_core.schemas.models import (
    CONSTRUCTED_DEMO_CRITERIA_SOURCE_URI,
    JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION,
    RULESET_VERSION,
    CheckState,
    CriteriaRevision,
    Criterion,
    EvidenceLevel,
    EvidenceSourceScope,
    FileScopeDecision,
    HumanDecision,
    IngestionState,
    Priority,
    PullRequestSnapshot,
    RepositoryVisibility,
    ResolutionEvent,
    RetrievedFile,
    Review,
    ReviewBundle,
    ReviewInputOrigin,
    ReviewState,
    RuntimeEvidence,
    require_verified_public_origin,
)
from scopeproof_core.storage.discovery import format_saved_review_label, load_discovered_review
from scopeproof_core.storage.json_store import (
    JsonReviewStore,
    StaleReviewState,
    UnsafeReviewStore,
    UnsupportedRecordVersion,
    default_local_review_directory,
)
from scopeproof_core.verification.plan import current_decision_cautions, verification_plan
from scopeproof_core.verification.service import build_findings

st.set_page_config(page_title="ScopeProof", page_icon="🔎", layout="wide")
if old_timeline := st.session_state.pop("timeline_download_lease", None):
    old_timeline.set()
retire_ci_snapshot_download()
retire_session_download()
retire_handoff_download()
st.session_state.pop("response_comparison_pin", None)
handoff_launch = st.session_state.pop("handoff_launch", None)
finish_request = st.session_state.pop("finish_return_request", None)
prior_reanalysis_download = st.session_state.pop("reanalysis_download_expired", None)
if prior_reanalysis_download is not None:
    prior_reanalysis_download.set()
st.markdown(
    """
    <style>
    :where(
        button,
        a,
        input,
        textarea,
        select,
        [role="button"],
        [role="checkbox"],
        [role="combobox"],
        [tabindex]
    ):focus-visible {
        outline: 3px solid #ffbf47 !important;
        outline-offset: 3px !important;
        box-shadow: 0 0 0 2px #0e1117 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)
st.markdown(
    """
    <style>
    :root {
        --scopeproof-background: #0d0f12;
        --scopeproof-surface: #171a1f;
        --scopeproof-text: #f7f7f2;
        --scopeproof-lime: #d8ff63;
        --scopeproof-cyan: #8cecff;
        --scopeproof-warning: #ffad66;
    }
    [data-testid="stAppViewContainer"] {
        background: var(--scopeproof-background);
        color: var(--scopeproof-text);
    }
    [data-testid="stMainBlockContainer"] {
        max-width: 76rem;
        padding-block: 2rem 4rem;
    }
    [data-testid="stMainBlockContainer"] > div {
        gap: 1.25rem;
    }
    h1, h2, h3 {
        color: var(--scopeproof-text);
        letter-spacing: -0.02em;
    }
    h1 {
        border-bottom: 1px solid color-mix(in srgb, var(--scopeproof-cyan) 35%, transparent);
        padding-bottom: 0.35rem;
    }
    a {
        color: var(--scopeproof-cyan);
    }
    button {
        border-radius: 0.6rem;
    }
    [data-testid="stButton"] > button[kind="primary"] {
        background: var(--scopeproof-lime);
        border-color: var(--scopeproof-lime);
        color: #0d0f12;
    }
    [data-testid="stExpander"] details,
    [data-testid="stVerticalBlockBorderWrapper"] {
        background: var(--scopeproof-surface);
        border-color: color-mix(in srgb, var(--scopeproof-cyan) 28%, transparent);
        border-radius: 0.75rem;
    }
    [data-testid="stAlert"] {
        border-left: 3px solid var(--scopeproof-warning);
    }
    .sp-journey {
        display: flex;
        flex-wrap: wrap;
        gap: .25rem 1rem;
        border-block: 1px solid #36434c;
        padding-block: .4rem;
    }
    .sp-journey > a, .sp-journey > span {
        flex: 1 0 auto;
        padding: .5rem .1rem;
        font-weight: 600;
        font-size: .95rem;
        white-space: nowrap;
    }
    .sp-journey > a {
        color: var(--scopeproof-cyan);
        text-underline-offset: .25em;
    }
    .sp-journey > span { color: #a7b3c3; }
    .sp-journey [aria-hidden] {
        color: #a7b3c3;
        margin-right: .3rem;
        font: .78rem ui-monospace, monospace;
    }
    .sp-summary {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: .75rem;
        margin: .25rem 0;
    }
    .sp-summary dt { color: #bfced7; font-weight: 500; font-size: .9rem; }
    .sp-summary dd {
        margin: 0;
        font-weight: 600;
        font-size: 1.75rem;
        font-variant-numeric: tabular-nums;
    }
    .st-key-review_dashboard {
        border-top: 2px solid var(--scopeproof-cyan);
    }
    @media (max-width: 50rem) {
        .sp-summary { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        [data-testid="stMainBlockContainer"] { padding-inline: 1rem; }
    }
    @media (prefers-reduced-motion: reduce) {
        *, *::before, *::after {
            animation: none !important;
            scroll-behavior: auto !important;
            transition: none !important;
        }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

_STATE_DEFAULTS = {
    "snapshot": None,
    "criteria": [],
    "criteria_confirmed": False,
    "bundle": None,
    "source_text": "",
    "requirements_input": "",
    "resolutions": [],
    "review_state": None,
    "reopened_review_id": None,
    "source_reload_notice": None,
    "saved_review_fingerprint": None,
    "failed_review_save_fingerprint": None,
    "review_save_conflict": False,
    "deleted_review_save_fingerprint": None,
    "review_save_notice": None,
    "replace_unsaved_review_confirmed": False,
    "replace_unsaved_review_reset_pending": False,
    "review_reopen_notice": None,
    "delete_saved_review_confirmed": False,
    "saved_review_deletion_target": None,
    "delete_saved_review_reset_pending": False,
    "saved_review_delete_notice": None,
    "source_load_notice": None,
    "alpha_case_id": None,
    "alpha_case_notice": None,
    "alpha_outcome_notice": None,
    "candidate_files": [],
    "comparison_base_bundle": None,
    "criteria_source_provenance": None,
    "criteria_source_mode": "standard",
    "criteria_source_draft": None,
    "staged_requirements_pr": None,
    "criteria_source_widget_sync_pending": None,
    "source_widget_sync_pending": None,
    "junit_artifact_upload_version": 0,
}
for state_key, default in _STATE_DEFAULTS.items():
    if state_key not in st.session_state:
        st.session_state[state_key] = default

_criteria_source_widget_sync = st.session_state["criteria_source_widget_sync_pending"]
if _criteria_source_widget_sync is not None:
    for _widget_key, _widget_value in _criteria_source_widget_sync.items():
        st.session_state[_widget_key] = _widget_value
    st.session_state["criteria_source_widget_sync_pending"] = None

_source_widget_sync = st.session_state["source_widget_sync_pending"]
if _source_widget_sync is not None:
    for _widget_key, _widget_value in _source_widget_sync.items():
        st.session_state[_widget_key] = _widget_value
    st.session_state["source_widget_sync_pending"] = None

_active_source_provenance = st.session_state["criteria_source_provenance"]
_criteria_source_draft = st.session_state["criteria_source_draft"]
if _criteria_source_draft is not None:
    for _draft_key, _draft_value in _criteria_source_draft.items():
        if _draft_key not in st.session_state:
            st.session_state[_draft_key] = _draft_value
elif _active_source_provenance is not None:
    if "criteria_source_reference" not in st.session_state:
        st.session_state["criteria_source_reference"] = (
            _active_source_provenance.source_uri
        )
    if "criteria_source_revision" not in st.session_state:
        st.session_state["criteria_source_revision"] = (
            _active_source_provenance.source_revision or ""
        )
    if "criteria_source_confirmer" not in st.session_state:
        st.session_state["criteria_source_confirmer"] = (
            _active_source_provenance.confirmed_by
        )


def _retire_current_review_downloads() -> None:
    expired = st.session_state.pop("current_review_export_expired", None)
    if expired is not None:
        expired.set()


def _reset_analysis() -> None:
    st.session_state.pop("response_notice", None)
    detach_ci_inspection()
    st.session_state.pop("handoff_return", None)
    _retire_current_review_downloads()
    st.session_state.pop("ci_junit_mapping_draft", None)
    st.session_state.pop("ci_archive_confirmation", None)
    clear_source_attachment()
    clear_saved_comparison_selection()
    clear_historical_analysis_selection()
    reset_scope_file_selection()
    _clear_runtime_evidence_draft()
    st.session_state["criteria_confirmed"] = False
    st.session_state["bundle"] = None
    st.session_state["resolutions"] = []
    st.session_state["review_state"] = None
    st.session_state["reopened_review_id"] = None
    st.session_state["saved_review_fingerprint"] = None
    st.session_state["failed_review_save_fingerprint"] = None
    st.session_state["review_save_conflict"] = False
    st.session_state["deleted_review_save_fingerprint"] = None
    st.session_state["review_save_notice"] = None
    st.session_state["criteria_source_provenance"] = None
    st.session_state["criteria_source_widget_sync_pending"] = None
    st.session_state["source_widget_sync_pending"] = None
    st.session_state["replace_unsaved_review_reset_pending"] = True
    st.session_state["final_acceptance_note_reset_pending"] = True


def _remember_criteria_source_draft() -> None:
    """Preserve raw source fields across reruns that occur before their widgets render."""

    st.session_state["staged_requirements_pr"] = None
    if st.session_state.get("alpha_feedback_mode", False):
        source_reference = str(
            st.session_state.get("requirements_source_url", "")
        )
    elif st.session_state.get("criteria_source_mode") == "demo":
        source_reference = CONSTRUCTED_DEMO_CRITERIA_SOURCE_URI
    else:
        source_reference = str(
            st.session_state.get("criteria_source_reference", "")
        )
    st.session_state["criteria_source_draft"] = {
        "criteria_source_reference": source_reference,
        "criteria_source_revision": str(
            st.session_state.get("criteria_source_revision", "")
        ),
        "criteria_source_confirmer": str(
            st.session_state.get("criteria_source_confirmer", "")
        ),
    }


def _apply_criteria_update(
    operation: Callable[[], list[Criterion]],
    success_message: str,
    *,
    consumed_input_keys: tuple[str, ...] = (),
) -> None:
    if scope_draft_pending():
        return
    try:
        updated_criteria = operation()
    except ValueError:
        st.error(
            "Criteria could not be updated. The current review remains unchanged. "
            "Verify the edit and try again."
        )
    else:
        st.session_state["staged_requirements_pr"] = None
        st.session_state["criteria"] = updated_criteria
        if consumed_input_keys:
            st.session_state["criteria_authoring_reset_keys"] = consumed_input_keys
        _reset_analysis()
        st.success(success_message)
        st.rerun()


def _review_state_fingerprint(state: ReviewState) -> str:
    """Return a deterministic session-only identity for a validated review state."""
    return JsonReviewStore.state_fingerprint(state)


def _history_positions(state: ReviewState, fingerprint: str, reviewer: str) -> set[int] | None:
    """Filter display only. Comparisons still use the complete recorded history."""
    if len(state.resolution_events) < 2:
        return None
    targets: dict[str, set[int]] = {}
    individual: dict[str, set[int]] = {}
    for position, event in enumerate(state.resolution_events, 1):
        criterion = event.criterion_id
        group = "Final decisions" if criterion is None else f"Criterion {criterion}"
        targets.setdefault(group, set()).add(position)
        target = "Final acceptance" if criterion is None else criterion
        label = f"Event {position} · revision {event.criteria_revision_number} · {target}"
        individual[label] = {position}
    selected = st.selectbox(
        "Show resolution events", ["All events", *targets, *reversed(individual)],
        key=f"history_view_{fingerprint}_{source_text_sha256(reviewer)}",
        help="Search by event number or criterion ID across revisions. "
        "Filtering keeps the original event numbers and comparisons.",
    )
    return targets.get(selected) or individual.get(selected)


def _clear_final_acceptance_note() -> None:
    st.session_state["final_acceptance_note"] = ""
    st.session_state.pop("final_acceptance_note_context", None)
    st.session_state.pop("ci_note_insert", None)
    st.session_state.pop("ci_note_block_digest", None)
    st.session_state.pop("ci_note_snapshot", None)
    st.session_state.pop("ci_note_display", None)
    st.session_state.pop("ci_note_reference_warning", None)
    st.session_state.pop("final_acceptance_export_expired", None)


def _open_final_acceptance_note(state: ReviewState | None, reviewer: str) -> None:
    """Open a draft for the review and reviewer shown beside the action."""
    if state is not None and not (
        scope_draft_pending() or selected_reference_draft_pending()
        or st.session_state["review_save_conflict"]
    ):
        st.session_state.setdefault("final_acceptance_export_expired", Event()).set()
        st.session_state["final_acceptance_note_context"] = (
            _review_state_fingerprint(state), reviewer,
        )


def _review_matches_local_save(state: ReviewState) -> bool:
    saved_fingerprint = st.session_state["saved_review_fingerprint"]
    return bool(
        saved_fingerprint
        and not st.session_state["review_save_conflict"]
        and saved_fingerprint == _review_state_fingerprint(state)
    )


def _persist_review_state(state: ReviewState, store: JsonReviewStore) -> bool:
    if st.session_state["review_save_conflict"]:
        return False
    fingerprint = _review_state_fingerprint(state)
    try:
        store.save(
            state,
            expected_fingerprint=st.session_state["saved_review_fingerprint"],
        )
    except StaleReviewState:
        st.session_state["failed_review_save_fingerprint"] = fingerprint
        st.session_state["review_save_conflict"] = True
        return False
    except (OSError, ValueError):
        st.session_state["failed_review_save_fingerprint"] = fingerprint
        return False
    st.session_state["saved_review_fingerprint"] = fingerprint
    st.session_state["failed_review_save_fingerprint"] = None
    st.session_state["review_save_conflict"] = False
    st.session_state["deleted_review_save_fingerprint"] = None
    return True


def _autosave_review_if_eligible(
    *,
    state: ReviewState | None,
    store: JsonReviewStore,
    store_available: bool,
    has_pending_review_input: bool,
) -> bool:
    if (
        state is None or not store_available or has_pending_review_input
        or st.session_state["review_save_conflict"]
    ):
        return False
    fingerprint = _review_state_fingerprint(state)
    suppressed = {
        st.session_state["saved_review_fingerprint"],
        st.session_state["failed_review_save_fingerprint"],
        st.session_state["deleted_review_save_fingerprint"],
    }
    if fingerprint in suppressed:
        return False
    if not _persist_review_state(state, store):
        return False
    st.session_state["review_save_notice"] = (
        f"Review saved automatically. ID: {state.review.review_id}."
    )
    return True


def _refresh_clean_review_from_local_store(
    state: ReviewState | None,
    *,
    store: JsonReviewStore,
    store_available: bool,
    has_pending_review_input: bool,
) -> ReviewState | None:
    """Refresh a clean open review before rendering or exporting persisted truth."""

    if state is None:
        return state
    expected_fingerprint = st.session_state["saved_review_fingerprint"]
    current_fingerprint = _review_state_fingerprint(state)
    if not store_available:
        if expected_fingerprint:
            st.session_state["saved_review_fingerprint"] = None
            st.session_state["failed_review_save_fingerprint"] = current_fingerprint
            st.session_state["review_save_conflict"] = True
        return state
    if not expected_fingerprint or current_fingerprint != expected_fingerprint:
        return state
    try:
        with store.locked_load(state.review.review_id) as persisted:
            persisted_fingerprint = _review_state_fingerprint(persisted)
            if persisted_fingerprint == expected_fingerprint:
                return state
            if has_pending_review_input:
                st.session_state["failed_review_save_fingerprint"] = current_fingerprint
                st.session_state["review_save_conflict"] = True
                return state
            # Retire the previous form while keeping inspection if the scope context matches.
            discard_scope_decision_draft()
            _hydrate_reopened_review(persisted)
            st.session_state["review_save_notice"] = (
                "Review refreshed from local storage after an external update."
            )
            return persisted
    except FileNotFoundError:
        st.session_state["saved_review_fingerprint"] = None
        st.session_state["deleted_review_save_fingerprint"] = current_fingerprint
        st.session_state["review_save_conflict"] = False
        return state
    except (OSError, ValueError):
        st.session_state["saved_review_fingerprint"] = None
        st.session_state["failed_review_save_fingerprint"] = current_fingerprint
        st.session_state["review_save_conflict"] = True
        return state


@contextmanager
def _locked_review_status_snapshot(
    state: ReviewState | None,
    *,
    store: JsonReviewStore,
    store_available: bool,
    has_pending_review_input: bool,
) -> Iterator[bool]:
    """Lock persisted review truth and signal when the page needs to refresh."""

    if state is None or not store_available:
        _refresh_clean_review_from_local_store(
            state,
            store=store,
            store_available=store_available,
            has_pending_review_input=has_pending_review_input,
        )
        yield False
        return
    expected_fingerprint = st.session_state["saved_review_fingerprint"]
    current_fingerprint = _review_state_fingerprint(state)
    if not expected_fingerprint or current_fingerprint != expected_fingerprint:
        yield False
        return
    lock_stack = ExitStack()
    try:
        persisted = lock_stack.enter_context(
            store.locked_load(state.review.review_id)
        )
    except FileNotFoundError:
        lock_stack.close()
        st.session_state["saved_review_fingerprint"] = None
        st.session_state["deleted_review_save_fingerprint"] = current_fingerprint
        st.session_state["review_save_conflict"] = False
        yield False
        return
    except (OSError, ValueError):
        lock_stack.close()
        st.session_state["saved_review_fingerprint"] = None
        st.session_state["failed_review_save_fingerprint"] = current_fingerprint
        st.session_state["review_save_conflict"] = True
        yield False
        return
    try:
        persisted_fingerprint = _review_state_fingerprint(persisted)
        if persisted_fingerprint != expected_fingerprint:
            if not has_pending_review_input:
                # Hydrate on the next pass, before widgets for the old state exist.
                yield True
                return
            st.session_state["failed_review_save_fingerprint"] = current_fingerprint
            st.session_state["review_save_conflict"] = True
        yield False
    finally:
        lock_stack.close()


def _mark_open_review_deleted(review_id: str) -> bool:
    current: ReviewState | None = st.session_state["review_state"]
    if current is None or current.review.review_id != review_id:
        return False
    current_fingerprint = _review_state_fingerprint(current)
    st.session_state["saved_review_fingerprint"] = None
    st.session_state["deleted_review_save_fingerprint"] = current_fingerprint
    st.session_state["review_save_conflict"] = False
    if st.session_state["failed_review_save_fingerprint"] == current_fingerprint:
        st.session_state["failed_review_save_fingerprint"] = None
    return True


def _render_local_review_storage(
    state: ReviewState,
    *,
    store: JsonReviewStore,
    store_available: bool,
    has_pending_review_input: bool,
    pending_messages: list[str],
) -> None:
    current_fingerprint = _review_state_fingerprint(state)
    review_matches_local_save = bool(
        _review_matches_local_save(state) and not has_pending_review_input
    )
    save_failed = (
        st.session_state["failed_review_save_fingerprint"] == current_fingerprint
    )
    save_conflict = st.session_state["review_save_conflict"]
    save_deleted = (
        st.session_state["deleted_review_save_fingerprint"] == current_fingerprint
    )
    with st.expander("Local review storage", expanded=save_failed):
        st.caption("Storage directory:")
        st.text(str(store.directory))
        st.caption("Current review ID")
        st.code(state.review.review_id, language=None)
        for message in pending_messages:
            st.caption(message)
        if not store_available:
            if save_conflict:
                export_availability = "exports require a verified saved review."
            elif has_pending_review_input:
                export_availability = (
                    "exports remain unavailable until pending review inputs are confirmed, "
                    "submitted, discarded, or cleared."
                )
            else:
                export_availability = "exports remain available."
            st.warning(
                "Local saving is unavailable. The current review remains open as unsaved work, "
                f"and {export_availability} Verify that the ScopeProof review directory is a "
                "regular local directory; ScopeProof will recheck it on the next interaction."
            )
        elif review_matches_local_save:
            st.caption("Saved locally — current review matches local storage.")
        elif save_conflict:
            st.warning(
                "The saved review changed outside this workbench. Reopen it before saving "
                "again so newer lifecycle events are not overwritten. This open review "
                "remains available as unsaved work."
            )
        elif save_failed:
            st.error(
                "The review could not be saved locally. The current review remains open as "
                "unsaved work. Verify the local review directory and review integrity, then "
                "try again."
            )
        elif save_deleted:
            st.caption("Deleted locally — use Save now to recreate this review.")
        save_label = "Retry local save" if save_failed else "Save now"
        save_clicked = st.button(
            save_label,
            key="save_review",
            disabled=(
                review_matches_local_save
                or has_pending_review_input
                or not store_available
                or save_conflict
            ),
        )
        if save_clicked and not has_pending_review_input and source_authority_check(state)():
            if _persist_review_state(state, store):
                st.session_state["review_save_notice"] = (
                    f"Review saved locally. ID: {state.review.review_id}."
                )
                st.rerun()
            else:
                if st.session_state["review_save_conflict"]:
                    st.warning(
                        "The saved review changed outside this workbench. Reopen it before "
                        "saving again so newer lifecycle events are not overwritten. This "
                        "open review remains available as unsaved work."
                    )
                else:
                    st.error(
                        "The review could not be saved locally. The current review remains "
                        "open as unsaved work. Verify the local review directory and review "
                        "integrity, then try again."
                    )


def _record_reopened_source_reload(
    snapshot: PullRequestSnapshot, *, staged_saved_requirements: bool = False,
) -> None:
    """Compare a reopened review with the same PR before invalidating its analysis."""
    state: ReviewState | None = st.session_state["review_state"]
    reopened_id: str | None = st.session_state["reopened_review_id"]
    st.session_state["source_reload_notice"] = None
    st.session_state["comparison_base_bundle"] = None
    st.session_state.pop("refresh_source", None)
    st.session_state.pop("refreshed_requirements_pair", None)
    if (
        state is not None
        and reopened_id == state.review.review_id
        and state.review.repository == snapshot.repository
        and state.review.pr_number == snapshot.pr_number
    ):
        notice = JsonReviewStore.detect_head_change(state, snapshot)
        st.session_state["source_reload_notice"] = notice
        if state.bundle is not None:
            st.session_state["comparison_base_bundle"] = state.bundle.model_copy(deep=True)
            if staged_saved_requirements:
                st.session_state["refresh_source"] = RefreshSource(
                    state.review.review_id, st.session_state["saved_review_fingerprint"],
                    snapshot.head_sha, snapshot.base_sha,
                )


def _saved_requirements_for_refresh(
    state: ReviewState | None, snapshot: PullRequestSnapshot, store: JsonReviewStore,
) -> CriteriaRevision | None:
    """Read the exact reopened record before copying its requirements as a draft."""
    if (
        state is None
        or snapshot.repository_visibility is not RepositoryVisibility.VERIFIED_PUBLIC
        or snapshot.repository.casefold() != state.review.repository.casefold()
        or snapshot.pr_number != state.review.pr_number
        or not _review_matches_local_save(state)
    ):
        return None
    revision = state.criteria_revision
    provenance = revision.source_provenance
    if (
        not revision.confirmed
        or provenance is None
        or provenance.source_uri == CONSTRUCTED_DEMO_CRITERIA_SOURCE_URI
    ):
        return None
    try:
        saved = load_discovered_review(
            store, state.review.review_id,
            expected_fingerprint=st.session_state["saved_review_fingerprint"],
        )
    except (OSError, ValueError):
        return None
    return saved.criteria_revision


def _checklist_sources(text: str, criteria: list[Criterion]) -> dict[str, tuple[str, str]]:
    """Quote checklist items by ID and line. Keep extra source lines separately labeled."""
    if text != st.session_state["source_text"] or not any(c.source_span for c in criteria):
        return {}
    try:
        preview = preview_checklist(text)
    except ValueError:
        return {}
    # A full reconciliation keeps audit IDs when source positions change.
    complete = complete_anchors(preview, criteria)
    listed = {c.source_span: c for c in preview.listed}
    additional = {f"L{row.number}": row.text for row in preview.other_lines}
    sources = {}
    for item in criteria:
        cid, span = item.criterion_id, item.source_span
        if span in listed and (complete or listed[span].criterion_id == cid):
            sources[cid] = f"Prepared checklist · {span}", listed[span].text
        elif span and span in additional:
            sources[cid] = f"Additional source · {span}", additional[span]
    return sources


def _prepare_from_text(text: str, checklist: list[Criterion] | None = None) -> None:
    st.session_state["staged_requirements_pr"] = None
    st.session_state["criteria"] = checklist if checklist is not None else [
        Criterion(criterion_id=draft.criterion_id, text=draft.text)
        for draft in parse_criteria(text)
    ]
    _clear_criteria_draft(st.session_state["criteria"])
    _reset_analysis()


def _hydrate_reopened_review(state: ReviewState) -> None:
    """Restore persisted review state without claiming its source snapshot is loaded."""
    detach_ci_inspection()
    st.session_state.pop("response_notice", None)
    st.session_state.pop("handoff_return", None)
    _retire_current_review_downloads()
    clear_source_attachment()
    clear_saved_comparison_selection()
    clear_historical_analysis_selection()
    _clear_runtime_evidence_draft()
    st.session_state["snapshot"] = None
    st.session_state.pop("invalidated_requirements_pr", None)
    st.session_state["staged_requirements_pr"] = None
    st.session_state.pop("staged_issue_identity", None)
    st.session_state.pop("issue_revision_change", None)
    st.session_state["criteria"] = state.criteria_revision.criteria
    _clear_criteria_draft(state.criteria_revision.criteria)
    _clear_criteria_authoring_drafts(("new_criterion_text", "split_criterion_text"))
    st.session_state["criteria_confirmed"] = state.review.criteria_confirmed
    st.session_state["bundle"] = state.bundle
    st.session_state["source_text"] = state.criteria_revision.source_text
    st.session_state["requirements_input"] = state.criteria_revision.source_text
    st.session_state["resolutions"] = []
    st.session_state["review_state"] = state
    st.session_state["reopened_review_id"] = state.review.review_id
    st.session_state["source_reload_notice"] = None
    st.session_state["saved_review_fingerprint"] = _review_state_fingerprint(state)
    st.session_state["failed_review_save_fingerprint"] = None
    st.session_state["review_save_conflict"] = False
    st.session_state["deleted_review_save_fingerprint"] = None
    st.session_state["review_save_notice"] = None
    st.session_state["candidate_files"] = []
    unchanged_candidate_paths = (
        sorted(
            {
                item.file_path
                for item in [*state.bundle.evidence, *active_references(state.bundle)]
                if item.source_scope is EvidenceSourceScope.UNCHANGED_CANDIDATE
            }
        )
        if state.bundle is not None
        else []
    )
    st.session_state["source_widget_sync_pending"] = {
        "pr_url": (
            f"https://github.com/{state.review.repository}/pull/"
            f"{state.review.pr_number}"
        ),
        "candidate_paths": "\n".join(unchanged_candidate_paths),
    }
    st.session_state["comparison_base_bundle"] = None
    st.session_state.pop("refresh_source", None)
    st.session_state.pop("refreshed_requirements_pair", None)
    st.session_state["alpha_case_id"] = None
    provenance = state.review.criteria_source_provenance
    st.session_state["criteria_source_provenance"] = provenance
    st.session_state["criteria_source_mode"] = (
        "demo"
        if provenance is not None
        and provenance.source_uri == CONSTRUCTED_DEMO_CRITERIA_SOURCE_URI
        else "standard"
    )
    st.session_state["criteria_source_reference"] = (
        provenance.source_uri if provenance is not None else ""
    )
    st.session_state["criteria_source_revision"] = (
        provenance.source_revision or "" if provenance is not None else ""
    )
    st.session_state["criteria_source_confirmer"] = (
        provenance.confirmed_by if provenance is not None else ""
    )
    st.session_state["criteria_source_draft"] = {
        "criteria_source_reference": st.session_state["criteria_source_reference"],
        "criteria_source_revision": st.session_state["criteria_source_revision"],
        "criteria_source_confirmer": st.session_state["criteria_source_confirmer"],
    }
    st.session_state["replace_unsaved_review_reset_pending"] = True
    st.session_state["final_acceptance_note_reset_pending"] = True


def _analyze(*, unchanged_files: list[RetrievedFile] | None = None) -> ReviewBundle:
    snapshot = st.session_state["snapshot"]
    criteria = st.session_state["criteria"]
    input_origin = (
        ReviewInputOrigin.CONSTRUCTED_DEMO
        if st.session_state["criteria_source_mode"] == "demo"
        else ReviewInputOrigin.LIVE_PUBLIC_GITHUB
    )
    require_verified_public_origin(snapshot.repository_visibility, input_origin)
    review = Review(
        repository=snapshot.repository,
        repository_visibility=snapshot.repository_visibility,
        pr_number=snapshot.pr_number,
        base_sha=snapshot.base_sha,
        head_sha=snapshot.head_sha,
        check_state=snapshot.check_state,
        ci_observation=snapshot.ci_observation,
        criteria_confirmed=st.session_state["criteria_confirmed"],
        criteria_source_provenance=st.session_state["criteria_source_provenance"],
        ingestion_state=snapshot.ingestion_state,
        ingestion_warnings=snapshot.warnings,
        skipped_files=snapshot.skipped_files,
        changed_file_inventory=snapshot.scope_inventory(),
        input_origin=input_origin,
        analysis_source_identity=current_core_source_identity(),
    )
    retrieval_result = retrieve_evidence_with_diagnostics(
        snapshot, criteria,
        unchanged_files=(
            st.session_state["candidate_files"] if unchanged_files is None else unchanged_files
        ),
    )
    evidence = retrieval_result.evidence
    findings = build_findings(criteria, evidence, snapshot.ingestion_state)
    resolutions = st.session_state["resolutions"]
    gate = evaluate_gate(review, criteria, findings, resolutions, evidence)
    return ReviewBundle(
        review=review,
        source_text=st.session_state["source_text"],
        criteria=criteria,
        evidence=evidence,
        retrieval_diagnostics=retrieval_result.diagnostics,
        findings=findings,
        resolutions=resolutions,
        gate=gate,
    )


def _status_label(value: str) -> str:
    return value.replace("_", " ").title()


def _request_inspection(
    fingerprint: str, criterion_id: str, *, context: str | None = None,
) -> None:
    # The event can arrive in the same interaction as new draft fields or a changed upload.
    st.session_state["criterion_inspection_request"] = (fingerprint, criterion_id, context)


def _request_overview_blocker(fingerprint: str, criterion_id: str) -> None:
    st.session_state["decision_overview_blocker_request"] = (fingerprint, criterion_id)


def _render_decision_overview(
    bundle: ReviewBundle,
    *,
    fingerprint: str,
    blocker_ids: list[str],
    revalidation_failed: bool,
    source_conflict: bool,
    source_conflict_detail: str | None,
    store_available: bool,
    has_pending_inputs: bool,
) -> None:
    refresh_required = source_conflict or revalidation_failed
    review = bundle.review
    st.markdown("### Decision overview")
    if refresh_required:
        st.markdown("**Decision status: Refresh required**")
    else:
        st.markdown(f"**Recorded verdict: {review_status_label(bundle.gate.verdict)}**")
    st.text(f"Reviewed head: {review.head_sha}")
    snapshot = st.session_state["snapshot"]
    if source_conflict:
        st.caption("Source observations conflict with this analysis.")
        if source_conflict_detail is not None:
            st.text(source_conflict_detail)
    elif review.input_origin is ReviewInputOrigin.CONSTRUCTED_DEMO:
        st.caption("Constructed demo. The reviewed head comes from the fixture.")
    elif snapshot is not None and (
        snapshot.repository, snapshot.pr_number, snapshot.head_sha
    ) == (review.repository, review.pr_number, review.head_sha):
        st.caption("Source loaded for the reviewed head.")
    else:
        st.caption("Saved analysis. Current PR head unverified in this view.")
    st.text(f"Recorded final acceptance: {'Yes' if review.final_acceptance else 'No'}")

    if revalidation_failed:
        save_status = "Revalidation required"
    elif not store_available:
        save_status = "Local storage unavailable"
    elif has_pending_inputs:
        save_status = "Pending inputs excluded"
    elif st.session_state["saved_review_fingerprint"] == fingerprint:
        save_status = "Saved locally"
    elif st.session_state["deleted_review_save_fingerprint"] == fingerprint:
        save_status = "Deleted locally"
    else:
        save_status = "Unsaved"
    st.text(f"Local save: {save_status}")

    if refresh_required:
        st.markdown("[See refresh guidance](#6-summary-and-export)")
        return
    count = len(blocker_ids)
    preview = ", ".join(blocker_ids[:3])
    if count > 3:
        preview += f" and {count - 3} more"
    st.text(f"Blocking criteria ({count}): {preview or 'None'}")
    render_scope_overview(bundle)
    if bundle.gate.reason_codes:
        st.caption("Gate reasons: " + " · ".join(map(_status_label, bundle.gate.reason_codes)))
    if not blocker_ids:
        st.markdown("[See next steps](#6-summary-and-export)")
        return
    next_id = blocker_ids[0]
    if not has_pending_inputs and st.session_state.get("selected_criterion") == next_id:
        st.markdown(f"[Go to {next_id} decision controls](#4-criterion-review)")
    else:
        st.button(
            f"Open next blocker · {next_id}",
            key="open_next_overview_blocker",
            disabled=has_pending_inputs,
            on_click=_request_overview_blocker,
            args=(fingerprint, next_id),
        )


def _render_comparison_reference(
    label: str, reference: EvidenceReference | None, *, show_context: bool = False,
) -> None:
    """Render one validated comparison reference without trusting its text as Markdown."""

    if reference is None:
        return
    st.markdown(f"**{label}**")
    st.caption(comparison_candidate_label(reference))
    st.caption("Immutable location")
    st.code(
        f"{reference.file_path}:L{reference.line_start}-L{reference.line_end}"
        f" @ {reference.commit_sha}",
        language=None,
    )
    st.caption("Candidate excerpt")
    st.code(reference.excerpt, language=None)
    if show_context:
        if reference.context_excerpt is None:
            st.caption("No surrounding context was recorded.")
        else:
            st.caption("Recorded source context")
            st.code(reference.context_excerpt, language=None)
    st.markdown(render_artifact_reference_markdown(reference.permalink))


def _criteria_draft_pending(criteria: list[Criterion]) -> bool:
    return any(
        criterion_editor_values(item) != (item.text, item.priority, item.required_evidence_level)
        for item in criteria
    )


def _discard_staged_key(target: str, text: str, criteria: list[Criterion]) -> str:
    """Bind discard consent to the target and the edits the reviewer can see."""
    draft = (
        target, text, canonical_criteria_sha256(criteria),
        st.session_state["criteria_source_draft"],
        st.session_state.get("new_criterion_text", ""),
        st.session_state.get("split_criterion_text", ""),
        st.session_state.get("split_criterion_id") if st.session_state.get("split_criterion_text")
        else None,
        [criterion_editor_values(item) for item in criteria],
    )
    return "discard_staged_" + source_text_sha256(json.dumps(draft, sort_keys=True))


def _clear_criteria_draft(criteria: list[Criterion]) -> None:
    """Let the editor rebuild from the current criteria defaults."""
    for item in criteria:
        for field in ("text", "priority", "level"):
            st.session_state.pop(f"criterion_{field}_{item.criterion_id}", None)


def _criteria_authoring_draft_pending() -> bool:
    return any(
        bool(str(st.session_state.get(key, "")).strip())
        for key in ("new_criterion_text", "split_criterion_text")
    )


def _clear_criteria_authoring_drafts(keys: tuple[str, ...]) -> None:
    for key in keys:
        st.session_state[key] = ""


def _requirements_draft_pending() -> bool:
    return st.session_state.get("requirements_input", "") != st.session_state.get(
        "source_text", ""
    )


def _criteria_source_draft_pending(criteria: list[Criterion]) -> bool:
    """Return whether typed source identity differs from the confirmed snapshot."""

    provenance = st.session_state.get("criteria_source_provenance")
    if provenance is None:
        return False
    if st.session_state.get("alpha_feedback_mode", False):
        source_reference = str(
            st.session_state.get("requirements_source_url", "")
        ).strip()
    elif st.session_state.get("criteria_source_mode") == "demo":
        source_reference = CONSTRUCTED_DEMO_CRITERIA_SOURCE_URI
    else:
        source_reference = str(
            st.session_state.get("criteria_source_reference", "")
        ).strip()
    source_revision = (
        str(st.session_state.get("criteria_source_revision", "")).strip() or None
    )
    confirmer = str(st.session_state.get("criteria_source_confirmer", "")).strip()
    return bool(
        source_reference != provenance.source_uri
        or source_revision != provenance.source_revision
        or confirmer != provenance.confirmed_by
        or source_text_sha256(st.session_state.get("source_text", ""))
        != provenance.source_text_sha256
        or canonical_criteria_sha256(criteria)
        != provenance.normalized_criteria_sha256
    )


def _clear_requirements_draft() -> None:
    st.session_state["requirements_input"] = st.session_state["source_text"]


def _junit_artifact_upload_key() -> str:
    version = int(st.session_state["junit_artifact_upload_version"])
    return (
        "junit_artifact_upload"
        if version == 0
        else f"junit_artifact_upload_{version}"
    )


def _junit_audit_draft_pending() -> bool:
    return junit_withdrawal_draft_pending() or junit_correction_draft_pending()


RUNTIME_TEXT_FIELDS = (
    "runtime_artifact_reference",
    "runtime_scenario",
    "runtime_environment",
    "runtime_result",
    "runtime_reviewer",
    "runtime_limitations",
)


def _runtime_widget_key(field: str, form_id: str) -> str:
    return f"{field}_{form_id}"


def _runtime_draft_pending() -> bool:
    if st.session_state.get("repeat_build_draft") is not None:
        return True
    form_id = st.session_state.get("runtime_verification_form_id")
    if form_id is None:
        return False
    return any(
        st.session_state.get(_runtime_widget_key(field, form_id), "")
        for field in RUNTIME_TEXT_FIELDS
    ) or (
        st.session_state.get(
            _runtime_widget_key("runtime_evidence_level", form_id), EvidenceLevel.E3,
        )
        != EvidenceLevel.E3
    )


def _criterion_detail_draft_pending(
    *, include_selected_reference: bool = True, include_junit_withdrawal: bool = True,
    include_junit_correction: bool = True,
) -> bool:
    junit_pending = bool(
        st.session_state.get(_junit_artifact_upload_key())
        or str(st.session_state.get("junit_importer", "")).strip()
        or str(st.session_state.get("junit_limitations", "")).strip()
        or st.session_state.get("junit_mapping_scopes", [])
        or st.session_state.get("junit_mapping_draft") is not None
    )
    selected_pending = include_selected_reference and selected_reference_draft_pending()
    withdrawal_pending = include_junit_withdrawal and junit_withdrawal_draft_pending()
    correction_pending = include_junit_correction and junit_correction_draft_pending()
    return (
        selected_pending or junit_pending or withdrawal_pending or correction_pending
        or _runtime_draft_pending()
    ) or (
        st.session_state.get("resolution_decision") is not None
        or bool(str(st.session_state.get("resolution_note", "")))
        or "manual_evidence_level" in st.session_state
    )


def _replacement_context(state: ReviewState) -> str:
    """Bind permission to discard unsaved work to the edits and targets shown."""
    fields = (
        "pr_url", "candidate_paths", "saved_reopen_review_id", "reopen_review_id",
        "selected_criterion", "decision_reviewer", "resolution_decision", "resolution_note",
        "manual_evidence_level", "selected_reference_action", "selected_reference_target",
        "selected_reference_reason", "selected_reference_source", "selected_reference_line",
        "selected_reference_query", "selected_reference_reviewer", "selected_reference_rationale",
        "junit_importer", "junit_limitations", "junit_mapping_target", "junit_mapping_scopes",
        "junit_mapping_remove_criterion", "junit_mapping_remove_cases",
        "junit_withdrawal_target", "junit_withdrawal_reviewer",
        "junit_withdrawal_reason", "junit_correction_target", "junit_correction_criterion",
        "junit_correction_cases", "junit_correction_remove", "junit_correction_reviewer",
        "junit_correction_reason", "junit_correction_confirm",
    )
    edits = {field: st.session_state.get(field) for field in fields}
    form_id = st.session_state["runtime_verification_form_id"]
    for field in (*RUNTIME_TEXT_FIELDS, "runtime_evidence_level"):
        edits[field] = st.session_state.get(_runtime_widget_key(field, form_id))
    # A newly previewed upload initializes an empty mapping after this checkbox.
    mapping = st.session_state.get("junit_mapping_draft")
    if mapping is not None and mapping.selections:
        edits["mapping"] = mapping.model_dump_json()
    correction = st.session_state.get("junit_correction_draft")
    if correction is not None and st.session_state.get("junit_correction_dirty"):
        edits["correction"] = correction.model_dump_json()
    # The upload ID distinguishes replacement files without reading their contents.
    upload = st.session_state.get(_junit_artifact_upload_key())
    edits["upload_id"] = upload.file_id if upload is not None else None
    edits["review"] = _review_state_fingerprint(state)
    return _discard_staged_key(
        json.dumps(edits, sort_keys=True), st.session_state["requirements_input"],
        st.session_state["criteria"],
    )


def _clear_runtime_evidence_draft() -> None:
    # A retired widget payload must never populate a later form, even on the same criterion.
    st.session_state.pop("repeat_build_draft", None)
    st.session_state["runtime_verification_form_id"] = str(uuid4())


def _seed_runtime_setup(previous: RuntimeEvidence) -> str:
    _clear_runtime_evidence_draft()
    form_id = st.session_state["runtime_verification_form_id"]
    st.session_state[_runtime_widget_key("runtime_scenario", form_id)] = previous.scenario
    st.session_state[_runtime_widget_key("runtime_environment", form_id)] = previous.environment
    return form_id


def _clear_resolution_draft() -> None:
    st.session_state.pop("disabled_resolution_draft", None)
    st.session_state.pop("enabled_criterion_resolution", None)
    st.session_state["resolution_decision"] = None
    st.session_state["resolution_note"] = ""
    st.session_state.pop("manual_evidence_level", None)


def _clear_junit_import_draft() -> None:
    st.session_state.pop(_junit_artifact_upload_key(), None)
    st.session_state["junit_artifact_upload_version"] += 1
    st.session_state["junit_importer"] = ""
    st.session_state["junit_limitations"] = ""
    st.session_state["junit_mapping_scopes"] = []
    clear_junit_mapping_draft()


def _clear_criterion_detail_drafts() -> bool:
    """Clear unsaved target-specific inputs and report whether any draft existed."""
    had_pending_input = _criterion_detail_draft_pending()
    _clear_runtime_evidence_draft()
    _clear_resolution_draft()
    _clear_junit_import_draft()
    clear_junit_withdrawal_draft()
    clear_junit_correction_draft()
    clear_selected_reference_draft()
    return had_pending_input


def _render_sidebar_step(text: str, anchor: str | None = None) -> None:
    st.markdown(f"[{text}]({anchor})" if anchor is not None else text)


def _render_loaded_source_identity(snapshot: PullRequestSnapshot) -> None:
    changed_file_count = len(snapshot.files)
    changed_file_label = "file" if changed_file_count == 1 else "files"
    with st.container(border=True):
        st.markdown("**Loaded source**")
        st.text(f"{snapshot.repository} · PR #{snapshot.pr_number}")
        st.caption("Head SHA")
        st.code(snapshot.head_sha, language=None)
        st.caption(
            f"{changed_file_count} changed {changed_file_label} fetched · "
            f"{_status_label(snapshot.ingestion_state.value)} ingestion"
        )


def _clear_matrix_view() -> None:
    st.session_state.update(
        matrix_search="", matrix_order="Confirmed order", status_filter=[],
        priority_filter=[], blocking_only=False, evidence_level_filter=[],
    )


def _render_ci_observation_summary(bundle: ReviewBundle) -> None:
    observation = bundle.review.ci_observation
    with st.container(border=True):
        st.markdown("**Observed CI and verification boundary**")
        st.caption(f"Observed CI: {_status_label(observation.state.value)}")
        st.caption(
            f"Collection: {'Complete' if observation.collection_complete else 'Incomplete'}"
        )
        st.caption(
            f"{observation.total_check_runs} total · "
            f"{observation.successful_check_runs} successful · "
            f"{observation.pending_check_runs} pending · "
            f"{observation.failing_check_runs} failing · "
            f"{observation.neutral_check_runs} neutral · "
            f"{observation.skipped_check_runs} skipped · "
            f"{observation.concrete_legacy_status_count} concrete legacy statuses"
        )
        st.caption("Deterministic reason")
        st.text(observation.reason)
        st.caption(
            "Runtime verification: "
            f"{bundle.runtime_verification_state.value.replace('_', ' ').capitalize()}"
        )
        if (
            observation.state is not CheckState.PASSING
            or not observation.collection_complete
            or observation.skipped_check_runs > 0
        ):
            if observation.state is not CheckState.PASSING or not observation.collection_complete:
                st.warning(
                    "Observed CI has a limiting state. Review its deterministic reason before "
                    "relying on the gate."
                )
            if observation.skipped_check_runs > 0:
                st.warning(
                    "Observed CI includes skipped checks. Skipped checks were not executed; "
                    "review its deterministic reason and CI details before relying on the gate."
                )

    with st.expander("CI details and evidence boundary", expanded=False):
        if observation.skipped_check_names:
            st.caption("Skipped CI checks (unexecuted)")
            for name in observation.skipped_check_names:
                st.text(name)
        if observation.collection_notes:
            st.caption("CI collection diagnostics")
            for note in observation.collection_notes:
                st.text(note)
        st.caption(
            "Static candidates and observed CI do not establish runtime verification. "
            "Runtime evidence and reviewer decisions remain separate."
        )
        if bundle.research_context is not None:
            st.caption("Public engineering research · Stage 1 credit: 0")
            st.caption("Case ID")
            st.code(bundle.research_context.case_id, language=None)
            st.text(bundle.research_context.boundary_note)


def _render_ingestion_limitations(source: PullRequestSnapshot | Review | None) -> None:
    if source is None or source.ingestion_state is not IngestionState.PARTIAL:
        return
    ingestion_warnings = (
        source.warnings
        if isinstance(source, PullRequestSnapshot)
        else source.ingestion_warnings
    )
    st.warning(
        "Partial PR ingestion: ScopeProof did not inspect every changed file. Results remain "
        "bounded to the files retrieved, and the gate cannot be Ready. Narrow or split the PR, "
        "then reload it for a complete review."
    )
    if ingestion_warnings:
        st.caption("Ingestion details reported by the repository adapter:")
        for warning in ingestion_warnings:
            st.code(warning, language=None)
    if source.skipped_files:
        with st.expander(f"Skipped changed files ({len(source.skipped_files)})"):
            st.caption("These paths were not inspected and are not evidence for any criterion.")
            for path in source.skipped_files:
                st.code(path, language=None)


if st.session_state["replace_unsaved_review_reset_pending"]:
    st.session_state["replace_unsaved_review_confirmed"] = False
    st.session_state["replace_unsaved_review_reset_pending"] = False
if st.session_state["delete_saved_review_reset_pending"]:
    st.session_state["delete_saved_review_reset_pending"] = False
    st.session_state["saved_reopen_review_id"] = None
    clear_saved_delete_confirmation()
if st.session_state.pop("selected_reference_form_reset_pending", False):
    clear_selected_reference_draft()
if st.session_state.pop("junit_import_form_reset_pending", False):
    _clear_junit_import_draft()
if st.session_state.pop("junit_withdrawal_reset_pending", False):
    clear_junit_withdrawal_draft()
if st.session_state.pop("junit_correction_reset_pending", False):
    clear_junit_correction_draft()
if st.session_state.pop("resolution_form_reset_pending", False):
    _clear_resolution_draft()
if st.session_state.pop("final_acceptance_note_reset_pending", False):
    _clear_final_acceptance_note()
if st.session_state.pop("criteria_draft_reset_pending", False):
    _clear_criteria_draft(st.session_state["criteria"])
criteria_authoring_reset_keys = st.session_state.pop(
    "criteria_authoring_reset_keys", ()
)
if criteria_authoring_reset_keys:
    _clear_criteria_authoring_drafts(criteria_authoring_reset_keys)
if st.session_state.pop("requirements_draft_reset_pending", False):
    _clear_requirements_draft()

configured_storage = getenv(WORKBENCH_STORAGE_ENV)
storage_directory = (
    Path(configured_storage) if configured_storage else default_local_review_directory()
)
review_store = workbench_store(storage_directory)
try:
    saved_review_ids = review_store.list_review_ids()
except (OSError, UnsafeReviewStore):
    saved_review_ids = []
    review_store_available = False
else:
    review_store_available = True

current_review_state: ReviewState | None = st.session_state["review_state"]
runtime_form_id = st.session_state.get("runtime_verification_form_id")
if runtime_form_id is None or (
    current_review_state is not None and current_review_state.bundle is not None
    and any(
        item.runtime_evidence_id == runtime_form_id
        for item in current_review_state.bundle.runtime_evidence
    )
):
    # A rerun may interrupt Save after the record has been appended in session.
    _clear_runtime_evidence_draft()
previous_verification = st.session_state.pop("enabled_runtime_verification", None)
previous_resolution = st.session_state.pop("enabled_criterion_resolution", None)
prior_disabled_draft = st.session_state.pop("disabled_resolution_draft", (None, ""))
if previous_resolution is None and st.session_state.get("save_resolution"):
    # A delayed click can carry old field values even after the button became disabled.
    # Restore the last incomplete draft before any pending-input or save checks.
    st.session_state["resolution_decision"], st.session_state["resolution_note"] = (
        prior_disabled_draft
    )
previous_decision = st.session_state.pop("enabled_final_decision", None)
acceptance_note_context = st.session_state.get("final_acceptance_note_context")
has_pending_acceptance_note = acceptance_note_context is not None
acceptance_note_expired = has_pending_acceptance_note and (
    current_review_state is None
    or acceptance_note_context != (
        _review_state_fingerprint(current_review_state),
        st.session_state.get("decision_reviewer", "Local reviewer").strip(),
    )
)
if acceptance_note_expired:
    _clear_final_acceptance_note()
    has_pending_acceptance_note = False
if not has_pending_acceptance_note:
    # Only the immediately preceding eligible render can provide this note's evidence.
    st.session_state.pop("ci_note_snapshot", None)
prepare_junit_withdrawal_context(current_review_state, st.session_state.get("selected_criterion"))
prepare_junit_correction_context(current_review_state, st.session_state.get("selected_criterion"))
has_pending_criteria_draft = _criteria_draft_pending(st.session_state["criteria"])
has_pending_criteria_authoring_draft = _criteria_authoring_draft_pending()
has_pending_requirements_draft = _requirements_draft_pending()
has_pending_criterion_detail_draft = _criterion_detail_draft_pending()
has_pending_criteria_source = _criteria_source_draft_pending(
    st.session_state["criteria"]
)
has_missing_active_provenance = bool(
    current_review_state is not None
    and current_review_state.review.criteria_source_provenance is None
)
has_pending_review_drafts = (
    has_pending_criteria_draft
    or has_pending_criteria_authoring_draft
    or has_pending_requirements_draft
    or has_pending_criterion_detail_draft
    or has_pending_criteria_source
)
has_other_pending_review_input = has_pending_review_drafts or has_missing_active_provenance
has_pending_review_input = has_other_pending_review_input or has_pending_acceptance_note
reconcile_scope_file_selection(current_review_state)
has_pending_scope_draft = scope_draft_pending()
draft_export_expired = st.session_state.setdefault("review_draft_export_expired", Event())
if has_pending_review_drafts or has_pending_scope_draft:
    draft_export_expired.set()
elif draft_export_expired.is_set():
    # Keep the old event set for callbacks from before the draft.
    draft_export_expired = Event()
    st.session_state["review_draft_export_expired"] = draft_export_expired
has_pending_current_review = has_pending_review_input or has_pending_scope_draft
refreshed_review_state = _refresh_clean_review_from_local_store(
    current_review_state,
    store=review_store,
    store_available=review_store_available,
    has_pending_review_input=has_pending_current_review,
)
if refreshed_review_state is not current_review_state:
    # Render the replacement before any queued action from the old review can run.
    st.rerun()
pending_storage_messages: list[str] = []
if has_pending_criteria_draft:
    pending_storage_messages.append(
        "Pending criteria edits are not saved or exported. Confirm or discard them "
        "before relying on this review ID."
    )
if has_pending_criteria_authoring_draft:
    pending_storage_messages.append(
        "Pending add or split criterion inputs are not saved or exported. Submit or "
        "clear them before relying on this review ID."
    )
if has_pending_requirements_draft:
    pending_storage_messages.append(
        "Pending requirements changes are not saved or exported. Prepare or discard "
        "them before relying on this review ID."
    )
if has_pending_criterion_detail_draft:
    pending_storage_messages.append(
        "Pending criterion-detail inputs are not saved or exported. Submit or clear "
        "them before relying on this review ID."
    )
if has_pending_acceptance_note:
    pending_storage_messages.append("Record the acceptance event or clear its pending note.")
if has_pending_scope_draft:
    pending_storage_messages.append(
        "Save or discard the pending file-scope decision before saving or downloading "
        "the current review."
    )
if has_pending_criteria_source:
    pending_storage_messages.append(
        "Pending criteria source changes are not saved or exported. Reconfirm the source "
        "snapshot before relying on this review ID."
    )
if has_missing_active_provenance:
    pending_storage_messages.append(
        "This legacy review has no criteria source provenance. Reconfirm the source "
        "snapshot before saving, exporting, or recording final acceptance."
    )
validate_current_source_attachment(current_review_state)
source_observation_conflict = not source_authority_guard().allows(current_review_state)
autosaved = _autosave_review_if_eligible(
    state=current_review_state,
    store=review_store,
    store_available=review_store_available,
    has_pending_review_input=has_pending_current_review or source_observation_conflict,
)
if autosaved and current_review_state is not None:
    saved_review_ids = sorted(
        {*saved_review_ids, current_review_state.review.review_id}
    )

st.title("ScopeProof")
st.markdown("See which acceptance criteria have credible PR evidence and which need review.")
st.caption(
    "No paid LLM API. ScopeProof does not replace QA or prove correctness. "
    "You decide what to accept."
)
review_header = st.container()

has_unsaved_review = bool(
    current_review_state is not None
    and (
        not _review_matches_local_save(current_review_state)
        or has_pending_review_input
    )
)
if has_pending_scope_draft:
    st.warning("Save or discard the pending file-scope decision before changing this review.")
    st.markdown("[Return to the file-scope draft](#changed-file-scope)")
if has_pending_acceptance_note:
    st.warning("Submit or clear the acceptance note before replacing this review.")
explicit_draft_resolution_required = has_pending_acceptance_note or has_pending_scope_draft
if explicit_draft_resolution_required:
    st.session_state["replace_unsaved_review_confirmed"] = False
    replace_unsaved_review_confirmed = False
elif has_unsaved_review and current_review_state is not None:
    replacement_context = _replacement_context(current_review_state)
    if st.session_state.get("replacement_context") != replacement_context:
        st.session_state["replace_unsaved_review_confirmed"] = False
        st.session_state["replacement_context"] = replacement_context
    st.warning(
        "The current review has unsaved changes. Replacing it will discard unsaved changes. "
        "Editing the draft or changing the target clears your permission."
    )
    replace_unsaved_review_confirmed = st.checkbox(
        "Allow replacing the unsaved current review",
        key="replace_unsaved_review_confirmed",
    )
else:
    st.session_state["replace_unsaved_review_confirmed"] = False
    replace_unsaved_review_confirmed = False
replacement_blocked = explicit_draft_resolution_required or (
    has_unsaved_review and not replace_unsaved_review_confirmed
)
authoring_submission_blocked = explicit_draft_resolution_required or bool(
    current_review_state is not None
    and (
        not _review_matches_local_save(current_review_state)
        or has_pending_criteria_draft
        or has_pending_requirements_draft
        or has_pending_criterion_detail_draft
    )
    and not replace_unsaved_review_confirmed
)
requirements_submission_blocked = explicit_draft_resolution_required or bool(
    current_review_state is not None
    and (
        not _review_matches_local_save(current_review_state)
        or has_pending_criteria_draft
        or has_pending_criteria_authoring_draft
        or has_pending_criterion_detail_draft
    )
    and not replace_unsaved_review_confirmed
)


# Observation conflicts are separate from discardable drafts and storage conflicts.
# Compute replacement guards from actual drafts first, so explicit re-review stays available.
actual_pending_review_input = has_pending_review_input
has_pending_review_input = has_pending_review_input or source_observation_conflict
has_pending_current_review = has_pending_current_review or source_observation_conflict
if source_observation_conflict:
    pending_storage_messages.append(
        "Fresh source observations require re-review or matching source before current authority."
    )

st.header("1 · Start Review")
st.caption("Public PR → Confirm criteria → Review coverage → Record decisions → Export")
public_entry, sample_entry = st.columns([3, 2], gap="medium")
pr_url = public_entry.text_input(
    "Public GitHub pull request URL",
    placeholder="https://github.com/owner/repository/pull/123",
    key="pr_url",
)
target_pr = None
switching_source = False
discard_staged_required = False
demo_source = st.session_state["criteria_source_mode"] == "demo"
staged_text = st.session_state["requirements_input"]
staged_criteria = st.session_state["criteria"]
protect_draft = False
if current_review_state is None:
    protect_draft = has_pending_review_drafts or bool(
        (staged_text or staged_criteria) and not st.session_state["staged_requirements_pr"]
    )
    if demo_source and not has_pending_review_drafts:
        sample = load_demo_labels()
        protect_draft = (
            staged_text != sample["source_text"]
            or staged_criteria != [Criterion.model_validate(c) for c in sample["criteria"]]
        )
if pr_url.strip():
    try:
        target_owner, target_repo, target_number = parse_pr_url(pr_url)
    except InvalidPullRequestUrl:
        st.warning(
            "Enter a public GitHub pull request URL in this format: "
            "`https://github.com/OWNER/REPO/pull/NUMBER`."
        )
    else:
        target_pr = (f"{target_owner}/{target_repo}".casefold(), target_number)
        previous_snapshot = st.session_state["snapshot"]
        prior_source = previous_snapshot
        if prior_source is None and current_review_state is not None:
            prior_source = current_review_state.review
        previous_pr = (
            (prior_source.repository.casefold(), prior_source.pr_number)
            if prior_source is not None
            else st.session_state.get("invalidated_requirements_pr")
        )
        switching_source = demo_source or (previous_pr is not None and previous_pr != target_pr)
        if switching_source and current_review_state is None:
            if protect_draft:
                discard_staged_required = not public_entry.checkbox(
                    "Discard the staged requirements when the new pull request loads",
                    key=_discard_staged_key(pr_url, staged_text, staged_criteria),
                )
            else:
                public_entry.caption("The new pull request starts with its own requirements.")
fetch_action_placeholder = public_entry.empty()
alpha_feedback_mode = bool(st.session_state.get("alpha_feedback_mode", False))

with sample_entry.container(border=True):
    st.markdown("**Deliberately constructed demonstration**")
    st.caption(
        "Practice with four CSV export criteria offline. Saved records remain "
        "constructed-demo-tagged and segregated from genuine review claims."
    )
    demo_blocked = replacement_blocked or alpha_feedback_mode
    if protect_draft and not demo_blocked:
        demo_blocked = not st.checkbox(
            "Discard my draft when loading the demo",
            key=_discard_staged_key("demo", staged_text, staged_criteria),
        )
    demo_action_label = "Load deliberately constructed demo"
    if st.button(
        demo_action_label,
        key="load_demo",
        disabled=demo_blocked,
        use_container_width=True,
    ) and not demo_blocked:
        labels = load_demo_labels()
        snapshot = load_demo_snapshot()
        _record_reopened_source_reload(snapshot)
        st.session_state.pop("invalidated_requirements_pr", None)
        st.session_state["snapshot"] = snapshot
        st.session_state["staged_requirements_pr"] = None
        st.session_state["source_text"] = labels["source_text"]
        st.session_state["requirements_input"] = labels["source_text"]
        st.session_state["criteria"] = [
            Criterion.model_validate(item) for item in labels["criteria"]
        ]
        _clear_criteria_draft(st.session_state["criteria"])
        _clear_criteria_authoring_drafts(("new_criterion_text", "split_criterion_text"))
        st.session_state["candidate_files"] = []
        st.session_state["criteria_source_mode"] = "demo"
        st.session_state["criteria_source_reference"] = (
            CONSTRUCTED_DEMO_CRITERIA_SOURCE_URI
        )
        st.session_state["criteria_source_revision"] = ""
        st.session_state["criteria_source_confirmer"] = ""
        st.session_state["criteria_source_draft"] = {
            "criteria_source_reference": CONSTRUCTED_DEMO_CRITERIA_SOURCE_URI,
            "criteria_source_revision": "",
            "criteria_source_confirmer": "",
        }
        _reset_analysis()
        st.rerun()

with st.expander("Advanced source options", expanded=False):
    github_token = st.text_input(
        "Optional GitHub token",
        type="password",
        help=(
            "Used only in this session to increase free GitHub rate limits. "
            "Never exported or saved."
        ),
        key="github_token",
    )
    candidate_paths_text = st.text_area(
        "Bounded unchanged candidate paths (optional)",
        key="candidate_paths",
        help=(
            "One explicit repository-relative file path per line. ScopeProof does not "
            "infer paths or scan the repository. It skips paths associated with changed files."
        ),
    )
    candidate_paths = list(
        dict.fromkeys(
            line.strip() for line in candidate_paths_text.splitlines() if line.strip()
        )
    )
    st.caption("At most eight explicit UTF-8 text files are fetched at the PR head SHA.")

requirements_source_url = ""
with st.expander("Research and historical options", expanded=False):
    st.caption(
        "Stage 1 is closed and external feedback is not required for owner-led Stage 2. "
        "This optional research path is separate from the standard product workflow."
    )
    alpha_feedback_mode = st.checkbox(
        "Collect local alpha feedback for this review",
        value=False,
        key="alpha_feedback_mode",
    )
    if alpha_feedback_mode:
        st.caption(
            "Qualification is session-only. Confirm a genuine public case before fetching; "
            "ScopeProof does not store these preflight fields here."
        )
        requirements_source_url = st.text_input(
            "Public requirements source URL",
            placeholder="https://github.com/owner/repository/issues/123",
            key="requirements_source_url",
        )
        participant_role = st.selectbox(
            "Participant role",
            options=[role.value for role in ParticipantRole],
            key="participant_role",
        )
        source_owner_confirmed = st.checkbox(
            "I am the source owner or directly authorized to confirm these requirements",
            key="source_owner_confirmed",
        )
        no_confidential_information = st.checkbox(
            "This review contains no confidential information, secrets, or private links",
            key="no_confidential_information",
        )

alpha_qualification_ready = True
alpha_qualification_input: AlphaQualificationInput | None = None
alpha_qualification: AlphaQualification | None = None
if alpha_feedback_mode:
    alpha_qualification_ready = False
    if (
        target_pr is not None
        and requirements_source_url.strip()
        and source_owner_confirmed
        and no_confidential_information
    ):
        try:
            alpha_qualification_input = AlphaQualificationInput(
                public_pr_url=pr_url,
                requirements_source_url=requirements_source_url,
                participant_role=ParticipantRole(participant_role),
                source_owner_confirmed=True,
                no_confidential_information=True,
            )
        except ValueError:
            st.warning("Use a public HTTPS requirements source and a canonical public PR URL.")
        else:
            alpha_qualification_ready = True
    loaded_for_alpha = st.session_state["snapshot"]
    if alpha_qualification_input is not None and loaded_for_alpha is not None:
        try:
            alpha_owner, alpha_repository, alpha_pr_number = parse_pr_url(
                alpha_qualification_input.public_pr_url
            )
            if (
                f"{alpha_owner}/{alpha_repository}" != loaded_for_alpha.repository
                or alpha_pr_number != loaded_for_alpha.pr_number
            ):
                raise ValueError("alpha qualification must match the loaded public PR")
            alpha_qualification = AlphaQualification(
                **alpha_qualification_input.model_dump(mode="python"),
                repository_visibility=loaded_for_alpha.repository_visibility,
            )
        except ValueError:
            alpha_qualification = None
else:
    st.caption("Standard review mode does not create participant research records.")

checking_reopened_review = (
    current_review_state is not None
    and st.session_state["reopened_review_id"] == current_review_state.review.review_id
)
fetch_action_label = "Check current head" if checking_reopened_review else "Fetch public PR"
if fetch_action_placeholder.button(
    fetch_action_label,
    key="fetch_pr",
    disabled=(
        target_pr is None
        or not alpha_qualification_ready
        or discard_staged_required
        or replacement_blocked
    ),
    use_container_width=True,
) and target_pr is not None and not (replacement_blocked or discard_staged_required):
    # A fresh contradiction applies to the active analysis even before its first reopen.
    head_check_state = None
    if (
        current_review_state is not None
        and current_review_state.review.input_origin is ReviewInputOrigin.LIVE_PUBLIC_GITHUB
        and target_pr == (
            current_review_state.review.repository.casefold(),
            current_review_state.review.pr_number,
        )
    ):
        head_check_state = current_review_state
    snapshot = None
    try:
        client = GitHubClient(token=github_token or None)
        with st.spinner("Loading the public pull request and checks…"):
            snapshot = client.fetch_pull_request(pr_url)
        if head_check_state is not None:
            observe_current_head(head_check_state, snapshot)
        candidate_files = []
        requested_candidate_paths = eligible_unchanged_candidate_paths(snapshot, candidate_paths)
        if not snapshot.changed_file_list_truncated:
            candidate_files = client.fetch_candidate_files(
                snapshot.repository,
                snapshot.head_sha,
                requested_candidate_paths,
                allow_missing=True,
            )
        saved_requirements = _saved_requirements_for_refresh(
            head_check_state if checking_reopened_review and not alpha_feedback_mode else None,
            snapshot, review_store,
        )
        if saved_requirements is not None:
            assert head_check_state is not None
            snapshot = snapshot.model_copy(
                update={"repository": head_check_state.review.repository},
            )
        loaded_pr = (
            (snapshot.repository.casefold(), snapshot.pr_number)
            if snapshot.repository_visibility is RepositoryVisibility.VERIFIED_PUBLIC
            and not alpha_feedback_mode
            else None
        )
        staged_pr = st.session_state["staged_requirements_pr"]
        retained_source = {}
        if (
            checking_reopened_review or switching_source
            or (staged_pr is not None and staged_pr != loaded_pr)
        ):
            st.session_state.pop("staged_issue_identity", None)
            st.session_state.pop("issue_revision_change", None)
            criteria = saved_requirements.criteria if saved_requirements is not None else []
            source_text = saved_requirements.source_text if saved_requirements is not None else ""
            st.session_state["staged_requirements_pr"] = (
                loaded_pr if saved_requirements is not None else None
            )
            st.session_state["criteria"] = criteria
            st.session_state["source_text"] = source_text
            st.session_state["requirements_input"] = source_text
            _clear_criteria_draft(criteria)
            _clear_criteria_authoring_drafts(("new_criterion_text", "split_criterion_text"))
        elif (
            loaded_pr is not None
            and loaded_pr == previous_pr
            and (
                previous_snapshot is None
                or previous_snapshot.repository_visibility is RepositoryVisibility.VERIFIED_PUBLIC
            )
            and (st.session_state["requirements_input"] or st.session_state["criteria"])
        ):
            # Refreshing the PR does not re-read the issue or confirm its revision.
            retained_source = st.session_state["criteria_source_draft"] or {}
        _record_reopened_source_reload(
            snapshot, staged_saved_requirements=saved_requirements is not None,
        )
        st.session_state.pop("invalidated_requirements_pr", None)
        st.session_state["snapshot"] = snapshot
        st.session_state["candidate_files"] = candidate_files
        st.session_state["alpha_case_id"] = None
        st.session_state["criteria_source_mode"] = "standard"
        previous_provenance = (
            saved_requirements.source_provenance if saved_requirements is not None else None
        )
        source_draft = {
            "criteria_source_reference": (
                previous_provenance.source_uri if previous_provenance is not None
                else retained_source.get("criteria_source_reference", "")
            ),
            "criteria_source_revision": (
                previous_provenance.source_revision or "" if previous_provenance is not None
                else retained_source.get("criteria_source_revision", "")
            ),
            "criteria_source_confirmer": "",
        }
        if previous_provenance is not None and previous_provenance.source_revision:
            reference = previous_provenance.source_uri.casefold()
            if reference.startswith(f"https://github.com/{snapshot.repository.casefold()}/issues/"):
                assert head_check_state is not None
                pending_issue = source_authority_guard().pending_issue(head_check_state)
                if pending_issue:
                    # A cached preview is not a fresh read through this PR.
                    st.session_state.pop("issue_preview", None)
                st.session_state["staged_issue_identity"] = IssueBaseline(
                    pending_issue=pending_issue,
                    reference=reference, revision=previous_provenance.source_revision,
                    body_sha256=previous_provenance.source_text_sha256,
                    saved_review_sha256=st.session_state["saved_review_fingerprint"],
                )
        st.session_state.update(source_draft)
        st.session_state["criteria_source_draft"] = source_draft
        _reset_analysis()
        if saved_requirements is not None:
            source_load_notice = (
                "Public PR loaded. Saved requirements and source details are staged "
                "for confirmation."
            )
        elif retained_source.get("criteria_source_reference"):
            source_load_notice = (
                "Public PR refreshed. Check the retained source and revision before confirming "
                "criteria. Linked issues were not fetched again."
            )
        else:
            source_load_notice = "Public PR loaded. Add and confirm criteria before analysis."
        if len(candidate_files) < len(requested_candidate_paths):
            source_load_notice += (
                f" The optional source request returned {len(candidate_files)} of "
                f"{len(requested_candidate_paths)} files at this commit."
            )
        st.session_state["source_load_notice"] = source_load_notice
        st.rerun()
    except GitHubClientSetupError as error:
        st.error(f"{error} No review data was changed.")
    except (GitHubIngestionError, ValueError) as error:
        if head_check_state is not None:
            if snapshot is None and isinstance(error, PrivateOrInaccessibleRepository):
                observe_repository_visibility(head_check_state, error)
            if not source_authority_guard().allows(head_check_state):
                st.session_state["reviewed_source_error"] = (
                    f"{error} The existing review was preserved. "
                    "Reload the public PR and review the new source before using this analysis."
                )
                st.rerun()
        st.error(
            f"{error} No review data was changed. Verify that the PR is public and "
            "try again. Use the optional token only if GitHub reports a rate limit."
        )

render_source_attachment(
    st.session_state["review_state"], store=review_store,
    current_is_saved=(review_store_available and st.session_state["review_state"] is not None
                      and _review_matches_local_save(st.session_state["review_state"])),
    has_pending_inputs=actual_pending_review_input or has_pending_scope_draft,
    source_conflict=source_observation_conflict,
    token=github_token or None,
    research_mode=alpha_feedback_mode,
)

render_session_capture(current_review_state.bundle if current_review_state else None)
render_handoff_files()
visible_saved_review_ids = saved_review_ids
saved_discovery_entries = {}
with st.expander("Resume a saved review", expanded=False):
    if configured_storage:
        st.caption("Review folder for this launch")
        st.text(str(review_store.directory))
    if review_store_available:
        visible_saved_review_ids, saved_discovery_entries = render_saved_discovery(
            review_store, saved_review_ids, target_pr=target_pr,
        )
    inbox_request = (
        render_review_inbox(review_store, blocked=replacement_blocked or protect_draft)
        if review_store_available and saved_discovery_entries else None
    )
    inbox_target = inbox_request.review_id if inbox_request else None
    if inbox_target in visible_saved_review_ids:
        saved_review_target_changed()
        st.session_state["saved_reopen_review_id"] = inbox_target
    direct_reopen = st.session_state.get("saved_discovery_direct_id", False)
    if not review_store_available:
        reopen_id = ""
        st.error(
            "Local review storage is unavailable. Verify that the ScopeProof review directory "
            "is a regular local directory."
        )
    elif saved_review_ids and not direct_reopen:
        reopen_id = st.selectbox(
            "Saved review ID",
            options=visible_saved_review_ids,
            format_func=lambda review_id: (
                format_saved_review_label(saved_discovery_entries[review_id])
                if review_id in saved_discovery_entries else review_id
            ),
            index=None,
            placeholder="Select a saved review",
            key="saved_reopen_review_id",
            on_change=saved_review_target_changed,
        )
        record_label = "review" if len(saved_review_ids) == 1 else "reviews"
        st.caption(
            f"{len(saved_review_ids)} saved local {record_label} found. "
            "The selected record is validated when opened."
        )
    else:
        reopen_id = st.text_input(
            "Review ID", key="reopen_review_id", on_change=saved_review_target_changed,
        )
        if not saved_review_ids:
            st.caption("No saved local reviews found.")
    reopen_id = (reopen_id or "").strip()
    selected_saved_entry = saved_discovery_entries.get(reopen_id)
    expected_saved_fingerprint = (
        selected_saved_entry.metadata.state_fingerprint
        if selected_saved_entry is not None and selected_saved_entry.metadata is not None else None
    )
    render_saved_review_summary(selected_saved_entry)
    reopen_blocked = not reopen_id or replacement_blocked or not review_store_available
    if protect_draft and not reopen_blocked:
        reopen_blocked = not st.checkbox(
            "Discard my draft when opening this saved review",
            key=_discard_staged_key(
                f"saved:{reopen_id}:{expected_saved_fingerprint}", staged_text, staged_criteria,
            ),
        )
    reopen_requested = st.button(
        "Reopen local review", key="reopen_review", disabled=reopen_blocked,
    )
    if (reopen_requested or inbox_target == reopen_id) and not reopen_blocked:
        try:
            reopened_state = load_discovered_review(
                review_store, reopen_id, expected_fingerprint=expected_saved_fingerprint,
            )
        except FileNotFoundError:
            st.error("No saved review was found for that review ID.")
        except UnsupportedRecordVersion:
            st.error("This saved review requires a different ScopeProof record version.")
        except (OSError, ValueError):
            st.error(
                "The saved review could not be opened. Refresh saved details and select it again, "
                "or verify its ID and record integrity."
            )
        else:
            reset_scope_file_selection()
            _hydrate_reopened_review(reopened_state)
            if inbox_request and inbox_target == reopen_id and expected_saved_fingerprint:
                if (
                    inbox_request.returned
                    and inbox_request.returned.fingerprint == expected_saved_fingerprint
                ):
                    # Opening an inbox return selects it over any separately prepared
                    # worksheet. Keep that worksheet and its edits available in the editor.
                    if editor := st.session_state.get("observation_editor"):
                        editor.reviewing = False
                    st.session_state["handoff_return"] = inbox_request.returned
                    if inbox_request.finish:
                        st.session_state["finish_return_request"] = (
                            inbox_request.returned, inbox_request.criterion_id,
                        )
                    st.session_state["decision_reviewer"] = inbox_request.returned.reviewer
                    st.session_state["show_verification_session"] = True
                if (
                    inbox_request.inspection
                    and inbox_request.inspection.fingerprint == expected_saved_fingerprint
                ):
                    st.session_state["handoff_inspection"] = inbox_request.inspection
                    st.session_state["decision_reviewer"] = inbox_request.inspection.reviewer
                if (
                    inbox_request.response
                    and inbox_request.response.fingerprint == expected_saved_fingerprint
                ):
                    st.session_state["response_notice"] = inbox_request.response
                    st.session_state["decision_reviewer"] = inbox_request.response.reviewer
                if inbox_request.launch:
                    st.session_state["handoff_launch"] = inbox_request.launch
                if inbox_request.criterion_id:
                    _request_inspection(
                        _review_state_fingerprint(reopened_state), inbox_request.criterion_id,
                    )
            st.session_state["review_reopen_notice"] = (
                "Review reopened from local storage after validation."
            )
            st.rerun()
    if saved_review_ids and reopen_id and review_store_available and not direct_reopen:
        delete_confirmed = st.checkbox(
            "Permanently delete the selected local review",
            key="delete_saved_review_confirmed",
            on_change=capture_saved_delete_confirmation,
            args=(review_store, reopen_id),
        )
        deletion_target = st.session_state["saved_review_deletion_target"]
        delete_enabled = (
            delete_confirmed and deletion_target is not None
            and deletion_target.review_id == reopen_id
        )
        if st.button(
            "Delete saved review",
            key="delete_saved_review",
            disabled=not delete_enabled,
        ) and delete_enabled:
            try:
                review_store.delete(
                    reopen_id,
                    expected_target=deletion_target,
                    expected_fingerprint=expected_saved_fingerprint,
                )
            except FileNotFoundError:
                _mark_open_review_deleted(reopen_id)
                st.session_state["saved_review_delete_notice"] = (
                    "The selected saved review was already removed. Refresh the saved "
                    "review list."
                )
            except StaleReviewState:
                st.session_state["saved_review_delete_notice"] = (
                    "The selected file or its preview changed after confirmation. "
                    "Refresh saved details, select the record, and confirm deletion again."
                )
            except (OSError, ValueError):
                st.session_state["saved_review_delete_notice"] = (
                    "The saved review could not be deleted. Verify the local review "
                    "directory and try again."
                )
            else:
                if _mark_open_review_deleted(reopen_id):
                    st.session_state["saved_review_delete_notice"] = (
                        "Saved review deleted. The open review remains available as "
                        "unsaved work."
                    )
                else:
                    st.session_state["saved_review_delete_notice"] = (
                        "Saved review deleted."
                    )
            if not has_pending_requirements_draft:
                st.session_state["requirements_draft_reset_pending"] = True
            st.session_state["delete_saved_review_reset_pending"] = True
            st.rerun()
    render_review_transfer(
        review_store, selected_review_id=reopen_id, store_available=review_store_available,
        expected_fingerprint=expected_saved_fingerprint,
        open_review_id=(
            current_review_state.review.review_id if current_review_state is not None else None
        ),
        # An unconfirmed saved record is transferable without inventing confirmation.
        has_pending_inputs=(
            has_pending_criteria_draft or has_pending_criteria_authoring_draft
            or has_pending_requirements_draft or has_pending_criterion_detail_draft
            or has_pending_criteria_source or has_pending_acceptance_note
        ),
    )
saved_review_delete_notice = st.session_state.pop("saved_review_delete_notice", None)
if saved_review_delete_notice is not None:
    if saved_review_delete_notice.startswith("Saved review deleted."):
        st.success(saved_review_delete_notice)
    else:
        st.warning(saved_review_delete_notice)
review_reopen_notice = st.session_state.pop("review_reopen_notice", None)
if review_reopen_notice is not None:
    st.success(review_reopen_notice)

source_load_notice = st.session_state.pop("source_load_notice", None)
if source_load_notice is not None:
    st.success(source_load_notice)

source_reload_notice = st.session_state["source_reload_notice"]
if source_reload_notice is not None and source_reload_notice.changed:
    st.warning(
        f"PR head changed from {source_reload_notice.saved_head_sha} to "
        f"{source_reload_notice.current_head_sha}. Prior saved evidence remains anchored "
        "to the old head. Reconfirm criteria and run a new review; do not reuse old evidence."
    )
if source_reload_notice is not None and source_reload_notice.base_changed:
    st.warning(
        "PR base changed. The diff may have changed. Reconfirm the criteria and review "
        "the changed files before relying on earlier decisions."
    )
    st.text(
        f"Saved base · {source_reload_notice.saved_base_sha}\n"
        f"Current base · {source_reload_notice.current_base_sha}"
    )
elif source_reload_notice is not None and not source_reload_notice.changed:
    st.info(
        f"PR source reloaded at the same head SHA: {source_reload_notice.current_head_sha}. "
        "Reconfirm criteria and run a new review before relying on current results."
    )

loaded_snapshot = st.session_state["snapshot"]
if loaded_snapshot is not None:
    _render_loaded_source_identity(loaded_snapshot)

ingestion_limitations_source = st.session_state["snapshot"]
if ingestion_limitations_source is None and current_review_state is not None:
    ingestion_limitations_source = current_review_state.review
_render_ingestion_limitations(ingestion_limitations_source)

st.markdown("### Requirements input")
if (
    loaded_snapshot is not None
    and not alpha_feedback_mode
    and not requirements_submission_blocked
    and current_review_state is None
):
    pr_update = render_pr_requirements(loaded_snapshot)
    issue_update = render_linked_requirements(loaded_snapshot)
    # Only the preview matching the staged source reference can offer a revision.
    description_update = pr_update or issue_update
    if description_update is not None:
        revision_key = _discard_staged_key(
            f"{loaded_snapshot.base_sha}:{loaded_snapshot.head_sha}:"
            f"{description_update.model_dump_json()}", staged_text, staged_criteria,
        )
        retained = review_description_update(description_update, staged_text, revision_key)
        if retained is not None:
            if not retained and description_update.body != staged_text:
                _clear_criteria_draft(staged_criteria)
                _clear_criteria_authoring_drafts(("new_criterion_text", "split_criterion_text"))
            st.session_state["criteria"] = retained
            st.session_state["source_text"] = description_update.body if retained else ""
            st.session_state["staged_requirements_pr"] = None
            stage_description(description_update)
            _reset_analysis()
            st.rerun()
        if keep_saved_issue_wording(description_update, staged_text, revision_key):
            stage_description(description_update, keep_wording=True)
            _reset_analysis()
            st.rerun()

requirements_text = st.text_area(
    "Product requirements or acceptance criteria",
    height=150,
    key="requirements_input",
    help="Use one independently judgeable behavior per line. ScopeProof will not invent criteria.",
)
requirements_draft_discard_notice = st.session_state.pop(
    "requirements_draft_discard_notice", None
)
if requirements_draft_discard_notice is not None:
    st.success(requirements_draft_discard_notice)
if has_pending_requirements_draft and st.button(
    "Discard unprepared requirements changes",
    key="discard_requirements_draft",
):
    if not st.session_state["criteria"] and not st.session_state["source_text"]:
        # The copied description has no prepared requirements to restore its source to.
        st.session_state["criteria_source_draft"] = None
        for field in ("criteria_source_reference", "criteria_source_revision",
                      "criteria_source_confirmer"):
            st.session_state.pop(field, None)
    st.session_state["requirements_draft_reset_pending"] = True
    st.session_state["requirements_draft_discard_notice"] = (
        "Unprepared requirements changes discarded without changing the review."
    )
    st.rerun()
requirements_are_prepared = (
    bool(st.session_state["criteria"])
    and st.session_state["bundle"] is None
    and requirements_text == st.session_state["source_text"]
)
checklist_preview: list[Criterion] | None = None
checklist_mode = bool(requirements_text.strip()) and not requirements_are_prepared and st.toggle(
    "Preview a Markdown or Jira checklist",
    key="checklist_mode",
    help=(
        "Paste one list or a ticket with an Acceptance Criteria heading. Use bullets, "
        "numbers, Markdown tasks or Jira # list items. Keep each item on one line."
    ),
)
extra_lines = []
if checklist_mode:
    try:
        ticket_preview = preview_checklist(requirements_text)
        options = {row.number: row for row in ticket_preview.other_lines}
        if ticket_preview.beyond_preview:
            st.warning(
                f"{ticket_preview.beyond_preview} additional lines exceed preview limits. "
                "Check the full ticket for omitted wording."
            )
        if options:
            st.caption(
                f"{len(options)} other source lines outside the checklist. "
                "Review the surrounding text. Headings, examples in code blocks, comments "
                "and crossed-out lines are excluded from these choices."
            )
            cues = [row.label() for row in options.values() if row.cue]
            if cues:
                st.caption("Check these lines for restrictions. Keyword matches only.")
                st.code("\n".join(cues), language=None, wrap_lines=True)
            if len(ticket_preview.listed) < 100:
                render_scope_questions(ticket_preview)
                extra_lines = st.multiselect(
                    "Include other source lines", list(options),
                    key=f"ticket_lines_{ticket_preview.source_text_sha256}",
                    format_func=lambda n: options[n].label(),
                    max_selections=100 - len(ticket_preview.listed),
                    help="Append selected lines in source order. Check each before confirmation.",
                )
            else:
                st.caption("This checklist already contains the maximum of 100 items.")
        checklist_preview = ticket_preview.prepare(
            source_text_sha256(requirements_text), extra_lines,
        )
    except ValueError as error:
        st.warning(str(error))
    else:
        crossed_out = [
            f"{item.criterion_id} ({item.source_span})" for item in checklist_preview
            if has_crossed_out_wording(item.text)
        ]
        if crossed_out:
            st.warning(
                f"Check crossed-out wording in {', '.join(crossed_out)}. "
                "Preparation keeps the original wording. Edit or remove withdrawn items "
                "before confirming."
            )
        st.caption(
            f"Review {len(checklist_preview)} proposed items and their source lines. "
            "Only the rows below become criteria. The full source remains attached. "
            "Checked boxes do not count as decisions."
        )
        st.code(
            "\n".join(
                f"{item.source_span} · {item.criterion_id}   {item.text}"
                for item in checklist_preview
            ),
            language=None, wrap_lines=True,
        )
prepare_disabled = (
    not bool(requirements_text.strip())
    or requirements_submission_blocked
    or requirements_are_prepared
    or (checklist_mode and not checklist_preview)
)
if st.button(
    "Prepare listed criteria" if checklist_mode else "Prepare criteria",
    key=(
        f"prepare_list_{source_text_sha256(requirements_text)}"
        + ("_" + source_text_sha256(json.dumps(extra_lines)) if extra_lines else "")
        if checklist_mode else "prepare_criteria"
    ),
    disabled=prepare_disabled,
) and not prepare_disabled:
    st.session_state["source_text"] = requirements_text
    _prepare_from_text(requirements_text, checklist_preview)
    st.rerun()

if requirements_are_prepared and not st.session_state["criteria_confirmed"]:
    st.success("Criteria prepared. Review the set before explicitly confirming it.")
    st.markdown("[Continue to 2 · Confirm Criteria](#2-confirm-criteria)")

st.header("2 · Confirm Criteria")
criteria: list[Criterion] = st.session_state["criteria"]
edited_criteria = criteria
criteria_edits_pending = False
stale_requirements = False
stale_issue = None
analysis_continuation_placeholder = None
if not criteria:
    st.info("Load the demo or prepare at least one criterion to continue.")
else:
    st.caption(
        "The source owner must review and explicitly confirm the normalized criteria "
        "before analysis. "
        "Evidence levels set the minimum proof needed for each criterion: "
        "E1 = implementation or contract candidate; E2 = test candidate; "
        "E3 = manually recorded runtime verification. Static PR analysis can produce "
        "only E1 or E2."
    )
    with st.container(border=True):
        st.markdown("**Criteria source**")
        if alpha_feedback_mode:
            criteria_source_reference = requirements_source_url.strip()
            st.caption("Public requirements source")
            if criteria_source_reference:
                st.code(criteria_source_reference, language=None)
            else:
                st.caption("Enter the public requirements URL in the alpha session above.")
        else:
            criteria_source_reference = st.text_input(
                "Source reference",
                key="criteria_source_reference",
                disabled=st.session_state["criteria_source_mode"] == "demo",
                on_change=_remember_criteria_source_draft,
                help=(
                    "Use the public HTTPS requirements location. The bundled demo uses its "
                    "explicit constructed-source reference."
                ),
            ).strip()
        with st.expander("Source revision (optional)", expanded=False):
            st.caption(
                "Add an issue edit, document revision, or other immutable source version "
                "when one is available."
            )
            criteria_source_revision = st.text_input(
                "Revision identifier",
                key="criteria_source_revision",
                on_change=_remember_criteria_source_draft,
            ).strip()
        criteria_source_confirmer = st.text_input(
            "Confirmed by",
            key="criteria_source_confirmer",
            on_change=_remember_criteria_source_draft,
            help="Name or role of the human who checked this normalized criterion set.",
        ).strip()
        st.caption(
            "Confirmation binds the exact source text and ordered normalized criteria to "
            "this source snapshot."
        )
    if loaded_snapshot is not None:
        stale_issue = changed_issue_number(
            loaded_snapshot, criteria_source_reference, criteria_source_revision,
        )
        stale_requirements = stale_issue is not None or pr_description_changed(
            loaded_snapshot, criteria_source_reference, criteria_source_revision,
        )
    criteria_summary_placeholder = st.empty()
    criteria_validation_placeholder = st.container()
    confirm_action_placeholder = st.empty()
    analysis_continuation_placeholder = st.empty()
    criterion_validation_placeholders = {}
    with st.expander("Add or split criteria", expanded=False):
        new_criterion_text = st.text_input("Add criterion", key="new_criterion_text")
        if st.button(
            "Add criterion",
            key="add_criterion_ui",
            disabled=not new_criterion_text.strip() or authoring_submission_blocked,
        ) and not authoring_submission_blocked:
            _apply_criteria_update(
                partial(add_criterion, criteria, new_criterion_text),
                "Criterion added. Confirm the updated set before analysis.",
                consumed_input_keys=("new_criterion_text",),
            )
        split_target = st.selectbox(
            "Split criterion",
            options=[item.criterion_id for item in criteria],
            key="split_criterion_id",
        )
        split_text = st.text_area(
            "Split criterion into one behavior per line",
            key="split_criterion_text",
        )
        if st.button(
            "Split criterion",
            key="split_criterion_ui",
            disabled=(
                len([line for line in split_text.splitlines() if line.strip()]) < 2
                or authoring_submission_blocked
            ),
        ) and not authoring_submission_blocked:
            split_texts = [line.strip() for line in split_text.splitlines() if line.strip()]
            _apply_criteria_update(
                partial(split_criterion, criteria, split_target, split_texts),
                "Criterion split. Confirm the updated set before analysis.",
                consumed_input_keys=("split_criterion_text",),
            )
    criteria_authoring_clear_notice = st.session_state.pop(
        "criteria_authoring_clear_notice", None
    )
    if criteria_authoring_clear_notice is not None:
        st.success(criteria_authoring_clear_notice)
    if has_pending_criteria_authoring_draft and st.button(
        "Clear unsubmitted add and split inputs",
        key="clear_criteria_authoring_drafts",
    ):
        st.session_state["criteria_authoring_reset_keys"] = (
            "new_criterion_text",
            "split_criterion_text",
        )
        st.session_state["criteria_authoring_clear_notice"] = (
            "Unsubmitted add and split inputs cleared without changing the review."
        )
        st.rerun()
    edited_criteria: list[Criterion] = []
    blank_criterion_ids: list[str] = []
    checklist_sources = _checklist_sources(requirements_text, criteria)
    for position, criterion in enumerate(criteria):
        displayed_priority = st.session_state.get(
            f"criterion_priority_{criterion.criterion_id}", criterion.priority
        )
        displayed_level = st.session_state.get(
            f"criterion_level_{criterion.criterion_id}", criterion.required_evidence_level
        )
        editor_label = (
            f"{criterion.criterion_id} · {_status_label(displayed_priority.value)} · "
            f"{displayed_level.value}"
        )
        with st.expander(editor_label, expanded=False):
            requirement_label = (
                "Confirmed requirement" if st.session_state["criteria_confirmed"]
                else "Draft requirement"
            )
            if original_item := checklist_sources.get(criterion.criterion_id):
                origin_label, original_text = original_item
                if original_text == criterion.text:
                    requirement_label += f" · {origin_label}"
                else:
                    st.caption(origin_label)
                    st.text(original_text)
            st.caption(requirement_label)
            st.text(criterion.text)
            text_column, priority_column, level_column, actions_column = st.columns(
                [5, 2, 2, 2]
            )
            with text_column:
                edited_text = st.text_input(
                    criterion.criterion_id,
                    value=criterion.text,
                    key=f"criterion_text_{criterion.criterion_id}",
                )
            with priority_column:
                priority = st.selectbox(
                    f"Priority for {criterion.criterion_id}",
                    options=list(Priority),
                    index=list(Priority).index(criterion.priority),
                    format_func=lambda item: _status_label(item.value),
                    key=f"criterion_priority_{criterion.criterion_id}",
                )
            with level_column:
                level_options = [
                    level
                    for level in EvidenceLevel
                    if level in (
                        EvidenceLevel.E1,
                        EvidenceLevel.E2,
                        EvidenceLevel.E3,
                        criterion.required_evidence_level,
                    )
                ]
                level = st.selectbox(
                    f"Required evidence for {criterion.criterion_id}",
                    options=level_options,
                    index=level_options.index(criterion.required_evidence_level),
                    key=f"criterion_level_{criterion.criterion_id}",
                )
            with actions_column:
                if st.button(
                    f"Remove {criterion.criterion_id}",
                    key=f"remove_{criterion.criterion_id}",
                    disabled=replacement_blocked,
                ) and not replacement_blocked:
                    _apply_criteria_update(
                        partial(remove_criterion, criteria, criterion.criterion_id),
                        "Criterion removed. Confirm the updated set before analysis.",
                    )
                if position > 0 and st.button(
                    f"Move {criterion.criterion_id} up",
                    key=f"move_up_{criterion.criterion_id}",
                    disabled=replacement_blocked,
                ) and not replacement_blocked:
                    order = [item.criterion_id for item in criteria]
                    order[position - 1], order[position] = order[position], order[position - 1]
                    _apply_criteria_update(
                        partial(reorder_criteria, criteria, order),
                        "Criterion order changed. Confirm the updated set before analysis.",
                    )
            criterion_validation_placeholders[criterion.criterion_id] = st.empty()
        if not edited_text.strip():
            blank_criterion_ids.append(criterion.criterion_id)
            edited_criteria.append(criterion)
        else:
            edited_criteria.append(
                Criterion(
                    criterion_id=criterion.criterion_id,
                    text=edited_text,
                    priority=priority,
                    criterion_type=criterion.criterion_type,
                    criterion_source=criterion.criterion_source,
                    source_span=criterion.source_span,
                    required_evidence_level=level,
                )
            )
    warnings = validate_criteria(edited_criteria)
    criteria_edits_pending = _criteria_draft_pending(criteria)
    criteria_summary_placeholder.caption(
        f"Criteria: {len(criteria)} · "
        f"Confirmation: {'Confirmed' if st.session_state['criteria_confirmed'] else 'Required'} · "
        f"Pending edits: {'Present' if criteria_edits_pending else 'None'}"
    )
    with criteria_validation_placeholder:
        for criterion_id in blank_criterion_ids:
            st.warning(f"{criterion_id}: Criterion text cannot be blank.")
        for warning in warnings:
            st.warning(f"{warning.criterion_id}: {warning.message}")

    warnings_by_criterion: dict[str, list[str]] = {
        criterion.criterion_id: [] for criterion in criteria
    }
    for criterion_id in blank_criterion_ids:
        warnings_by_criterion[criterion_id].append("Criterion text cannot be blank.")
    for warning in warnings:
        warnings_by_criterion[warning.criterion_id].append(warning.message)
    for criterion_id, placeholder in criterion_validation_placeholders.items():
        with placeholder.container():
            for message in warnings_by_criterion[criterion_id]:
                st.warning(message)

    st.caption(
        "Typing or pressing Enter only stages draft changes. Use the explicit action below "
        "to apply edits and bind the confirmed criteria snapshot."
    )
    confirm_clicked = confirm_action_placeholder.button(
        "Apply edits and confirm criteria",
        key="confirm_criteria",
        disabled=(
            bool(blank_criterion_ids)
            or has_pending_requirements_draft
            or explicit_draft_resolution_required
            or stale_requirements
            or not criteria_source_reference
            or not criteria_source_confirmer
            or (
                st.session_state["criteria_confirmed"]
                and not criteria_edits_pending
                and not has_pending_criteria_source
                and not has_missing_active_provenance
            )
        ),
        use_container_width=True,
    )
    criteria_draft_discard_notice = st.session_state.pop(
        "criteria_draft_discard_notice", None
    )
    if criteria_draft_discard_notice is not None:
        st.success(criteria_draft_discard_notice)
    if criteria_edits_pending and st.button(
        "Discard unconfirmed criteria edits",
        key="discard_criteria_draft",
    ):
        st.session_state["criteria_draft_reset_pending"] = True
        st.session_state["criteria_draft_discard_notice"] = (
            "Unconfirmed criteria edits discarded without changing the review."
        )
        st.rerun()
    if (
        confirm_clicked and not explicit_draft_resolution_required
        and not has_pending_requirements_draft and not stale_requirements
    ):
        state: ReviewState | None = st.session_state["review_state"]
        alpha_case = None
        try:
            if state is not None and (
                state.bundle is not None
                or state.criteria_revision.criteria != edited_criteria
                or state.criteria_revision.source_text
                != st.session_state["source_text"]
                or (
                    state.review.criteria_source_provenance is not None
                    and has_pending_criteria_source
                )
            ):
                state = revise_criteria(
                    state, edited_criteria, st.session_state["source_text"]
                )
            provenance = build_criteria_source_provenance(
                source_uri=criteria_source_reference,
                source_revision=criteria_source_revision or None,
                source_text=st.session_state["source_text"],
                criteria=edited_criteria,
                confirmed_by=criteria_source_confirmer,
                confirmed_at=datetime.now(UTC),
            )
            if state is not None:
                state = confirm_criteria(state, provenance)
            if alpha_feedback_mode:
                if alpha_qualification is None:
                    raise ValueError("alpha qualification is incomplete")
                loaded_for_alpha = st.session_state["snapshot"]
                if loaded_for_alpha is None:
                    raise ValueError("alpha qualification requires a loaded public PR")
                alpha_owner, alpha_repository, alpha_pr_number = parse_pr_url(
                    alpha_qualification.public_pr_url
                )
                if (
                    f"{alpha_owner}/{alpha_repository}" != loaded_for_alpha.repository
                    or alpha_pr_number != loaded_for_alpha.pr_number
                ):
                    raise ValueError("alpha qualification must match the loaded public PR")
                alpha_store = JsonAlphaCaseStore(default_alpha_case_directory())
                alpha_case = ensure_alpha_case(
                    store=alpha_store,
                    # A repeated confirmation represents changed authoritative input.
                    # Preserve the prior immutable alpha case and create a new snapshot.
                    case_id=None,
                    public_pr_url=alpha_qualification.public_pr_url,
                    requirements_source_url=str(
                        alpha_qualification.requirements_source_url
                    ),
                    participant_role=alpha_qualification.participant_role,
                    source_owner_confirmed=True,
                    no_confidential_information=True,
                    confirmed_criteria=[item.text for item in edited_criteria],
                    confirmed_criterion_snapshot=edited_criteria,
                    criteria_source_provenance=provenance,
                    repository_visibility=alpha_qualification.repository_visibility,
                )
        except ValueError:
            st.error(
                "Criteria could not be confirmed. The current review remains unchanged. "
                "Verify the edited criteria and try again."
            )
        else:
            if alpha_case is not None:
                st.session_state["alpha_case_id"] = alpha_case.case_id
                st.session_state["alpha_case_notice"] = (
                    f"Alpha case created locally: {alpha_case.case_id}."
                )
            if state is not None:
                st.session_state["review_state"] = state
            clear_source_attachment()
            reset_scope_file_selection()
            st.session_state["criteria"] = edited_criteria
            st.session_state["criteria_confirmed"] = True
            st.session_state["criteria_source_provenance"] = provenance
            st.session_state["criteria_source_draft"] = {
                "criteria_source_reference": provenance.source_uri,
                "criteria_source_revision": provenance.source_revision or "",
                "criteria_source_confirmer": provenance.confirmed_by,
            }
            st.session_state["criteria_source_widget_sync_pending"] = {
                "criteria_source_reference": provenance.source_uri,
                "criteria_source_revision": provenance.source_revision or "",
                "criteria_source_confirmer": provenance.confirmed_by,
                **(
                    {"requirements_source_url": provenance.source_uri}
                    if alpha_feedback_mode
                    else {}
                ),
            }
            st.session_state["bundle"] = None if state is None else state.bundle
            criteria_edits_pending = False
            st.rerun()

alpha_case_notice = st.session_state.pop("alpha_case_notice", None)
if alpha_case_notice is not None:
    st.success(alpha_case_notice)

if stale_issue is not None:
    st.warning(
        f"Confirmation and analysis are paused. Reopen issue #{stale_issue} above and review "
        "the update, or supply a different requirements source and its revision. "
        "Your edits and earlier confirmation are preserved."
    )
elif stale_requirements:
    st.warning(
        "Confirmation and analysis are paused. Review the updated PR description above "
        "or supply a different requirements source and its revision. Your edits are preserved."
    )
elif has_missing_active_provenance:
    st.warning(
        "This legacy review has no criteria source provenance. Enter the source reference "
        "and confirmer, then reconfirm before analysis, export, or final acceptance."
    )
elif has_pending_criteria_source:
    st.warning(
        "Criteria source changes are pending confirmation. The saved review still uses the "
        "last confirmed source snapshot. Reconfirm before analysis, export, or acceptance."
    )
elif has_pending_requirements_draft and criteria:
    st.caption("Prepare or discard the changed requirements before confirmation and analysis.")
elif criteria_edits_pending:
    st.warning(
        "Criteria edits are pending confirmation. Visible evidence and verdict still use "
        "the last confirmed criteria. Confirm the updated set before rerunning analysis."
    )
elif st.session_state["criteria_confirmed"]:
    st.success("Criteria confirmed by the reviewer.")
else:
    st.caption("Analysis remains locked until the criterion set is explicitly confirmed.")

active_criteria_source = st.session_state.get("criteria_source_provenance")
if active_criteria_source is not None:
    with st.expander("Confirmed criteria source", expanded=False):
        st.caption("Source reference")
        st.code(active_criteria_source.source_uri, language=None)
        st.caption("Source revision")
        st.text(active_criteria_source.source_revision or "Not supplied")
        st.caption("Exact source text SHA-256")
        st.code(active_criteria_source.source_text_sha256, language=None)
        st.caption("Ordered normalized criteria SHA-256")
        st.code(active_criteria_source.normalized_criteria_sha256, language=None)
        st.caption("Confirmed by")
        st.text(active_criteria_source.confirmed_by)
        st.caption("Confirmed at (UTC)")
        st.text(active_criteria_source.model_dump(mode="json")["confirmed_at"])

analysis_disabled = not (
    st.session_state["snapshot"] is not None
    and not stale_requirements
    and st.session_state["criteria_confirmed"]
    and bool(st.session_state["criteria"])
    and not criteria_edits_pending
    and not has_pending_requirements_draft
    and not has_pending_criteria_source
    and not has_missing_active_provenance
    and (
        st.session_state["review_state"] is None
        or st.session_state["review_state"].bundle is None
    )
)
if not analysis_disabled and analysis_continuation_placeholder is not None:
    analysis_continuation_placeholder.markdown(
        "[Continue to run deterministic analysis](#run-deterministic-analysis)"
    )
st.markdown("### Run deterministic analysis")
if st.button(
    "Run deterministic analysis", key="run_analysis", disabled=analysis_disabled,
) and not analysis_disabled:
    try:
        existing_state = st.session_state["review_state"]
        saved_continuation = (
            existing_state is not None
            and st.session_state["reopened_review_id"] == existing_state.review.review_id
        )
        if saved_continuation:
            snapshot = st.session_state["snapshot"]
            required_paths = set(required_source_candidate_paths(existing_state))
            candidates = [
                file for file in st.session_state["candidate_files"]
                if file.path in required_paths
            ]
            attachment = st.session_state.get("review_source_attachment")
            if attachment is None:
                attachment = prepare_saved_source_attachment(
                    review_store, existing_state, snapshot=snapshot, candidate_files=candidates,
                    source_origin=existing_state.review.input_origin,
                    expected_state_fingerprint=_review_state_fingerprint(existing_state),
                )
            bundle = _analyze(unchanged_files=candidates)
            state = attach_saved_pending_analysis(
                review_store, existing_state, bundle, attachment=attachment,
                snapshot=snapshot, candidate_files=candidates,
            )
        else:
            bundle = _analyze()
            state = (
                new_review_state(bundle)
                if existing_state is None
                else attach_analysis(existing_state, bundle)
            )
    except (OSError, ValueError):
        st.error(
            "Analysis could not be completed. No review state was changed. Verify the "
            "confirmed criteria and loaded source, then try again."
        )
    else:
        if saved_continuation:
            st.session_state["candidate_files"] = candidates
            st.session_state["saved_review_fingerprint"] = _review_state_fingerprint(state)
            st.session_state["failed_review_save_fingerprint"] = None
            st.session_state["review_save_conflict"] = False
            st.session_state["deleted_review_save_fingerprint"] = None
        clear_source_attachment()
        _clear_runtime_evidence_draft()
        st.session_state["review_state"] = state
        st.session_state["bundle"] = state.bundle
        st.session_state["source_reload_notice"] = None
        st.rerun()

review_state: ReviewState | None = st.session_state["review_state"]
bundle: ReviewBundle | None = review_state.bundle if review_state else st.session_state["bundle"]
review_matches_local_save = bool(
    review_state is not None
    and _review_matches_local_save(review_state)
    and not has_pending_review_input
)
review_save_notice = st.session_state.pop("review_save_notice", None)
inspection_request = st.session_state.pop("criterion_inspection_request", None)
overview_blocker_request = st.session_state.pop("decision_overview_blocker_request", None)
overview_selection_to_restore = st.session_state.pop("decision_overview_restore_selection", None)
st.header("3 · Decision Progress")
decision_overview = st.empty() if bundle is not None else None
retained_definitions = render_historical_analysis_selector(
    review_state, store=review_store,
    current_is_saved=(
        review_store_available and review_state is not None
        and _review_matches_local_save(review_state)
    ),
)
saved_comparison, saved_comparison_selection, saved_definitions = render_saved_comparison_selector(
    review_state,
    store=review_store,
    saved_review_ids=visible_saved_review_ids,
    discovery_entries=saved_discovery_entries,
    launch=handoff_launch,
    current_is_saved=(
        review_matches_local_save and review_store_available and not source_observation_conflict
    ),
)
handoff_comparison = None
if handoff_launch is not None:
    if handoff_launch.requirements_only:
        if handoff_launch.selection == st.session_state.get("saved_requirements_selection"):
            handoff_comparison = saved_definitions
    elif handoff_launch.selection == saved_comparison_selection:
        handoff_comparison = saved_comparison
if bundle is None:
    with review_header:
        render_intake_guide(
            has_source=loaded_snapshot is not None,
            prepared=bool(criteria),
            demo=st.session_state["criteria_source_mode"] == "demo",
            can_analyze=not analysis_disabled,
            pending_text=has_pending_requirements_draft,
        )
    st.info("Confirm criteria and run analysis to generate the evidence matrix.")
    if review_save_notice is not None:
        st.success(review_save_notice)
    if review_state is not None:
        criterion_detail_draft_clear_notice = st.session_state.pop(
            "criterion_detail_draft_clear_notice", None
        )
        if criterion_detail_draft_clear_notice is not None:
            st.success(criterion_detail_draft_clear_notice)
        if has_pending_criterion_detail_draft:
            st.warning(
                "Pending criterion inputs are not part of the review, local save, or exports. "
                "Clear them to continue with this revised review."
            )
            if st.button(
                "Clear pending criterion inputs",
                key="clear_criterion_detail_drafts",
            ):
                _clear_criterion_detail_drafts()
                st.session_state["criterion_detail_draft_clear_notice"] = (
                    "Pending criterion inputs cleared without changing the review."
                )
                st.rerun()
        _render_local_review_storage(
            review_state,
            store=review_store,
            store_available=review_store_available,
            has_pending_review_input=has_pending_current_review,
            pending_messages=pending_storage_messages,
        )
else:
    comparison_base: ReviewBundle | None = st.session_state["comparison_base_bundle"]
    comparison: ReviewComparison | None = saved_comparison
    if comparison is None and comparison_base is not None:
        try:
            comparison = compare_reviews(comparison_base, bundle)
        except ValueError as error:
            st.session_state["comparison_base_bundle"] = None
            refresh = st.session_state.pop("refresh_source", None)
            pair = (
                refresh.changed_definitions(comparison_base, review_state, error)
                if refresh and review_state else None
            )
            if pair:
                st.session_state["refreshed_requirements_pair"] = pair
            else:
                st.warning(
                    "The previous review cannot be compared with this analysis because the pull "
                    "request, exact head identity, confirmed criteria, or criteria source changed. "
                    "No prior decisions were carried forward."
                )
    if review_state is not None:
        offer_refreshed_requirements(
            review_store, review_state,
            available=(
                review_matches_local_save and review_store_available
                and not source_observation_conflict
            ),
        )
    comparison_visible = (
        comparison is not None and not source_observation_conflict
        and not st.session_state["review_save_conflict"]
    )
    if comparison_visible:
        assert comparison is not None
        st.markdown("### Re-review comparison")
        render_reverification_guide(comparison, bundle)
        st.caption("Automatic candidates and recorded selected-reference context stay separate.")
        st.caption(f"Previous head: {comparison.previous_head_sha}")
        st.caption(f"Current head: {comparison.current_head_sha}")
        st.markdown(
            f"**Review status:** {_status_label(comparison.previous_gate.value)} → "
            f"{_status_label(comparison.current_gate.value)}"
        )
        st.markdown("#### Gate reasons")
        reasons = comparison.gate_reason_comparison
        if reasons is None:
            st.info(GATE_REASON_COMPARISON_UNAVAILABLE)
        else:
            st.caption(GATE_REASON_COMPARISON_BOUNDARY)
            for label, codes in reasons.reason_groups():
                values = ", ".join(_status_label(code) for code in codes) or "None"
                st.text(f"{label} · {values}")
        st.markdown(
            "**Candidate changes:** "
            f"Modified: {comparison.evidence_change_counts.modified} · "
            f"Relocated: {comparison.evidence_change_counts.relocated} · "
            f"Added: {comparison.evidence_change_counts.added} · "
            f"Removed: {comparison.evidence_change_counts.removed} · "
            f"Unchanged: {comparison.evidence_change_counts.unchanged}"
        )
        st.caption(
            "Candidate comparison does not prove criterion satisfaction. Review the current "
            "evidence before recording a new decision."
        )
        if levels := comparison.cited_level_changes():
            for cid, delta in levels.items():
                st.text(f"{cid} · Cited static evidence · {delta}")
            st.caption(CITED_LEVEL_GUIDE)
        render_file_scope_comparison(comparison.file_scope)
        render_selected_reference_comparison(comparison.selected_reference_comparison)
        render_decision_context_comparison(comparison.decision_context_comparison)
        render_final_acceptance_comparison(comparison.final_acceptance_comparison)
        comparison_download_panel = st.container()
        unchanged_evidence = []
        for evidence_change in comparison.evidence_changes:
            citation_change = evidence_change.finding_citation_change(comparison.file_scope)
            if evidence_change.kind.value == "unchanged" and not citation_change:
                unchanged_evidence.append(evidence_change)
                continue
            with st.container(border=True):
                st.markdown(
                    f"**{evidence_change.criterion_id} · "
                    f"{_status_label(evidence_change.kind.value)}**"
                )
                st.caption(evidence_change.reason)
                if citation_change:
                    st.text(citation_change)
                _render_comparison_reference(
                    "Previous candidate", evidence_change.previous,
                    show_context=evidence_change.context_changed,
                )
                _render_comparison_reference(
                    "Current candidate", evidence_change.current,
                    show_context=evidence_change.context_changed,
                )
        if unchanged_evidence:
            with st.expander(
                f"Unchanged candidates ({len(unchanged_evidence)})",
                expanded=False,
            ):
                st.caption(
                    "Exact immutable candidate references match across both reviews. "
                    "This does not carry forward a human decision."
                )
                for evidence_change in unchanged_evidence:
                    with st.container(border=True):
                        st.markdown(f"**{evidence_change.criterion_id} · Unchanged**")
                        st.caption(evidence_change.reason)
                        _render_comparison_reference(
                            "Previous candidate", evidence_change.previous
                        )
                        _render_comparison_reference(
                            "Current candidate", evidence_change.current
                        )
        if comparison.junit_import_changes:
            st.markdown("**Imported external test result changes**")
            st.caption(JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION)
            st.caption("No prior decision was carried forward.")
            if summary := comparison.junit_count_warning_summary():
                st.text(summary)
            for junit_change in comparison.junit_import_changes:
                with st.container(border=True):
                    st.text(
                        "Imported test result: "
                        f"{_status_label(junit_change.kind.value)}"
                    )
                    st.code(junit_change.artifact_sha256)
                    if details := junit_change.result_comparison_lines():
                        st.warning(details[0])
                        for detail in details[1:]:
                            st.text(detail)
                    transitions = junit_change.active_mapping_changes()
                    if transitions is None:
                        st.caption("Cannot compare active mappings without import status.")
                    elif transitions:
                        st.caption("Active JUnit mapping changes · Previous → Current")
                        for transition in transitions:
                            st.text(
                                f"{transition.previous} → {transition.current} · "
                                + ", ".join(transition.case_ids)
                                + f" · {transition.result_label()}"
                            )
                    for label, reference in (
                        ("Previous import", junit_change.previous),
                        ("Current import", junit_change.current),
                    ):
                        if reference is None:
                            continue
                        st.text(
                            f"{label}: {reference.import_id} · asserted importer: "
                            f"{reference.asserted_importer}"
                        )
                        st.caption("Import status")
                        st.text(
                            reference.status.title() if reference.status else "Status unavailable"
                        )
                        for warning_label in reference.parser_warning_labels():
                            st.text(warning_label)
                        if reference.withdrawal_event is not None:
                            for field, value in junit_withdrawal_fields(reference.withdrawal_event):
                                st.caption(field)
                                st.text(value)
                        for event in reference.mapping_correction_events:
                            for field, value in junit_correction_fields(event):
                                st.caption(field)
                                st.text(value)
                        if reference.mapping_correction_events:
                            st.caption("Original mappings (retained)")
                            for mapping in reference.original_mappings or []:
                                st.text(
                                    f"{mapping.criterion_id}: " + ", ".join(mapping.test_case_ids)
                                )
                            st.caption("Current effective mappings")
                        for mapping in reference.mappings:
                            st.text(
                                f"{mapping.criterion_id}: "
                                + ", ".join(mapping.test_case_ids)
                            )
        if comparison.changed_finding_statuses:
            st.markdown("**Changed criterion findings**")
            for change in comparison.changed_finding_statuses:
                previous = (
                    _status_label(change.previous_status.value)
                    if change.previous_status is not None
                    else "None"
                )
                current = (
                    _status_label(change.current_status.value)
                    if change.current_status is not None
                    else "None"
                )
                st.markdown(f"- {change.criterion_id}: {previous} → {current}")
        if comparison.changed_human_resolutions:
            st.markdown("**Changed reviewer decisions**")
            for change in comparison.changed_human_resolutions:
                previous = (
                    _status_label(change.previous_decision.value)
                    if change.previous_decision is not None
                    else "None"
                )
                current = (
                    _status_label(change.current_decision.value)
                    if change.current_decision is not None
                    else "None"
                )
                st.markdown(f"- {change.criterion_id}: {previous} → {current}")
        if comparison.criteria_requiring_decision_review:
            st.warning(
                "Prior decisions must be revisited for: "
                + ", ".join(comparison.criteria_requiring_decision_review)
                + ". ScopeProof does not carry a prior decision forward automatically."
            )
        st.caption(
            "Ruleset changed between reviews."
            if comparison.ruleset_version_changed
            else "Ruleset unchanged between reviews."
        )
    finding_by_id = {finding.criterion_id: finding for finding in bundle.findings}
    can_suggest_verification = not (
        source_observation_conflict
        or st.session_state["review_save_conflict"]
        or st.session_state["deleted_review_save_fingerprint"] is not None
        or _junit_audit_draft_pending()
    )
    next_action_by_id = criterion_next_actions(
        bundle, suggest_external_verification=can_suggest_verification,
    )
    diagnostic_by_id = {
        diagnostic.criterion_id: diagnostic
        for diagnostic in bundle.retrieval_diagnostics
    }
    resolution_by_id = {
        resolution.criterion_id: resolution for resolution in bundle.resolutions
    }
    coverage_by_id = {
        row.criterion_id: row for row in criterion_coverage_rows(bundle)
    }
    blocking_criteria = set(bundle.gate.blocking_criteria)
    overview_blocker_ids = [
        criterion.criterion_id for criterion in bundle.criteria
        if criterion.criterion_id in blocking_criteria
    ]
    unresolved_ids = [
        criterion.criterion_id
        for criterion in bundle.criteria
        if criterion.criterion_id not in resolution_by_id
    ]
    unresolved_ids = prioritize_unresolved_criterion_ids(
        unresolved_ids=unresolved_ids,
        blocking_ids=blocking_criteria,
    )
    # Criterion IDs repeat across reviews. Reset the view before rendering
    # its widgets so a previous selection or filter cannot hide the next blocker.
    previous_criterion_detail_target = st.session_state.get("criterion_detail_form_target")
    if (
        previous_criterion_detail_target is not None
        and previous_criterion_detail_target[0] != bundle.review.review_id
    ):
        _clear_matrix_view()
        st.session_state.pop("selected_criterion", None)
        overview_selection_to_restore = None
    assert review_state is not None
    inspection_fingerprint = _review_state_fingerprint(review_state)
    inspection_paused = has_pending_current_review or st.session_state["review_save_conflict"]
    recorded_decisions = len(bundle.criteria) - len(unresolved_ids)
    st.markdown("### Decision progress")
    st.caption(
        f"Decisions recorded: {recorded_decisions} of {len(bundle.criteria)}."
    )
    # Fill after validating the saved review and reading this render's CI inputs.
    queue_panel = st.container()
    if not unresolved_ids:
        st.success("A current human decision is recorded for every active criterion.")
    st.header("4 · Criterion Review")
    if source_observation_conflict:
        st.warning(
            "Saving decisions and evidence requires matching reviewed source or a fresh review."
        )
    final_acceptance_recorded = review_state.review.final_acceptance
    if overview_selection_to_restore is not None:
        st.session_state["selected_criterion"] = overview_selection_to_restore[0]
    overview_previous_selection = None
    criterion_ids = [criterion.criterion_id for criterion in bundle.criteria]
    if overview_blocker_ids and overview_blocker_request == (
        inspection_fingerprint, overview_blocker_ids[0],
    ):
        inspection_request = (*overview_blocker_request, None)
    if (
        inspection_request is not None and not inspection_paused
        and inspection_request[0] == inspection_fingerprint
        and inspection_request[1] in criterion_ids
    ):
        overview_previous_selection = (st.session_state.get("selected_criterion"),)
        st.session_state["selected_criterion"] = inspection_request[1]
    selected_criterion = st.session_state.get("selected_criterion")
    if selected_criterion not in criterion_ids:
        st.session_state["selected_criterion"] = default_criterion_detail_id(
            criterion_ids=criterion_ids,
            unresolved_ids=unresolved_ids,
            blocking_ids=blocking_criteria,
            selected_id=selected_criterion,
        )
    selected_id = st.selectbox(
        "Inspect criterion",
        options=criterion_ids,
        key="selected_criterion",
    )
    criterion_detail_target = (
        review_state.review.review_id,
        review_state.review.head_sha,
        review_state.criteria_revision.number,
        selected_id,
    )
    criterion_detail_target_changed_with_draft = (
        previous_criterion_detail_target is not None
        and previous_criterion_detail_target != criterion_detail_target
        and _clear_criterion_detail_drafts()
    )
    st.session_state["criterion_detail_form_target"] = criterion_detail_target
    if criterion_detail_target_changed_with_draft:
        st.session_state["criterion_detail_form_reset_notice"] = (
            "Unsaved criterion inputs were cleared because the review "
            f"target changed. Re-enter them for {selected_id} before saving."
        )
        st.rerun()
    criterion_detail_form_reset_notice = st.session_state.pop(
        "criterion_detail_form_reset_notice", None
    )
    if criterion_detail_form_reset_notice is not None:
        st.info(criterion_detail_form_reset_notice)
    criterion_detail_draft_clear_notice = st.session_state.pop(
        "criterion_detail_draft_clear_notice", None
    )
    if criterion_detail_draft_clear_notice is not None:
        st.success(criterion_detail_draft_clear_notice)
    if _criterion_detail_draft_pending():
        st.warning(
            "Pending criterion inputs are not part of the review, local save, or exports. "
            "Submit them through the matching form or clear them before continuing."
        )
        if st.button(
            "Clear pending criterion inputs",
            key="clear_criterion_detail_drafts",
        ):
            _clear_criterion_detail_drafts()
            st.session_state["criterion_detail_draft_clear_notice"] = (
                "Pending criterion inputs cleared without changing the review."
            )
            st.rerun()
    selected_criterion = next(
        criterion for criterion in bundle.criteria if criterion.criterion_id == selected_id
    )
    selected_finding = finding_by_id[selected_id]
    selected_resolution = (
        _status_label(resolution_by_id[selected_id].decision.value)
        if selected_id in resolution_by_id
        else "Unresolved"
    )
    st.markdown("### Selected criterion")
    st.caption("Criterion ID")
    st.code(selected_id, language=None)
    st.caption("Confirmed requirement")
    st.text(selected_criterion.text)
    evidence_column, decision_column = st.columns([3, 2], gap="large")
    selected_coverage = coverage_by_id[selected_id]
    with evidence_column:
        st.markdown("### Evidence")
        st.caption("Evidence status")
        st.text(evidence_status_text(selected_coverage.evidence_status))
        st.caption("Required evidence")
        st.text(selected_criterion.required_evidence_level.value)
        st.caption("Observed evidence")
        st.text(selected_finding.evidence_level.value)
        st.caption("Confidence")
        st.text(selected_finding.confidence_band.value.title())
        st.caption("Candidate count")
        st.text(str(len(selected_finding.evidence_ids)))
        st.caption("Human resolution")
        st.text(selected_resolution)
        st.caption("Finding rationale")
        st.text(selected_finding.reason)
        st.markdown("### How ScopeProof searched")
        selected_diagnostic = diagnostic_by_id.get(selected_id)
        if selected_diagnostic is None:
            st.caption("Retrieval diagnostics were not recorded for this review.")
        else:
            st.caption("Search outcome")
            st.text(_status_label(selected_diagnostic.outcome.value))
            st.caption("Searched terms")
            st.text(", ".join(selected_diagnostic.searched_terms) or "None")
            st.caption("Exact identifiers")
            st.text(", ".join(selected_diagnostic.exact_identifiers) or "None")
            if missing := uncited_identifiers(bundle, selected_id):
                st.text("Uncited in automatic candidate lines: " + ", ".join(missing))
                st.caption(
                    "Check these names separately. When source is available, use "
                    "Find related code and test definitions below."
                )
            code_gaps = automatic_implementation_gaps(bundle, selected_id)
            if code_gaps.support_matches:
                st.text(
                    "Check implementation outside support files · "
                    + ", ".join(code_gaps.support_matches)
                )
                st.caption(
                    "A fixture, mock or dependency can match the requirement. "
                    "Inspect the application code separately."
                )
            if code_gaps.comments_only:
                st.text(
                    "Implementation matches only in comments · "
                    + ", ".join(code_gaps.comments_only)
                )
                st.caption(
                    "A comment cannot establish implementation. Use Find related code and "
                    "test definitions to inspect the source when available."
                )
            if code_gaps.absent:
                st.text(
                    "Exact names absent from automatic implementation lines · "
                    + ", ".join(code_gaps.absent)
                )
                st.caption(
                    "Other candidates mention these names. Inspect the implementation separately "
                    "with Find related code and test definitions when source is available."
                )
            test_gaps = automatic_test_gaps(bundle, selected_id)
            if test_gaps.test_declarations:
                st.text(
                    "Check test titles or disabled declarations · "
                    + ", ".join(test_gaps.test_declarations)
                )
                st.caption(
                    "A title or disabled declaration cannot show that a test ran. "
                    "Inspect the assertion and verify the reported result separately."
                )
            if test_gaps.comments_only:
                st.text(
                    "Test matches only in comments · "
                    + ", ".join(test_gaps.comments_only)
                )
                st.caption(
                    "A comment cannot establish test coverage. Inspect the test definition "
                    "and check the reported execution separately."
                )
            if test_gaps.absent:
                st.text(
                    "Exact names absent from automatic test lines · " + ", ".join(test_gaps.absent)
                )
                st.caption(
                    "Other candidates mention these names. Tests may use different names. "
                    "Inspect the test source separately before judging coverage."
                )
            st.caption("Searched evidence types")
            st.text(
                ", ".join(
                    _status_label(item.value)
                    for item in selected_diagnostic.searched_evidence_types
                )
                or "None"
            )
            st.caption("Searched paths")
            st.text(str(len(selected_diagnostic.searched_paths)))
            if selected_diagnostic.searched_paths:
                with st.expander("Inspect searched paths"):
                    st.code("\n".join(selected_diagnostic.searched_paths), language=None)
            st.caption("Retrieval counts")
            st.text(
                "Inspectable lines: "
                f"{selected_diagnostic.inspectable_line_count} · "
                "Term-overlap lines: "
                f"{selected_diagnostic.term_overlap_line_count} · "
                "Below-threshold lines: "
                f"{selected_diagnostic.below_threshold_line_count} · "
                "Accepted candidates: "
                f"{selected_diagnostic.accepted_candidate_count}"
            )
            st.caption("Candidate selection")
            st.text(candidate_selection_text(selected_diagnostic))
            st.caption(
                "Search diagnostics explain retrieval; they are not evidence that the criterion "
                "is satisfied or missing from the repository."
            )
        if selected_finding.contradictions:
            st.markdown("**Recorded contradictions**")
            for conflict in selected_finding.contradictions:
                st.text(conflict)
        if selected_finding.missing_evidence:
            st.markdown("**Missing evidence**")
            for missing in selected_finding.missing_evidence:
                st.text(missing)
        st.markdown("**Recommended next action**")
        st.code(next_action_by_id[selected_id], language=None)
        check_plan_panel = st.container()
        st.markdown("### Candidate evidence")
        evidence_by_id = {item.evidence_id: item for item in bundle.evidence}
        if not selected_finding.evidence_ids:
            st.caption("No candidate evidence is linked to this provisional finding.")
            if st.session_state["snapshot"] is None:
                st.caption("Load matching reviewed source to search lines for this criterion.")
            elif not review_state.review.final_acceptance:
                st.caption(
                    "Search a loaded file at the reviewed commit, then choose a line "
                    "to record a static reference for this criterion."
                )
        selected_items = [
            evidence_by_id[evidence_id] for evidence_id in selected_finding.evidence_ids
        ]
        for group_number, group in enumerate(group_candidate_evidence(selected_items), start=1):
            group_label = (
                f"Evidence group {group_number} · {_status_label(group.evidence_type.value)} · "
                f"{len(group.items)} {'item' if len(group.items) == 1 else 'items'}"
            )
            with st.expander(group_label, expanded=False):
                st.caption("Repository path")
                st.code(group.file_path, language=None)
                for item in group.items:
                    with st.container(border=True):
                        st.caption("Evidence ID")
                        st.code(item.evidence_id, language=None)
                        st.caption(
                            f"Lines {item.line_start}-{item.line_end} · "
                            f"Level {item.evidence_level.value}"
                        )
                        if item.evidence_type.value == "test":
                            st.caption(
                                "Test/eval definition shows intent, not executed verification."
                            )
                        st.code(item.excerpt)
                        if item.context_excerpt:
                            st.caption("Bounded context")
                            st.code(item.context_excerpt)
                        st.markdown(render_artifact_reference_markdown(item.permalink))
                        st.caption("Matching rationale")
                        st.text(item.relevance_reason)
                        st.caption("Matching rule")
                        st.text(item.matching_rule)
                        for limitation in item.limitations:
                            st.caption("Limitation")
                            st.text(limitation)

        reference_state = render_selected_references(
            review_state, st.session_state["snapshot"], selected_id,
            unchanged_files=st.session_state["candidate_files"],
            note_pending=has_pending_acceptance_note,
            source_conflict=(
                source_observation_conflict or st.session_state["review_save_conflict"]
                or st.session_state["deleted_review_save_fingerprint"] is not None
            ),
            blocked=(
                has_pending_criteria_draft or has_pending_criteria_authoring_draft
                or has_pending_requirements_draft or has_pending_criteria_source
                or _criterion_detail_draft_pending(include_selected_reference=False)
                or st.session_state["review_save_conflict"]
                or source_observation_conflict
            ),
        )
        if reference_state is not None:
            st.session_state["review_state"] = reference_state
            st.session_state["bundle"] = reference_state.bundle
            st.session_state["selected_reference_form_reset_pending"] = True
            st.session_state["selected_reference_save_notice"] = (
                "Selected-reference action recorded as non-gating static context. "
                "Local save status is shown separately."
            )
            st.rerun()
        render_selected_reference_records(bundle, selected_id)

    with decision_column:
        resolution_save_notice = st.session_state.pop("resolution_save_notice", None)

        st.markdown("### Criterion resolution")
        st.caption("This decision will be recorded for the selected criterion above.")
        st.caption("It does not record final review acceptance.")
        decision_markers = st.container()
        if final_acceptance_recorded:
            st.caption(REVOKE_BEFORE_CRITERION_WRITE)
        decision_reviewer = st.text_input(
            "Decision reviewer (required)",
            value="Local reviewer",
            key="decision_reviewer",
        )
        decision_reviewer_ready = bool(decision_reviewer.strip())
        if not decision_reviewer_ready:
            st.caption("Decision reviewer is required for an attributable audit event.")
        decision_options = [
            HumanDecision.ACCEPTED,
            HumanDecision.CHANGE_REQUIRED,
            HumanDecision.REJECTED_FINDING,
            HumanDecision.ACCEPTED_EXCEPTION,
            HumanDecision.NOT_IN_SCOPE,
        ]
        decision = st.selectbox(
            "Human decision",
            options=decision_options,
            index=None,
            placeholder="Select a decision",
            format_func=lambda item: _status_label(item.value),
            key="resolution_decision",
            disabled=final_acceptance_recorded,
        )
        if decision is not None:
            st.caption(f"Decision impact: {decision_guidance(decision)}")
        elif not final_acceptance_recorded:
            st.caption("Select a decision to see its deterministic gate impact.")
        decision_brief_slot = st.container()
        resolution_note = st.text_area(
            "Reviewer note", key="resolution_note", disabled=final_acceptance_recorded,
        )
        acceptance_below_required = decision is not None and acceptance_requires_comment(
            decision,
            selected_finding.evidence_level,
            selected_criterion.required_evidence_level,
        )
        if acceptance_below_required:
            st.warning("Accept despite insufficient candidate evidence")
            st.caption(
                f"Required {selected_criterion.required_evidence_level.value} · "
                f"observed {selected_finding.evidence_level.value}"
            )
            st.caption(
                "Add a reviewer note explaining the inspected basis for acceptance. "
                "The note does not raise the evidence level."
            )
        resolution_note_ready = bool(resolution_note.strip()) or not acceptance_below_required
        if resolution_save_notice is not None:
            st.success(resolution_save_notice)
        enabled_resolution = None
        if (
            not final_acceptance_recorded and decision is not None and decision_reviewer_ready
            and resolution_note_ready and not source_observation_conflict
            and not _junit_audit_draft_pending()
        ):
            enabled_resolution = (
                inspection_fingerprint, selected_id, decision_reviewer.strip(), decision,
                source_text_sha256(resolution_note),
            )
            st.session_state["enabled_criterion_resolution"] = enabled_resolution
        elif decision is not None or resolution_note:
            st.session_state["disabled_resolution_draft"] = (decision, resolution_note)
        if st.button(
            "Save resolution", key="save_resolution", disabled=enabled_resolution is None,
        ):
            if enabled_resolution is None or previous_resolution != enabled_resolution:
                st.warning(
                    "No resolution was saved. Check the current requirement, reviewer, decision "
                    "and note before submitting again."
                )
            elif review_state is None:
                st.error("Run analysis before recording a human resolution.")
            else:
                assert decision is not None
                try:
                    event = ResolutionEvent(
                        criterion_id=selected_id,
                        decision=decision,
                        comment=resolution_note,
                        reviewer=decision_reviewer.strip(),
                    )
                    review_state = append_resolution(review_state, event)
                except ValueError:
                    st.error(
                        "Criterion resolution could not be recorded. The review remains "
                        "unchanged. Verify the active review state and try again."
                    )
                else:
                    st.session_state["review_state"] = review_state
                    st.session_state["bundle"] = review_state.bundle
                    bundle = review_state.bundle
                    continue_recovery_after_decision(
                        inspection_fingerprint, review_state, decision_reviewer,
                    )
                    continue_inbox_after_decision(
                        inspection_fingerprint, review_state, selected_id, decision_reviewer,
                    )
                    st.session_state["resolution_form_reset_pending"] = True
                    st.session_state["resolution_save_notice"] = (
                        "Human resolution appended to the local review history."
                    )
                    st.rerun()

        junit_import_save_notice = st.session_state.pop(
            "junit_import_save_notice", None
        )
        if junit_import_save_notice is not None:
            st.success(junit_import_save_notice)

        with st.expander("Import external JUnit results", expanded=False):
            st.caption(JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION)
            st.caption(
                "ScopeProof reads bounded local XML bytes only. It does not run tests, "
                "execute target-repository code, follow artifact references, or treat the "
                "import as E1, E2, E3, E4, correctness, or acceptance."
            )
            exact_head_ready = bool(
                len(bundle.review.head_sha) == 40
                and all(character in "0123456789abcdef" for character in bundle.review.head_sha)
            )
            if not exact_head_ready:
                st.caption(
                    "An exact 40-character reviewed head is required before import."
                )
            st.caption(
                f"JUnit XML payload limit: 1 MiB ({MAX_JUNIT_BYTES:,} bytes). "
                "Larger files remain unsaved."
            )
            uploaded_junit = st.file_uploader(
                "Local JUnit XML artifact",
                type=["xml"],
                accept_multiple_files=False,
                key=_junit_artifact_upload_key(),
                # The frontend's MB can be decimal; the exact binary limit is checked below.
                max_upload_size=2,
                help=(
                    "The upload control has a larger allowance so a full 1 MiB XML file "
                    "can reach ScopeProof's exact size check."
                ),
            )
            junit_importer = st.text_input(
                "Asserted JUnit importer (required)", key="junit_importer"
            )
            junit_limitations = st.text_area(
                "Additional JUnit limitations (optional; one per line)",
                key="junit_limitations",
            )
            parsed_junit = None
            available_scope_ids: list[str] = []
            scope_labels: dict[str, str] = {}
            if uploaded_junit is not None:
                if uploaded_junit.size > MAX_JUNIT_BYTES:
                    st.error(
                        "JUnit artifact could not be inspected. It exceeds the local "
                        "import byte limit and remains unsaved."
                    )
                else:
                    try:
                        parsed_junit = parse_junit_artifact(uploaded_junit.getvalue())
                    except JUnitRetryError as error:
                        st.error(str(error))
                    except (JUnitImportError, TypeError, ValueError):
                        st.error(
                            "JUnit artifact could not be inspected. It is malformed, "
                            "unsafe, unsupported, or over a bounded parser limit; the "
                            "review remains unchanged."
                        )
                    else:
                        st.caption("Sanitized JUnit preview")
                        st.text(
                            "Computed results: "
                            f"{parsed_junit.totals.total} total · "
                            f"{parsed_junit.totals.passed} passed · "
                            f"{parsed_junit.totals.failures} failed · "
                            f"{parsed_junit.totals.errors} errors · "
                            f"{parsed_junit.totals.skipped} skipped"
                        )
                        for suite in parsed_junit.suites:
                            available_scope_ids.append(suite.suite_id)
                            scope_labels[suite.suite_id] = (
                                f"{suite.suite_id} · suite · {suite.suite_name}"
                            )
                            st.text(scope_labels[suite.suite_id])
                            for case in suite.test_cases:
                                available_scope_ids.append(case.test_case_id)
                                scope_labels[case.test_case_id] = junit_case_label(case)
                                st.text(scope_labels[case.test_case_id])
                        if parsed_junit.parser_warnings:
                            st.caption("Parser warnings")
                            for warning in parsed_junit.parser_warnings:
                                st.text(warning)
            junit_review_state = review_state
            if (
                st.session_state["review_save_conflict"]
                or st.session_state["deleted_review_save_fingerprint"] is not None
            ):
                junit_review_state = None
                st.info(
                    "The saved review changed, is unavailable or was deleted. "
                    "Reopen or explicitly restore the review, then stage JUnit mappings again. "
                    "Previous draft choices were cleared."
                )
            junit_import_candidate = render_junit_mapping_draft(
                junit_review_state,
                uploaded_junit.getvalue() if parsed_junit is not None else None,
                parsed_junit, scope_ids=available_scope_ids, scope_labels=scope_labels,
                importer=junit_importer,
                limitations=[
                    line.strip() for line in junit_limitations.splitlines() if line.strip()
                ],
            )
            if junit_import_candidate is not None:
                try:
                    assert review_state is not None
                    append_junit_evidence_import(review_state, junit_import_candidate)
                except (JUnitImportError, TypeError, ValueError):
                    junit_import_candidate = None
            if save_junit_import_requested(
                junit_import_candidate,
                disabled=source_observation_conflict or _junit_audit_draft_pending(),
            ):
                assert review_state is not None
                assert junit_import_candidate is not None
                try:
                    review_state = append_junit_evidence_import(
                        review_state, junit_import_candidate
                    )
                except (JUnitImportError, TypeError, ValueError):
                    st.error(
                        "JUnit results could not be saved. The artifact, mapping, or "
                        "active review identity is invalid; the review remains unchanged."
                    )
                else:
                    st.session_state["review_state"] = review_state
                    st.session_state["bundle"] = review_state.bundle
                    bundle = review_state.bundle
                    st.session_state["junit_import_form_reset_pending"] = True
                    st.session_state["junit_import_save_notice"] = (
                        "Imported JUnit results appended as external non-gating context."
                    )
                    st.rerun()

        prepare_junit_withdrawal_context(review_state, selected_id)
        withdrawal_request = render_junit_withdrawal(
            review_state,
            disabled=(
                not review_store_available or not _review_matches_local_save(review_state)
                or st.session_state["review_save_conflict"] or source_observation_conflict
                or st.session_state["deleted_review_save_fingerprint"] is not None
                or has_pending_criteria_draft or has_pending_criteria_authoring_draft
                or has_pending_requirements_draft or has_pending_criteria_source
                or _criterion_detail_draft_pending(include_junit_withdrawal=False)
            ),
        )
        if withdrawal_request is not None:
            try:
                updated, _saved_path = review_store.mutate(
                    review_state.review.review_id,
                    lambda current: withdraw_junit_evidence_import(current, **withdrawal_request),
                )
            except (OSError, ValueError):
                st.error(
                    "JUnit withdrawal could not be saved. The saved record changed, was deleted "
                    "or storage failed; reopen the record before trying again."
                )
            else:
                st.session_state["review_state"] = updated
                st.session_state["bundle"] = updated.bundle
                st.session_state["saved_review_fingerprint"] = _review_state_fingerprint(updated)
                st.session_state["failed_review_save_fingerprint"] = None
                st.session_state["review_save_conflict"] = False
                st.session_state["junit_withdrawal_reset_pending"] = True
                st.session_state["junit_withdrawal_notice"] = "JUnit import withdrawal saved."
                st.rerun()
        withdrawal_notice = st.session_state.pop("junit_withdrawal_notice", None)
        if withdrawal_notice:
            st.success(withdrawal_notice)

        prepare_junit_correction_context(review_state, selected_id)
        correction_request = render_junit_correction(
            review_state,
            disabled=(
                not review_store_available or not _review_matches_local_save(review_state)
                or st.session_state["review_save_conflict"] or source_observation_conflict
                or st.session_state["deleted_review_save_fingerprint"] is not None
                or has_pending_criteria_draft or has_pending_criteria_authoring_draft
                or has_pending_requirements_draft or has_pending_criteria_source
                or _criterion_detail_draft_pending(include_junit_correction=False)
            ),
        )
        if correction_request is not None:
            try:
                updated, _saved_path = review_store.mutate(
                    review_state.review.review_id,
                    lambda current: correct_junit_mappings(current, **correction_request),
                )
            except (OSError, ValueError):
                st.error(
                    "JUnit mapping correction could not be saved. The record changed, was "
                    "deleted or storage failed; reopen the record before trying again."
                )
            else:
                st.session_state["review_state"] = updated
                st.session_state["bundle"] = updated.bundle
                st.session_state["saved_review_fingerprint"] = _review_state_fingerprint(updated)
                st.session_state["failed_review_save_fingerprint"] = None
                st.session_state["review_save_conflict"] = False
                st.session_state["junit_correction_reset_pending"] = True
                st.session_state["junit_correction_notice"] = "JUnit mapping correction saved."
                st.rerun()
        correction_notice = st.session_state.pop("junit_correction_notice", None)
        if correction_notice:
            st.success(correction_notice)

        selected_junit_imports = [
            (evidence_import, mapping)
            for evidence_import in bundle.junit_evidence_imports
            for mapping in effective_junit_mappings(bundle, evidence_import.import_id)
            if mapping.criterion_id == selected_id
        ]
        retired_junit_imports = [
            item for item in bundle.junit_evidence_imports
            if selected_id in junit_mapping_criterion_ids(bundle, item.import_id)
            and selected_id not in {mapping.criterion_id for mapping in
                                    effective_junit_mappings(bundle, item.import_id)}
        ]
        if retired_junit_imports:
            with st.expander(f"Retained JUnit mapping history ({len(retired_junit_imports)})"):
                st.caption("No current mapped cases; retained mapping history only.")
                for item in retired_junit_imports:
                    st.code(item.import_id, language=None)
                    render_junit_import_audit(bundle, item.import_id)
        with st.expander(
            f"Recorded imported JUnit results ({len(selected_junit_imports)})",
            expanded=False,
        ):
            if not selected_junit_imports:
                st.caption(
                    "No external JUnit results are mapped to this criterion."
                )
            for evidence_import, mapping in selected_junit_imports:
                cases_by_id = {
                    item.test_case_id: item for item in evidence_import.test_cases
                }
                with st.container(border=True):
                    st.caption("External non-gating import ID")
                    st.code(evidence_import.import_id, language=None)
                    render_junit_import_audit(bundle, evidence_import.import_id)
                    st.caption("Artifact SHA-256")
                    st.code(evidence_import.artifact_sha256, language=None)
                    st.caption("Bound repository and pull request")
                    st.text(
                        f"{evidence_import.repository} · PR #{evidence_import.pr_number}"
                    )
                    st.caption("Bound exact head")
                    st.code(evidence_import.head_sha, language=None)
                    st.caption("Asserted importer")
                    st.text(evidence_import.imported_by)
                    st.caption("Imported at (UTC)")
                    st.text(
                        evidence_import.model_dump(mode="json")["imported_at"]
                    )
                    st.caption("Explicitly mapped sanitized test cases")
                    for case_id in mapping.test_case_ids:
                        case = cases_by_id[case_id]
                        st.text(junit_case_label(case))
                    if evidence_import.parser_warnings:
                        st.caption("Parser warnings")
                        for warning in evidence_import.parser_warnings:
                            st.text(warning)
                    st.caption("Limitations")
                    for limitation in evidence_import.limitations:
                        st.text(limitation)

        runtime_evidence_save_notice = st.session_state.pop("runtime_evidence_save_notice", None)
        if runtime_evidence_save_notice is not None:
            st.success(runtime_evidence_save_notice)

        selected_runtime = [
            item for item in bundle.runtime_evidence if item.criterion_id == selected_id
        ]
        runtime_resolution = resolution_by_id.get(selected_id)
        change_observation = current_change_observation(bundle, selected_id)
        with st.expander(
            EXTERNAL_VERIFICATION_LABEL,
            expanded=change_observation is not None or _runtime_draft_pending(),
        ):
            runtime_form_id = st.session_state["runtime_verification_form_id"]
            runtime_key = partial(_runtime_widget_key, form_id=runtime_form_id)
            st.caption(
                "Record a human-supplied observation only. ScopeProof does not run PR code or "
                "infer runtime results. Choose whether the observation supports verification "
                "or requires changes."
            )
            st.caption("This record will be attached to the selected criterion.")
            st.caption(
                "Runtime evidence identity is bound automatically to the active review."
            )
            if change_observation is not None:
                st.caption("Previous observation · Current change request")
                st.text(change_observation.result)
                st.caption(
                    "Recheck the scenario and confirm the environment. Enter a fresh artifact, "
                    "result, reviewer and any limitations. The previous decision stays in effect."
                )
                can_recheck = (
                    can_suggest_verification and decision_reviewer_ready
                    and not inspection_paused and not final_acceptance_recorded
                )
                recheck_context = source_text_sha256(json.dumps((
                    inspection_fingerprint, selected_id, runtime_form_id,
                    decision_reviewer.strip(), can_recheck,
                )))
                if st.button(
                    "Reuse scenario and environment",
                    key=f"start_runtime_recheck_{recheck_context}",
                    disabled=not can_recheck,
                ) and can_recheck:
                    _seed_runtime_setup(change_observation)
                    st.rerun()
            # Editing the observation retires the comparison UI. Keep its two exact pins
            # on the new form until an explicit decision or discard.
            repeat_draft = st.session_state.get("repeat_build_draft")
            repeat_valid = True
            repeat_prior = None
            if repeat_draft is not None:
                if (
                    can_suggest_verification and decision_reviewer_ready
                    and repeat_draft.selection.current_fingerprint == inspection_fingerprint
                    and repeat_draft.criterion_id == selected_id
                    and repeat_draft.reviewer == decision_reviewer.strip()
                    and repeat_draft.form_id == runtime_form_id
                    and not has_pending_requirements_draft and not has_pending_criteria_draft
                    and not has_pending_criteria_authoring_draft and not has_pending_criteria_source
                ):
                    repeat_prior, _ = render_failure_setup(review_store, repeat_draft, active=True)
                repeat_valid = repeat_prior is not None
                if not repeat_valid:
                    st.warning(
                        "The baseline, target or reviewer no longer matches this draft. "
                        "Keep your notes and restore the context or discard the draft."
                    )
                if st.button("Discard baseline draft", key=f"discard_repeat_{runtime_form_id}"):
                    _clear_runtime_evidence_draft()
                    st.rerun()
            elif (
                saved_comparison_selection is not None and saved_comparison is not None
                and saved_comparison_selection.history_index is None
                and can_suggest_verification and decision_reviewer_ready
                and not inspection_paused and not final_acceptance_recorded
                and runtime_resolution is None and not _runtime_draft_pending()
                and any(
                    r.criterion_id == selected_id
                    and r.previous_decision is HumanDecision.CHANGE_REQUIRED
                    for r in saved_comparison.changed_human_resolutions
                )
            ):
                setup, use_setup = render_failure_setup(
                    review_store, RepeatDraft(
                        saved_comparison_selection, selected_id, decision_reviewer.strip(),
                        runtime_form_id,
                    ), active=False,
                )
                if use_setup and setup is not None:
                    st.session_state["repeat_build_draft"] = RepeatDraft(
                        saved_comparison_selection, selected_id, decision_reviewer.strip(),
                        _seed_runtime_setup(setup),
                    )
                    st.rerun()
            runtime_artifact = st.text_input(
                "Artifact or URL (required)", key=runtime_key("runtime_artifact_reference"),
                disabled=final_acceptance_recorded,
            )
            runtime_scenario = st.text_area(
                "Runtime scenario (required)", key=runtime_key("runtime_scenario"),
                disabled=final_acceptance_recorded,
            )
            runtime_environment = st.text_input(
                "Environment (required)", key=runtime_key("runtime_environment"),
                disabled=final_acceptance_recorded,
            )
            previous_check = repeat_prior or change_observation
            if previous_check is not None:
                for caution in recheck_cautions(
                    previous_check, artifact_reference=runtime_artifact,
                    scenario=runtime_scenario, environment=runtime_environment,
                ):
                    st.warning(caution)
            runtime_result = st.text_input(
                "Observed result (required)", key=runtime_key("runtime_result"),
                disabled=final_acceptance_recorded,
            )
            runtime_reviewer = st.text_input(
                "Runtime reviewer (required)", key=runtime_key("runtime_reviewer"),
                disabled=final_acceptance_recorded,
            )
            normalized_runtime_reviewer = runtime_reviewer.strip()
            runtime_limitations = st.text_area(
                "Runtime limitations (optional)", key=runtime_key("runtime_limitations"),
                disabled=final_acceptance_recorded,
            )
            runtime_level = st.selectbox(
                "Runtime evidence level",
                options=[EvidenceLevel.E3, EvidenceLevel.E4],
                key=runtime_key("runtime_evidence_level"),
                disabled=final_acceptance_recorded,
            )
            st.caption(
                "E3 records an external observation. E4 means explicit human acceptance. "
                "Save external verification marks this criterion manually verified. "
                "Requesting changes at E3 blocks final acceptance, even for E4 requirements. "
                "Neither action records final review acceptance. "
                "Artifact, scenario, environment, observed result, and reviewer are required. "
                "Limitations are optional."
            )
            required_runtime_fields = (
                ("Artifact or URL", runtime_artifact),
                ("Runtime scenario", runtime_scenario),
                ("Environment", runtime_environment),
                ("Observed result", runtime_result),
                ("Runtime reviewer", normalized_runtime_reviewer),
            )
            missing_runtime_fields = [
                label for label, value in required_runtime_fields if not value.strip()
            ]
            runtime_level_sufficient = (
                runtime_level.rank >= selected_criterion.required_evidence_level.rank
            )
            if not runtime_level_sufficient and not final_acceptance_recorded:
                st.warning(
                    "This criterion requires E4. Select E4 only when you have explicit "
                    "human acceptance for the reviewed commit."
                )
            if missing_runtime_fields and not final_acceptance_recorded:
                st.caption(
                    "Complete required fields to enable Save: "
                    + ", ".join(missing_runtime_fields)
                    + "."
                )
            enabled_verification = None
            if (
                repeat_valid and not missing_runtime_fields and not final_acceptance_recorded
                and not source_observation_conflict and not _junit_audit_draft_pending()
            ):
                # A click on an E3 form cannot also promote its contents to E4.
                enabled_verification = (
                    inspection_fingerprint, selected_id, runtime_form_id, runtime_level,
                    repeat_draft,
                    source_text_sha256(json.dumps((required_runtime_fields, runtime_limitations))),
                )
                st.session_state["enabled_runtime_verification"] = enabled_verification
            can_verify = enabled_verification is not None and runtime_level_sufficient
            can_request_changes = (
                enabled_verification is not None and runtime_level is EvidenceLevel.E3
            )
            save_verification = st.button(
                "Save external verification",
                key=runtime_key("save_runtime_evidence"),
                disabled=not can_verify,
            )
            request_changes = st.button(
                "Save observation and request changes",
                key=runtime_key("request_runtime_changes"),
                disabled=not can_request_changes,
            )
            if save_verification or request_changes:
                if (
                    (save_verification and request_changes)
                    or previous_verification != enabled_verification
                    or (save_verification and not can_verify)
                    or (request_changes and not can_request_changes)
                ):
                    st.warning(
                        "No external verification was saved. Check the current requirement, "
                        "observation, reviewer and evidence level before submitting again."
                    )
                elif review_state is None:
                    st.error("Run analysis before recording external verification.")
                else:
                    try:
                        runtime_evidence = RuntimeEvidence(
                            runtime_evidence_id=runtime_form_id,
                            repository=review_state.review.repository,
                            pr_number=review_state.review.pr_number,
                            head_sha=review_state.review.head_sha,
                            criterion_id=selected_id,
                            artifact_reference=runtime_artifact,
                            scenario=runtime_scenario,
                            environment=runtime_environment,
                            result=runtime_result,
                            reviewer=normalized_runtime_reviewer,
                            evidence_level=runtime_level,
                            limitations=[
                                line.strip()
                                for line in runtime_limitations.splitlines()
                                if line.strip()
                            ],
                        )
                        if request_changes:
                            proposed = append_runtime_change_request(
                                review_state, runtime_evidence,
                                comment=f"Changes requested. {runtime_result.strip()}",
                            )
                        else:
                            verification_event = ResolutionEvent(
                                criterion_id=selected_id,
                                decision=HumanDecision.MANUALLY_VERIFIED,
                                comment=f"Externally observed result: {runtime_result.strip()}",
                                claimed_evidence_level=runtime_level,
                                runtime_evidence_id=runtime_form_id,
                                reviewer=normalized_runtime_reviewer,
                            )
                            proposed = append_external_verification(
                                review_state, runtime_evidence, verification_event
                            )
                        if repeat_draft is not None:
                            proposed = repeat_draft.save(review_store, proposed)
                            st.session_state["saved_review_fingerprint"] = (
                                _review_state_fingerprint(proposed)
                            )
                        review_state = proposed
                        st.session_state["review_state"] = review_state
                        st.session_state["bundle"] = review_state.bundle
                        bundle = review_state.bundle
                        continue_recovery_after_decision(
                            inspection_fingerprint, review_state, normalized_runtime_reviewer,
                        )
                        continue_inbox_after_decision(
                            inspection_fingerprint, review_state, selected_id,
                            normalized_runtime_reviewer,
                        )
                        _clear_runtime_evidence_draft()
                        st.session_state["runtime_evidence_save_notice"] = (
                            "Observation saved and changes requested. Final acceptance is blocked."
                            if request_changes else
                            "External verification and reviewer decision recorded together."
                        )
                        st.rerun()
                    except (OSError, ValueError):
                        st.error(
                            "Could not save this repeat check. Recheck both saved builds and "
                            "your observation. Your draft is still available."
                            if repeat_draft is not None else
                            "Change request could not be saved. "
                            "Check required fields and select E3."
                            if request_changes else
                            "External verification could not be saved. Check every required "
                            "field and select E3 or E4."
                        )
        with st.expander(
            f"Recorded runtime evidence ({len(selected_runtime)})",
            expanded=False,
        ):
            if not selected_runtime:
                st.caption("No runtime evidence has been recorded for this criterion.")
            current_runtime_id = (
                runtime_resolution.runtime_evidence_id if runtime_resolution
                and runtime_resolution.decision is HumanDecision.MANUALLY_VERIFIED else None
            )
            for item in selected_runtime:
                recorded_at = item.model_dump(mode="json")["timestamp"]
                with st.container(border=True):
                    if item.runtime_evidence_id is None:
                        st.warning(LEGACY_RUNTIME_LINK)
                    else:
                        if item.runtime_evidence_id == current_runtime_id:
                            level = verification_level_label(
                                item.evidence_level, selected_criterion.required_evidence_level,
                            )
                            st.caption(f"Linked to current decision · {level}")
                        elif item is change_observation:
                            st.caption("Linked to current change request · E3 observation")
                        else:
                            st.caption("Historical observation · No current decision link")
                        st.caption("Runtime evidence ID")
                        st.code(item.runtime_evidence_id, language=None)
                        st.caption("Bound repository and pull request")
                        st.text(f"{item.repository} · PR #{item.pr_number}")
                        st.caption("Bound head")
                        st.code(item.head_sha, language=None)
                    st.caption("Artifact reference")
                    st.markdown(render_artifact_reference_markdown(item.artifact_reference))
                    st.caption("Runtime scenario")
                    st.text(item.scenario)
                    st.caption("Environment")
                    st.text(item.environment)
                    st.caption("Observed result")
                    st.text(item.result)
                    st.caption("Evidence level")
                    st.text(item.evidence_level.value)
                    st.caption("Reviewer")
                    st.text(item.reviewer)
                    st.caption("Recorded at (UTC)")
                    st.text(recorded_at)
                    st.caption("Limitations")
                    if item.limitations:
                        for limitation in item.limitations:
                            st.text(limitation)
                    else:
                        st.caption("No limitations recorded.")

    st.header("5 · Evidence Matrix")
    st.caption(
        "Evidence status describes deterministic candidates, not correctness. Evidence types "
        "keep implementation, test, and externally recorded runtime observations separate."
    )
    _render_ci_observation_summary(bundle)
    evidence_strength_counts = {
        EvidenceStatus.STRONG_CANDIDATE: 0,
        EvidenceStatus.WEAK_CANDIDATE: 0,
        EvidenceStatus.NO_CANDIDATE: 0,
        EvidenceStatus.ANALYSIS_INCOMPLETE: 0,
    }
    for row in coverage_by_id.values():
        if row.evidence_status in evidence_strength_counts:
            evidence_strength_counts[row.evidence_status] += 1
    st.markdown(
        "**Candidate strength:** "
        f"Strong {evidence_strength_counts[EvidenceStatus.STRONG_CANDIDATE]} · "
        f"Weak {evidence_strength_counts[EvidenceStatus.WEAK_CANDIDATE]} · "
        f"None {evidence_strength_counts[EvidenceStatus.NO_CANDIDATE]} · "
        f"Incomplete {evidence_strength_counts[EvidenceStatus.ANALYSIS_INCOMPLETE]}"
    )
    search_column, sort_column = st.columns([3, 2])
    matrix_search = search_column.text_input(
        "Search criterion ID or requirement", key="matrix_search",
        placeholder="For example, AC-02 or active filters",
    ).strip().casefold()
    matrix_order = sort_column.selectbox(
        "Order evidence by",
        options=["Confirmed order", "Blocking first", "Fewest candidates", "Awaiting decision"],
        key="matrix_order",
    )
    with st.expander("Filter evidence matrix (optional)", expanded=False):
        status_filter = st.multiselect(
            "Filter evidence status",
            options=list(EvidenceStatus),
            format_func=evidence_status_text,
            key="status_filter",
        )
        priority_filter = st.multiselect(
            "Filter priority",
            options=list(Priority),
            format_func=lambda item: _status_label(item.value),
            key="priority_filter",
        )
        blocking_only = st.checkbox(
            "Show blocking criteria only",
            key="blocking_only",
        )
        evidence_level_filter = st.multiselect(
            "Filter evidence level",
            options=list(EvidenceLevel),
            format_func=lambda item: item.value,
            key="evidence_level_filter",
            help="Match the candidate level or the level linked to the current manual decision.",
        )
    if (
        matrix_search or matrix_order != "Confirmed order" or status_filter
        or priority_filter or blocking_only or evidence_level_filter
    ):
        st.button("Reset evidence view", key="reset_matrix", on_click=_clear_matrix_view)
    matrix = []
    matrix_criteria = list(bundle.criteria)
    if matrix_order == "Blocking first":
        matrix_criteria.sort(key=lambda c: c.criterion_id not in blocking_criteria)
    elif matrix_order == "Fewest candidates":
        matrix_criteria.sort(key=lambda c: len(finding_by_id[c.criterion_id].evidence_ids))
    elif matrix_order == "Awaiting decision":
        matrix_criteria.sort(key=lambda c: c.criterion_id in resolution_by_id)
    for criterion in matrix_criteria:
        if matrix_search and matrix_search not in (
            f"{criterion.criterion_id} {criterion.text}".casefold()
        ):
            continue
        finding = finding_by_id[criterion.criterion_id]
        coverage = coverage_by_id[criterion.criterion_id]
        if status_filter and coverage.evidence_status not in status_filter:
            continue
        if priority_filter and criterion.priority not in priority_filter:
            continue
        if blocking_only and criterion.criterion_id not in blocking_criteria:
            continue
        resolution = resolution_by_id.get(criterion.criterion_id)
        verification_level = linked_verification_level(resolution)
        if evidence_level_filter and not (
            finding.evidence_level in evidence_level_filter
            or verification_level in evidence_level_filter
        ):
            continue
        verification_label = verification_level_label(
            verification_level, criterion.required_evidence_level,
        )
        matrix.append(
            {
                "Criterion": criterion.criterion_id,
                "Requirement": criterion.text,
                "Priority": coverage.priority,
                "Evidence status": evidence_status_text(coverage.evidence_status),
                "Evidence types": ", ".join(coverage.evidence_types) or "None",
                "Candidate evidence level": finding.evidence_level.value,
                "Recorded verification level": verification_label,
                "Reviewer decision": coverage.reviewer_decision,
                "Candidate count": len(finding.evidence_ids),
                "Rationale": finding.reason,
                "Missing evidence": finding.missing_evidence,
                "Recorded contradictions": finding.contradictions,
                "Recommended action": next_action_by_id[criterion.criterion_id],
            }
        )
    if not matrix:
        st.info("No criteria match the current filters.")
    else:
        st.caption(
            f"Showing {len(matrix)} of {len(bundle.criteria)} criteria. "
            "Filters and sorting affect this view only."
        )
        for row in matrix:
            with st.container(border=True):
                st.markdown(f"#### Evidence for {row['Criterion']}")
                st.markdown(f"**Criterion:** {row['Criterion']}")
                st.caption("Requirement")
                st.text(row["Requirement"])
                st.caption(f"Priority: {row['Priority']}")
                st.caption(f"Evidence status: {row['Evidence status']}")
                st.caption(f"Candidate evidence level: {row['Candidate evidence level']}")
                if row["Recorded verification level"]:
                    st.caption(f"Recorded verification level: {row['Recorded verification level']}")
                st.caption(f"Evidence types: {row['Evidence types']}")
                st.caption(f"Reviewer decision: {row['Reviewer decision']}")
                st.caption(f"Candidate count: {row['Candidate count']}")
                st.caption("Why ScopeProof classified it this way")
                st.text(row["Rationale"])
                if row["Recorded contradictions"]:
                    st.caption("Recorded contradictions")
                    for conflict in row["Recorded contradictions"]:
                        st.text(conflict)
                if row["Missing evidence"]:
                    st.caption("Missing evidence")
                    for missing in row["Missing evidence"]:
                        st.text(missing)
                st.caption("Recommended next action")
                st.code(row["Recommended action"], language=None)
                st.button(
                    "Inspect this criterion",
                    key=f"inspect_matrix_{row['Criterion']}",
                    disabled=inspection_paused, on_click=_request_inspection,
                    args=(inspection_fingerprint, row["Criterion"]),
                )

    st.markdown("### Changed-file scope")
    inventory = bundle.review.changed_file_inventory
    if inventory is None:
        st.warning(
            "This saved review has no verified changed-file inventory. Reload the exact "
            "pull-request head and run a new confirmed analysis before Ready is possible."
        )
    else:
        linked_evidence_ids = {
            evidence_id for finding in bundle.findings for evidence_id in finding.evidence_ids
        }
        cited_paths = {
            item.file_path for item in bundle.evidence
            if item.source_scope is EvidenceSourceScope.CHANGED_FILE
            and item.commit_sha == bundle.review.head_sha
            and item.evidence_id in linked_evidence_ids
        }
        uncited_paths = sorted(
            item.path for item in inventory.files if item.path not in cited_paths
        )
        latest_scope_decisions = {
            item.path: item for item in bundle.file_scope_decisions
        }
        if uncited_paths:
            st.caption(
                "Every uncited changed file needs an explicit exact-head scope decision. "
                "A within-criteria decision still needs a candidate citation before Ready. "
                "A file name alone never establishes that a change is out of scope."
            )
            for path in uncited_paths:
                prior = latest_scope_decisions.get(path)
                st.code(path, language=None)
                st.caption(
                    "Unresolved" if prior is None else
                    f"Reviewer decision: {_status_label(prior.disposition)}"
                )
                if prior is not None:
                    st.text(
                        f"Reviewer: {prior.reviewer}\n"
                        f"Recorded: {prior.timestamp.isoformat()}\n"
                        f"Head: {prior.head_sha}\n"
                        f"Criteria revision: {prior.criteria_revision_number}\n"
                        f"Explanation: {prior.note}"
                    )
            prepare_scope_draft_context(review_state, st.session_state["snapshot"])
            scope_selection = scope_file_selection()
            selected_scope_path = scope_selection.path
            st.selectbox(
                "Uncited changed file",
                options=uncited_paths,
                index=(
                    uncited_paths.index(selected_scope_path)
                    if selected_scope_path in uncited_paths else None
                ),
                placeholder="Select one changed file",
                key=scope_selection.key("scope_file_path"),
                disabled=has_pending_scope_draft,
            )
            if has_pending_scope_draft:
                st.caption("Save or discard this draft to select another file.")
            render_scope_file_preview(
                review_state, st.session_state["snapshot"], scope_selection,
                source_allowed=source_authority_check(review_state)(),
            )
            if final_acceptance_recorded:
                st.caption("Revoke final acceptance before changing file scope.")
            scope_disposition = st.selectbox(
                "File scope decision",
                options=["outside_confirmed_criteria", "within_confirmed_criteria"],
                index=None,
                placeholder="Select a scope decision",
                format_func=_status_label,
                key=scope_selection.key("scope_disposition"),
                disabled=final_acceptance_recorded or selected_scope_path is None,
            )
            scope_criterion_id = None
            if scope_disposition == "within_confirmed_criteria":
                scope_criterion_id = st.selectbox(
                    "Confirmed criterion for this file",
                    options=[item.criterion_id for item in bundle.criteria],
                    index=None,
                    key=scope_selection.key("scope_criterion_id"),
                    disabled=final_acceptance_recorded,
                )
            scope_note = st.text_area(
                "File scope explanation (required)", key=scope_selection.key("scope_note"),
                disabled=final_acceptance_recorded or selected_scope_path is None,
            )
            if has_pending_scope_draft:
                st.button(
                    "Discard file-scope draft",
                    key=scope_selection.key("discard_scope_decision_draft"),
                    on_click=discard_scope_decision_draft, args=(scope_selection,),
                )
            can_save_scope_decision = (
                not final_acceptance_recorded
                and selected_scope_path in uncited_paths
                and scope_disposition is not None
                and (
                    scope_disposition != "within_confirmed_criteria"
                    or scope_criterion_id is not None
                )
                and bool(scope_note.strip())
                and decision_reviewer_ready
                and not source_observation_conflict
                and not _junit_audit_draft_pending()
            )
            if st.button(
                "Save file scope decision",
                key=scope_selection.key("save_scope_decision"),
                disabled=not can_save_scope_decision,
            ) and can_save_scope_decision:
                try:
                    assert review_state is not None
                    review_state = append_file_scope_decision(
                        review_state,
                        FileScopeDecision(
                            event_id=scope_selection.event_id,
                            review_id=review_state.review.review_id,
                            path=selected_scope_path,
                            head_sha=review_state.review.head_sha,
                            criteria_revision_number=review_state.criteria_revision.number,
                            normalized_criteria_sha256=(
                                review_state.review.criteria_source_provenance.normalized_criteria_sha256
                                if review_state.review.criteria_source_provenance else ""
                            ),
                            disposition=scope_disposition,
                            criterion_id=scope_criterion_id,
                            note=scope_note,
                            reviewer=decision_reviewer.strip(),
                        ),
                    )
                except ValueError:
                    st.error(
                        "File scope decision could not be saved. "
                        "Review the active head and try again."
                    )
                else:
                    st.session_state["review_state"] = review_state
                    st.session_state["bundle"] = review_state.bundle
                    discard_scope_decision_draft(scope_selection)
                    st.session_state["scope_save_notice"] = (
                        "File scope decision appended to review history."
                    )
                    st.rerun()
        if not uncited_paths:
            st.caption("Every inspected changed file has a candidate citation.")
        if bundle.file_scope_decisions:
            with st.expander("File scope decision history"):
                for item in bundle.file_scope_decisions:
                    st.text(
                        f"{item.path}: {item.disposition}\n"
                        f"Reviewer: {item.reviewer}\n"
                        f"Recorded: {item.timestamp.isoformat()}\n"
                        f"Head: {item.head_sha}\n"
                        f"Criteria revision: {item.criteria_revision_number}\n"
                        f"Explanation: {item.note}"
                    )
        scope_notice = st.session_state.pop("scope_save_notice", None)
        if scope_notice:
            st.success(scope_notice)

    final_acceptance_save_notice = st.session_state.pop("final_acceptance_save_notice", None)
    acceptance_blockers = final_acceptance_blockers(review_state)
    final_acceptance_eligible = not acceptance_blockers
    below_required_verification = below_required_manual_verification_ids(bundle)
    runtime_reconfirmation_required = bool(
        review_state is not None
        and review_state.bundle is not None
        and "runtime_verification_reconfirmation_required"
        in review_state.bundle.gate.reason_codes
    )

    st.markdown("### Final review acceptance")
    if order_warning := acceptance_order_warning(review_state):
        st.warning(order_warning)
    acceptance_ci_notice = st.empty()
    decision_input_check = st.empty()
    st.caption(
        "This records a review-level acceptance event. It does not resolve individual criteria "
        "or override the deterministic gate. Review every criterion and its evidence before "
        "recording final acceptance."
    )
    if not final_acceptance_recorded and not source_observation_conflict:
        for blocker in acceptance_blockers:
            if blocker is not FinalAcceptanceBlocker.BELOW_REQUIRED_MANUAL_VERIFICATION:
                st.caption(FINAL_ACCEPTANCE_BLOCKER_GUIDANCE[blocker])
    if below_required_verification:
        criteria_to_verify = ", ".join(below_required_verification)
        if final_acceptance_recorded:
            st.warning(
                "Revoke final acceptance before replacing manual verification for "
                f"{criteria_to_verify}."
            )
        st.caption(
            f"Before new final acceptance, record E4 verification for {criteria_to_verify} "
            "or record an explicit reviewer decision with the applicable rationale."
        )
    elif final_acceptance_recorded and runtime_reconfirmation_required:
        st.warning(
            "Revoke final acceptance before recording new E3/E4 verification at the active "
            "head."
        )
    if source_observation_conflict:
        review_action = (
            demo_action_label
            if bundle.review.input_origin is ReviewInputOrigin.CONSTRUCTED_DEMO
            else fetch_action_label
        )
        recovery_guidance = (
            "Use **Load matching reviewed source** to check for an exact match. "
            f"If the source has changed, use **{review_action}**, confirm the criteria "
            "and run a new analysis."
        )
        st.caption(recovery_guidance)
        if has_pending_scope_draft or has_pending_review_drafts:
            st.caption("Clear pending review inputs before refreshing the review.")
    else:
        if has_pending_scope_draft:
            st.caption("Save or discard the pending file-scope decision before continuing.")
        if (
            has_pending_scope_draft
            or FinalAcceptanceBlocker.UNRESOLVED_FILE_SCOPE in acceptance_blockers
        ):
            st.markdown("[Review changed-file scope before acceptance](#changed-file-scope)")
        if has_pending_review_drafts:
            st.caption("Submit or clear other pending review inputs before continuing.")
    if not decision_reviewer_ready:
        st.caption("Enter a decision reviewer before continuing.")
    acceptance_save_conflict = st.session_state["review_save_conflict"]
    acceptance_note_conflict = has_pending_acceptance_note and (
        acceptance_save_conflict or st.session_state["deleted_review_save_fingerprint"] is not None
    )
    acceptance_input_blocked = (
        has_other_pending_review_input or has_pending_scope_draft
        or source_observation_conflict or acceptance_save_conflict or acceptance_note_conflict
    )
    if acceptance_note_expired:
        st.warning("The unsent acceptance note was cleared because the review or reviewer changed.")
    if acceptance_note_conflict:
        st.warning("The saved review changed or was removed. Clear the note before continuing.")
    elif acceptance_save_conflict:
        st.caption("Reopen the saved review before changing final acceptance.")
    acceptance_action: bool | None = None
    insert_reference = False
    reference_control = None
    refresh_control = None
    trace_control = None
    acceptance_note = ""
    record_blocked = acceptance_input_blocked or not decision_reviewer_ready
    before_note = None
    if has_pending_acceptance_note:
        apply_note_reference(acceptance_note_context)
        # Commit editor changes to this session independently of the decision form.
        # Otherwise changing a CI input can discard the form's buffered rationale.
        acceptance_note = st.text_area(
            "Final acceptance note (optional)", key="final_acceptance_note",
            help="Edits stay in this session for this review and reviewer. "
            "Only recording or revoking acceptance adds the note to review history.",
        ).strip()
        with st.form("final_acceptance_note_form", enter_to_submit=False, border=False):
            if final_acceptance_recorded:
                if st.form_submit_button(
                    "Revoke final acceptance", key="revoke_final_acceptance",
                    disabled=record_blocked,
                ):
                    acceptance_action = False
            elif st.form_submit_button(
                "Record final acceptance", key="record_final_acceptance",
                disabled=record_blocked or not final_acceptance_eligible,
            ):
                acceptance_action = True
            trace_control = st.empty()
            # Submit plain text to this session without creating an event or adding CI hashes.
            if st.form_submit_button(
                "Keep draft in this session", key="keep_acceptance_draft",
                disabled=record_blocked,
                help="Apply the selected test trace and check the current draft. "
                "Closing this session or switching reviewers clears the draft.",
            ):
                acceptance_action = None
                st.caption("Draft kept in this session. No decision was recorded.")
            refresh_control = st.empty()
            snapshot_for_note = st.session_state.get("ci_note_snapshot")
            if snapshot_for_note and snapshot_for_note.can_cite(bundle.review.head_sha):
                reference_control = st.empty()
                with reference_control.container():
                    insert_reference = st.form_submit_button(
                        "Insert CI fingerprints into note", key="insert_ci_note_reference",
                        disabled=record_blocked,
                        help="Adds editable commit and input hashes. Check the note before "
                        "recording or revoking acceptance. No files or results are included.",
                    )
        st.button(
            "Clear pending final acceptance note", key="clear_final_acceptance_note",
            on_click=_clear_final_acceptance_note,
        )
    else:
        can_open_note = not record_blocked and (
            final_acceptance_eligible or final_acceptance_recorded
        )
        if can_open_note:
            before_note = st.container()
        st.button(
            "Add final acceptance note", key="add_final_acceptance_note",
            disabled=not can_open_note,
            on_click=_open_final_acceptance_note, args=(review_state, decision_reviewer.strip()),
        )
        if st.button(
            "Record final acceptance", key="record_final_acceptance",
            disabled=record_blocked or final_acceptance_recorded or not final_acceptance_eligible,
        ):
            acceptance_action = True
        if final_acceptance_recorded and st.button(
            "Revoke final acceptance", key="revoke_final_acceptance", disabled=record_blocked,
        ):
            acceptance_action = False
    decision_feedback = st.empty()
    if final_acceptance_save_notice is not None:
        st.success(final_acceptance_save_notice)

    if review_state is not None:
        st.markdown("### Resolution history")
        if review_state.resolution_events:
            st.caption(RESOLUTION_HISTORY_BOUNDARY)
            visible_positions = _history_positions(
                review_state, inspection_fingerprint, decision_reviewer.strip(),
            )
            timeline_panel = st.empty()
            for position, event, fields in resolution_history_rows(review_state):
                if visible_positions is not None and position not in visible_positions:
                    continue
                with st.container(border=True, key=f"resolution_history_event_{position}"):
                    st.markdown(f"#### Event {position}")
                    for label, value in fields:
                        st.caption(label)
                        if label == "Event status":
                            st.text(f"{value} · revision {event.criteria_revision_number}")
                        elif (
                            label == "Runtime evidence link" and value == LEGACY_RUNTIME_LINK
                            and event.runtime_evidence_id is None
                        ):
                            st.warning(value)
                        elif label in {"Event ID", "Target", "Change request observation"} or (
                            label.startswith("Runtime evidence link")
                            and event.runtime_evidence_id is not None
                        ):
                            st.code(value, language=None, wrap_lines=True)
                        else:
                            st.text(value)
        else:
            st.caption(RESOLUTION_HISTORY_EMPTY)

    # Finish the bounded peer read before locking this review. Another session
    # may be inspecting the same records with the opposite review selected.
    inbox_inspection = st.session_state.get("handoff_inspection")
    if (
        inbox_inspection and inbox_inspection.peers and review_store_available
        and inbox_inspection.reviewer == decision_reviewer.strip()
        and inbox_inspection.fingerprint == st.session_state["saved_review_fingerprint"]
    ):
        st.session_state["handoff_inspection"] = inbox_inspection.revalidate_comparison(
            review_store,
        )

    with _locked_review_status_snapshot(
        review_state,
        store=review_store,
        store_available=review_store_available,
        has_pending_review_input=has_pending_current_review,
    ) as refresh_workbench:
        review_fingerprint = _review_state_fingerprint(review_state)
        revalidation_failed = st.session_state["review_save_conflict"]
        # The comparison renders before the final storage check. Remove stale controls
        # on the first conflict without discarding the reviewer's pending inputs.
        if refresh_workbench or (
            revalidation_failed and (comparison_visible or overview_previous_selection is not None)
        ):
            if overview_previous_selection is not None:
                st.session_state["decision_overview_restore_selection"] = (
                    overview_previous_selection
                )
            st.rerun()
        review_truth_conflict = source_observation_conflict or revalidation_failed
        export_has_provenance = bundle.review.criteria_source_provenance is not None
        acceptance_export_expired = st.session_state.setdefault(
            "final_acceptance_export_expired", Event(),
        )
        review_export_expired = st.session_state.setdefault(
            "current_review_export_expired", Event(),
        )
        expected_export_fingerprint = (
            st.session_state["saved_review_fingerprint"]
            if review_state is not None and _review_matches_local_save(review_state)
            else None
        )
        prepare_review_download = partial(
            deferred_review_export,
            review_state if review_state is not None else bundle,
            store=review_store,
            expected_fingerprint=expected_export_fingerprint,
            authority_check=source_authority_check(review_state),
            expired_by_acceptance_note=acceptance_export_expired.is_set,
            expired_by_review_draft=draft_export_expired.is_set,
        )
        if (
            review_state and review_state.resolution_events and expected_export_fingerprint
            and export_has_provenance and not has_pending_current_review
            and not review_truth_conflict
        ):
            with timeline_panel.container():
                render_requirement_timeline(
                    review_state, visible_positions, decision_reviewer.strip(),
                    expected_export_fingerprint, prepare_review_download, review_export_expired,
                )
        if comparison_visible and not has_pending_current_review:
            if saved_comparison_selection is not None:
                prepare_comparison = partial(
                    deferred_saved_comparison_export, saved_comparison_selection,
                    store=review_store, lease=st.session_state["saved_comparison_export_lease"],
                )
            else:
                assert comparison_base is not None
                reanalysis_expired = Event()
                st.session_state["reanalysis_download_expired"] = reanalysis_expired
                prepare_comparison = partial(
                    deferred_reanalysis_export,
                    partial(
                        prepare_review_download,
                        expired_by_review_change=review_export_expired.is_set,
                    ),
                    comparison_base, lease=reanalysis_expired,
                )
            formats = (
                ("Markdown", "md", "text/markdown", export_comparison_markdown),
                ("JSON", "json", "application/json", export_comparison_json),
            )
            for column, (label, suffix, mime, renderer) in zip(
                comparison_download_panel.columns(2), formats, strict=True,
            ):
                with column:
                    st.download_button(
                        f"Download comparison {label}", prepare_comparison(renderer),
                        file_name=f"scopeproof-pr-{bundle.review.pr_number}-comparison.{suffix}",
                        mime=mime, key=f"download_comparison_{label.lower()}", on_click="ignore",
                    )
        assert decision_overview is not None
        with decision_overview.container(border=True):
            _render_decision_overview(
                bundle,
                fingerprint=review_fingerprint,
                blocker_ids=overview_blocker_ids,
                revalidation_failed=revalidation_failed,
                source_conflict=source_observation_conflict,
                source_conflict_detail=(
                    source_authority_guard().conflict_detail(review_state)
                    if source_observation_conflict else None
                ),
                store_available=review_store_available,
                has_pending_inputs=actual_pending_review_input or has_pending_scope_draft,
            )
        inbox_return = st.session_state.get("handoff_return")
        if inbox_return and (
            review_truth_conflict or inbox_return.fingerprint != expected_export_fingerprint
            or inbox_return.reviewer != decision_reviewer.strip()
        ):
            st.session_state.pop("handoff_return", None)
            inbox_return = None
        inspection = st.session_state.get("handoff_inspection")
        if inspection and (
            review_truth_conflict or inspection.fingerprint != expected_export_fingerprint
            or inspection.reviewer != decision_reviewer.strip() or inbox_return
        ):
            detach_ci_inspection()
            inspection = None
        response_notice = st.session_state.get("response_notice")
        if response_notice and (
            review_truth_conflict or response_notice.fingerprint != expected_export_fingerprint
            or response_notice.reviewer != decision_reviewer.strip() or inbox_return
            or response_notice.pin != st.session_state.get("response_comparison_pin")
        ):
            st.session_state.pop("response_notice", None)
            response_notice = None
        if response_notice and response_notice.criterion_id == selected_id:
            with decision_brief_slot:
                st.warning(response_notice.message)
        shared_ci_notice = inspection.reminder() if inspection else ""
        if inspection and not final_acceptance_recorded and (
            reminder := inspection.reminder(selected_id)
        ):
            with decision_brief_slot:
                st.warning(reminder)
        st.markdown("### Verification")
        ci_view = render_criterion_ci_status(
            bundle, before_note=before_note, inbox_return=inbox_return, inspection=inspection,
            available=not review_truth_conflict,
            draft_context=acceptance_note_context if not record_blocked else None,
            prepare_download=(
                prepare_review_download
                if export_has_provenance and not has_pending_current_review
                else None
            ),
            review_saved=expected_export_fingerprint is not None,
        )
        definitions = tuple(item for item in (
            retained_definitions,
            saved_definitions,
        ) if item is not None)
        queue_key = queue_context(
            review_fingerprint, decision_reviewer, comparison, ci_view, definitions,
        )
        if (
            overview_previous_selection is not None and inspection_request is not None
            and inspection_request[2] is not None
            and (review_truth_conflict or inspection_request[2] != queue_key)
        ):
            # The CI panel resolves after the criterion picker. Roll back a click
            # if its displayed evidence disappeared or changed during this rerun.
            st.session_state["decision_overview_restore_selection"] = overview_previous_selection
            st.rerun()
        queue_rows = ()
        requested_trace = None
        prepare_worksheet = None
        if not review_truth_conflict:
            if ci_view and not has_pending_acceptance_note:
                requested_trace = render_attempt_search(
                    bundle, ci_view, queue_key,
                    allow_trace=before_note is not None and not has_pending_current_review,
                )
            with queue_panel:
                if (
                    can_suggest_verification and not final_acceptance_recorded
                    and expected_export_fingerprint is not None and export_has_provenance
                    and decision_reviewer_ready
                ):
                    prepare_worksheet = partial(
                        prepare_review_download,
                        expired_by_review_change=review_export_expired.is_set,
                        baseline=saved_comparison_selection or (
                            st.session_state.get("saved_requirements_selection")
                            if saved_definitions is not None else None
                        ),
                    )
                    returned = render_verification_session(
                        bundle, selected_id=selected_id, reviewer=decision_reviewer,
                        context=queue_key, pending=inspection_paused, view=ci_view,
                        start_from=handoff_comparison,
                        inbox_sheet=inbox_return.payload if inbox_return else None,
                        reference_notes=inbox_return.reference_notes if inbox_return else (),
                        finish_inbox=bool(
                            inbox_return and finish_request == (inbox_return, selected_id)
                        ),
                        comparisons=(
                            *((comparison,) if comparison else ()),
                            *definitions,
                        ),
                        inspect=partial(
                            _request_inspection, inspection_fingerprint, context=queue_key,
                        ),
                        prepare=prepare_worksheet,
                    )
                    if returned and not _criterion_detail_draft_pending():
                        _clear_runtime_evidence_draft()
                        new_form = st.session_state["runtime_verification_form_id"]
                        for field, text in returned.model_dump().items():
                            widget = _runtime_widget_key(f"runtime_{field}", new_form)
                            st.session_state[widget] = text
                        st.session_state[_runtime_widget_key("runtime_reviewer", new_form)] = (
                            decision_reviewer.strip()
                        )
                        st.rerun()
                queue_rows = render_review_queue(
                    bundle, comparison=comparison, definitions=definitions,
                    ci_view=ci_view, coverage=coverage_by_id,
                    actions=next_action_by_id, pending=inspection_paused, context=queue_key,
                    inbox_criterion=selected_id if inspection else None,
                    inspect=partial(_request_inspection, inspection_fingerprint, context=queue_key),
                )
        if (
            can_suggest_verification and not review_truth_conflict and decision_reviewer_ready
            and expected_export_fingerprint is not None and export_has_provenance
        ):
            with decision_brief_slot:
                render_decision_brief(
                    bundle, selected_id, queue_key, ci_view, reviewer=decision_reviewer,
                    prepare=None if inspection_paused else prepare_worksheet,
                )
        if (
            can_suggest_verification and not review_truth_conflict
            and st.session_state["deleted_review_save_fingerprint"] is None
            and (plan := verification_plan(bundle, selected_id))
        ):
            with decision_markers:
                render_decision_markers(plan)
            with check_plan_panel.expander(
                f"Plan this check · {selected_id}",
                key=f"plan_{queue_key}_{selected_id}",
            ):
                st.caption(
                    "Local guidance based on the confirmed wording and requirement type. "
                    "Copy it for your own check. No observation or decision is recorded."
                )
                st.code(plan.text(), language=None, wrap_lines=True)
                render_plan_changes(queue_rows, plan, queue_key)
                if plan.saved_junit:
                    st.markdown("[Inspect saved JUnit results](#final-review-acceptance)")
                render_plan_sources(bundle, plan, queue_key)
                render_check_ideas(plan, queue_key, ci_view)
                if ci_view:
                    render_plan_attempts(ci_view, plan, bundle, queue_key)
        queue_count = len(queue_rows)
        if (
            review_state is not None and ci_view and not ci_view.pending_rerun
            and not has_pending_current_review and not review_truth_conflict
        ):
            with decision_input_check.container():
                render_decision_checks(review_state, ci_view, queue_key)
        ci_advisory = ci_view.review_advisory if ci_view else ""
        decision_context = (review_fingerprint, decision_reviewer.strip())
        note_evidence = evidence_for_note(
            ci_view, context=decision_context,
            editing=has_pending_acceptance_note, requested_trace=requested_trace,
            available=not review_truth_conflict and not acceptance_note_conflict and (
                has_pending_acceptance_note
                or (not has_pending_current_review and not record_blocked)
            ),
        )
        # An upload callback can discard the snapshot before the form submission runs.
        prior_display = st.session_state.get("ci_note_display")
        expired_draft = has_pending_acceptance_note and not note_evidence and bool(prior_display)
        expired_during_submit = expired_draft and prior_display == "visible"
        if reference_control is not None and not note_evidence:
            reference_control.empty()
        if (
            refresh_control is not None and not note_evidence and ci_view and not record_blocked
            and not review_truth_conflict
        ):
            with refresh_control.container():
                offer_note_refresh(
                    ci_view, acceptance_note_context, bundle.review.head_sha,
                    initial=not expired_draft,
                )
        elif refresh_control is not None and note_evidence and not record_blocked:
            with refresh_control.container():
                offer_note_replacement(note_evidence, bundle)
        traced_test = None
        if trace_control is not None and note_evidence and not record_blocked:
            with trace_control.container():
                traced_test = choose_note_test(note_evidence)
        if insert_reference:
            if note_evidence and not record_blocked:
                insert_note_reference(note_evidence, bundle)
            else:
                st.warning("CI inputs changed or became unavailable. No fingerprints were added.")
        paused_notice = note_evidence.advisory if note_evidence else ""
        prior_warning = st.session_state.pop("ci_note_reference_warning", None)
        new_reference_warning = False
        junit_follow_up = None
        with acceptance_ci_notice.container():
            if response_notice:
                st.warning(response_notice.message)
            if shared_ci_notice:
                st.warning(shared_ci_notice)
            if not review_truth_conflict and not acceptance_note_conflict:
                for caution in current_recheck_warnings(review_state):
                    st.warning(caution)
                if marked := current_decision_cautions(bundle):
                    count = "1 requirement" if len(marked) == 1 else f"{len(marked)} requirements"
                    with st.expander(f"Test markers on current sources · {count}"):
                        st.caption(
                            "Check these current lines alongside the recorded decisions. "
                            "Markers alone cannot establish execution or change acceptance."
                        )
                        for cid, checks in marked.items():
                            for check in checks:
                                st.text(f"{cid} · {check}")
                junit_follow_up = render_saved_junit_results(bundle, context=decision_context)
                if has_pending_acceptance_note:
                    warning = render_draft_references(
                        bundle, acceptance_note_context, note_evidence, state=review_state,
                        saved_checks=tuple(
                            row.criterion_id for row in queue_rows
                            if row.imports or row.repeated_passes
                        ),
                    )
                    if warning is not None:
                        st.session_state["ci_note_reference_warning"] = warning
                        new_reference_warning = warning != prior_warning
            if note_evidence:
                st.session_state["ci_note_display"] = "visible"
                render_note_evidence(note_evidence, bundle, traced_test=traced_test)
            else:
                if expired_draft:
                    st.session_state["ci_note_display"] = "expired"
                    st.warning(
                        "The CI snapshot for this draft expired. Your text is unchanged. "
                        "Treat existing fingerprints as historical."
                    )
                if ci_advisory:
                    st.warning(
                        f"{ci_advisory} {CI_REVIEW_LINK} and check the cited runs. "
                        "Supplied results leave the gate and recorded decisions unchanged."
                    )
        with review_header:
            render_dashboard(
                bundle, ci_view=ci_view, comparison=comparison,
                pending=has_pending_current_review, conflict=review_truth_conflict,
                unresolved=unresolved_ids, blockers=overview_blocker_ids, queue_count=queue_count,
                junit_follow_up=junit_follow_up,
            )
        st.header("6 · Summary & Export")
        review_status = (
            "Refresh required"
            if review_truth_conflict
            else review_status_label(bundle.gate.verdict)
        )
        status_label = (
            "Recorded review status"
            if below_required_verification and not review_truth_conflict
            else "Review status"
        )
        st.markdown(f"**{status_label}: {review_status}**")
        if source_observation_conflict:
            st.warning(
                "Fresh source facts conflict with this saved analysis. "
                "The saved gate is historical. " + recovery_guidance
            )
        elif review_truth_conflict:
            st.warning(
                "The persisted review could not be revalidated. Reopen it before relying on the "
                "status or exporting this review."
            )
        if bundle.gate.reason_codes:
            labels = [_status_label(code) for code in bundle.gate.reason_codes]
            st.write("Gate reasons: " + " · ".join(labels))
        guidance = gate_guidance(
            bundle.gate,
            include_final_acceptance=not (
                review_truth_conflict or queue_count or ci_advisory or shared_ci_notice
                or paused_notice or expired_draft or junit_follow_up
            ),
        )
        if guidance:
            st.markdown("### What to do next")
            for message in guidance:
                st.text(message)
        if unresolved_ids and queue_count:
            st.markdown(
                "[Review next unresolved criterion]"
                f"(#review-{unresolved_ids[0].lower()})"
            )
        elif expired_draft:
            st.markdown("[Check expired CI references in your note](#final-review-acceptance).")
        elif paused_notice:
            st.markdown(
                "[Review the earlier CI warning beside your note](#final-review-acceptance)."
            )
        elif shared_ci_notice:
            st.markdown("[Check the inbox comparison before deciding](#final-review-acceptance).")
        elif ci_advisory:
            st.markdown(f"{CI_REVIEW_LINK} · {ci_advisory}")
        elif junit_follow_up or queue_count:
            if junit_follow_up:
                st.markdown(f"{junit_follow_up.link} · {junit_follow_up.summary}")
            if queue_count:
                st.markdown(RECHECK_LINK)
        elif final_acceptance_eligible and not record_blocked and not review_truth_conflict:
            st.markdown(
                "[Record final acceptance after reviewing every criterion]"
                "(#final-review-acceptance)"
            )
        elif (
            final_acceptance_recorded and not has_pending_current_review
            and not review_truth_conflict
        ):
            st.caption("Save the validated review locally or download an export below.")
        st.caption(
            f"Head SHA {bundle.review.head_sha} · Ruleset {bundle.review.ruleset_version} · "
            "export preserves review inputs; validation uses the installed policy"
        )
    # A queued click can arrive with a different reviewer or newly enabled controls.
    # Bind only the action, leaving the optional note editable until submission.
    enabled_decision = None
    if (
        not record_blocked and not review_truth_conflict
        and (final_acceptance_recorded or final_acceptance_eligible)
    ):
        enabled_decision = (
            review_fingerprint, decision_reviewer.strip(), has_pending_acceptance_note,
            decision_input_fingerprint(ci_view), not final_acceptance_recorded,
        )
        st.session_state["enabled_final_decision"] = enabled_decision
    # Validate the displayed CI snapshot first. Save only after releasing the review read lock.
    if acceptance_action is not None and not insert_reference:
        verb = "recorded" if acceptance_action else "revoked"
        if acceptance_save_conflict or revalidation_failed or (
            has_pending_acceptance_note
            and st.session_state["deleted_review_save_fingerprint"] is not None
        ):
            decision_feedback.error("Reopen the saved review before changing final acceptance.")
        elif record_blocked or acceptance_note_expired:
            decision_feedback.error(
                f"Final acceptance cannot be {verb} while review inputs are pending. "
                "Submit or clear them before trying again."
            )
        elif expired_during_submit:
            decision_feedback.warning(
                "CI evidence changed or expired during submission. No decision was saved. "
                "Check the note and its historical references, then submit again."
            )
        elif new_reference_warning:
            decision_feedback.warning(
                "The draft CI references need review. No decision was saved. "
                "Check the warning and submit again to keep these historical references."
            )
        elif (
            enabled_decision is None or previous_decision != enabled_decision
            or acceptance_action != enabled_decision[-1]
        ):
            decision_feedback.warning(
                "The review, reviewer, CI inputs or available action changed. No decision "
                "was saved. Check the current evidence and reviewer before submitting again."
            )
        elif review_state is None:
            decision_feedback.error("Run analysis before changing final acceptance.")
        else:
            try:
                updated_acceptance = append_resolution(
                    review_state,
                    ResolutionEvent(
                        final_acceptance=acceptance_action,
                        comment=acceptance_note or f"Reviewer {verb} final acceptance",
                        reviewer=decision_reviewer.strip(),
                    ),
                )
            except ValueError:
                decision_feedback.error(
                    f"Final acceptance could not be {verb}. The review remains unchanged. "
                    "Verify the active review state and try again."
                )
            else:
                acceptance_requires_save = (
                    bool(acceptance_note)
                    or st.session_state["saved_review_fingerprint"] is not None
                )
                if acceptance_requires_save and (
                    not review_store_available
                    or not _persist_review_state(updated_acceptance, review_store)
                ):
                    if acceptance_note:
                        decision_feedback.error(
                            "The acceptance event could not be saved. Your note is still pending."
                        )
                    else:
                        decision_feedback.error(
                            "The acceptance event could not be saved. Check local storage."
                        )
                else:
                    _retire_current_review_downloads()
                    st.session_state["review_state"] = updated_acceptance
                    st.session_state["bundle"] = updated_acceptance.bundle
                    event_label = "Final acceptance" if acceptance_action else (
                        "Final acceptance revocation"
                    )
                    st.session_state["final_acceptance_save_notice"] = (
                        f"{event_label} appended to the local review history."
                    )
                    st.session_state["final_acceptance_note_reset_pending"] = True
                    st.rerun()
    if has_pending_current_review:
        st.warning(
            "Resolve, submit, discard, or clear pending inputs before exporting the "
            "authoritative review."
        )
    export_formats = (
        ("Markdown", "md", "text/markdown", export_markdown),
        ("JSON", "json", "application/json", export_json),
        ("CSV", "csv", "text/csv", export_csv),
        ("HTML", "html", "application/octet-stream", export_html),
    )
    st.caption("Open the HTML report in a browser to read it offline.")
    for column, (label, extension, mime, renderer) in zip(
        st.columns(len(export_formats)), export_formats, strict=True,
    ):
        data = (
            prepare_review_download(renderer, expired_by_review_change=review_export_expired.is_set)
            if export_has_provenance else ""
        )
        column.download_button(
            f"Download {label}",
            data,
            file_name=f"scopeproof-pr-{bundle.review.pr_number}.{extension}",
            mime=mime,
            disabled=(
                has_pending_current_review or review_truth_conflict or not export_has_provenance
            ),
            key=f"download_{label.lower()}",
            on_click="ignore",
        )
    if review_save_notice is not None:
        st.success(review_save_notice)
    if review_state is not None:
        _render_local_review_storage(
            review_state,
            store=review_store,
            store_available=review_store_available,
            has_pending_review_input=has_pending_current_review,
            pending_messages=pending_storage_messages,
        )
    if alpha_feedback_mode and st.session_state["alpha_case_id"] is not None:
        with st.expander("Alpha feedback outcome (optional)"):
            st.caption(
                "Record one voluntary outcome for this local case. This is participant "
                "feedback, not proof of correctness, market demand, or repeat use."
            )
            st.code(st.session_state["alpha_case_id"], language=None)
            alpha_store = JsonAlphaCaseStore(default_alpha_case_directory())
            try:
                alpha_record = alpha_store.load(st.session_state["alpha_case_id"])
            except (OSError, ValueError):
                st.warning(
                    "The local alpha case is unavailable. The review and exports remain "
                    "unchanged."
                )
            else:
                if alpha_record.outcome is not None:
                    st.success(
                        "Alpha feedback completed locally: "
                        f"{_status_label(alpha_record.outcome.value)}."
                    )
                else:
                    alpha_outcome = st.selectbox(
                        "Participant outcome",
                        options=list(AlphaOutcome),
                        index=None,
                        placeholder="Select one outcome",
                        format_func=lambda item: _status_label(item.value),
                        key="alpha_outcome",
                    )
                    friction_stage = None
                    if alpha_outcome is AlphaOutcome.CREATED_FRICTION:
                        friction_stage = st.selectbox(
                            "Friction stage",
                            options=list(AlphaFrictionStage),
                            format_func=lambda item: _status_label(item.value),
                            key="alpha_friction_stage",
                        )
                    outcome_notes = st.text_area(
                        "Outcome notes (optional)", key="alpha_outcome_notes"
                    )
                    report_consent = st.checkbox(
                        "Allow this case in an anonymized aggregate report",
                        value=False,
                        key="alpha_report_consent",
                    )
                    quote_consent = st.checkbox(
                        "Allow a direct quotation from the optional notes",
                        value=False,
                        key="alpha_quote_consent",
                    )
                    alpha_outcome_ready = bool(
                        alpha_outcome is not None
                        and review_state is not None
                        and review_matches_local_save
                    )
                    if not review_matches_local_save:
                        st.caption(
                            "Save the current review locally before recording participant "
                            "feedback."
                        )
                    if st.button(
                        "Record alpha outcome",
                        key="record_alpha_outcome",
                        disabled=not alpha_outcome_ready,
                    ):
                        assert review_state is not None
                        assert alpha_outcome is not None
                        try:
                            completed_alpha_record = record_alpha_outcome(
                                alpha_record,
                                review_state=review_state,
                                outcome=alpha_outcome,
                                friction_stage=friction_stage,
                                outcome_notes=outcome_notes.strip() or None,
                                report_consent=report_consent,
                                quote_consent=quote_consent,
                            )
                            alpha_store.update(completed_alpha_record)
                        except (OSError, ValueError):
                            st.error(
                                "Alpha feedback could not be recorded. The review and "
                                "existing alpha case remain unchanged."
                            )
                        else:
                            st.session_state["alpha_outcome_notice"] = (
                                "Alpha feedback outcome recorded locally."
                            )
                            st.rerun()
            alpha_outcome_notice = st.session_state.pop("alpha_outcome_notice", None)
            if alpha_outcome_notice is not None:
                st.success(alpha_outcome_notice)

st.divider()
if bundle is None or bundle.review.input_origin is ReviewInputOrigin.CONSTRUCTED_DEMO:
    st.caption(
        "The bundled CSV export case is a deliberately constructed demo, "
        "not a real production incident."
    )

has_source = st.session_state["snapshot"] is not None
has_criteria = bool(st.session_state["criteria"])
criteria_are_confirmed = (
    st.session_state["criteria_confirmed"]
    and not stale_requirements
    and not criteria_edits_pending
    and not has_pending_criteria_source
    and not has_missing_active_provenance
)
has_analysis = bundle is not None
sidebar_ruleset_version = (
    bundle.review.ruleset_version if bundle is not None else RULESET_VERSION
)

with st.sidebar:
    st.markdown("**Review status**")
    if has_source:
        _render_sidebar_step("Complete — Source loaded", "#1-start-review")
    elif has_analysis:
        _render_sidebar_step(
            "Next — Reload source to rerun analysis", "#1-start-review"
        )
    else:
        _render_sidebar_step("Next — Load a public PR or demo", "#1-start-review")
    if has_pending_requirements_draft:
        _render_sidebar_step("Next — Prepare the changed requirements", "#requirements-input")
    elif has_criteria:
        _render_sidebar_step("Complete — Criteria prepared", "#2-confirm-criteria")
    else:
        _render_sidebar_step("Locked — Prepare at least one criterion")
    if has_pending_requirements_draft:
        _render_sidebar_step("Locked — Confirm criteria")
    elif criteria_edits_pending:
        _render_sidebar_step("Next — Confirm updated criteria", "#2-confirm-criteria")
    elif criteria_are_confirmed:
        _render_sidebar_step("Complete — Criteria confirmed", "#2-confirm-criteria")
    elif has_criteria:
        _render_sidebar_step("Next — Confirm criteria", "#2-confirm-criteria")
    else:
        _render_sidebar_step("Locked — Confirm criteria")
    if has_analysis:
        _render_sidebar_step("Complete — Analysis generated", "#3-decision-progress")
    elif not analysis_disabled:
        _render_sidebar_step(
            "Next — Run deterministic analysis", "#run-deterministic-analysis"
        )
    else:
        _render_sidebar_step("Locked — Run deterministic analysis")
    if has_analysis and has_pending_current_review:
        _render_sidebar_step("Pending — Resolve inputs before export")
    elif has_analysis:
        _render_sidebar_step("Available — Review evidence and export")
    else:
        _render_sidebar_step("Locked — Review and export")
    st.divider()
    st.caption(
        f"Ruleset {sidebar_ruleset_version} · local-first · public repositories only"
    )
