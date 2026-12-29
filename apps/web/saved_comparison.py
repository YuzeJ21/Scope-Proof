"""Explicit, session-only selection of validated saved comparison baselines."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

import streamlit as st

from apps.web.criteria_comparison import DefinitionBaseline
from apps.web.deferred_exports import SavedComparisonExportLease, deferred_saved_requirements_export
from apps.web.requirement_links import render_test_links
from apps.web.scope_file_preview import (
    ScopeFileSelection,
    discard_scope_decision_draft,
    scope_draft_pending,
    scope_file_selection,
)
from scopeproof_core.reporting.criteria_comparison import export_saved_requirements_markdown
from scopeproof_core.reviews.comparison import (
    ComparisonIncompatible,
    ComparisonRejectionReason,
    ReviewComparison,
)
from scopeproof_core.reviews.criteria_comparison import (
    CRITERIA_COMPARISON_BOUNDARY,
    RecordedCriteriaDiff,
)
from scopeproof_core.reviews.saved_comparison import (
    SavedComparisonIncompatible,
    SavedComparisonSelection,
    locked_saved_comparison,
    locked_saved_definitions,
    prepare_saved_comparison,
    prepare_saved_requirements_comparison,
)
from scopeproof_core.schemas.models import ReviewBundle, ReviewInputOrigin, ReviewState
from scopeproof_core.storage.discovery import (
    SavedReviewDiscoveryEntry,
    format_saved_review_label,
    load_discovered_review,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.reassessment import definition_decisions

if TYPE_CHECKING:
    from apps.web.review_handoff import RecheckLaunch

_COMPARISON_REFUSAL_GUIDANCE = {
    ComparisonRejectionReason.DIFFERENT_REPOSITORY: (
        "The recorded repository identifiers differ. Choose a baseline from the same repository."
    ),
    ComparisonRejectionReason.DIFFERENT_PULL_REQUEST: (
        "The recorded pull request numbers differ. Choose a baseline from the same pull request."
    ),
    ComparisonRejectionReason.MISSING_EXACT_HEAD: (
        "One analysis lacks the full reviewed head required for evidence comparison. "
        "Use analyses that record their full reviewed heads."
    ),
    ComparisonRejectionReason.DIFFERENT_CRITERIA: (
        "The recorded criterion definitions or their order differ. "
        "Evidence comparison requires identical ordered criteria."
    ),
    ComparisonRejectionReason.MISSING_CRITERIA_SOURCE: (
        "One analysis is missing confirmed criteria source provenance. "
        "Use analyses with recorded confirmed sources."
    ),
    ComparisonRejectionReason.DIFFERENT_CRITERIA_SOURCE: (
        "The recorded criteria source provenance differs. "
        "Evidence comparison requires matching source details."
    ),
}


@dataclass(frozen=True)
class RefreshSource:
    review_id: str
    fingerprint: str
    new_head: str
    new_base: str

    def changed_definitions(
        self, previous: ReviewBundle, current: ReviewState, error: ValueError,
    ) -> SavedComparisonSelection | None:
        if (
            not isinstance(error, ComparisonIncompatible)
            or error.reason not in {
                ComparisonRejectionReason.DIFFERENT_CRITERIA,
                ComparisonRejectionReason.DIFFERENT_CRITERIA_SOURCE,
            }
            or previous.review.review_id != self.review_id
            or current.review.review_id == self.review_id
            or current.review.head_sha != self.new_head or current.review.base_sha != self.new_base
            or any(
                review.input_origin != ReviewInputOrigin.LIVE_PUBLIC_GITHUB
                or not review.criteria_confirmed or not review.criteria_source_provenance
                for review in (previous.review, current.review)
            )
        ):
            return None
        return SavedComparisonSelection(
            baseline_review_id=self.review_id, baseline_fingerprint=self.fingerprint,
            current_review_id=current.review.review_id,
            current_fingerprint=JsonReviewStore.state_fingerprint(current),
        )


def offer_refreshed_requirements(
    store: JsonReviewStore, current: ReviewState, *, available: bool,
) -> None:
    """A PR refresh can change both definitions and head. Compare only saved definitions."""
    pair = st.session_state.get("refreshed_requirements_pair")
    if pair is None or st.session_state.get("saved_comparison_baseline") is not None:
        return
    if (
        current.review.review_id != pair.current_review_id
        or store.state_fingerprint(current) != pair.current_fingerprint
    ):
        st.session_state.pop("refreshed_requirements_pair", None)
        return
    if not available or scope_draft_pending():
        return
    st.caption(
        "Requirements or their source changed since you reopened this PR. Compare saved "
        "definitions and plan fresh checks. Earlier decisions stay with the earlier review. "
        "No evidence or observations carry over."
    )
    if not st.button(
        "Reassess changed requirements",
        key=f"refresh_checks_{pair.baseline_fingerprint}_{pair.current_fingerprint}",
    ):
        return
    try:
        selection = prepare_saved_requirements_comparison(
            store, current, pair.baseline_review_id,
            expected_baseline_fingerprint=pair.baseline_fingerprint,
        )
    except (OSError, ValueError):
        st.session_state.pop("refreshed_requirements_pair", None)
        st.warning("The saved records changed or became unavailable. Reopen them before comparing.")
        return
    from apps.web.review_handoff import RecheckLaunch

    st.session_state["handoff_launch"] = RecheckLaunch(selection, requirements_only=True)
    st.rerun()


def clear_saved_comparison_selection(*, clear_choice: bool = True) -> None:
    """Invalidate callbacks without accessing Streamlit state from download workers."""
    for lease_key in ("saved_comparison_export_lease", "saved_requirements_export_lease"):
        lease = st.session_state.get(lease_key)
        if lease is not None:
            lease.invalidate()
    st.session_state["saved_comparison_selection"] = None
    st.session_state["saved_requirements_selection"] = None
    if clear_choice:
        st.session_state["saved_comparison_baseline"] = None
        st.session_state["saved_comparison_analysis"] = None
        st.session_state["saved_comparison_analysis_context"] = None


def _baseline_changed() -> None:
    st.session_state.pop("refreshed_requirements_pair", None)
    _analysis_changed()
    st.session_state["saved_comparison_analysis"] = None
    st.session_state["saved_comparison_analysis_context"] = None


def _analysis_changed() -> None:
    clear_saved_comparison_selection(clear_choice=False)
    st.session_state["comparison_base_bundle"] = None


def _render_foreign_analysis_selector(
    store: JsonReviewStore, baseline_id: str, *, eligible: bool,
    expected_preview_fingerprint: str | None = None,
) -> tuple[int | None, str | None, bool]:
    """Load only the chosen record and bind displayed positions to its complete snapshot."""
    try:
        baseline = load_discovered_review(
            store, baseline_id, expected_fingerprint=expected_preview_fingerprint,
        )
        fingerprint = store.state_fingerprint(baseline)
    except (OSError, ValueError):
        _analysis_changed()
        st.session_state["saved_comparison_analysis"] = None
        st.session_state["saved_comparison_analysis_context"] = (baseline_id, "unavailable")
        st.warning(
            "Selected saved record is unavailable or changed since its preview. "
            "Refresh saved details and select its baseline again."
        )
        st.selectbox(
            "Baseline analysis", options=[], index=None, disabled=True,
            key="saved_comparison_analysis",
        )
        return None, None, False

    options: dict[str, tuple[int | None, str]] = {}
    if baseline.bundle is not None:
        options["active"] = (
            None, f"Active analysis · criteria revision {baseline.bundle.criteria_revision_number} "
            f"· head {baseline.bundle.review.head_sha}",
        )
    for index, historical in enumerate(baseline.analysis_history):
        options[f"history:{index}"] = (
            index, f"History {index + 1} · criteria revision {historical.criteria_revision_number} "
            f"· head {historical.review.head_sha}",
        )
    context = (baseline_id, fingerprint)
    previous_context = st.session_state.get("saved_comparison_analysis_context")
    if previous_context != context:
        _analysis_changed()
        st.session_state["saved_comparison_analysis"] = (
            "active" if previous_context is None and "active" in options else None
        )
        st.session_state["saved_comparison_analysis_context"] = context
        if previous_context is not None:
            st.warning("Saved baseline changed. Select its analysis again before comparing.")
    if not options:
        st.caption("No active or retained historical analysis is available in this saved record.")
    st.text(f"Baseline source record: {baseline_id}")
    choice = st.selectbox(
        "Baseline analysis", options=list(options), index=None,
        key="saved_comparison_analysis", format_func=lambda value: options[value][1],
        placeholder="Select an analysis from this saved record",
        disabled=not eligible or not options, on_change=_analysis_changed,
    )
    return (
        options[choice][0] if choice is not None else None,
        fingerprint,
        choice is not None,
    )


def _clear_scope_draft(expected: ScopeFileSelection) -> None:
    if scope_file_selection() == expected:
        clear_saved_comparison_selection()
        discard_scope_decision_draft(expected)


def _render_saved_requirements(
    diff: RecordedCriteriaDiff, selection: SavedComparisonSelection, *, decided: set[str],
) -> None:
    st.markdown("### Saved requirements comparison")
    st.warning(CRITERIA_COMPARISON_BOUNDARY)
    st.text(f"{diff.current.repository} · PR #{diff.current.pr_number}")
    location = (
        f"History {selection.history_index + 1}" if selection.history_index is not None
        else "Active analysis"
    )
    st.text(f"Baseline analysis: {location}")
    st.text(f"Recorded source text changed: {'Yes' if diff.source_text_changed else 'No'}")
    st.text(
        f"Recorded source provenance changed: {'Yes' if diff.source_provenance_changed else 'No'}"
    )
    st.text(f"Shared criterion order changed: {'Yes' if diff.criterion_order_changed else 'No'}")
    changes = diff.criterion_changes
    revisit = [
        change.criterion_id for change in changes
        if change.kind in {"only_current", "fields_changed"}
    ]
    if revisit:
        st.text(
            "Review the new or edited definitions against the current commit · "
            + ", ".join(revisit)
        )
        for cid in revisit:
            if cid in decided:
                st.markdown(f"[Open Criterion Review](#4-criterion-review) and select {cid}.")
            else:
                st.markdown(f"[Review current {cid}](#review-{cid.lower()})")
    elif diff.source_text_changed or diff.source_provenance_changed or diff.criterion_order_changed:
        st.caption(
            "Check the source and criterion order before comparing evidence. "
            "Matching IDs alone do not establish that the requirements are equivalent."
        )
    for change in changes:
        st.text(
            f"{change.criterion_id} · {change.kind.replace('_', ' ').capitalize()}\n"
            f"Baseline position: {change.previous_position or 'None'}\n"
            f"Current position: {change.current_position or 'None'}\n"
            f"Changed fields: {', '.join(change.changed_fields) or 'None'}"
        )
    for label, snapshot in (
        ("Baseline recorded requirements", diff.previous),
        ("Current recorded requirements", diff.current),
    ):
        st.markdown(f"#### {label}")
        st.text(f"Saved record: {snapshot.review_id}")
        st.text(f"Recorded head: {snapshot.head_sha}")
        st.text(f"Criteria revision: {snapshot.revision_number}")
        st.text(f"Confirmation: {'Confirmed (asserted)' if snapshot.confirmed else 'Unconfirmed'}")
        provenance = snapshot.source_provenance
        if provenance is None:
            st.text("Recorded source provenance unavailable")
        else:
            st.text(f"Source reference: {provenance.source_uri}")
            st.text(f"Source revision: {provenance.source_revision or 'Not recorded'}")
            st.text(
                f"Confirmed by: {provenance.confirmed_by} · {provenance.confirmed_at.isoformat()}"
            )
        st.caption("Recorded source text")
        st.text(snapshot.source_text)
        st.caption("Recorded criterion definitions")
        for criterion in snapshot.criteria:
            st.text(
                f"{criterion.criterion_id} · {criterion.priority.value} · "
                f"{criterion.required_evidence_level.value}\n{criterion.text}\n"
                f"Type: {criterion.criterion_type.value} · "
                f"Origin: {criterion.criterion_source.value}\n"
                f"Source span: {criterion.source_span or 'Not recorded'}"
            )


def render_saved_comparison_selector(
    current: ReviewState | None,
    *,
    store: JsonReviewStore,
    saved_review_ids: list[str],
    current_is_saved: bool,
    discovery_entries: dict[str, SavedReviewDiscoveryEntry] | None = None,
    launch: RecheckLaunch | None = None,
) -> tuple[ReviewComparison | None, SavedComparisonSelection | None, DefinitionBaseline | None]:
    """Read selected saved truth on each rerun; return no stale or unapplied comparison."""
    if "saved_comparison_export_lease" not in st.session_state:
        st.session_state["saved_comparison_export_lease"] = SavedComparisonExportLease()
    requirements_lease = st.session_state.setdefault(
        "saved_requirements_export_lease", SavedComparisonExportLease(),
    )
    has_scope_draft = scope_draft_pending()
    eligible = (
        current is not None and current.bundle is not None
        and current_is_saved and not has_scope_draft
    )
    context = (
        current.review.review_id if current is not None else None,
        store.state_fingerprint(current) if eligible else None,
    )
    if st.session_state.get("saved_comparison_context") != context:
        clear_saved_comparison_selection()
        st.session_state["saved_comparison_context"] = context
    if current is None:
        return None, None, None

    entries = discovery_entries or {}
    sources: dict[str, tuple[str, int | None, str]] = {
        f"saved:{review_id}": (review_id, None, (
            format_saved_review_label(entries[review_id])
            if review_id in entries else f"Saved review · {review_id}"
        ))
        for review_id in sorted(saved_review_ids) if review_id != current.review.review_id
    }
    # A deliberately reopened record can fall outside the current discovery page after
    # the new review is saved. Keep only this requested pair available across reruns.
    refreshed = st.session_state.get("refreshed_requirements_pair")
    requested_pair = launch.selection if launch else st.session_state.get(
        "saved_requirements_selection",
    )
    if refreshed is not None and requested_pair == refreshed and context == (
        refreshed.current_review_id, refreshed.current_fingerprint,
    ):
        prior = refreshed.baseline_review_id
        sources.setdefault(f"saved:{prior}", (prior, None, f"Before PR refresh · {prior}"))
    for index, historical in enumerate(current.analysis_history):
        sources[f"history:{index}"] = (
            current.review.review_id, index,
            f"History {index + 1} · criteria revision {historical.criteria_revision_number} "
            f"· head {historical.review.head_sha}",
        )
    if launch is not None:
        requested = launch.selection
        baseline_key = f"saved:{requested.baseline_review_id}"
        if eligible and baseline_key in sources and context == (
            requested.current_review_id, requested.current_fingerprint,
        ):
            st.session_state["saved_comparison_baseline"] = baseline_key
        else:
            launch = None
            st.warning("The handoff target is no longer current. Reload the saved records.")
    candidate = st.session_state.get("saved_comparison_baseline")
    if candidate is not None and candidate not in sources:
        clear_saved_comparison_selection()

    comparison = None
    requirements = None
    with st.expander("Compare saved analyses", expanded=candidate is not None):
        st.text(
            f"Current saved review: {current.review.review_id}\n"
            f"Head: {current.review.head_sha}\n"
            f"Criteria revision: {current.criteria_revision.number}"
        )
        st.caption(
            "Choose another saved review, then its active or historical analysis, or choose "
            "a retained analysis from this review. Comparing is read-only; "
            "it does not reload GitHub, rerun analysis or carry forward a decision."
        )
        if not eligible:
            clear_saved_comparison_selection()
            st.info(
                "Saved comparison requires a saved active analysis with no pending inputs "
                "or save conflict. Save or reopen the review before selecting a baseline."
            )
        if has_scope_draft:
            st.info(
                "Unsubmitted file-scope inputs are not part of the saved review. Save the "
                "scope decision below or clear those inputs before comparing."
            )
            scope_selection = scope_file_selection()
            st.button(
                "Clear pending file-scope inputs",
                key=scope_selection.key("clear_saved_comparison_scope_draft"),
                on_click=_clear_scope_draft, args=(scope_selection,),
            )
        if not sources:
            st.caption("No other saved review or historical analysis is available.")
        candidate = st.selectbox(
            "Comparison baseline", options=list(sources), index=None,
            placeholder="Select a saved analysis", key="saved_comparison_baseline",
            format_func=lambda key: sources[key][2], disabled=not eligible or not sources,
            on_change=_baseline_changed,
        )
        has_analysis = candidate is not None
        baseline_id, history_index, _ = sources.get(candidate, (None, None, ""))
        expected_baseline_fingerprint = None
        if baseline_id is not None and baseline_id != current.review.review_id:
            history_index, expected_baseline_fingerprint, has_analysis = (
                _render_foreign_analysis_selector(
                    store, baseline_id, eligible=eligible,
                    expected_preview_fingerprint=(
                        entries[baseline_id].metadata.state_fingerprint
                        if baseline_id in entries and entries[baseline_id].metadata is not None
                        else None
                    ),
                )
            )
        elif baseline_id is not None:
            expected_baseline_fingerprint = store.state_fingerprint(current)
        if launch is not None:
            # The selector may have cleared a stale source or changed its analysis.
            # Both records are checked again under lock before any comparison is used.
            requested = launch.selection
            if (
                has_analysis and history_index is None
                and baseline_id == requested.baseline_review_id
                and expected_baseline_fingerprint == requested.baseline_fingerprint
            ):
                key = (
                    "saved_requirements_selection" if launch.requirements_only
                    else "saved_comparison_selection"
                )
                st.session_state[key] = requested
            else:
                st.warning("The handoff baseline is no longer current. Reload the saved records.")
        if st.button(
            "Compare selected saved analysis", key="compare_saved_analysis",
            disabled=not eligible or not has_analysis,
        ):
            _analysis_changed()
            try:
                selection = prepare_saved_comparison(
                    store, current, baseline_id, history_index=history_index,
                    expected_baseline_fingerprint=expected_baseline_fingerprint,
                )
            except ComparisonIncompatible as error:
                st.warning(
                    "Selected saved analysis cannot be compared. "
                    + _COMPARISON_REFUSAL_GUIDANCE[error.reason]
                )
                if isinstance(error, SavedComparisonIncompatible) and error.requirements_available:
                    st.caption(
                        "Use Compare saved requirements to inspect the recorded differences."
                    )
            except (OSError, ValueError):
                st.warning(
                    "Selected saved analysis cannot be compared. The selected comparison "
                    "could not be validated. Reopen the current review and select the "
                    "baseline again."
                )
            else:
                st.session_state["saved_comparison_selection"] = selection

        if baseline_id is not None and baseline_id != current.review.review_id:
            requirements_clicked = st.button(
                "Compare saved requirements", key="compare_saved_requirements",
                disabled=not eligible or not has_analysis,
            )
            if requirements_clicked and eligible and has_analysis:
                _analysis_changed()
                try:
                    st.session_state["saved_requirements_selection"] = (
                        prepare_saved_requirements_comparison(
                            store, current, baseline_id, history_index=history_index,
                            expected_baseline_fingerprint=expected_baseline_fingerprint,
                        )
                    )
                except (OSError, ValueError):
                    st.warning(
                        "Saved requirements could not be compared. Select available analyses "
                        "from the same pull request."
                    )
        requirements_selection = st.session_state.get("saved_requirements_selection")
        if requirements_selection is not None and eligible:
            try:
                with locked_saved_definitions(store, requirements_selection) as (diff, earlier):
                    assert current.bundle is not None
                    labels = definition_decisions(earlier)
                    _render_saved_requirements(
                        diff, requirements_selection,
                        decided={item.criterion_id for item in current.bundle.resolutions},
                    )
                    render_test_links(
                        earlier, current.bundle, lease_key="saved_test_links_lease",
                        context=sha256(requirements_selection.model_dump_json().encode()).hexdigest(),
                        locked=lambda: locked_saved_definitions(store, requirements_selection),
                    )
                    requirements_lease.selection = requirements_selection
                    st.download_button(
                        "Download requirements comparison",
                        data=deferred_saved_requirements_export(
                            requirements_selection, export_saved_requirements_markdown,
                            store=store, lease=requirements_lease,
                        ),
                        file_name=f"{requirements_selection.current_review_id}-requirements.md",
                        mime="text/markdown",
                        key="download_saved_requirements_markdown", on_click="ignore",
                    )
                requirements = DefinitionBaseline(
                    diff, labels, requirements_selection.baseline_fingerprint,
                )
            except (OSError, ValueError):
                clear_saved_comparison_selection(clear_choice=False)
                st.warning("Saved requirements changed or became unavailable. Select again.")

        selection = st.session_state.get("saved_comparison_selection")
        if selection is not None and eligible:
            try:
                with locked_saved_comparison(store, selection) as validated:
                    comparison = validated
            except (OSError, ValueError):
                clear_saved_comparison_selection(clear_choice=False)
                selection = None
                st.warning(
                    "Saved comparison expired because a saved record changed or became "
                    "unavailable. Select the baseline again to compare current saved truth."
                )
            else:
                previous = comparison.file_scope.previous
                location = (
                    f"History {selection.history_index + 1}"
                    if selection.history_index is not None else "Active analysis"
                )
                st.text(
                    f"Baseline record: {selection.baseline_review_id}\n"
                    f"Analysis: {location}\nHead: {comparison.previous_head_sha}\n"
                    f"Criteria revision: {previous.criteria_revision_number}"
                )
        st.session_state["saved_comparison_export_lease"].selection = selection
    return comparison, selection, requirements
