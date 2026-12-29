"""Compose supplied attempts without inferring execution, accepting tests or editing a review."""

from __future__ import annotations

import re
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scopeproof_core.importers.ci_attempt import ParsedCIAttempt, looks_like_junit, parse_ci_attempt
from scopeproof_core.reviews.ci_comparison import CIStatusComparison
from scopeproof_core.reviews.ci_history import (
    ActionsJob,
    AttemptSourceKey,
    attempt_history_gaps,
    attempt_source_key,
    changed_job_sources,
    numbered_attempt,
    source_link_warning,
)
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    MAX_GUIDED_ATTEMPTS,
    CIStatusManifest,
    CIStatusRun,
    CIStatusRunReference,
    MappingAudit,
    MappingChange,
    ReportFingerprint,
    ReportFingerprints,
    criteria_by_test,
    criterion_ci_statuses,
    github_actions_identity,
    identical_report_warnings,
    is_github_actions_host,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle, normalized_criteria_sha256

MAX_JOB_SUMMARY_CHARS = 2048


def github_attempt_link(url: str, repository: str) -> tuple[str, int] | None:
    """Recognize the canonical Actions attempt link for this reviewed repository only."""
    match = re.fullmatch(
        rf"https://github[.]com/{re.escape(repository)}/actions/runs/"
        r"([1-9][0-9]{0,18})/attempts/([1-9][0-9]{0,5})/?",
        url, flags=re.ASCII | re.IGNORECASE,
    )
    return (match[1], int(match[2])) if match else None


def github_numbered_job_link(url: str, repository: str) -> tuple[str, int, str] | None:
    """A parallel JUnit job must identify its attempt in the link itself."""
    prefix, marker, job = url.removesuffix("/").rpartition("/job/")
    if not marker or prefix.endswith("/") or not re.fullmatch(r"[1-9][0-9]{0,18}", job):
        return None
    attempt = github_attempt_link(prefix, repository)
    return (*attempt, job) if attempt else None


def parse_junit_job_summary(
    text: str, *, repository: str, head_sha: str, archive_sha256: str, job_url: str = "",
    xml_sha256: str | None = None,
) -> tuple[CIStatusRunReference, int]:
    """Keep the original pair for callers that only need the numbered attempt."""
    summary = read_junit_job_summary(
        text, repository=repository, head_sha=head_sha, archive_sha256=archive_sha256,
        job_url=job_url, xml_sha256=xml_sha256,
    )
    return summary.reference, summary.attempt_number


class JUnitJobSummary(BaseModel):
    """Local assertions only. A reported artifact cannot establish an execution."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    reference: CIStatusRunReference
    archive_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    attempt_number: int = Field(ge=1, le=999999)
    artifact_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    xml_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class JobSummaryHeadMismatch(ValueError):
    """A well-formed SHA can be compared with inspected metadata without echoing the input."""

    def __init__(self, reported: str):
        self.reported = reported
        super().__init__("The tested PR head differs from the reviewed commit. Check the checkout.")


class JobSummaryXMLMismatch(ValueError):
    """Expose a valid digest for a local lookup only after checking the source fields."""

    def __init__(self, expected: str):
        self.expected = expected
        super().__init__("The selected XML does not match the job summary.")


def read_junit_job_summary(
    text: str, *, repository: str, head_sha: str, archive_sha256: str, job_url: str = "",
    xml_sha256: str | None = None,
) -> JUnitJobSummary:
    """Check the example job's assertions, including summaries predating artifact IDs."""
    summary = _job_summary_claims(
        text, repository=repository, head_sha=head_sha, archive_sha256=archive_sha256,
        job_url=job_url,
    )
    if summary.xml_sha256 is not None and summary.xml_sha256 != xml_sha256:
        raise JobSummaryXMLMismatch(summary.xml_sha256)
    return summary


def job_summary_xml_digest(
    text: str, *, repository: str, head_sha: str, archive_sha256: str,
) -> str:
    """Return only the lookup key until the reviewer selects the report itself."""
    summary = _job_summary_claims(
        text, repository=repository, head_sha=head_sha, archive_sha256=archive_sha256, job_url="",
    )
    if summary.xml_sha256 is None:
        raise ValueError("No XML digest in this summary. Turn off lookup and select manually.")
    return summary.xml_sha256


def _job_summary_claims(
    text: str, *, repository: str, head_sha: str, archive_sha256: str, job_url: str,
) -> JUnitJobSummary:
    summary = _parse_job_summary(text, repository=repository, head_sha=head_sha, job_url=job_url)
    if summary.archive_sha256 != archive_sha256:
        raise ValueError("The job summary ZIP digest differs from the uploaded archive.")
    return summary


def saved_github_attempt(run: CIStatusRun, repository: str) -> tuple[str, int] | None:
    """Only an explicit attempt in the saved source can bind a new summary."""
    job = github_numbered_job_link(run.source_url, repository)
    return job[:2] if job else github_attempt_link(run.source_url, repository)


def saved_junit_summary(text: str, *, repository: str, run: CIStatusRun) -> JUnitJobSummary:
    """Read expected digests for a recheck. The summary cannot identify a parallel job."""
    summary = _parse_job_summary(text, repository=repository, head_sha=run.head_sha, job_url="")
    if saved_github_attempt(run, repository) != (summary.reference.run_id, summary.attempt_number):
        raise ValueError("Use the GitHub summary for the exact saved run and numbered attempt.")
    if summary.xml_sha256 is None or summary.artifact_id is None:
        raise ValueError("Use all five fields, including artifact ID and JUnit XML SHA-256.")
    return summary


def _parse_job_summary(
    text: str, *, repository: str, head_sha: str, job_url: str,
) -> JUnitJobSummary:
    invalid = "Paste only the ScopeProof inputs from one GitHub job summary."
    if len(text) > MAX_JOB_SUMMARY_CHARS:
        raise ValueError(invalid)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and lines[0] in {"ScopeProof inputs", "### ScopeProof inputs"}:
        lines = lines[1:]
    if len(lines) not in (3, 4, 5):
        raise ValueError(invalid)
    head, source, digest, *extra = [re.sub(r"^[-•*]\s+", "", line) for line in lines]
    artifact_id = None
    if extra:
        artifact = re.fullmatch(r"Artifact ID · ([1-9][0-9]{0,18})", extra[0])
        if not artifact or int(artifact[1]) >= 2**63:
            raise ValueError(invalid)
        artifact_id = int(artifact[1])
    reported_xml = None
    if len(extra) == 2:
        xml = re.fullmatch(r"JUnit XML SHA-256 · ([a-fA-F0-9]{64})", extra[1])
        if not xml:
            raise ValueError(invalid)
        reported_xml = xml[1].lower()
    tested = re.fullmatch(r"PR head tested · ([0-9a-f]{40})", head)
    link = re.fullmatch(r"Attempt · (\S+)", source)
    archive = re.fullmatch(r"ZIP SHA-256 · (?:sha256:)?([a-fA-F0-9]{64})", digest)
    if not tested or not link or not archive:
        raise ValueError(invalid)
    if tested[1] != head_sha:
        raise JobSummaryHeadMismatch(tested[1])
    identity = github_attempt_link(link[1], repository)
    if identity is None:
        raise ValueError("Use an exact GitHub Actions attempt URL for this repository.")
    if job_url:
        job = github_numbered_job_link(job_url, repository)
        if not job or job[:2] != identity:
            raise ValueError(
                "Use a numbered job link for the repository, run and attempt in the summary."
            )
    run, number = identity
    return JUnitJobSummary(
        reference=CIStatusRunReference(
            run_id=run, head_sha=tested[1], source_url=job_url or link[1],
        ),
        attempt_number=number, archive_sha256=archive[1].lower(),
        artifact_id=artifact_id, xml_sha256=reported_xml,
    )


class SuppliedAttempt(BaseModel):
    """The exact input bytes plus reviewer-supplied identifiers only for unbound JUnit."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    payload: bytes = Field(min_length=1, max_length=MAX_CI_STATUS_BYTES)
    reference: CIStatusRunReference | None = None
    attempt_number: int | None = Field(default=None, ge=1, le=999999)

    def bind(self, bundle: ReviewBundle) -> tuple[ParsedCIAttempt, CIStatusRun]:
        parsed = parse_ci_attempt(self.payload)
        if parsed.format == "junit":
            if self.reference is None or self.attempt_number is None:
                raise ValueError("Supply the run ID, attempt number, tested commit and source URL.")
            url = urlsplit(self.reference.source_url)
            job = github_numbered_job_link(self.reference.source_url, bundle.review.repository)
            if job is not None:
                if job[:2] != (self.reference.run_id, self.attempt_number):
                    raise ValueError(
                        "Use the exact GitHub Actions attempt URL or numbered job link "
                        "for this run ID and attempt number."
                    )
            elif is_github_actions_host(url.hostname):
                path = re.fullmatch(
                    r"/([^/]+/[^/]+)/actions/runs/([1-9][0-9]*)/attempts/([1-9][0-9]*)/?",
                    url.path,
                )
                if url.port not in (None, 443) or not path or (
                    path[1].casefold() != bundle.review.repository.casefold()
                    or path[2] != self.reference.run_id
                    or path[3] != str(self.attempt_number)
                ):
                    raise ValueError(
                        "Copy the exact GitHub Actions attempt URL for this repository, "
                        "run ID and attempt number."
                    )
            ref = self.reference.model_dump()
            ref["run_id"] = f"{self.reference.run_id}/attempts/{self.attempt_number}"
            if job is not None:
                ref["run_id"] += f"/job/{job[2]}"
        else:
            if self.reference is not None or self.attempt_number is not None:
                raise ValueError("Use the run identity already recorded in the supplied file.")
            if (
                parsed.repository is None
                or parsed.repository.casefold() != bundle.review.repository.casefold()
                or parsed.pr_number != bundle.review.pr_number
                or parsed.criteria_sha256 != normalized_criteria_sha256(bundle.criteria)
                or parsed.suggested_mappings.keys() - {c.criterion_id for c in bundle.criteria}
            ):
                raise ValueError("Choose a file for this pull request and confirmed criteria.")
            ref = {
                "run_id": parsed.run_id, "head_sha": parsed.head_sha,
                "source_url": parsed.source_url,
            }
        if ref["head_sha"] != bundle.review.head_sha:
            raise ValueError(
                "The tested commit differs from the reviewed commit. Open its matching review. "
                "A merge commit cannot stand in for the pull request head."
            )
        try:
            return parsed, CIStatusRun.model_validate({**ref, "outcomes": parsed.outcomes})
        except ValidationError:
            raise ValueError("Check the run ID length, tested commit and HTTPS run URL.") from None


def parameter_case_groups(attempts: list[ParsedCIAttempt]) -> tuple[tuple[str, ...], ...]:
    """Group distinct cases for inspection using only metadata from open JUnit reports."""
    groups: dict[str, set[str]] = {}
    for attempt in attempts:
        if attempt.format == "junit":
            for test, variant in attempt.junit_variants.items():
                if variant.pytest_style and test in attempt.outcomes:
                    groups.setdefault(variant.group_sha256, set()).add(test)
    return tuple(sorted(tuple(sorted(ids)) for ids in groups.values() if len(ids) > 1))


class MappingReviewItem(BaseModel, frozen=True):
    """Differences from a template. Outcomes come only from the new uploads."""

    test_id: str
    previous: tuple[str, ...]
    assignments: tuple[tuple[str, ...], ...]
    observation: Literal["reported", "skipped", "missing"]

    @property
    def changed(self) -> bool:
        return bool(self.previous) and any(
            cids and cids != self.previous for cids in self.assignments
        )


def conflicting_assignments(
    *mappings: dict[str, list[str]],
) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Compare all declared links per test. A targeted report may omit a test entirely."""
    sources = [criteria_by_test(mapping) for mapping in mappings]
    conflicts = {}
    for test in sorted({test for source in sources for test in source}):
        assignments = tuple(tuple(source.get(test, ())) for source in sources)
        if len({ids for ids in assignments if ids}) > 1:
            conflicts[test] = assignments
    return conflicts


def review_mapping_reuse(
    template: CIStatusManifest, attempts: list[ParsedCIAttempt],
) -> tuple[MappingReviewItem, ...]:
    """Compare exact identifiers. An absent assignment in a partial run is not a move."""
    previous = criteria_by_test(template.expected_tests)
    supplied = [criteria_by_test(attempt.suggested_mappings) for attempt in attempts]
    ids = set(previous)
    for attempt, declared in zip(attempts, supplied, strict=True):
        ids.update(attempt.outcomes)
        ids.update(declared)
    differences = []
    for test in sorted(ids):
        outcomes = {a.outcomes[test] for a in attempts if test in a.outcomes}
        item = MappingReviewItem(
            test_id=test, previous=tuple(previous.get(test, ())),
            assignments=tuple(tuple(mapping.get(test, ())) for mapping in supplied),
            observation=(
                "missing" if not outcomes else "skipped" if outcomes == {"skipped"} else "reported"
            ),
        )
        if not item.previous or item.changed or item.observation != "reported":
            differences.append(item)
    return tuple(differences)


def _mapping_changes(
    declared: dict[str, list[str]], chosen: dict[str, list[str]], run: CIStatusRun | None,
    source_sha256: str,
) -> tuple[MappingChange, ...]:
    # A targeted run can omit tests. Compare only links explicitly declared by this source.
    return tuple(
        MappingChange(
            test_id=test, run_id=run.run_id if run else None,
            outcome=run.outcomes.get(test) if run else None,
            declared=before, selected=after, source_sha256=source_sha256,
        )
        for test, (before, after) in conflicting_assignments(declared, chosen).items()
    )


def compare_supplied_links(
    bundle: ReviewBundle, current_payload: bytes, reports: tuple[bytes, ...], *,
    mapping_source: bytes | None = None, report_fingerprints: ReportFingerprints | None = None,
) -> MappingAudit | None:
    """Compare explicitly reattached sources without claiming they were the original uploads."""
    if len(reports) > MAX_GUIDED_ATTEMPTS:
        raise ValueError(f"Compare at most {MAX_GUIDED_ATTEMPTS} supplied reports.")
    current = load_ci_status_manifest(current_payload)
    criterion_ci_statuses(bundle, current)
    runs = {r.run_id: r for r in current.runs}
    digests = report_fingerprints.checked_digests(
        current, sha256(current_payload).hexdigest(),
    ) if report_fingerprints else {}
    sources: dict[str, ParsedCIAttempt] = {}
    for payload in reports:
        if looks_like_junit(payload):
            raise ValueError("JUnit XML has no requirement links. Supply a single-run JSON report.")
        parsed, run = SuppliedAttempt(payload=payload).bind(bundle)
        if run.run_id in sources:
            raise ValueError("Supply only one link report per current run.")
        if runs.get(run.run_id) != run:
            raise ValueError("Each link report must match a current run, commit, URL and outcomes.")
        if run.run_id in digests and digests[run.run_id] != parsed.artifact_sha256:
            raise ValueError("Use the same report file for the run and its supplied links.")
        sources[run.run_id] = parsed

    selected = current.expected_tests
    known = set(criteria_by_test(selected))
    changes = []

    def compare(mapping: dict[str, list[str]], run: CIStatusRun | None, digest: str) -> None:
        if criteria_by_test(mapping).keys() - known:
            raise ValueError("A supplied assignment refers to a test outside the current manifest.")
        changes.extend(_mapping_changes(mapping, selected, run, digest))

    # A pair may include additional runs. Only compare declarations the reviewer supplied.
    for run in current.runs:
        if source := sources.get(run.run_id):
            compare(source.suggested_mappings, run, source.artifact_sha256)
    if mapping_source is not None:
        template = load_ci_status_manifest(mapping_source)
        criterion_ci_statuses(bundle, template)
        compare(template.expected_tests, None, sha256(mapping_source).hexdigest())
    if not changes:
        return None
    return MappingAudit(
        manifest_sha256=sha256(current_payload).hexdigest(), changes=tuple(changes),
    )


class CIPreparation(BaseModel):
    """A transient, review-bound preview. No review or acceptance state is written."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    initial: bytes
    combined: bytes
    report_fingerprints: ReportFingerprints
    mapping_sha256: str | None
    warnings: tuple[str, ...]
    mapping_changes: tuple[MappingChange, ...] = ()

    @property
    def artifact_hashes(self) -> tuple[str, ...]:
        return tuple(row.sha256 for row in self.report_fingerprints.reports)

    @property
    def mapping_audit(self) -> MappingAudit | None:
        if not self.mapping_changes:
            return None
        return MappingAudit(
            manifest_sha256=sha256(self.combined).hexdigest(), changes=self.mapping_changes,
        )

    @property
    def fingerprint(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


def _manifest_bytes(
    bundle: ReviewBundle, runs: list[CIStatusRun], mapping: dict[str, list[str]],
) -> bytes:
    try:
        manifest = CIStatusManifest(
            schema_version="criterion-ci-status-v1",
            repository=bundle.review.repository,
            pr_number=bundle.review.pr_number,
            criteria_sha256=normalized_criteria_sha256(bundle.criteria),
            expected_tests=mapping, runs=runs,
        )
    except ValidationError:
        raise ValueError(
            "Check run identities and the test mappings for duplicate or invalid entries."
        ) from None
    payload = (manifest.model_dump_json(indent=2) + "\n").encode()
    criterion_ci_statuses(bundle, load_ci_status_manifest(payload))
    return payload


def prepare_ci_inputs(
    bundle: ReviewBundle, initial: SuppliedAttempt, rerun: SuppliedAttempt | None,
    *, expected_tests: dict[str, list[str]], mapping_source: bytes | None = None,
    additional_reruns: tuple[SuppliedAttempt, ...] = (),
) -> CIPreparation:
    """Validate the complete selection for preview. Neither order nor authorship is inferred."""
    criterion_ci_statuses(bundle)
    if not isinstance(additional_reruns, tuple):
        raise ValueError("Provide additional reruns as an ordered tuple.")
    if additional_reruns and rerun is None:
        raise ValueError("Select the first rerun before adding more attempts.")
    if len(additional_reruns) > MAX_GUIDED_ATTEMPTS - 2:
        raise ValueError(f"Select up to {MAX_GUIDED_ATTEMPTS} reports, including the initial run.")
    selected = (initial,) if rerun is None else (initial, rerun, *additional_reruns)
    if any(not isinstance(item, SuppliedAttempt) for item in selected):
        raise ValueError("Choose a complete supplied attempt for every selected result.")
    selected = tuple(SuppliedAttempt.model_validate(item.model_dump()) for item in selected)
    parsed, runs = zip(*(item.bind(bundle) for item in selected), strict=True)
    if len({a.format for a in parsed}) > 1:
        raise ValueError("Use the same result format for all attempts so test IDs are comparable.")
    gaps, job_notes = _check_attempt_history(runs)
    required = {test for attempt in parsed for test in attempt.outcomes}
    required.update(
        test for attempt in parsed
        for tests in attempt.suggested_mappings.values() for test in tests
    )
    template = None
    if mapping_source is not None:
        template = load_ci_status_manifest(mapping_source)
        criterion_ci_statuses(bundle, template)
        required.update(test for ids in template.expected_tests.values() for test in ids)
    mapped = {test for test_ids in expected_tests.values() for test in test_ids}
    if required - mapped:
        raise ValueError("Map every supplied test to at least one confirmed requirement.")
    if mapped - required:
        raise ValueError("Choose only tests declared by these attempts.")
    warnings = [warning for attempt in parsed for warning in attempt.warnings]
    warnings.extend(job_notes)
    for run in runs:
        if required - run.outcomes.keys():
            warnings.append(
                f"{run.run_id} omits {len(required - run.outcomes.keys())} expected test(s). "
                "An omission supplies no result."
            )
    combined = _manifest_bytes(bundle, list(runs), expected_tests)
    if parsed[0].format == "junit":
        warnings.extend(
            f"{run_id} has missing earlier attempts. Verify the remaining history."
            for run_id in gaps
        )
    elif gaps:
        warnings.extend(attempt_history_gaps(
            load_ci_status_manifest(combined), bundle.review.head_sha,
        ))
    reports = tuple(
        ReportFingerprint(
            run_id=run.run_id, sha256=attempt.artifact_sha256, junit=attempt.format == "junit",
            zero_assertion_digests=attempt.zero_assertion_digests,
        )
        for run, attempt in zip(runs, parsed, strict=True)
    )
    warnings.extend(identical_report_warnings({row.run_id: row.sha256 for row in reports}))
    changes = [
        change for attempt, run in zip(parsed, runs, strict=True)
        for change in _mapping_changes(
            attempt.suggested_mappings, expected_tests, run, attempt.artifact_sha256,
        )
    ]
    template_digest = sha256(mapping_source).hexdigest() if mapping_source else None
    if template and template_digest:
        changes.extend(_mapping_changes(
            template.expected_tests, expected_tests, None, template_digest,
        ))
    return CIPreparation(
        initial=_manifest_bytes(bundle, [runs[0]], expected_tests),
        mapping_changes=tuple(changes),
        combined=combined,
        report_fingerprints=ReportFingerprints(
            manifest_sha256=sha256(combined).hexdigest(), reports=reports,
        ),
        mapping_sha256=template_digest,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def numbered_job_id(run: CIStatusRun) -> str | None:
    """A label alone cannot establish that two GitHub jobs belong to one attempt."""
    source = attempt_source_key(run)
    if not isinstance(source, ActionsJob):
        return None
    action = github_actions_identity(run.source_url, include_subpaths=True, run_id=run.run_id)
    return source.job_id if action and action[2] is not None else None


def _require_direct_source(run: CIStatusRun) -> None:
    if warning := source_link_warning(run):
        raise ValueError(warning)


def _check_attempt_history(
    runs: list[CIStatusRun] | tuple[CIStatusRun, ...],
) -> tuple[list[str], list[str]]:
    """Use the same source and ordering checks for new and reopened histories."""
    if len({r.run_id for r in runs}) != len(runs):
        raise ValueError("Select distinct run attempts. This run ID is already in the history.")
    sources: dict[AttemptSourceKey, int] = {}
    latest: dict[tuple[str, str], int] = {}
    jobs: dict[tuple[tuple[str, str], int], list[str]] = {}
    gaps = []
    for position, run in enumerate(runs, 1):
        _require_direct_source(run)
        source = attempt_source_key(run)
        if source in sources:
            label = (
                f"GitHub Actions job {source.job_id}"
                if isinstance(source, ActionsJob) else "the same URL"
            )
            raise ValueError(
                f"Inputs {sources[source]} and {position} cite {label}. "
                "Supply a distinct source link for each attempt in the history."
            )
        sources[source] = position
        identity = numbered_attempt(run)
        if identity is None:
            continue
        key, number = identity
        prior = latest.get(key, 0)
        if number < prior:
            raise ValueError("Choose the earlier attempt first for this workflow run.")
        job_id = numbered_job_id(run)
        if number == prior and (not job_id or identity not in jobs):
            raise ValueError("Reports for the same attempt must cite distinct GitHub Actions jobs.")
        if job_id:
            jobs.setdefault(identity, []).append(job_id)
        if number > prior + 1:
            gaps.append(run.run_id)
        latest[key] = number
    job_notes = [
        f"Run {key[1]} attempt {number} includes separate GitHub Actions jobs {', '.join(ids)}."
        for (key, number), ids in jobs.items() if len(ids) > 1
    ]
    return gaps, job_notes


def _mapping_pairs(mapping: dict[str, list[str]]) -> set[tuple[str, str]]:
    return {(criterion, test) for criterion, tests in mapping.items() for test in tests}


def manifest_append_blocker(bundle: ReviewBundle, saved: CIStatusManifest) -> str | None:
    """Check attempt history after validating the manifest against the confirmed review."""
    if not saved.runs or any(not run.outcomes for run in saved.runs):
        return "Choose a saved history with a reported result for every run."
    if len(saved.runs) >= MAX_GUIDED_ATTEMPTS:
        return f"A comparison can include up to {MAX_GUIDED_ATTEMPTS} reports."
    if any(run.head_sha != bundle.review.head_sha for run in saved.runs):
        return "Every saved run must use the same tested commit as this review."
    try:
        _check_attempt_history(saved.runs)
    except ValueError as error:
        return str(error)
    return None


def append_blocker(comparison: CIStatusComparison) -> str | None:
    """Never roll a comparison forward if doing so would hide same-commit observations."""
    saved = comparison.current_manifest
    if reason := manifest_append_blocker(comparison.bundle, saved):
        return reason
    head = comparison.bundle.review.head_sha
    for run in comparison.previous_manifest.runs:
        if run.head_sha == head and run not in saved.runs:
            return "The current input does not retain all previous runs on the reviewed commit."
    if changed_job_sources(comparison.previous_manifest, saved, head):
        return (
            "Appending would discard a conflicting GitHub job citation. Check the original "
            "job and tested commit before preparing a separate comparison."
        )
    # Appending replaces the earlier input with the current one. An unchanged run
    # can still lose a requirement link or gain a retroactive assignment.
    earlier = criteria_by_test(comparison.previous_manifest.expected_tests)
    current = criteria_by_test(saved.expected_tests)
    if any(current.get(test) != ids for test, ids in earlier.items()):
        return (
            "Test assignments changed between the saved inputs. Check the mapping changes "
            "below and prepare a separate comparison with the intended assignments."
        )
    return None


def saved_parallel_jobs(saved: CIStatusManifest) -> dict[tuple[str, int], dict[str, int]]:
    """Index explicit same-repository job URLs by attempt and one-based saved row."""
    jobs: dict[tuple[str, int], dict[str, int]] = {}
    for row, run in enumerate(saved.runs, 1):
        job = github_numbered_job_link(run.source_url, saved.repository)
        if job and not source_link_warning(run):
            jobs.setdefault(job[:2], {})[job[2]] = row
    return jobs


def _gap_position(runs: list[CIStatusRun], incoming: CIStatusRun) -> int:
    """Insert before the next numbered attempt, preserving all saved relative order."""
    _require_direct_source(incoming)
    identity = numbered_attempt(incoming)
    if identity is not None:
        key, number = identity
        for index, run in enumerate(runs):
            saved = numbered_attempt(run)
            if saved and saved[0] == key:
                if saved[1] == number:
                    break
                if saved[1] > number:
                    return index
    raise ValueError(
        "Choose a missing attempt number from the same workflow run. "
        "Use Append a rerun for a later result."
    )


def extended_attempt_history(
    saved: CIStatusManifest, additions: tuple[CIStatusRun, ...], *,
    fill_gap: bool, parallel_to: tuple[str, int] | None,
) -> tuple[list[CIStatusRun], list[str]]:
    """Check source identity and ordering for both suggested and confirmed reports."""
    # Check each position against the original history. Two parallel jobs can fill
    # the same missing attempt. A new report cannot introduce a gap for another.
    inserts: dict[int, list[CIStatusRun]] = {}
    if parallel_to is not None:
        jobs = saved_parallel_jobs(saved)
        if (
            fill_gap or not isinstance(parallel_to, tuple) or len(parallel_to) != 2
            or not isinstance(parallel_to[0], str) or type(parallel_to[1]) is not int
            or parallel_to not in jobs
        ):
            raise ValueError("Choose a saved attempt with an explicit GitHub Actions job link.")
        # Insert after its last saved sibling. Other runs may be interleaved.
        after = max(jobs[parallel_to].values())
    for incoming in additions:
        if parallel_to is not None:
            job = github_numbered_job_link(incoming.source_url, saved.repository)
            if not job or job[:2] != parallel_to:
                raise ValueError("Supply a numbered GitHub job link for the selected attempt.")
            pos = after
        else:
            pos = _gap_position(saved.runs, incoming) if fill_gap else len(saved.runs)
        inserts.setdefault(pos, []).append(incoming)
    runs = list(saved.runs)
    for pos in sorted(inserts, reverse=True):
        runs[pos:pos] = inserts[pos]
    _, job_notes = _check_attempt_history(runs)
    return runs, job_notes


def append_ci_attempt(
    bundle: ReviewBundle, baseline: bytes, rerun: SuppliedAttempt, *,
    expected_tests: dict[str, list[str]], fill_gap: bool = False,
    parallel_to: tuple[str, int] | None = None,
    additional_reruns: tuple[SuppliedAttempt, ...] = (),
    baseline_links: MappingAudit | None = None, baseline_reports: ReportFingerprints | None = None,
) -> CIPreparation:
    """Extend a saved manifest without retroactively assigning old results to new criteria.

    Refuse incoming suggestions that move saved tests. For new tests, keep the reviewer's
    explicit mapping and flag any departure from the incoming suggestions for confirmation.
    """
    if not isinstance(baseline, bytes) or not isinstance(additional_reruns, tuple):
        raise ValueError("Choose a saved manifest and an ordered selection of reports.")
    if len(additional_reruns) >= MAX_GUIDED_ATTEMPTS:
        raise ValueError(f"A comparison can include up to {MAX_GUIDED_ATTEMPTS} reports.")
    selected_reports = (rerun, *additional_reruns)
    if any(not isinstance(item, SuppliedAttempt) for item in selected_reports):
        raise ValueError("Choose a complete supplied attempt for every selected result.")
    saved = load_ci_status_manifest(baseline)
    criterion_ci_statuses(bundle, saved)
    if reason := manifest_append_blocker(bundle, saved):
        raise ValueError(reason)
    if len(saved.runs) + len(selected_reports) > MAX_GUIDED_ATTEMPTS:
        raise ValueError(f"A comparison can include up to {MAX_GUIDED_ATTEMPTS} reports.")
    retained = baseline_links.checked_changes(
        saved, sha256(baseline).hexdigest(), {c.criterion_id for c in bundle.criteria},
    ) if baseline_links else ()
    bound = [
        SuppliedAttempt.model_validate(item.model_dump()).bind(bundle)
        for item in selected_reports
    ]
    if len({parsed.format for parsed, _ in bound}) > 1:
        raise ValueError("Use the same result format for all new reports.")
    runs, job_notes = extended_attempt_history(
        saved, tuple(run for _, run in bound), fill_gap=fill_gap, parallel_to=parallel_to,
    )

    prior = _mapping_pairs(saved.expected_tests)
    old_tests = {test for _, test in prior}
    suggestions = [parsed.suggested_mappings for parsed, _ in bound]
    proposed = {pair for mapping in suggestions for pair in _mapping_pairs(mapping)}
    selected = _mapping_pairs(expected_tests)
    if {(cid, test) for cid, test in selected if test in old_tests} != prior:
        raise ValueError("Keep each saved mapping unchanged. Assign only newly declared tests.")
    conflicts = conflicting_assignments(saved.expected_tests, *suggestions)
    if conflicts.keys() & old_tests:
        raise ValueError(
            "The new report conflicts with a saved mapping. Check the requirement links "
            "or prepare a separate comparison if those links changed."
        )
    if conflicts:
        raise ValueError("New reports disagree on requirement links. Check their assignments.")
    reported = {test for _, run in bound for test in run.outcomes}
    required = old_tests | reported | {test for _, test in proposed}
    mapped = {test for _, test in selected}
    if required - mapped:
        raise ValueError("Map every new test to at least one confirmed requirement.")
    if mapped - required:
        raise ValueError("Choose only tests declared by the saved history or new attempt.")

    combined = _manifest_bytes(bundle, runs, expected_tests)
    digests = baseline_reports.checked_digests(
        saved, sha256(baseline).hexdigest(), retained,
    ) if baseline_reports else {}
    by_id = {row.run_id: row for row in baseline_reports.reports} if baseline_reports else {}
    for parsed, incoming in bound:
        digests[incoming.run_id] = parsed.artifact_sha256
        by_id[incoming.run_id] = ReportFingerprint(
            run_id=incoming.run_id, sha256=parsed.artifact_sha256, junit=parsed.format == "junit",
            zero_assertion_digests=parsed.zero_assertion_digests,
        )
    reports = tuple(by_id[run.run_id] for run in runs if run.run_id in by_id)
    warnings = [warning for parsed, _ in bound for warning in parsed.warnings]
    warnings.extend(job_notes)
    warnings.extend(identical_report_warnings(digests))
    if proposed and {pair for pair in proposed if pair[1] not in old_tests} != selected - prior:
        warnings.append("New mappings differ from the supplied suggestions. Verify each change.")
    warnings.extend(attempt_history_gaps(load_ci_status_manifest(combined), bundle.review.head_sha))
    new_ids = {run.run_id for _, run in bound}
    for run in runs:
        declared = required if run.run_id in new_ids else old_tests
        if missing := declared - run.outcomes.keys():
            warnings.append(
                f"{run.run_id} omits {len(missing)} expected test(s). "
                "An omission supplies no result."
            )
    return CIPreparation(
        initial=baseline, combined=combined,
        report_fingerprints=ReportFingerprints(
            manifest_sha256=sha256(combined).hexdigest(), reports=reports,
        ),
        mapping_changes=retained + tuple(
            change for parsed, incoming in bound
            for change in _mapping_changes(
                parsed.suggested_mappings, expected_tests, incoming, parsed.artifact_sha256,
            )
        ),
        mapping_sha256=sha256(baseline).hexdigest(), warnings=tuple(dict.fromkeys(warnings)),
    )
