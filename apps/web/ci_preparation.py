"""Prepare an inspectable comparison from separate local results in the workbench."""

from __future__ import annotations

import re
from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
from threading import Event

import streamlit as st
from pydantic import ValidationError

from apps.web.ci_comparison import CIStatusView, render_prepared_comparison
from apps.web.ci_discovery import attempt_url, render_ci_discovery
from apps.web.deferred_exports import ExportRenderer, deferred_ci_export
from scopeproof_core.github.discovery import AttemptPreview
from scopeproof_core.importers.ci_artifact import (
    MAX_CI_ARTIFACT_BYTES,
    inspect_ci_artifact,
    read_ci_artifact_member,
)
from scopeproof_core.importers.ci_attempt import ParsedCIAttempt, parse_ci_attempt
from scopeproof_core.reporting.ci_snapshot import (
    build_ci_status_snapshot,
    export_ci_status_snapshot_html,
)
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_history import AttemptHistory, attempt_history_gaps
from scopeproof_core.reviews.ci_preparation import (
    MAX_GUIDED_ATTEMPTS,
    CIPreparation,
    SuppliedAttempt,
    conflicting_assignments,
    prepare_ci_inputs,
    review_mapping_reuse,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    MAX_TESTS_PER_CRITERION,
    CIStatusRunReference,
    criterion_ci_statuses,
    github_actions_identity,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle

_EXPIRED = "Prepared results expired. Confirm the current files and mappings again."


def _show_archive_matches(
    digest: str | None, preview: AttemptPreview | None, source_url: str | None = None,
    *, run_id: str | None = None,
) -> None:
    if digest is None or preview is None or preview.files is None:
        return
    available = [a for a in preview.files.artifacts if a.sha256 and not a.expired]
    matches = sorted(a.id for a in available if a.sha256 == digest)
    if matches:
        ids = ", ".join(f"#{i}" for i in matches)
        run = preview.attempt
        try:
            citation = (
                github_actions_identity(source_url, include_subpaths=True, run_id=run_id)
                if source_url else None
            )
        except ValueError:
            # A partially entered URL is validated separately before confirmation.
            citation = None
        match = f"ZIP bytes match {ids} from GitHub run {run.id}."
        if citation and (
            citation[0].casefold() != run.repository.full_name.casefold()
            or citation[1] != str(run.id)
        ):
            st.warning(
                f"{match} The report cites GitHub run {citation[1]}. "
                "The run or repository differs. Check the selected report before confirming."
            )
        elif citation and citation[2] is not None and citation[2] != run.run_attempt:
            st.warning(
                f"{match} The report cites attempt {citation[2]}. "
                f"You inspected attempt {run.run_attempt}. "
                "Check which attempt produced the report before confirming."
            )
        elif source_url and not citation:
            st.caption(f"{match} Verify the report source separately using the supplied link.")
        else:
            st.success(match)
        st.caption("The match covers the ZIP only. Check the attempt and tested commit separately.")
    elif available:
        st.caption(
            f"No matching SHA-256 among the visible artifacts for run {preview.attempt.id}. "
            "Check the original ZIP and run before using the file."
        )


def read_attempt(
    label: str, key: str, uploads: list[tuple[BytesIO, bytes]], inspection: AttemptPreview | None,
) -> tuple[SuppliedAttempt, ParsedCIAttempt, str] | None:
    uploaded = st.file_uploader(
        f"{label} results", type=["xml", "json", "zip"], key=key,
        max_upload_size=MAX_CI_ARTIFACT_BYTES // 2**20,
        help="Choose a JUnit XML, one-run JSON, or a ZIP containing only XML or JSON reports.",
    )
    if uploaded is None:
        return None
    payload = uploaded.getvalue()
    uploads.append((uploaded, payload))
    identity = ""
    digest = None
    if uploaded.name.lower().endswith(".zip"):
        archive = inspect_ci_artifact(payload)
        digest = archive.archive_sha256
        member = st.selectbox(
            f"{label} report in ZIP", archive.members, index=None,
            placeholder="Choose one report for this attempt",
            key=f"{key}_member_{archive.archive_sha256}",
        )
        if member is None:
            _show_archive_matches(digest, inspection)
            st.info("Select the file produced by this attempt. Other files stay out of the review.")
            return None
        payload = read_ci_artifact_member(payload, member)
        # Bind the source fields and mapping confirmation even for byte-identical members.
        with st.expander(f"{label} ZIP and report fingerprints"):
            st.text(f"ZIP SHA-256 · {archive.archive_sha256}")
            st.text(f"{member} · SHA-256 {sha256(payload).hexdigest()}")
            expected = st.text_input(
                f"{label} expected ZIP SHA-256 (optional)", key=f"{key}_expected_zip",
                max_chars=80, help="Paste the digest from the original artifact record.",
            ).strip().lower()
        if expected:
            if not re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", expected):
                raise ValueError("Enter 64 hexadecimal digits, optionally prefixed by sha256:.")
            if expected.removeprefix("sha256:") != archive.archive_sha256:
                raise ValueError(
                    f"{label} ZIP does not match the expected SHA-256. "
                    "Check the download and the original artifact record."
                )
            st.success(f"{label} ZIP matches the supplied SHA-256.")
        identity = sha256(f"{archive.archive_sha256}:{member}:{expected}".encode()).hexdigest()
    preview = parse_ci_attempt(payload)
    identity = identity or preview.artifact_sha256
    if preview.format == "constructed":
        st.caption("Constructed walkthrough data. The run link is illustrative.")
    if preview.format != "junit":
        _show_archive_matches(digest, inspection, preview.source_url, run_id=preview.run_id)
        st.text(f"{preview.run_id} · {preview.head_sha}\n{preview.source_url}")
        return SuppliedAttempt(payload=payload), preview, identity

    st.caption(
        "JUnit does not prove where the tests ran. Copy the actual tested commit and the "
        "attempt URL from CI. A pull request workflow may have tested a merge commit."
    )
    key = f"{key}_{identity}"
    inspected = inspection.attempt if inspection else None
    if inspected is not None and inspected.run_attempt <= 999999 and st.button(
        f"Copy run {inspected.id} · attempt {inspected.run_attempt} to {label.lower()} results",
        key=f"{key}_copy_{inspected.id}_{inspected.run_attempt}",
        help="Replace the run ID, attempt number and URL. Re-enter the commit tested by CI.",
    ):
        st.session_state.update({
            f"{key}_run": str(inspected.id),
            f"{key}_num": inspected.run_attempt,
            f"{key}_source": attempt_url(inspected),
            f"{key}_head": "",
        })
    run_id = st.text_input(f"{label} run ID", key=f"{key}_run", max_chars=140).strip()
    number = st.number_input(
        f"{label} attempt number", min_value=1, max_value=999999, value=None, key=f"{key}_num",
    )
    head = st.text_input(f"{label} tested commit", key=f"{key}_head").strip()
    source = st.text_input(f"{label} HTTPS attempt URL", key=f"{key}_source").strip()
    if not (run_id and number and head and source):
        _show_archive_matches(digest, inspection, source)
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
    _show_archive_matches(digest, inspection, reference.source_url)
    return SuppliedAttempt(
        payload=payload, reference=reference, attempt_number=number,
    ), preview, identity


def group_junit_tests(
    bundle: ReviewBundle, key: str, reported: set[str], mapping: dict[str, list[str]],
    *, frozen: dict[str, list[str]] | None = None,
) -> None:
    remaining = sorted(reported.difference(*mapping.values()))
    if not remaining or len(reported) < 2:
        return
    with st.expander(f"Map unmapped JUnit tests together · {len(remaining)} left"):
        query = st.text_input(
            "Filter unmapped test IDs", key=f"{key}_filter",
            help="Match part of a test ID. Leave blank to show all unassigned results.",
        ).strip().casefold()
        matches = [test for test in remaining if query in test.casefold()]
        if not matches:
            st.caption("No unmapped tests match this filter.")
            return
        st.dataframe([{"Test to assign": test} for test in matches], hide_index=True)
        labels = {c.criterion_id: f"{c.criterion_id} · {c.text}" for c in bundle.criteria}
        target = st.selectbox(
            "Destination requirement", list(labels), index=None, format_func=labels.get,
            key=f"{key}_destination", placeholder="Choose a confirmed requirement",
        )
        if target is None:
            return
        selected = sorted(mapping.get(target, []) + matches)
        existing = len(frozen.get(target, [])) if frozen else 0
        if existing + len(selected) > MAX_TESTS_PER_CRITERION:
            st.warning(
                "Filter to a smaller group. Each requirement allows up to "
                f"{MAX_TESTS_PER_CRITERION} tests."
            )
            return

        def assign_group() -> None:
            st.session_state[f"{key}_map_{target}"] = selected
            st.session_state[f"{key}_destination"] = None
            st.session_state[f"{key}_filter"] = ""

        st.button(
            f"Assign {len(matches)} shown to {target}", key=f"{key}_assign",
            on_click=assign_group,
            help="Add only the listed tests. Review all mappings before confirming.",
        )


def _attempt_label(index: int) -> str:
    return ("Initial", "Rerun")[index] if index < 2 else f"Rerun {index}"


def _assignment_columns(assignments: tuple[tuple[str, ...], ...]) -> dict[str, str]:
    return {
        _attempt_label(i) + " requirements": ", ".join(cids) or "Not supplied"
        for i, cids in enumerate(assignments)
    }


def _mapping_preview(
    bundle: ReviewBundle, attempts: list[ParsedCIAttempt], key: str,
    uploads: list[tuple[BytesIO, bytes]],
) -> tuple[dict[str, list[str]], bytes | None]:
    st.markdown("**2 · Match tests to confirmed requirements**")
    suggestions = [attempt.suggested_mappings for attempt in attempts]
    template = None
    conflicts = {}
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
        key += sha256(template).hexdigest()
        st.caption("Only mappings are suggested. Previous outcomes and decisions are excluded.")
        differences = review_mapping_reuse(previous, attempts)
        changed = {item.test_id for item in differences if item.changed}
        suggestions = [{
            cid: [test for test in tests if test not in changed]
            for cid, tests in previous.expected_tests.items()
        }]
        if changed:
            st.warning(
                f"Test IDs with conflicting assignments · {len(changed)}. "
                "Choose the correct requirements for those tests before confirming."
            )
        if differences:
            st.markdown("**Check changes before reusing mappings**")
            st.caption(
                "New or reassigned tests need a selection. Missing and skipped checks stay "
                "visible. A new ID cannot replace an earlier test automatically."
            )
            observations = {
                "missing": "No result", "skipped": "Explicitly skipped", "reported": "Reported",
            }
            st.dataframe([
                {
                    "Test ID": item.test_id,
                    "Mapping": (
                        "New" if not item.previous else "Changed" if item.changed else "Same"
                    ),
                    "Results in uploads": observations[item.observation],
                    "Previous requirements": ", ".join(item.previous) or "None",
                    **_assignment_columns(item.assignments),
                }
                for item in differences
            ], hide_index=True)
    elif len(suggestions) > 1 and (conflicts := conflicting_assignments(*suggestions)):
        st.markdown("**Check conflicting requirement links**")
        st.dataframe([
            {"Test ID": test, **_assignment_columns(assignments)}
            for test, assignments in conflicts.items()
        ], hide_index=True)
    tests = sorted(
        {test for attempt in attempts for test in attempt.outcomes}
        | {test for a in attempts for ids in a.suggested_mappings.values() for test in ids}
        | {test for suggestion in suggestions for ids in suggestion.values() for test in ids}
    )
    rows = []
    for test in tests:
        row = {"Test": test}
        for position, attempt in enumerate(attempts):
            label = _attempt_label(position)
            row[label] = CI_STATUS_LABELS.get(attempt.outcomes.get(test, ""), "No result")
        rows.append(row)
    st.dataframe(rows, hide_index=True)
    for attempt in attempts:
        for test, detail in attempt.failure_details.items():
            st.text(f"{attempt.run_id} · {test}\n{detail}")
    group = st.container()
    mapping = {}
    for criterion in bundle.criteria:
        cid = criterion.criterion_id
        st.text(f"{cid} · {criterion.text}")
        candidates = [sorted(s[cid]) for s in suggestions if cid in s]
        first = candidates[0] if candidates else []
        different = any(candidate != first for candidate in candidates[1:])
        default = [] if different else [test for test in first if test not in conflicts]
        if different or default != first:
            st.warning(f"Mappings for {cid} differ. Select the correct tests explicitly.")
        selected = st.multiselect(
            f"Tests for {cid}", tests, default=default,
            key=f"{key}_map_{cid}",
        )
        if selected:
            mapping[cid] = sorted(selected)
    if all(attempt.format == "junit" for attempt in attempts):
        with group:
            reported = {test for attempt in attempts for test in attempt.outcomes}
            group_junit_tests(bundle, key, reported, mapping)
    return mapping, template


def render_ci_preparation(
    bundle: ReviewBundle, *, widget_suffix: str,
    prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool,
) -> CIStatusView | None:
    """Keep uploads in this session. Each rerun must revoke old download leases first."""
    # Keep attempt widgets mounted while a reviewer edits a note. Hiding them on a
    # transient draft destroys Streamlit upload state. Exports still require fresh authority.
    inspected = (
        render_ci_discovery(bundle, widget_suffix=widget_suffix)
        if prepare_download is not None else None
    )
    key = f"guide_{widget_suffix}_{bundle.criteria_revision_number}"
    st.markdown("**1 · Choose the original results and any targeted rerun**")
    st.caption(
        "Use JUnit XML or single-run JSON up to 1 MiB per report. For a ZIP containing "
        "only reports, select one file per attempt (32 entries and 4 MiB total at most). "
        "For the constructed Build B walkthrough use B-ci.json and B-targeted-ci.json. "
        "Keep the original files. Downloads contain normalized results, not the raw logs."
    )
    uploads: list[tuple[BytesIO, bytes]] = []
    try:
        first = read_attempt("Initial", key + "_first", uploads, inspected)
        if first is None:
            return None
        first[0].bind(bundle)
        selected = [first]
        if st.checkbox("Include a targeted rerun", key=f"{key}_retry"):
            second = read_attempt("Rerun", key + "_second", uploads, inspected)
            if second is None:
                return None
            second[0].bind(bundle)
            selected.append(second)
            extra = st.number_input(
                "Additional reruns", min_value=0, max_value=MAX_GUIDED_ATTEMPTS - 2,
                value=0, key=f"{key}_extra_count",
                help="Include more attempts for the same commit, in order. "
                     "Changing the selection requires fresh confirmation.",
            )
            for position in range(2, 2 + extra):
                attempt = read_attempt(
                    f"Rerun {position}", f"{key}_extra_{position}", uploads, inspected,
                )
                if attempt is None:
                    return None
                attempt[0].bind(bundle)
                selected.append(attempt)
            if extra:
                st.caption(
                    f"Compare the initial upload with all {len(selected)} supplied attempts. "
                    "A later pass cannot erase an earlier failure."
                )
        attempts = [item[1] for item in selected]
        mapping_key = key + "".join(item[2] for item in selected)
        mapping, template = _mapping_preview(bundle, attempts, mapping_key, uploads)
        prepared = prepare_ci_inputs(
            bundle, first[0], selected[1][0] if len(selected) > 1 else None,
            expected_tests=mapping, mapping_source=template,
            additional_reruns=tuple(item[0] for item in selected[2:]),
        )
        return confirm_preparation(
            bundle, prepared, uploads, mapping_key=mapping_key, prepare_download=prepare_download,
            review_saved=review_saved,
        )
    except ValidationError:
        st.error("Check the file size, source information and selected mappings.")
        return None
    except (OSError, ValueError) as error:
        st.error(str(error))
        return None


def confirm_preparation(
    bundle: ReviewBundle, prepared: CIPreparation, uploads: list[tuple[BytesIO, bytes]], *,
    mapping_key: str, prepare_download: Callable[[ExportRenderer], Callable[[], str]] | None,
    review_saved: bool,
) -> CIStatusView | None:
    """Confirm the exact preview and bind downloads to every input, including a resumed file."""
    manifest = load_ci_status_manifest(prepared.combined)
    statuses = criterion_ci_statuses(bundle, manifest)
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
            key=f"{mapping_key}_{name}", mime="application/octet-stream", on_click="ignore",
        )

    if prepared.initial != prepared.combined:
        comparison = compare_ci_status(bundle, prepared.initial, prepared.combined)
        view = render_prepared_comparison(
            comparison, current, prepare_download, review_saved=review_saved,
        )
    else:
        view = CIStatusView(
            statuses,
            history=AttemptHistory(gaps=attempt_history_gaps(manifest, bundle.review.head_sha)),
        )

        def snapshot(authoritative: ReviewBundle) -> str:
            return export_ci_status_snapshot_html(build_ci_status_snapshot(
                authoritative, manifest, manifest_payload=prepared.combined, source="manual-upload",
            ))
        download("Download CI snapshot", "snapshot.html", snapshot)
    download("Download prepared manifest", "manifest.json", lambda _: prepared.combined.decode())
    return view
