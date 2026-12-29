"""Inspect two CI manifests independently while comparing rewritten requirements."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from hashlib import sha256
from threading import Event

import streamlit as st

from apps.web.deferred_exports import DeferredExportUnavailable, _leased_download
from scopeproof_core.reviews.requirement_links import (
    LinkComparison,
    Observation,
    compare_test_links,
)
from scopeproof_core.schemas.models import ReviewBundle

_CHANGES = {
    "retained": "Linked to both", "elsewhere": "Linked elsewhere in B",
    "absent": "Absent from B", "added": "New for the selected B requirement",
}
_EXPIRED = "Test link comparison expired. Select both records and reports again."


def _observe(side: str, observation: Observation | None) -> str:
    if observation is None:
        return f"{side} · No declared link in this manifest"
    positions = ", ".join(f"{cid} #{pos}" for cid, pos in observation.positions.items())
    details = [
        f"{key.replace('_', ' ').capitalize()} rows " + ", ".join(map(str, rows))
        for key in ("passed", "failed", "skipped", "other_head")
        if (rows := getattr(observation, key))
    ]
    status = observation.status.capitalize()
    return f"{side} · {positions} · {status} · " + (" · ".join(details) or "No reported result")


def _show(result: LinkComparison, key: str) -> None:
    st.caption(result.guidance)
    if result.shared:
        opposing = sum(source.opposing_results for source in result.shared)
        scope = "on the same build" if result.a.head == result.b.head else "across commits"
        st.warning(
            f"Both manifests cite {len(result.shared)} shared sources {scope}. "
            f"Opposing results in {opposing}. Inspect the original jobs before using either report."
        )
    if not result.rows:
        st.warning("Neither selected requirement has linked tests. Inspect both mappings.")
        return
    st.text(" · ".join(
        f"{label} {sum(row.change == code for row in result.rows)}"
        for code, label in _CHANGES.items()
    ))
    if result.wording_changed:
        st.caption("Wording differs. Recheck what each test actually asserts.")
    reveal = st.toggle("Show local test IDs", key=f"reveal_links_{key}")
    rows = list(enumerate(result.rows, 1))
    if len(rows) > 10:
        if st.toggle("Only changes or results to inspect", key=f"changed_links_{key}"):
            rows = [
                (n, r) for n, r in rows if r.change != "retained"
                or r.a.positions != r.b.positions
                or any(o.status != "passed" or o.skipped or o.other_head for o in (r.a, r.b))
            ]
            if not rows:
                st.caption("No changes or flagged results in the selected pair.")
        if len(rows) > 10:
            page = st.selectbox(
                "Test links page", range(1, (len(rows) + 9) // 10 + 1),
                key=f"links_page_{key}_{len(rows)}",
            )
            rows = rows[(page - 1) * 10:page * 10]
    for n, row in rows:
        label = f"Test {n} · {_CHANGES[row.change]}"
        if (
            result.a.head == result.b.head and row.a and row.b
            and ((row.a.passed and row.b.failed) or (row.b.passed and row.a.failed))
        ):
            label += " · Conflicting claims on the same commit"
        if reveal:
            label += f" · {row.local_test}"
        st.text(f"{label}\n{_observe('A', row.a)}\n{_observe('B', row.b)}")


def render_test_links(
    first: ReviewBundle, second: ReviewBundle, *, context: str, lease_key: str,
    locked: Callable[[], AbstractContextManager], pair: tuple[str, str] | None = None,
) -> None:
    if not st.toggle(
        "Compare test links", key=f"inspect_links_{context}",
        help="Choose a manifest for each build. No outcomes or test assignments are imported.",
    ):
        return
    targets = []
    for i, (side, bundle) in enumerate((("A", first), ("B", second))):
        st.text(f"{side} · {bundle.review.review_id} · {bundle.review.head_sha}")
        definitions = {c.criterion_id: c.text for c in bundle.criteria}
        cid = pair[i] if pair else st.selectbox(
            f"Requirement {side}", list(definitions), index=None,
            format_func=lambda c, texts=definitions: f"{c} · {texts[c][:88]}",
            key=f"links_{context}_{side}",
        )
        if cid:
            st.text(f"{cid} · {definitions[cid]}")
            targets.append(cid)
    if len(targets) != 2:
        return
    uploads = [
        st.file_uploader(
            f"CI manifest {side}", type=["json"], max_upload_size=1,
            key=f"links_report_{context}_{side}",
        ) for side in ("A", "B")
    ]
    if any(upload is None for upload in uploads):
        return
    try:
        result = compare_test_links(
            first, targets[0], uploads[0].getvalue(), second, targets[1], uploads[1].getvalue(),
        )
        raw = result.export()
    except ValueError as error:
        st.warning(str(error))
        return
    key = f"{lease_key}_{sha256(raw.encode()).hexdigest()}"
    _show(result, key)

    def download() -> str:
        try:
            with locked():
                return raw
        except (ValueError, OSError):
            raise DeferredExportUnavailable(_EXPIRED) from None

    lease = st.session_state[lease_key] = Event()
    st.download_button(
        "Download test link comparison", _leased_download(download, lease, _EXPIRED),
        file_name="scopeproof-test-links.json", mime="application/json", on_click="ignore",
        key=f"download_{key}",
        help="Includes review and requirement IDs, commit hashes, file hashes and row numbers. "
        "Excludes test IDs, run IDs, URLs, requirement wording and notes.",
    )
