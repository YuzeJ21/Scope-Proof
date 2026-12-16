"""Prepare an inspectable comparison from separate local results in the workbench."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
from threading import Event

import streamlit as st
from pydantic import ValidationError

from apps.web.ci_comparison import render_prepared_comparison
from apps.web.ci_discovery import render_ci_discovery
from apps.web.deferred_exports import ExportRenderer, deferred_ci_export
from scopeproof_core.importers.ci_attempt import ParsedCIAttempt, parse_ci_attempt
from scopeproof_core.reporting.ci_snapshot import (
    build_ci_status_snapshot,
    export_ci_status_snapshot_html,
)
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_preparation import SuppliedAttempt, prepare_ci_inputs
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    CIStatusRunReference,
    CriterionCIStatus,
    criterion_ci_statuses,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle

_EXPIRED = "Prepared results expired. Confirm the current files and mappings again."


def _read_attempt(
    label: str, key: str, uploads: list[tuple[BytesIO, bytes]],
) -> tuple[SuppliedAttempt, ParsedCIAttempt] | None:
    uploaded = st.file_uploader(
        f"{label} results", type=["xml", "json"], key=key, max_upload_size=1,
        help="JUnit XML, a single-run ScopeProof manifest or an original walkthrough run.",
    )
    if uploaded is None:
        return None
    payload = uploaded.getvalue()
    preview = parse_ci_attempt(payload)
    uploads.append((uploaded, payload))
    if preview.format == "constructed":
        st.caption("Constructed walkthrough data. The run link is illustrative.")
    if preview.format != "junit":
        st.text(f"{preview.run_id} · {preview.head_sha}\n{preview.source_url}")
        return SuppliedAttempt(payload=payload), preview

    st.caption(
        "JUnit does not prove where the tests ran. Copy the actual tested commit and the "
        "attempt URL from CI. A pull request workflow may have tested a merge commit."
    )
    key = f"{key}_{preview.artifact_sha256}"
    run_id = st.text_input(f"{label} run ID", key=f"{key}_run", max_chars=140).strip()
    number = st.number_input(
        f"{label} attempt number", min_value=1, max_value=999999, value=None, key=f"{key}_num",
    )
    head = st.text_input(f"{label} tested commit", key=f"{key}_head").strip()
    source = st.text_input(f"{label} HTTPS attempt URL", key=f"{key}_source").strip()
    if not (run_id and number and head and source):
        st.info("All four source fields are required for this attempt.")
        return None
    try:
        reference = CIStatusRunReference(
            run_id=run_id, head_sha=head, source_url=source,
        )
    except ValidationError:
        raise ValueError(
            "Use a simple run ID, a full 40-character lowercase commit SHA and a valid "
            "HTTPS URL without embedded credentials."
        ) from None
    return SuppliedAttempt(
        payload=payload, reference=reference, attempt_number=number,
    ), preview


def _mapping_preview(
    bundle: ReviewBundle, attempts: list[ParsedCIAttempt], key: str,
    uploads: list[tuple[BytesIO, bytes]],
) -> tuple[dict[str, list[str]], bytes | None]:
    st.markdown("**2 · Match tests to confirmed requirements**")
    suggestions = [attempt.suggested_mappings for attempt in attempts]
    template = None
    if st.checkbox("Reuse mappings from a prepared manifest", key=f"{key}_reuse"):
        source = st.file_uploader(
            "Previous mappings", type=["json"], max_upload_size=1, key=f"{key}_mapping_file",
        )
        if source is None:
            raise ValueError("Choose a prepared manifest or turn off mapping reuse.")
        template = source.getvalue()
        uploads.append((source, template))
        try:
            previous = load_ci_status_manifest(template)
            criterion_ci_statuses(bundle, previous)
        except ValueError:
            raise ValueError("Use a manifest for the same PR and confirmed criteria.") from None
        suggestions = [previous.expected_tests]
        key += sha256(template).hexdigest()
        st.caption("Only mappings are suggested. Previous outcomes and decisions are excluded.")
    tests = sorted(
        {test for attempt in attempts for test in attempt.outcomes}
        | {test for a in attempts for ids in a.suggested_mappings.values() for test in ids}
        | {test for suggestion in suggestions for ids in suggestion.values() for test in ids}
    )
    rows = []
    for test in tests:
        row = {"Test": test}
        for label, attempt in zip(("Initial", "Rerun"), attempts, strict=False):
            row[label] = CI_STATUS_LABELS.get(attempt.outcomes.get(test, ""), "No result")
        rows.append(row)
    st.dataframe(rows, hide_index=True)
    for attempt in attempts:
        for test, detail in attempt.failure_details.items():
            st.text(f"{attempt.run_id} · {test}\n{detail}")
    mapping = {}
    for criterion in bundle.criteria:
        cid = criterion.criterion_id
        st.text(f"{cid} · {criterion.text}")
        defaults = [sorted(s[cid]) for s in suggestions if cid in s]
        if len(defaults) > 1 and defaults[0] != defaults[1]:
            defaults = []
            st.warning(f"Mappings for {cid} differ. Select the correct tests explicitly.")
        selected = st.multiselect(
            f"Tests for {cid}", tests, default=defaults[0] if defaults else [],
            key=f"{key}_map_{cid}",
        )
        if selected:
            mapping[cid] = sorted(selected)
    return mapping, template


def render_ci_preparation(
    bundle: ReviewBundle, *, widget_suffix: str,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool,
) -> list[CriterionCIStatus] | None:
    """Keep uploads in this session. Each rerun must revoke old download leases first."""
    # Keep attempt widgets mounted while a reviewer edits a note. Hiding them on a
    # transient draft destroys Streamlit upload state. Exports still require fresh authority.
    if prepare_download is not None:
        render_ci_discovery(bundle, widget_suffix=widget_suffix)
    key = f"guide_{widget_suffix}_{bundle.criteria_revision_number}"
    st.markdown("**1 · Choose the original results and any targeted rerun**")
    st.caption(
        "Use separate JUnit XML or single-run JSON files, up to 1 MiB each. "
        "For the constructed Build B walkthrough use B-ci.json and B-targeted-ci.json. "
        "Keep the original files. Downloads contain normalized results, not the raw logs."
    )
    uploads: list[tuple[BytesIO, bytes]] = []
    try:
        first = _read_attempt("Initial", key + "_first", uploads)
        if first is None:
            return None
        first[0].bind(bundle)
        second = None
        if st.checkbox("Include a targeted rerun", key=f"{key}_retry"):
            second = _read_attempt("Rerun", key + "_second", uploads)
            if second is None:
                return None
            second[0].bind(bundle)
        attempts = [first[1]] + ([second[1]] if second else [])
        mapping_key = key + "".join(a.artifact_sha256 for a in attempts)
        mapping, template = _mapping_preview(bundle, attempts, mapping_key, uploads)
        prepared = prepare_ci_inputs(
            bundle, first[0], second[0] if second else None,
            expected_tests=mapping, mapping_source=template,
        )
        manifest = load_ci_status_manifest(prepared.combined)
        statuses = criterion_ci_statuses(bundle, manifest)
    except ValidationError:
        st.error("Check the file size, source information and selected mappings.")
        return None
    except (OSError, ValueError) as error:
        st.error(str(error))
        return None

    st.markdown("**3 · Confirm the preview**")
    for warning in prepared.warnings:
        st.warning(warning)
    st.caption(
        "Only the selected attempts are included. Conflicting passes and failures stay unknown. "
        "A skip cannot replace an observed pass or failure on this commit."
    )
    st.table([
        {
            "Requirement": item.criterion_id, "Preview": CI_STATUS_LABELS[item.status],
            "Supplying attempts": ", ".join(sorted(
                {run for test in item.tests for run in test.run_ids}
            )) or "No result",
        }
        for item in statuses
    ], hide_index=True)
    missing = [item.criterion_id for item in statuses if not item.tests]
    if missing:
        st.warning("No test mapping for " + ", ".join(missing) + ". These remain unknown.")
    if not st.checkbox(
        "I confirm the tested commit, selected attempts and test mappings for this review",
        key=f"{mapping_key}_confirm_{prepared.fingerprint}",
    ):
        return None

    if prepare_download is None:
        st.info("Resolve pending review changes before downloading a report.")
        return None

    def current(authoritative: ReviewBundle) -> None:
        if authoritative != bundle or any(file.getvalue() != raw for file, raw in uploads):
            raise ValueError(_EXPIRED)

    lease = Event()
    st.session_state["ci_snapshot_download_expired"] = lease

    def download(label: str, name: str, renderer: Callable[[ReviewBundle], str]) -> None:
        st.download_button(
            label, data=deferred_ci_export(
                prepare_download, renderer, require_inputs=current, lease=lease, message=_EXPIRED,
            ),
            file_name=f"scopeproof-pr-{bundle.review.pr_number}-{prepared.fingerprint[:12]}-{name}",
            key=f"{key}_{name}", mime="application/octet-stream", on_click="ignore",
        )

    if second:
        comparison = compare_ci_status(bundle, prepared.initial, prepared.combined)
        render_prepared_comparison(comparison, current, prepare_download, review_saved=review_saved)
    else:
        def snapshot(authoritative: ReviewBundle) -> str:
            return export_ci_status_snapshot_html(build_ci_status_snapshot(
                authoritative, manifest, manifest_payload=prepared.combined, source="manual-upload",
            ))
        download("Download CI snapshot", "snapshot.html", snapshot)
    download("Download prepared manifest", "manifest.json", lambda _: prepared.combined.decode())
    return statuses
