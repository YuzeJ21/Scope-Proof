"""Explicit source continuation and volatile authority after fresh contradictions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import streamlit as st

from apps.web.saved_comparison import clear_saved_comparison_selection
from scopeproof_core.demo import load_demo_snapshot
from scopeproof_core.github.client import (
    GitHubClient,
    GitHubIngestionError,
    PrivateOrInaccessibleRepository,
)
from scopeproof_core.reviews.source_attachment import (
    SourceAttachmentUnavailable,
    prepare_saved_source_attachment,
    require_matching_selected_references,
    required_source_candidate_paths,
    review_source_context_fingerprint,
    validate_recorded_review_snapshot,
    validate_review_source_snapshot,
    validate_source_attachment,
)
from scopeproof_core.schemas.models import (
    EvidenceSourceScope,
    PullRequestSnapshot,
    ReviewInputOrigin,
    ReviewState,
)
from scopeproof_core.storage.json_store import JsonReviewStore


@dataclass
class SourceAuthorityGuard:
    """A reopened context cannot discard known contradictions by clearing a draft."""

    conflicts: dict[str, str | None] = field(default_factory=dict)
    generations: dict[str, int] = field(default_factory=dict)
    issue_conflicts: dict[str, tuple[int, str]] = field(default_factory=dict)

    def bind(self, context: str) -> Callable[[], bool]:
        """A restored review can issue fresh controls, but cannot revive old ones."""
        generation = self.generations.get(context, 0)
        return lambda: (
            self.allows_context(context) and self.generations.get(context, 0) == generation
        )

    def allows_context(self, context: str) -> bool:
        return context not in self.conflicts

    def allows(self, state: ReviewState | None) -> bool:
        if state is None:
            return True
        try:
            return self.allows_context(review_source_context_fingerprint(state))
        except ValueError:
            return False

    def conflict_detail(self, state: ReviewState) -> str | None:
        try:
            return self.conflicts.get(review_source_context_fingerprint(state))
        except ValueError:
            return None

    def block(self, state: ReviewState, *, detail: str | None = None) -> None:
        context = review_source_context_fingerprint(state)
        if detail is None:
            # An inconclusive retry cannot replace an earlier specific observation.
            self.conflicts.setdefault(context, None)
        else:
            self.conflicts[context] = detail

    def require_issue_review(self, state: ReviewState, number: int, updated_at: str) -> None:
        context = review_source_context_fingerprint(state)
        previous = self.issue_conflicts.get(context)
        if previous is None or updated_at > previous[1]:
            self.issue_conflicts[context] = (number, updated_at)
        self.block(state, detail="Review the linked issue and reconfirm requirements.")

    def pending_issue(self, state: ReviewState) -> tuple[int, str] | None:
        return self.issue_conflicts.get(review_source_context_fingerprint(state))

    def restore(self, state: ReviewState) -> None:
        context = review_source_context_fingerprint(state)
        if context in self.issue_conflicts:
            # Loading matching code cannot validate the linked issue or a reviewer edit.
            return
        if context in self.conflicts:
            self.generations[context] = self.generations.get(context, 0) + 1
            del self.conflicts[context]


def source_authority_guard() -> SourceAuthorityGuard:
    if "source_authority_guard" not in st.session_state:
        st.session_state["source_authority_guard"] = SourceAuthorityGuard()
    return st.session_state["source_authority_guard"]


def source_authority_check(state: ReviewState | None) -> Callable[[], bool]:
    guard = source_authority_guard()
    if state is None:
        return lambda: True
    try:
        context = review_source_context_fingerprint(state)
    except ValueError:
        return lambda: False
    return guard.bind(context)


def clear_source_attachment() -> None:
    # The observation guard survives hydration/replacement of the same saved context.
    st.session_state["review_source_attachment"] = None


def block_source_context(state: ReviewState, *, detail: str | None = None) -> None:
    source_authority_guard().block(state, detail=detail)
    clear_source_attachment()
    st.session_state["snapshot"] = None
    st.session_state["candidate_files"] = []
    clear_saved_comparison_selection()


def observe_repository_visibility(
    state: ReviewState, unavailable: PrivateOrInaccessibleRepository,
) -> None:
    if unavailable.observed_non_public:
        repository = unavailable.observed_non_public_repository
        matches_saved_repository = (
            repository is not None
            and repository.casefold() == state.review.repository.casefold()
        )
        detail = (
            "GitHub reported non-public repository visibility."
            if matches_saved_repository else None
        )
        block_source_context(state, detail=detail)


def _observed_conflict_detail(
    state: ReviewState, unavailable: SourceAttachmentUnavailable,
) -> str | None:
    details = []
    if unavailable.observed_description_change:
        details.append(
            "The PR description used for the confirmed requirements has changed. "
            "Reload the PR and compare the requirements before confirming again."
        )
    if unavailable.observed_head_sha is not None:
        details.append(f"Observed different head: {unavailable.observed_head_sha}")
    if unavailable.observed_base_sha is not None:
        details.append(
            "PR base changed. Recheck the diff before relying on prior decisions.\n"
            f"Saved base · {state.review.base_sha}\n"
            f"Observed base · {unavailable.observed_base_sha}"
        )
    if unavailable.observed_check_state is not None:
        saved = state.review.check_state.value.capitalize()
        observed = unavailable.observed_check_state.value.capitalize()
        statuses = (
            f"Both observations report {saved}." if saved == observed
            else f"Saved status {saved}, observed status {observed}."
        )
        details.append(f"GitHub check details differ at the reviewed head. {statuses}")
    return "\n".join(details) or None


def observe_current_head(state: ReviewState, snapshot: PullRequestSnapshot) -> None:
    """Record contradictions without treating source replacement as an attachment."""
    if (
        snapshot.repository.casefold() != state.review.repository.casefold()
        or snapshot.pr_number != state.review.pr_number
    ):
        return
    try:
        observed = validate_recorded_review_snapshot(
            state.review,
            snapshot.model_copy(update={"repository": state.review.repository}),
            source_origin=ReviewInputOrigin.LIVE_PUBLIC_GITHUB,
            active_evidence=state.bundle.evidence if state.bundle is not None else (),
        )
        require_matching_selected_references(
            state, observed, source_scope=EvidenceSourceScope.CHANGED_FILE,
        )
    except SourceAttachmentUnavailable as unavailable:
        if unavailable.observed_conflict:
            block_source_context(state, detail=_observed_conflict_detail(state, unavailable))


def validate_current_source_attachment(state: ReviewState | None) -> None:
    attachment = st.session_state.get("review_source_attachment")
    if attachment is None:
        return
    if state is None:
        clear_source_attachment()
        return
    try:
        snapshot = st.session_state.get("snapshot")
        if snapshot is None:
            raise SourceAttachmentUnavailable("Attached source is no longer available.")
        validate_source_attachment(state, attachment, snapshot, st.session_state["candidate_files"])
    except ValueError:
        block_source_context(state)
        st.session_state["reviewed_source_error"] = (
            "Attached source changed or expired. "
            "Load matching source again or use explicit re-review."
        )


def render_source_attachment(
    state: ReviewState | None,
    *,
    store: JsonReviewStore,
    current_is_saved: bool,
    has_pending_inputs: bool,
    source_conflict: bool,
    token: str | None,
    research_mode: bool = False,
) -> None:
    if state is None:
        return
    error = st.session_state.pop("reviewed_source_error", None)
    if error:
        st.error(error)
    notice = st.session_state.pop("reviewed_source_notice", None)
    if notice:
        st.success(notice)
    if not source_conflict and st.session_state.get("reopened_review_id") != state.review.review_id:
        return
    if source_conflict and source_authority_guard().pending_issue(state):
        st.warning(
            "The linked issue needs review. The saved gate is historical. Refresh the PR, "
            "read the referenced issue and reconfirm the requirements before analysis. "
            "Matching code alone cannot establish the issue wording."
        )
        return
    if source_conflict:
        st.warning(
            "Fresh source observations conflict with this saved analysis. Its gate is historical. "
            "Current status, final acceptance and exports require explicit re-review "
            "or matching source."
        )
    try:
        paths = required_source_candidate_paths(state)
    except ValueError as unavailable:
        paths = []
        unavailable_message = str(unavailable)
    else:
        unavailable_message = None
    st.caption(
        "Load matching source to analyze this confirmed criteria revision. "
        "The retained analysis stays historical; previous decisions and evidence are not copied. "
        "Only recorded unchanged-file paths are restored."
        if state.bundle is None
        else "Load source for this saved analysis without replacing its criteria, "
        "decisions or gate. "
        "Only recorded unchanged-file paths are restored; this does not refresh the analysis."
    )
    st.text(
        f"Reviewed source: {state.review.repository} PR {state.review.pr_number} "
        f"at {state.review.head_sha}"
    )
    if paths:
        st.caption("Recorded unchanged source paths")
        st.code("\n".join(paths), language=None)
    if unavailable_message:
        st.caption(unavailable_message)
    load_blocked = (
        not current_is_saved
        or has_pending_inputs
        or research_mode
        or unavailable_message is not None
    )
    if not st.button(
        "Load matching reviewed source", key="load_reviewed_source", disabled=load_blocked,
    ) or load_blocked:
        return
    fingerprint = JsonReviewStore.state_fingerprint(state)
    origin = state.review.input_origin
    try:
        if origin is ReviewInputOrigin.CONSTRUCTED_DEMO:
            snapshot = load_demo_snapshot()
            validate_review_source_snapshot(state, snapshot, source_origin=origin)
            if paths:
                raise SourceAttachmentUnavailable(
                    "The constructed demo loader does not provide these unchanged source files."
                )
            candidates = []
        else:
            client = GitHubClient(token=token or None)
            url = f"https://github.com/{state.review.repository}/pull/{state.review.pr_number}"
            snapshot = client.fetch_pull_request(url)
            validate_review_source_snapshot(state, snapshot, source_origin=origin)
            candidates = client.fetch_candidate_files(snapshot.repository, snapshot.head_sha, paths)
        attachment = prepare_saved_source_attachment(
            store,
            state,
            snapshot=snapshot,
            candidate_files=candidates,
            source_origin=origin,
            expected_state_fingerprint=fingerprint,
        )
    except SourceAttachmentUnavailable as unavailable:
        if unavailable.observed_conflict:
            block_source_context(state, detail=_observed_conflict_detail(state, unavailable))
        st.session_state["reviewed_source_error"] = (
            str(unavailable) + " The saved analysis was not changed."
        )
        # A fetch may race a saved-record update. Reconcile at the top of a fresh
        # render, before comparison and criteria widgets have been instantiated.
        st.rerun()
    except PrivateOrInaccessibleRepository as unavailable:
        observe_repository_visibility(state, unavailable)
        st.session_state["reviewed_source_error"] = (
            "Matching source could not be loaded. The saved analysis was not changed."
        )
        st.rerun()
    except (GitHubIngestionError, OSError, ValueError):
        st.session_state["reviewed_source_error"] = (
            "Matching source could not be loaded. The saved analysis was not changed."
        )
        st.rerun()
    st.session_state["snapshot"] = attachment.snapshot
    st.session_state["candidate_files"] = list(attachment.candidate_files)
    st.session_state["review_source_attachment"] = attachment
    source_authority_guard().restore(state)
    st.session_state["reviewed_source_notice"] = (
        "Matching reviewed source loaded. Saved analysis and decisions were preserved."
    )
    st.rerun()
