"""Explicit, bounded, session-only previews of asserted local saved metadata."""

from __future__ import annotations

import re

import streamlit as st

from apps.web.review_handoff import InboxTarget, detach_ci_inspection, render_handoff
from apps.web.review_transfer import clear_review_transfer_selection
from apps.web.saved_comparison import clear_saved_comparison_selection
from scopeproof_core.schemas.models import GITHUB_REPOSITORY_PATTERN
from scopeproof_core.storage.discovery import (
    DISCOVERY_PAGE_SIZE,
    MAX_DISCOVERY_QUERY_CHARS,
    SavedReviewDiscoveryEntry,
    SavedReviewDiscoveryPage,
    discover_saved_review_page,
    matching_saved_review_ids,
    review_inbox,
    saved_review_ids_fingerprint,
)
from scopeproof_core.storage.json_store import JsonReviewStore


def _clear_targets() -> None:
    _clear_handoff()
    clear_review_transfer_selection()
    st.session_state["saved_reopen_review_id"] = None
    st.session_state["reopen_review_id"] = ""
    clear_saved_delete_confirmation()
    clear_saved_comparison_selection()
    st.session_state["saved_discovery_notice"] = (
        "Saved review choices cleared. Select a record again to reopen, compare, or transfer it."
    )


def clear_saved_delete_confirmation() -> None:
    """A new reopen target never inherits another target's deletion consent."""
    st.session_state["delete_saved_review_confirmed"] = False
    st.session_state["saved_review_deletion_target"] = None


def saved_review_target_changed() -> None:
    clear_review_transfer_selection()
    clear_saved_delete_confirmation()


def capture_saved_delete_confirmation(store: JsonReviewStore, review_id: str) -> None:
    """Capture the file once when the user checks the deletion confirmation."""
    st.session_state["saved_review_deletion_target"] = None
    if not st.session_state["delete_saved_review_confirmed"]:
        return
    try:
        st.session_state["saved_review_deletion_target"] = store.capture_deletion_target(review_id)
    except (OSError, ValueError):
        clear_saved_delete_confirmation()
        st.session_state["saved_review_delete_notice"] = (
            "The selected file could not be confirmed for deletion. Refresh saved reviews "
            "and verify that local deletion is available."
        )


def _keep_matches(keys: tuple[str, ...]) -> None:
    combined = list(dict.fromkeys([*st.session_state.get("collected_reviews", []), *keys]))
    if len(combined) <= DISCOVERY_PAGE_SIZE:
        st.session_state["collected_reviews"] = combined


def _collection_changed() -> None:
    if st.session_state.get("saved_collection_active"):
        _page_changed()


def _page_changed() -> None:
    _clear_targets()
    st.session_state.pop("saved_collection_active", None)
    st.session_state["saved_discovery_loaded_page"] = None
    st.session_state["saved_discovery_query"] = ""


def render_saved_discovery(
    store: JsonReviewStore,
    saved_review_ids: list[str],
    *, target_pr: tuple[str, int] | None = None,
) -> tuple[list[str], dict[str, SavedReviewDiscoveryEntry]]:
    """Default to IDs; load and search only an explicitly requested ten-record page."""
    inventory = saved_review_ids_fingerprint(saved_review_ids)
    previous = st.session_state.get("saved_discovery_inventory")
    selected_id = st.session_state.get("saved_reopen_review_id")
    if previous is not None and previous != inventory:
        st.session_state.pop("collected_reviews", None)
        if st.session_state.get("saved_discovery_loaded_page") is not None:
            _page_changed()
            st.info(
                "Saved record inventory changed. Select a review again; reload details if needed."
            )
        elif selected_id is not None and selected_id not in saved_review_ids:
            saved_review_target_changed()
            st.session_state["saved_reopen_review_id"] = None
    st.session_state["saved_discovery_inventory"] = inventory
    pages = max(1, (len(saved_review_ids) + DISCOVERY_PAGE_SIZE - 1) // DISCOVERY_PAGE_SIZE)
    if st.session_state.get("saved_discovery_page", 1) > pages:
        st.session_state["saved_discovery_page"] = 1
    page_number = st.number_input(
        "Saved details page",
        min_value=1,
        max_value=pages,
        value=1,
        step=1,
        key="saved_discovery_page",
        on_change=_page_changed,
    )
    st.caption(
        "Load up to 10 saved records on this page, limited to 1 MiB per record "
        "and 10 MiB per request. See local saved metadata, decisions and follow-up counts."
    )
    load = st.button("Load saved review details", key="load_saved_review_details")
    if target_pr and saved_review_ids:
        repository, number = target_pr
        url = f"https://github.com/{repository}/pull/{number}"
        if (
            re.fullmatch(GITHUB_REPOSITORY_PATTERN, repository)
            and number > 0 and len(url) <= MAX_DISCOVERY_QUERY_CHARS
            and st.button(
                f"Find {repository} #{number} on this page",
                key=f"find_saved_pr_{repository}_{number}",
                help="Load this page and match the entered PR locally. No GitHub request.",
            )
        ):
            st.session_state["saved_discovery_query"] = url
            st.session_state["saved_discovery_direct_id"] = False
            load = True
    collected = []
    load_collection = False
    if pages > 1:
        collected = st.multiselect(
            "Reviews across pages", saved_review_ids, key="collected_reviews",
            max_selections=DISCOVERY_PAGE_SIZE, on_change=_collection_changed,
            help="Choose IDs or keep matches from each page. Only the IDs stay in this session.",
        )
        load_collection = st.button(
            "Load selected inbox", key="load_collected_reviews", disabled=not collected,
        )
    if load or load_collection:
        _clear_targets()
        st.session_state.pop("saved_collection_active", None)
        if load_collection:
            st.session_state["saved_discovery_query"] = ""
            st.session_state["saved_discovery_direct_id"] = False
        expected = saved_review_ids_fingerprint(sorted(collected)) if load_collection else inventory
        try:
            page = discover_saved_review_page(
                store, page_index=0 if load_collection else int(page_number) - 1,
                selection=collected if load_collection else None,
            )
        except (OSError, ValueError):
            st.session_state["saved_discovery_loaded_page"] = None
            st.warning("Saved details are unavailable. Refresh the record list or use a review ID.")
        else:
            if page.candidate_ids_fingerprint != expected:
                st.session_state["saved_discovery_loaded_page"] = None
                st.warning("Saved record inventory changed. Refresh before loading details again.")
            else:
                st.session_state["saved_discovery_loaded_page"] = page
                st.session_state["saved_collection_active"] = load_collection
    notice = st.session_state.pop("saved_discovery_notice", None)
    if notice is not None:
        st.info(notice)
    page = st.session_state.get("saved_discovery_loaded_page")
    query = st.text_input(
        "Search loaded page by repository, PR, head, revision or ID",
        key="saved_discovery_query",
        max_chars=MAX_DISCOVERY_QUERY_CHARS,
        help="Paste a GitHub PR URL to match its repository and number, or use #12 for PR 12.",
        disabled=page is None,
        on_change=_clear_targets,
    )
    st.checkbox(
        "Enter a review ID directly",
        key="saved_discovery_direct_id",
        on_change=_clear_targets,
        help="Reopen a record outside the loaded page or its preview limits using full validation.",
    )
    if page is None:
        return saved_review_ids, {}
    entries = {entry.review_id: entry for entry in page.entries}
    visible = matching_saved_review_ids(page, query)
    active = st.session_state.get("saved_collection_active")
    if pages > 1 and not active:
        matches = tuple(key for key in visible if entries[key].metadata)
        new = set(matches).difference(collected)
        overflow = len(collected) + len(new) > DISCOVERY_PAGE_SIZE
        st.button(
            f"Keep matches from this page ({len(new)} new)", key="collect_matches",
            on_click=_keep_matches, args=(matches,), disabled=overflow or not new,
            help="Add matching IDs with available details to Reviews across pages.",
        )
        if overflow:
            st.caption("Narrow the matches or select individual IDs above to stay within ten.")
    window = "Loaded selection" if active else f"Loaded page {page.page_index + 1} of {pages}"
    st.caption(
        f"{window}: {len(page.entries)} of "
        f"{page.total_review_count} candidate records; {len(visible)} match on this loaded page. "
        "Search covers this page only. Metadata unavailable means preview limits or validation "
        "prevented details. Details are a loaded snapshot; refresh to update them. "
        "Opening, comparing, or preparing a download still performs full validation."
    )
    if not visible:
        st.info(
            "No matches on this loaded page. Choose another page or enter a review ID directly."
        )
    return visible, entries


def _clear_handoff() -> None:
    detach_ci_inspection()
    st.session_state.pop("handoff_ids", None)
    st.session_state.pop("handoff_target", None)
    st.session_state.pop("previous_review_handoff", None)


def render_review_inbox(
    store: JsonReviewStore, *, blocked: bool,
) -> InboxTarget | None:
    """Select from the loaded page. The caller revalidates the requested record on open."""
    page: SavedReviewDiscoveryPage | None = st.session_state.get("saved_discovery_loaded_page")
    if page is None or st.session_state.get("saved_discovery_direct_id"):
        return None
    inbox = review_inbox(page, st.session_state.get("saved_discovery_query", ""))
    if not inbox.items:
        return None
    st.markdown("#### Review inbox")
    st.caption(
        "Saved work on this page, with acceptance rechecks first. "
        "Reload details after changes. Live PR updates and unsaved CI uploads are excluded."
    )
    if blocked:
        st.caption("Resolve pending edits or use the guarded reopen controls below.")
    receipts = {
        entry.review_id: entry.metadata.state_fingerprint
        for entry in page.entries if entry.metadata
    }
    actions = [
        item.work.action.value if item.work else "Details unavailable" for item in inbox.items
    ]
    focus = st.selectbox(
        "Focus inbox", ["All actions", *dict.fromkeys(actions)], key="inbox_focus",
        on_change=_clear_handoff,
        format_func=lambda value: (
            f"{value} ({len(actions) if value == 'All actions' else actions.count(value)})"
        ),
    )
    request = None
    labels = {}
    for item, action in zip(inbox.items, actions, strict=True):
        if focus != "All actions" and action != focus:
            continue
        work = item.work
        if work is None:
            st.text(f"{item.review_id} · Details unavailable · Use the saved ID below")
            continue
        labels[item.review_id] = (
            f"{item.repository} #{item.pr_number} · {item.head_sha[:12]} · "
            f"Revision {item.revision} · {item.review_id}"
        )
        with st.container(border=True):
            st.text(labels[item.review_id])
            st.markdown(f"**{action}**")
            st.text(work.reason)
            if work.awaiting or work.rechecks:
                st.caption(f"Awaiting decision · {work.awaiting}    Rechecks · {work.rechecks}")
            if st.button(
                f"Open {work.criterion_id}" if work.criterion_id else "Open saved review",
                key=f"inbox_open_{receipts[item.review_id]}", disabled=blocked,
            ) and not blocked:
                request = InboxTarget(item.review_id, work.criterion_id)
    if not blocked and request is None:
        if labels and st.session_state.get("saved_collection_active") and st.button(
            "Use visible selection for handoff", key="handoff_collection",
        ):
            detach_ci_inspection()
            st.session_state["handoff_ids"] = list(labels)
        return render_handoff(store, labels, receipts)
    return request


def render_saved_review_summary(entry: SavedReviewDiscoveryEntry | None) -> None:
    """Render bounded metadata as inert text, without gate or fresh-source claims."""
    if entry is None or entry.metadata is None:
        return
    metadata = entry.metadata
    st.text(
        f"Local saved repository: {metadata.repository}\nPR: #{metadata.pr_number}\n"
        f"Head: {metadata.head_sha}\nCriteria revision: {metadata.criteria_revision_number}\n"
        f"Active analysis recorded: {'yes' if metadata.has_active_analysis else 'no'}\n"
        f"Retained historical analyses: {metadata.retained_history_count}"
    )
