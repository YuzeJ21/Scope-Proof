"""Check optional run reports and link sources for this session only."""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
from typing import NamedTuple

import streamlit as st

from apps.web.ci_note import SelectedArchive, invalidate_note_evidence, render_mapping_changes
from apps.web.ci_source import UploadedCase, inspect_test_source, mapped_source_cases
from scopeproof_core.importers.ci_artifact import (
    MAX_CI_ARTIFACT_BYTES,
    MAX_JUNIT_RECEIPT_BYTES,
    inspect_ci_artifact,
)
from scopeproof_core.importers.ci_attempt import is_opaque_junit_id
from scopeproof_core.reporting.ci_snapshot import ZipSourceWarnings, shared_zip_sources
from scopeproof_core.reviews.ci_comparison import CIStatusComparison
from scopeproof_core.reviews.ci_history import selected_report_manifest
from scopeproof_core.reviews.ci_preparation import (
    MAX_GUIDED_ATTEMPTS,
    MAX_JOB_SUMMARY_CHARS,
    compare_supplied_links,
    saved_github_attempt,
)
from scopeproof_core.reviews.ci_report_check import (
    check_ci_report,
    report_expectations,
    report_targets,
)
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    MappingAudit,
    MappingChange,
    ReportFingerprints,
    changed_links_sha256,
    identical_report_warnings,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle


def job_summary_input(label: str, key: str) -> str:
    return st.text_area(
        f"{label} job summary", key=f"{key}_summary", max_chars=MAX_JOB_SUMMARY_CHARS + 1,
        placeholder=(
            "PR head tested · …\nAttempt · …\nZIP SHA-256 · …\nArtifact ID · …\n"
            "JUnit XML SHA-256 · …"
        ),
        on_change=invalidate_note_evidence,
        help="Paste only the public input lines. Leave out logs, credentials and notes.",
    )


def record_artifact_claim(
    claims: list[tuple[str, int, str, str]], label: str, artifact: int, run_id: str, digest: str,
) -> None:
    # All summaries here already cite the reviewed repository. Reports can
    # share an archive, but its ID must identify one run and one ZIP.
    for prior, claimed, run, archive in claims:
        if claimed == artifact and (run != run_id or archive != digest):
            conflict = "different runs" if run != run_id else "different ZIPs"
            raise ValueError(
                f"GitHub artifact #{artifact} appears in both the {prior} and {label} "
                f"summaries for {conflict}. Check both summaries and original downloads."
            )
    claims.append((label, artifact, run_id, digest))


class SourceMismatch(NamedTuple):
    """Include the check identity in transient queue and draft fingerprints."""

    run: str
    check_digest: str
    outcome_criteria: tuple[str, ...]
    file_criteria: tuple[str, ...]
    files: tuple[str, ...]


@dataclass(frozen=True)
class PendingSources:
    """Transient pointers to differing sources. Never used as accepted attachments."""

    mismatches: tuple[SourceMismatch, ...] = ()

    @property
    def warning(self) -> str:
        warnings = []
        for label, ids in (
            ("Attached outcomes", {cid for row in self.mismatches for cid in row.outcome_criteria}),
            ("File hashes", {cid for row in self.mismatches for cid in row.file_criteria}),
        ):
            if ids:
                summary = ", ".join(sorted(ids)[:5])
                if len(ids) > 5:
                    summary += f" and {len(ids) - 5} more"
                warnings.append(f"{label} differ for {summary}.")
        if warnings:
            warnings.append("Check the report under Verification.")
        return " ".join(warnings)

    def runs_for(self, criterion_id: str) -> tuple[str, ...]:
        return tuple(row.run for row in self.mismatches if criterion_id in row.outcome_criteria)

    def hash_warnings_for(self, criterion_id: str) -> tuple[str, ...]:
        return tuple(
            f"{row.run} · {label} SHA-256 mismatch. Check the file under Verification."
            for row in self.mismatches if criterion_id in row.file_criteria for label in row.files
        )


@dataclass(frozen=True)
class CheckedArchives:
    """Current-input ZIP evidence for this render. Only the validated warnings may be exported."""

    selected: tuple[SelectedArchive, ...] = ()
    warnings: tuple[str, ...] = ()
    checks: frozenset[str] = frozenset()
    export: ZipSourceWarnings | None = None
    summary_artifacts: tuple[tuple[str, int, str, str], ...] = ()
    zip_sizes: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class ReattachedLinks:
    audit: MappingAudit | None = None
    uploads: tuple[tuple[BytesIO, bytes], ...] = ()
    fingerprints: ReportFingerprints | None = None
    uploaded_cases: tuple[UploadedCase, ...] = ()
    archives: CheckedArchives = CheckedArchives()

    @property
    def changes(self) -> tuple[MappingChange, ...]:
        return self.audit.changes if self.audit else ()

    def require_current(self) -> None:
        if any(upload.getvalue() != raw for upload, raw in self.uploads):
            raise ValueError("The supplied reports or link sources changed.")


def _prior_xml_digest(key: str, run_id: str) -> str | None:
    return st.text_input(
        f"Prior original XML SHA-256 for {run_id} (optional)",
        key=key + "_original_digest", max_chars=80,
        help="Use the XML digest recorded before stripping diagnostics.",
        on_change=invalidate_note_evidence,
    ).strip() or None


def _show_matching_paths(raw: bytes, digest: str, *, original_xml: bool) -> None:
    try:
        matching = inspect_ci_artifact(
            raw, expected_original_xml_sha256=digest if original_xml else None,
            expected_report_sha256=None if original_xml else digest,
        )
    except ValueError as error:
        st.caption(str(error))
    else:
        kind = "XML" if original_xml else "report"
        st.caption(
            f"These paths match the prior {kind} digest. Check which file the job produced "
            "and choose the intended member."
        )
        st.text("\n".join(matching.members))


def _check_reports(
    bundle: ReviewBundle, current: bytes, prefix: str, comparison: CIStatusComparison | None,
) -> ReattachedLinks | PendingSources:
    if not st.checkbox(
        "Check saved run reports", key=prefix + "_check", on_change=invalidate_note_evidence,
        help="Compare XML, JSON or a report in a ZIP with saved results and prior hashes.",
    ):
        return ReattachedLinks()
    previous = comparison.previous_manifest if comparison else None
    select_previous = False
    if comparison:
        select_previous = st.radio(
            "Report input", ("Current input", "Previous input"), horizontal=True,
            key=prefix + "_side", on_change=invalidate_note_evidence,
            help="Switching inputs clears selected files and hashes, even for the same run ID.",
        ) == "Previous input"
        prefix += "_" + comparison.previous_sha256
    if select_previous:
        prefix += "_previous"
        st.caption(
            "Previous input only. This inspection stays here. Downloads and decision notes "
            "use the saved comparison without attaching these reports to current results."
        )
    current_manifest = load_ci_status_manifest(current)
    manifest = selected_report_manifest(
        current_manifest, previous, select_previous=select_previous,
    )
    targets = {row.run_id: row for row in report_targets(
        bundle, current_manifest, previous=previous, select_previous=select_previous,
    )}
    st.caption(
        "Match the saved ID and commit to the original report. "
        "A test count includes skips and does not verify execution."
    )
    st.dataframe([
        {
            "Saved report ID": row.run_id, "Requirements": ", ".join(row.criteria) or "None",
            "Reported tests": row.test_count, "Before attaching": row.problem or "Choose a report",
            "GitHub Actions link": row.github_link, "Reported commit": row.head_sha,
        }
        for row in targets.values()
    ], hide_index=True)
    eligible = [
        run for run in manifest.runs if run.head_sha == bundle.review.head_sha and run.outcomes
    ]
    selected = st.multiselect(
        "Runs to check", [r.run_id for r in eligible], max_selections=MAX_GUIDED_ATTEMPTS,
        key=prefix + "_runs", on_change=invalidate_note_evidence,
    )
    if not selected:
        st.caption("Choose a run with results on this commit or clear the check to resume.")
        return PendingSources()
    reports = []
    uploads = []
    matched = []
    zip_sizes = {}
    mismatches = []
    claims = []
    for run in eligible:
        if run.run_id not in selected:
            continue
        if problem := targets[run.run_id].problem:
            st.error(f"{run.run_id} · {problem} Check the manifest before attaching a report.")
            continue
        key = prefix + "_" + sha256(run.run_id.encode()).hexdigest()
        st.text(f"{run.run_id} · {run.head_sha}")
        st.text(run.source_url)
        file = st.file_uploader(
            f"Report for {run.run_id}", type=["xml", "json", "zip"],
            max_upload_size=MAX_CI_ARTIFACT_BYTES // 2**20,
            help="Reports up to 1 MiB, or report-only ZIPs up to 4 MiB. "
                 "Keep private originals local and use prepared XML for sharing.",
            key=key + "_file", on_change=invalidate_note_evidence,
        )
        expected = st.text_input(
            f"Prior report SHA-256 for {run.run_id} (optional)", key=key + "_digest",
            help="Copy the report hash from the earlier HTML. ZIP and manifest hashes differ.",
            on_change=invalidate_note_evidence,
        ).strip()
        # Expected hashes belong to this saved run. Keep them mounted when changing
        # uploads or members, even while the new file cannot satisfy the check.
        zipped = file is not None and file.name.lower().endswith(".zip")
        prior_zip = None
        if zipped or st.session_state.get(key + "_zip_hash"):
            prior_zip = st.text_input(
                f"Prior ZIP SHA-256 for {run.run_id} (optional)", key=key + "_zip_hash",
                max_chars=80, help="Use the original artifact digest from CI.",
                on_change=invalidate_note_evidence,
            ).strip() or None
        opaque_run = all(is_opaque_junit_id(test) for test in run.outcomes)
        receipt = None
        if all(test.startswith("junit.") for test in run.outcomes) and st.checkbox(
            f"Use JUnit preparation receipt for {run.run_id}", key=key + "_use_receipt",
            help="Rebuild the report in memory using the naming mode in the receipt. "
                 "This checks file hashes only. Verify the job and commit separately.",
            on_change=invalidate_note_evidence,
        ):
            receipt = st.text_area(
                f"Preparation receipt for {run.run_id} (JSON)", key=key + "_receipt",
                placeholder="Paste the JSON from the workbench receipt or "
                            "prepare-junit-report --show-fingerprints",
                max_chars=MAX_JUNIT_RECEIPT_BYTES + 1, on_change=invalidate_note_evidence,
            )
        keep_original = (opaque_run and receipt is None) or bool(
            st.session_state.get(key + "_original_digest")
        )
        prior_xml = _prior_xml_digest(key, run.run_id) if keep_original else None
        attempt = saved_github_attempt(run, bundle.review.repository)
        summary = None
        if attempt and st.checkbox(
            f"Check GitHub job summary for {run.run_id}", key=key + "_check_summary",
            help="Check the five example fields against this saved attempt and the original ZIP. "
                 "Verify the producing job and artifact ID separately.",
            on_change=invalidate_note_evidence,
        ):
            summary = job_summary_input(run.run_id, key)
            if not zipped:
                st.info("Paste the five ScopeProof inputs and attach the original JUnit ZIP.")
                continue
        if file is None:
            continue
        if prior_zip and not zipped:
            st.info("Attach the original ZIP or clear the prior ZIP digest to check a plain file.")
            continue
        try:
            if file.size > (MAX_CI_ARTIFACT_BYTES if zipped else MAX_CI_STATUS_BYTES):
                raise ValueError("Choose a report up to 1 MiB or a ZIP up to 4 MiB.")
            raw = file.getvalue()
            member = None
            if zipped:
                archive = inspect_ci_artifact(raw)
                st.text(f"ZIP SHA-256 · {archive.archive_sha256}")
                member = st.selectbox(
                    f"Report in ZIP for {run.run_id}", archive.members, index=None,
                    key=f"{key}_member_{archive.archive_sha256}",
                    on_change=invalidate_note_evidence, placeholder="Choose the original report",
                )
                if member is None:
                    if any(value is not None and not value.strip() for value in (receipt, summary)):
                        continue
                    if receipt or summary or prior_xml or expected:
                        # Prefer the original XML when known. An earlier HTML
                        # report hash may describe a prepared file instead.
                        pins = report_expectations(
                            run, repository=bundle.review.repository, in_archive=True,
                            expected_sha256=expected or None, expected_archive_sha256=prior_zip,
                            expected_original_xml_sha256=prior_xml, job_summary=summary,
                            preparation_receipt=receipt.encode() if receipt else None,
                            rebuild_report=receipt is None and bool(prior_xml or summary),
                        )
                        if pins.archive_sha256 and pins.archive_sha256 != archive.archive_sha256:
                            raise ValueError("This ZIP differs from the supplied archive SHA-256.")
                        if lookup := pins.original_xml_sha256 or pins.report_sha256:
                            _show_matching_paths(
                                raw, lookup, original_xml=pins.original_xml_sha256 is not None,
                            )
                    continue
            rebuild = False
            if receipt is not None:
                if not receipt.strip():
                    st.info("Paste the preparation receipt or clear the receipt check.")
                    continue
            elif (member or file.name).lower().endswith(".xml"):
                binding = sha256(raw).hexdigest() + ":" + (member or "")
                mode = "opaque XML" if opaque_run else "XML with original names"
                rebuild = st.checkbox(
                    f"Rebuild {mode} for {run.run_id}",
                    key=key + "_rebuild_" + sha256(binding.encode()).hexdigest(),
                    help="Select only for the original XML used with prepare-junit-report. "
                         "Leave off for an already prepared report.",
                    on_change=invalidate_note_evidence,
                )
                if rebuild and not keep_original:
                    prior_xml = _prior_xml_digest(key, run.run_id)
            if prior_xml and not rebuild and receipt is None:
                st.info(
                    "Rebuild XML from the original file or clear its prior digest "
                    "to check a prepared report."
                )
                continue
            if summary is not None and not summary.strip():
                st.info("Paste the five ScopeProof inputs or clear the job summary check.")
                continue
            result = check_ci_report(
                bundle, current_manifest, run.run_id, raw, member=member,
                select_previous=select_previous,
                expected_archive_sha256=prior_zip, opaque_ids=rebuild and opaque_run,
                rebuild_report=rebuild and not opaque_run,
                preparation_receipt=receipt.encode() if receipt is not None else None,
                expected_original_xml_sha256=prior_xml,
                expected_sha256=expected or None, previous=previous, job_summary=summary,
            )
            if result.matches and attempt and result.reported_artifact_id and result.archive_sha256:
                record_artifact_claim(
                    claims, run.run_id, result.reported_artifact_id, attempt[0],
                    result.archive_sha256,
                )
        except OSError:
            st.error("Reattach the report to retry the check.")
            continue
        except ValueError as error:
            st.error(str(error))
            continue
        if result.original_xml_sha256:
            st.text(f"Original XML SHA-256 · {result.original_xml_sha256}")
        st.text(f"Report SHA-256 · {result.sha256}")
        if result.matches:
            st.text(result.summary)
            uploads.append((file, raw))
            reports.append(result.fingerprint())
            matched.append(result)
            if result.archive_sha256:
                zip_sizes[result.archive_sha256] = len(raw)
        else:
            st.warning(result.summary)
            lookup = result.expected_original_xml_sha256
            if not result.original_xml_sha256:
                lookup = result.expected_sha256
            if (
                zipped and lookup and "ZIP" not in result.hash_mismatches
                and lookup != (result.original_xml_sha256 or result.sha256)
            ):
                _show_matching_paths(
                    raw, lookup, original_xml=bool(summary or result.original_xml_sha256),
                )
            ids = {cid for row in result.differences for cid in row.positions}
            mismatches.append(SourceMismatch(
                run=f"Previous input · {run.run_id}" if select_previous else run.run_id,
                check_digest=sha256(result.model_dump_json().encode()).hexdigest(),
                outcome_criteria=tuple(sorted(ids)),
                file_criteria=targets[run.run_id].criteria if result.hash_mismatches else (),
                files=result.hash_mismatches,
            ))
            if result.differences:
                st.caption(
                    "Each # marks the test position under its requirement in the saved mapping. "
                    "XML cases count from 1 across suites in the attached file. "
                    "The saved run remains unchanged."
                )
                st.dataframe([
                    {
                        "Saved mapping": row.mapping_label,
                        "Saved run": row.saved_label,
                        "Attached report": row.supplied_label,
                        **({"XML case": f"#{row.xml_case}" if row.xml_case else "—"}
                           if result.junit else {}),
                    }
                    for row in result.differences
                ], hide_index=True)
        st.caption(result.boundary)
    if len(reports) != len(selected):
        st.caption("Resolve the selected checks or clear the option to resume downloads.")
        return PendingSources(tuple(mismatches))
    for warning in identical_report_warnings({row.run_id: row.sha256 for row in reports}):
        st.warning(warning)
    digest = sha256(current).hexdigest()
    if comparison and select_previous:
        digest = comparison.previous_sha256
    fingerprints = ReportFingerprints(manifest_sha256=digest, reports=tuple(reports))
    cases = mapped_source_cases(bundle, manifest.expected_tests, matched)
    if cases:
        identity = sha256(fingerprints.model_dump_json().encode()).hexdigest()
        inspect_test_source(
            bundle, [case.test_id for case in cases], key=prefix + identity, uploaded=cases,
        )
    archives = tuple(
        SelectedArchive(
            row.run_id, row.archive_sha256, row.reported_artifact_id,
            xml_checked=row.reported_artifact_id is not None,
        )
        for row in matched if row.archive_sha256
    )
    shared = shared_zip_sources(
        manifest, {a.run_id: a.sha256 for a in archives}, select_previous=select_previous,
    )
    checks = frozenset(a.run_id for a in archives if a.sha256 in shared)
    for warning in shared.values():
        st.warning(warning)
    if select_previous:
        # Guard download expiry without supplying historical evidence to current-only consumers.
        return ReattachedLinks(uploads=tuple(uploads))
    st.caption(
        "HTML includes the checked report hashes. ZIP hashes, member paths and original XML "
        "hashes for rebuilt reports stay here. JSON and saved decisions stay unchanged."
    )
    export = None
    if shared:
        export = ZipSourceWarnings(
            review_id=bundle.review.review_id, repository=bundle.review.repository,
            head_sha=bundle.review.head_sha, checked_at=None, notices=(),
            reports_sha256=sha256(fingerprints.model_dump_json().encode()).hexdigest(),
            report_zips=tuple((a.run_id, a.sha256) for a in archives if a.run_id in checks),
        )
    return ReattachedLinks(
        uploads=tuple(uploads), fingerprints=fingerprints, uploaded_cases=cases,
        archives=CheckedArchives(
            archives, tuple(shared.values()), checks, export, tuple(claims),
            zip_sizes=tuple(zip_sizes.items()),
        ),
    )


def render_link_sources(
    bundle: ReviewBundle, current: bytes, *, key: str, comparison: CIStatusComparison | None = None,
) -> ReattachedLinks | PendingSources:
    """Keep absent sources optional. Never export a partial or rejected selection."""
    reviewer = st.session_state.get("decision_reviewer", "").strip()
    scope = (key, bundle.criteria_revision_number, reviewer, sha256(current).hexdigest())
    prefix = "ci_links_" + sha256(repr(scope).encode()).hexdigest()
    checked = _check_reports(bundle, current, prefix, comparison)
    if not st.checkbox(
        "Compare supplied test links", key=prefix, on_change=invalidate_note_evidence,
        help="Recheck a changed links fingerprint or inspect the assignments in source reports.",
    ):
        return checked
    st.caption(
        "Check current input links using their source reports or a mapping template. "
        "These files stay in this session. They cannot add results or change a decision."
    )
    reports = st.file_uploader(
        "Single-run link reports", type=["json"], accept_multiple_files=True,
        max_upload_size=1, key=prefix + "_reports", on_change=invalidate_note_evidence,
        help=f"Up to {MAX_GUIDED_ATTEMPTS} JSON reports matching separate current runs.",
    )
    template = st.file_uploader(
        "Mapping template for link comparison", type=["json"], max_upload_size=1,
        key=prefix + "_template", on_change=invalidate_note_evidence,
        help="Only its assignments are used. Results from the template are ignored.",
    )
    if isinstance(checked, PendingSources):
        return checked
    if not reports and template is None:
        st.caption("Attach a source or clear this option to resume CI downloads and note checks.")
        return PendingSources()
    if len(reports) > MAX_GUIDED_ATTEMPTS:
        st.error(f"Choose at most {MAX_GUIDED_ATTEMPTS} reports.")
        return PendingSources()
    files = [*reports, template] if template is not None else reports
    try:
        if any(file.size > MAX_CI_STATUS_BYTES for file in files):
            raise ValueError
        uploads = tuple((file, file.getvalue()) for file in files)
        audit = compare_supplied_links(
            bundle, current, tuple(raw for _, raw in uploads[:len(reports)]),
            mapping_source=uploads[-1][1] if template is not None else None,
            report_fingerprints=checked.fingerprints,
        )
    except (OSError, ValueError):
        st.error(
            "Check the link sources. Each report must match a separate current run, commit, "
            "URL and outcomes. Use a template for the same PR and confirmed criteria. "
            "Every declared test must appear in the current manifest. "
            "Use the same file when checking a run and its links."
        )
        return PendingSources()
    if audit:
        render_mapping_changes(audit.changes)
        st.text(f"Changed links SHA-256 · {changed_links_sha256(audit.changes)}")
        st.caption("HTML includes these differences. Keep the source files separately from JSON.")
    else:
        st.caption("No link differences in the supplied sources. Execution was not verified.")
    return replace(checked, audit=audit, uploads=uploads + checked.uploads)
