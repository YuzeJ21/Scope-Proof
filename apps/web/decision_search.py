"""Inspect mixed historical CI files without opening a review or changing active inputs."""

from hashlib import sha256
from threading import Event

import streamlit as st

from apps.web.decision_brief import choose_earlier_ids, render_decision_events
from apps.web.deferred_exports import DeferredExportUnavailable, _leased_download
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES
from scopeproof_core.reviews.decision_inputs import MAX_DECISION_FILES, traceable_ids
from scopeproof_core.schemas.models import ReviewState
from scopeproof_core.storage.decision_lookup import decision_lookup
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.review_handoff import locked_review_handoff

_EXPIRED = "Decision search expired. Refresh the saved reviews and select the files again."


def render_decision_search(
    store: JsonReviewStore, sources: dict[str, ReviewState], labels: dict[str, str],
    expected: dict[str, str],
) -> None:
    if len(sources) < 2 or not st.toggle(
        "Find files cited by decisions across reviews", key="inbox_decision_search",
        help="Check historical citations only. No file is attached to a current review.",
    ):
        return
    uploads = st.file_uploader(
        "Original CI manifests and saved comparisons", type=["json"], accept_multiple_files=True,
        key="inbox_decision_files",
        max_upload_size=(MAX_CI_CONTINUATION_BYTES + 2**20 - 1) // 2**20,
        help="Choose up to ten files in any order. Repeated files retain separate numbers.",
    )
    if not uploads:
        return
    if len(uploads) > MAX_DECISION_FILES or any(
        item.size > MAX_CI_CONTINUATION_BYTES for item in uploads
    ):
        st.warning("Choose up to ten original manifests or saved comparisons within their limits.")
        return

    selection = sha256(repr(tuple(expected.items())).encode()).hexdigest()
    focus = st.selectbox(
        "Decision history to inspect", list(sources), format_func=labels.__getitem__,
        key=f"history_focus_{selection}",
    )
    key = f"inbox_history_{selection}_{focus}"
    state = sources[focus]
    cid = st.selectbox(
        "Requirement in selected history", traceable_ids(state), index=None, key=f"trace_{key}",
        placeholder="Optional · Inspect decisions and report rows for this ID",
    )
    try:
        checks = choose_earlier_ids(state, key, cid, "") if cid else ()
        result = decision_lookup(
            sources, tuple(u.getvalue() for u in uploads), focus, criterion_id=cid,
            revision_checks=checks,
        )
        raw = result.export()
    except ValueError:
        st.warning(
            "Check the files and select at most one earlier ID per revision. "
            "If the index exceeds 1 MiB, choose fewer saved reviews."
        )
        return

    st.caption(result.guidance)
    for item, upload in zip(result.files, uploads, strict=True):
        ids = " · ".join(item.reviews)
        suffix = f" · {ids}" if ids else ""
        st.text(f"File {item.number} · {item.status} · {upload.name}{suffix}")
    st.dataframe([{
        "Saved review": record.review_id,
        "Final actions": len(record.events),
        "Inputs located": sum(e.lookup == "located" for e in record.events),
        "Missing inputs": sum(e.lookup == "missing_inputs" for e in record.events),
        "With warnings": sum(bool(e.warnings or e.order_notice) for e in record.events),
        "Revocations": sum(e.action == "revocation" for e in record.events),
    } for record in result.records], hide_index=True)
    st.text(f"Decision history · {focus}")
    if not result.records[0].events:
        st.caption("No final actions recorded for this review.")
    render_decision_events(result.records[0], key)

    def render() -> str:
        try:
            with locked_review_handoff(store, tuple(expected), expected=expected):
                return raw
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = st.session_state["inbox_decision_search_lease"] = Event()
    st.download_button(
        "Download decision search across reviews", data=_leased_download(render, lease, _EXPIRED),
        file_name="scopeproof-decision-search.json", mime="application/json", on_click="ignore",
        help="Includes review IDs and fingerprints. Omits filenames, notes, test names and files.",
    )
