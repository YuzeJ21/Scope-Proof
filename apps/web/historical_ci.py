"""Compare session-only files with one explicitly selected retained final decision."""

from hashlib import sha256

import streamlit as st

from scopeproof_core.reporting.ci_comparison import decision_ci_positions, note_result_warnings
from scopeproof_core.reporting.ci_snapshot import build_ci_status_snapshot
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES, load_ci_continuation
from scopeproof_core.reviews.ci_note import (
    NoteReference,
    check_retained_decision_note,
    revision_decision_labels,
)
from scopeproof_core.reviews.ci_preparation import MAX_GUIDED_ATTEMPTS, compare_supplied_links
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    changed_links_sha256,
    load_ci_status_manifest,
)
from scopeproof_core.reviews.historical_analysis import HistoricalAnalysisReport
from scopeproof_core.schemas.models import ReviewBundle, ReviewState


def _upload(label: str, key: str, limit: int = MAX_CI_STATUS_BYTES) -> bytes | None:
    file = st.file_uploader(
        label, type=["json"], key=key, max_upload_size=(limit + 2**20 - 1) // 2**20,
    )
    if file is None:
        return None
    if file.size > limit:
        raise ValueError("Historical file exceeds its limit.")
    return file.getvalue()


def _link_digest(bundle: ReviewBundle, current: bytes, key: str) -> str | None:
    st.caption("This decision also cites changed test links. Attach the original sources.")
    files = st.file_uploader(
        "Historical single-run link reports", type=["json"], accept_multiple_files=True,
        key=key + "_reports", max_upload_size=1,
        help=f"Choose up to {MAX_GUIDED_ATTEMPTS} JSON reports for distinct runs.",
    )
    template = _upload("Historical mapping template", key + "_template")
    if not files and template is None:
        return None
    if len(files) > MAX_GUIDED_ATTEMPTS or any(f.size > MAX_CI_STATUS_BYTES for f in files):
        raise ValueError("Invalid historical link attachments.")
    audit = compare_supplied_links(
        bundle, current, tuple(f.getvalue() for f in files), mapping_source=template,
    )
    return changed_links_sha256(audit.changes) if audit else None


def render_historical_ci(
    state: ReviewState, report: HistoricalAnalysisReport, generation: int,
) -> None:
    """Called under the saved history lock. Never attach these uploads to the active review."""
    bundle = report.analysis
    revision = bundle.criteria_revision_number
    if revision == "unknown" or not bundle.review.can_analyze:
        return
    events = state.resolution_events
    labels = revision_decision_labels(state, revision)
    if not any(NoteReference.has_marker(events[n - 1].comment) for n in labels):
        return
    reviewer = st.session_state.get("decision_reviewer", "Local reviewer").strip()
    context = (report.selection.model_dump_json(), generation, reviewer)
    key = "retained_ci_" + sha256(repr(context).encode()).hexdigest()
    number = st.selectbox(
        "Check historical CI fingerprints", list(labels), index=None, key=key,
        format_func=lambda n: f"Event {n} · {labels[n]} · {events[n - 1].timestamp.isoformat()}",
        placeholder="Choose a final decision in this revision",
        help="Compare original files with the editable fingerprints recorded in one note.",
    )
    if number is None:
        return
    ref = NoteReference.from_comment(events[number - 1].comment)
    if ref is None:
        st.info("This event has no usable CI fingerprint paragraph. Choose another decision.")
        return
    key += f"_{number}"
    st.caption(ref.inputs_to_locate())
    st.caption(
        "These files stay in this session. They cannot update current CI, evidence or decisions."
    )
    try:
        comparison = None
        candidate = None
        if len(ref.inputs) == 1:
            candidate = _upload("Historical manifest", key + "_single")
        else:
            mode = st.radio(
                "Historical CI files", ["Saved comparison", "Original manifests"],
                key=key + "_mode", horizontal=True,
            )
            if mode == "Saved comparison":
                data = _upload(
                    "Historical saved CI comparison", key + "_pair", MAX_CI_CONTINUATION_BYTES,
                )
                if data is None:
                    return
                comparison = load_ci_continuation(bundle, data)
            else:
                previous = _upload("Historical previous manifest", key + "_previous")
                current = _upload("Historical current manifest", key + "_current")
                if previous is not None and current is not None:
                    comparison = compare_ci_status(bundle, previous, current)
                else:
                    # A lone file can locate a role, but cannot match a two-input reference.
                    candidate = previous if previous is not None else current
        if comparison is not None:
            result = comparison
            digests = (comparison.previous_sha256, comparison.current_sha256)
            current = comparison.current_payload
        elif candidate is not None:
            current = candidate
            result = build_ci_status_snapshot(
                bundle, load_ci_status_manifest(current), manifest_payload=current,
                source="local-file",
            )
            digests = (result.manifest_sha256,)
        else:
            return
        links = None
        if ref.links_sha256 and digests == ref.inputs:
            links = _link_digest(bundle, current, key + "_".join(digests))
        check = check_retained_decision_note(
            state, digests, history_position=report.selection.history_index + 1,
            decision_event=number, links_sha256=links,
        )
    except (OSError, ValueError):
        st.error(
            "Check the historical CI files, size limits, retained commit and criteria. "
            "Use the original mapping sources for changed links."
        )
        return
    st.text(check.message)
    if check.status == "match":
        for message in note_result_warnings(result):
            st.warning(message)
        criterion = st.selectbox(
            "Inspect historical CI positions", [c.criterion_id for c in bundle.criteria],
            index=None, placeholder="Choose a requirement from this revision",
            key=key + "_positions_" + "_".join(digests),
        )
        if criterion is not None:
            st.code(
                decision_ci_positions(result, criterion, decision_event=number, historical=True),
                language=None, wrap_lines=True,
            )
