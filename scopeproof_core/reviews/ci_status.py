"""Read-only criterion status from an externally supplied CI manifest."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, validate_call

from scopeproof_core.reporting.references import is_linkable_artifact_reference
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    GITHUB_REPOSITORY_PATTERN,
    ReviewBundle,
    normalized_criteria_sha256,
)

MAX_CI_STATUS_BYTES = 1_048_576
MAX_GUIDED_ATTEMPTS = 5
MAX_TESTS_PER_CRITERION = 512
MAX_TEST_MAPPINGS = 4096
PREPARED_ACTIONS_JOB_ID = re.compile(
    r"([1-9][0-9]{0,18})/attempts/([1-9][0-9]{0,5})/job/([1-9][0-9]{0,18})"
)

_Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}$")]
_CriterionId = Annotated[str, Field(pattern=r"^AC-[0-9]{2,}$", max_length=40)]
_ReportedOutcome = Literal["passed", "failed", "skipped"]
_Status = Literal["passed", "failed", "skipped", "stale", "unknown"]
_FollowUpStatus = Literal["failed", "skipped", "stale", "unknown"]
_FOLLOW_UP_ORDER = {"failed": 0, "skipped": 1, "stale": 2, "unknown": 3}
CI_STATUS_LABELS = {
    "passed": "Passed",
    "failed": "Failed",
    "skipped": "Explicitly skipped",
    "stale": "Stale",
    "unknown": "Unknown",
}


class CIStatusRunReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    run_id: _Identifier
    head_sha: str = Field(pattern=EXACT_HEAD_PATTERN)
    source_url: str = Field(max_length=2048)

    @field_validator("source_url")
    @classmethod
    def validate_run_reference(cls, value: str) -> str:
        if not is_linkable_artifact_reference(value) or "\\" in value:
            raise ValueError("run reference must be an absolute HTTPS URL")
        url = urlsplit(value)
        if url.scheme != "https" or url.username is not None:
            raise ValueError("run reference must use HTTPS without user information")
        return value


class CIStatusRun(CIStatusRunReference):
    outcomes: dict[_Identifier, _ReportedOutcome] = Field(max_length=512)


def is_github_actions_host(hostname: str | None) -> bool:
    return (hostname or "").rstrip(".") in {"github.com", "www.github.com"}


def _actions_source(source_url: str) -> tuple[str, str, int | None, bool] | None:
    url = urlsplit(source_url)
    if not is_github_actions_host(url.hostname):
        return None
    parts = unquote(url.path).strip("/").split("/")
    if len(parts) < 5 or [part.lower() for part in parts[2:4]] != ["actions", "runs"]:
        return None
    repo, run_id = "/".join(parts[:2]), parts[4]
    if not re.fullmatch("[1-9][0-9]*", run_id):
        raise ValueError("Invalid GitHub Actions run number")
    if len(parts) > 5 and parts[5].lower() == "attempts":
        if len(parts) < 7 or not re.fullmatch("[1-9][0-9]*", parts[6]):
            raise ValueError("Invalid GitHub Actions attempt number")
        return repo, run_id, int(parts[6]), len(parts) > 7
    return repo, run_id, None, len(parts) > 5


def github_actions_run(source_url: str) -> tuple[str, str] | None:
    """Read only the repository and run, including for a link to an individual job."""
    source = _actions_source(source_url)
    return source[:2] if source else None


def _ambiguous_actions_path(path: str) -> bool:
    # Preserve legacy manifest validation, but never infer a path boundary by
    # decoding an escaped separator or collapsing multiple literal slashes.
    return "//" in path or re.search(r"%2[fF]|%5[cC]", path) is not None


def github_actions_job_id(path: str) -> str | None:
    """Read only the canonical job suffix of an already recognized Actions run."""
    if _ambiguous_actions_path(path):
        return None
    suffix = unquote(path).strip("/").split("/")[5:]
    if suffix and suffix[0].lower() == "attempts":
        suffix = suffix[2:]
    if (
        len(suffix) == 2 and suffix[0].lower() == "job"
        and re.fullmatch("[1-9][0-9]*", suffix[1])
    ):
        return suffix[1]
    return None


def github_actions_identity(
    source_url: str, *, include_subpaths: bool = False, run_id: str | None = None,
) -> tuple[str, str, int | None] | None:
    """Use an explicit attempt from the URL or the same run's numbered manifest ID."""
    source = _actions_source(source_url)
    if source is None or (source[3] and not include_subpaths):
        return None
    # The preview also calls this on partially entered, unvalidated URLs.
    # Retain historical citations without attributing other origins to public Actions.
    url = urlsplit(source_url)
    if (
        not is_linkable_artifact_reference(source_url) or "\\" in source_url
        or url.scheme != "https" or url.username is not None or url.port not in (None, 443)
        or _ambiguous_actions_path(url.path)
    ):
        return None
    repo, number, attempt, subpath = source
    # An artifact link can identify the parent run but cannot establish an attempt.
    job_id = github_actions_job_id(url.path) if subpath else None
    if subpath and job_id is None:
        return None
    # A prepared JUnit report identifies one job. Its URL must independently
    # identify that run, attempt and job before the citation can fill a gap.
    job = run_id and PREPARED_ACTIONS_JOB_ID.fullmatch(run_id)
    if job and (number, attempt, job_id) != (job[1], int(job[2]), job[3]):
        return None
    if subpath and attempt is None and run_id:
        claim = re.fullmatch(r"([1-9][0-9]*)/attempts/([1-9][0-9]{0,5})", run_id)
        if claim and claim[1] == number:
            attempt = int(claim[2])
    return repo, number, attempt


def _validate_actions_sources(repository: str, runs: Sequence[CIStatusRun]) -> None:
    seen: set[tuple[str, int | None]] = set()
    for run in runs:
        source = _actions_source(run.source_url)
        if source is None:
            continue
        repo, number, attempt, subpath = source
        if repo.casefold() != repository.casefold():
            raise ValueError("GitHub Actions source belongs to a different repository")
        # Historical labels are opaque. Only check an explicit numeric identity.
        claim = re.fullmatch(r"([0-9]+)(?:/attempts/([0-9]+))?", run.run_id)
        if claim and (claim[1] != number or (
            claim[2] and (attempt is not None or not subpath) and claim[2] != str(attempt)
        )):
            raise ValueError("GitHub Actions source disagrees with the run or attempt ID")
        if subpath:
            continue
        if (number, attempt) in seen:
            raise ValueError("duplicate GitHub Actions run or attempt reference")
        seen.add((number, attempt))


class CIStatusManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["criterion-ci-status-v1"]
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN, max_length=255)
    pr_number: int = Field(gt=0)
    criteria_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_tests: dict[
        _CriterionId, Annotated[
            list[_Identifier], Field(min_length=1, max_length=MAX_TESTS_PER_CRITERION)
        ]
    ] = Field(min_length=1, max_length=512)
    runs: list[CIStatusRun] = Field(max_length=100)

    @model_validator(mode="after")
    def require_unambiguous_manifest(self) -> CIStatusManifest:
        if sum(map(len, self.expected_tests.values())) > MAX_TEST_MAPPINGS:
            raise ValueError("CI status manifest exceeds 4,096 criterion-to-test mappings")
        if len({run.run_id for run in self.runs}) != len(self.runs):
            raise ValueError("duplicate CI run IDs")
        _validate_actions_sources(self.repository, self.runs)
        expected: set[str] = set()
        for tests in self.expected_tests.values():
            if len(set(tests)) != len(tests):
                raise ValueError("duplicate expected test for a criterion")
            expected.update(tests)
        if any(run.outcomes.keys() - expected for run in self.runs):
            raise ValueError("run outcome references an undeclared test")
        return self


def outcome_gaps(
    head: str, current: CIStatusManifest, *, previous: CIStatusManifest | None = None,
    pending_rerun: bool = False,
) -> tuple[str, ...]:
    """Distinguish an exact-commit run header from any reported pass or failure."""
    gaps = []
    last = "Baseline" if pending_rerun else "Current"
    for label, manifest in (("Previous", previous), (last, current)):
        if manifest is None:
            continue
        runs = [run for run in manifest.runs if run.head_sha == head]
        if not runs:
            continue  # A missing or different commit has its own warning.
        outcomes = {value for run in runs for value in run.outcomes.values()}
        if not outcomes or outcomes == {"skipped"}:
            detail = "Only skips" if outcomes else "No test outcomes"
            gaps.append(f"{label} input · {detail} reported for the reviewed commit.")
    return tuple(gaps)


def saved_test_positions(mapping: dict[str, list[str]]) -> dict[str, dict[str, int]]:
    """One-based positions under each requirement, independent of report order."""
    positions: dict[str, dict[str, int]] = {}
    for cid, tests in sorted(mapping.items()):
        for number, test in enumerate(tests, 1):
            positions.setdefault(test, {})[cid] = number
    return positions


def criteria_by_test(mapping: dict[str, list[str]]) -> dict[str, list[str]]:
    inverse: dict[str, list[str]] = {}
    for cid, tests in sorted(mapping.items()):
        for test in tests:
            inverse.setdefault(test, []).append(cid)
    return inverse


_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Links = Annotated[tuple[_CriterionId, ...], Field(min_length=1, max_length=512)]


class MappingChange(BaseModel, frozen=True, extra="forbid", strict=True, hide_input_in_errors=True):
    """One explicit departure from a validated report or mapping template."""

    test_id: _Identifier
    run_id: _Identifier | None
    source_sha256: _Digest
    outcome: _ReportedOutcome | None
    declared: _Links
    selected: _Links

    @property
    def affected(self) -> frozenset[str]:
        return frozenset(self.declared).symmetric_difference(self.selected)

    @property
    def result_label(self) -> str:
        if self.run_id is None:
            return "Mappings only"
        return CI_STATUS_LABELS[self.outcome] if self.outcome else "No result"


def changed_links_sha256(changes: tuple[MappingChange, ...]) -> str | None:
    """Bind the explicit deviations and source bytes without saving their contents."""
    if not changes:
        return None
    records = [row.model_dump(mode="json") for row in sorted(
        changes, key=lambda row: (row.run_id or "", row.test_id),
    )]
    encoded = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


class MappingAudit(BaseModel, frozen=True, extra="forbid", strict=True, hide_input_in_errors=True):
    """Supplied assignments from preparation, kept separate from effective test results."""

    manifest_sha256: _Digest
    changes: tuple[MappingChange, ...] = Field(min_length=1, max_length=6 * MAX_TEST_MAPPINGS)

    def checked_changes(
        self, manifest: CIStatusManifest, digest: str, criterion_ids: set[str],
    ) -> tuple[MappingChange, ...]:
        audit = MappingAudit.model_validate(self.model_dump())
        if audit.manifest_sha256 != digest:
            raise ValueError("Changed test links belong to a different prepared manifest.")
        runs = {run.run_id: run for run in manifest.runs}
        selections = criteria_by_test(manifest.expected_tests)
        seen = set()
        sources: dict[str | None, str] = {}
        for row in audit.changes:
            source = row.run_id
            key = source, row.test_id
            if (
                key in seen or sources.setdefault(source, row.source_sha256) != row.source_sha256
                or (source is not None and source not in runs)
                or row.outcome != (runs[source].outcomes.get(row.test_id) if source else None)
                or list(row.selected) != selections.get(row.test_id)
                or list(row.declared) != sorted(set(row.declared))
                or set(row.declared) - criterion_ids or not row.affected
            ):
                raise ValueError("Changed test links disagree with the supplied CI context.")
            seen.add(key)
        return audit.changes


def identical_reports_by_run(digests: dict[str, str]) -> dict[str, str]:
    """Only freshly supplied report bytes can be compared, never saved outcome rows."""
    groups: dict[str, list[str]] = {}
    for run_id, digest in digests.items():
        groups.setdefault(digest, []).append(run_id)
    notices = {}
    for ids in groups.values():
        if len(ids) > 1:
            notice = (
                f"Reports for {', '.join(ids)} have identical bytes. "
                "Check the original jobs before counting separate executions."
            )
            notices.update(dict.fromkeys(ids, notice))
    return notices


def identical_report_warnings(digests: dict[str, str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(identical_reports_by_run(digests).values()))


class ReportFingerprint(BaseModel, frozen=True, extra="forbid", strict=True):
    run_id: _Identifier
    sha256: _Digest
    # Only the parser can identify the format. Old hashes alone cannot.
    junit: bool | None = None
    # Bounded session context only. Avoid retaining names from a mismatched upload.
    zero_assertion_digests: tuple[_Digest, ...] = Field(
        default=(), max_length=512, exclude_if=lambda ids: not ids,
    )

    def zero_assertion_passes(self, run: CIStatusRun) -> list[str]:
        if not self.zero_assertion_digests:
            return []
        keys = set(self.zero_assertion_digests)
        tests = [
            test for test, status in run.outcomes.items()
            if status == "passed" and sha256(test.encode()).hexdigest() in keys
        ]
        if (
            not self.junit or run.run_id != self.run_id
            or len(tests) != len(self.zero_assertion_digests)
        ):
            raise ValueError("Report fingerprints must identify distinct JUnit passes.")
        return tests


class ReportFingerprints(BaseModel, frozen=True, extra="forbid", strict=True):
    """Only selected report bytes, bound to the manifest produced from them."""

    manifest_sha256: _Digest
    reports: tuple[ReportFingerprint, ...] = Field(min_length=1, max_length=MAX_GUIDED_ATTEMPTS)

    @property
    def warnings(self) -> tuple[str, ...]:
        return identical_report_warnings({r.run_id: r.sha256 for r in self.reports})

    def zero_assertion_checks(
        self, manifest: CIStatusManifest, head: str,
    ) -> dict[str, list[str]]:
        """Locate affected passes in the checked input, even beside another job's pass."""
        if not any(row.zero_assertion_digests for row in self.reports):
            return {}
        positions = saved_test_positions(manifest.expected_tests)
        checks: dict[str, list[str]] = {}
        by_run = {row.run_id: row for row in self.reports}
        for run in manifest.runs:
            if run.head_sha != head or run.run_id not in by_run:
                continue
            for test in by_run[run.run_id].zero_assertion_passes(run):
                for cid, number in positions.get(test, {}).items():
                    checks.setdefault(cid, []).append(f"{run.run_id} · {cid} #{number}")
        return checks

    def needs_inspection(self, manifest: CIStatusManifest, head: str) -> bool:
        return bool(self.warnings or self.zero_assertion_checks(manifest, head))

    def checked_digests(
        self, manifest: CIStatusManifest, digest: str, changes: tuple[MappingChange, ...] = (),
    ) -> dict[str, str]:
        checked = ReportFingerprints.model_validate(self.model_dump())
        digests = {row.run_id: row.sha256 for row in checked.reports}
        if (
            checked.manifest_sha256 != digest or len(digests) != len(checked.reports)
            or digests.keys() - {run.run_id for run in manifest.runs}
            or any(
                row.run_id in digests and row.source_sha256 != digests[row.run_id]
                for row in changes if row.run_id is not None
            )
        ):
            raise ValueError("Report fingerprints disagree with the prepared manifest or links.")
        runs = {run.run_id: run for run in manifest.runs}
        for row in checked.reports:
            row.zero_assertion_passes(runs[row.run_id])
        return digests


class CITestStatus(BaseModel, frozen=True):
    test_id: str
    status: _Status
    run_ids: tuple[str, ...] = ()
    reason: str


class CriterionCIStatus(BaseModel, frozen=True):
    criterion_id: str
    status: _Status
    tests: tuple[CITestStatus, ...] = ()


class CITestFollowUp(CITestStatus):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    status: _FollowUpStatus
    criterion_ids: tuple[str, ...] = Field(min_length=1)


class CIFollowUpSummary(BaseModel, frozen=True):
    tests: tuple[CITestFollowUp, ...]
    unmapped_criterion_ids: tuple[str, ...]


@validate_call(config=ConfigDict(strict=True, hide_input_in_errors=True))
def ci_test_ids_text(
    test_ids: Annotated[list[_Identifier], Field(min_length=1, max_length=MAX_TEST_MAPPINGS)],
) -> str:
    """One exact manifest ID per line, in first visible order. Never a runner command."""
    return "\n".join(dict.fromkeys(test_ids))


def summarize_ci_follow_up(statuses: Sequence[CriterionCIStatus]) -> CIFollowUpSummary:
    """Collect unresolved tests once without changing their reported status or citations."""
    tests: dict[str, CITestStatus] = {}
    criteria_by_test: dict[str, list[str]] = {}
    unmapped = []
    for criterion in statuses:
        if not criterion.tests:
            unmapped.append(criterion.criterion_id)
        for test in criterion.tests:
            if test != tests.setdefault(test.test_id, test):
                raise ValueError("inconsistent CI status for the same expected test")
            if test.status != "passed":
                criteria_by_test.setdefault(test.test_id, []).append(criterion.criterion_id)

    return CIFollowUpSummary(
        tests=tuple(
            CITestFollowUp(
                test_id=test.test_id,
                status=test.status,
                run_ids=test.run_ids,
                reason=test.reason,
                criterion_ids=tuple(criteria_by_test[test.test_id]),
            )
            for test in sorted(
                (tests[test_id] for test_id in criteria_by_test),
                key=lambda item: (_FOLLOW_UP_ORDER[item.status], item.test_id),
            )
        ),
        unmapped_criterion_ids=tuple(unmapped),
    )


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON keys in CI status manifest")
    return obj


def load_ci_status_manifest(payload: bytes) -> CIStatusManifest:
    """Parse one bounded UTF-8 manifest without following any references."""
    if len(payload) > MAX_CI_STATUS_BYTES:
        raise ValueError("CI status manifest exceeds the 1 MiB limit")
    try:
        obj = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("CI status manifest must be valid UTF-8 JSON") from exc
    return CIStatusManifest.model_validate(obj)


def _test_status(test_id: str, head: str, runs: Sequence[CIStatusRun]) -> CITestStatus:
    passed, failed, skipped, stale = [], [], [], []
    skipped_elsewhere = False
    for run in runs:
        outcome = run.outcomes.get(test_id)
        if outcome is None:
            continue
        if run.head_sha != head:
            if outcome == "skipped":
                skipped_elsewhere = True
            else:
                stale.append(run.run_id)
        elif outcome == "passed":
            passed.append(run.run_id)
        elif outcome == "failed":
            failed.append(run.run_id)
        else:
            skipped.append(run.run_id)
    # A targeted run can omit a test that already ran on this exact build.
    if passed and failed:
        status, ids, reason = "unknown", passed + failed, "Exact-build results conflict."
    elif failed:
        status, ids, reason = "failed", failed, "CI reports failure for the reviewed build."
    elif passed:
        status, ids, reason = "passed", passed, "CI reports a pass for the reviewed build."
    elif skipped:
        status, ids, reason = "skipped", skipped, "CI explicitly skipped this test on this build."
    elif stale:
        status, ids, reason = "stale", stale, "CI reports a result for a different build."
    elif skipped_elsewhere:
        status, ids, reason = "unknown", [], (
            "This test was skipped only on a different build. "
            "Supply a result for the reviewed commit."
        )
    else:
        status, ids, reason = "unknown", [], "The manifest supplies no result or explicit skip."
    return CITestStatus(test_id=test_id, status=status, run_ids=tuple(sorted(ids)), reason=reason)


def _criterion_status(tests: tuple[CITestStatus, ...]) -> _Status:
    statuses = {test.status for test in tests}
    if "failed" in statuses:
        return "failed"
    if statuses == {"passed"}:
        return "passed"
    if "skipped" in statuses and statuses <= {"passed", "skipped"}:
        return "skipped"
    if "stale" in statuses and statuses <= {"passed", "stale"}:
        return "stale"
    return "unknown"


def validate_ci_manifest_context(
    bundle: ReviewBundle, manifest: CIStatusManifest, criteria_digest: str,
) -> None:
    """Require compatible repository, PR and confirmed criteria for a supplied manifest."""
    review = bundle.review
    criterion_ids = {criterion.criterion_id for criterion in bundle.criteria}
    if (
        manifest.repository.casefold() != review.repository.casefold()
        or manifest.pr_number != review.pr_number
        or manifest.criteria_sha256 != criteria_digest
        or manifest.expected_tests.keys() - criterion_ids
    ):
        raise ValueError("CI status manifest does not match the confirmed review context")


def criterion_ci_statuses(
    bundle: ReviewBundle, manifest: CIStatusManifest | None = None,
) -> list[CriterionCIStatus]:
    """Project supplied CI context onto the confirmed analysis without updating it."""
    review = bundle.review
    if not review.criteria_confirmed or not re.fullmatch(EXACT_HEAD_PATTERN, review.head_sha):
        raise ValueError("CI status requires confirmed criteria and an exact reviewed head")
    if manifest is None:
        return [
            CriterionCIStatus(criterion_id=criterion.criterion_id, status="unknown")
            for criterion in bundle.criteria
        ]
    validate_ci_manifest_context(bundle, manifest, normalized_criteria_sha256(bundle.criteria))
    return project_ci_statuses(
        [criterion.criterion_id for criterion in bundle.criteria], review.head_sha, manifest,
    )


def project_ci_statuses(
    criterion_ids: Sequence[str], head_sha: str, manifest: CIStatusManifest,
) -> list[CriterionCIStatus]:
    """Derive the ordered results for an already matched review and manifest."""
    test_statuses = {
        test_id: _test_status(test_id, head_sha, manifest.runs)
        for test_id in {test_id for tests in manifest.expected_tests.values() for test_id in tests}
    }
    results = []
    for criterion_id in criterion_ids:
        tests = tuple(
            test_statuses[test_id]
            for test_id in manifest.expected_tests.get(criterion_id, ())
        )
        results.append(
            CriterionCIStatus(
                criterion_id=criterion_id, status=_criterion_status(tests), tests=tests,
            )
        )
    return results
