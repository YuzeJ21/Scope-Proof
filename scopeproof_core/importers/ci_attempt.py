"""Preview a single reported CI attempt without running tests or following links."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from typing import Literal
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.importers.junit import (
    _DISCARDED_WARNING,
    MAX_JUNIT_NAME_LENGTH,
    parse_junit_artifact,
)
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CIStatusRun,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import JUnitCaseResult, JUnitCaseStatus

# The three archived examples have no repository or review fields. Only the exact
# published files can inherit the simulated pipeline's identity and observation text.
_EXAMPLE_DIGESTS = {
    "983e0a1c1addaabccd1f6f318c52db47be4a34c6e448b6d556991ef8070ceeba",
    "0807f4aee54414567887045e8e62009029309e75b0d1d1bb9fc282640b4680a9",
    "aae1fa152f3bea3e5537b9b75d642bca46c2fa15178c62fb72190c6b5a506549",
}
_EXAMPLE_CRITERIA = "6d91bc9a2bd6f7a2ae8df11b71740a4d2262246e008b98fafad440083b5ada89"


class ParsedCIAttempt(BaseModel):
    """Sanitized preview. A reviewer must supply missing context and confirm all mappings."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    format: Literal["junit", "manifest", "constructed"]
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    outcomes: dict[str, Literal["passed", "failed", "skipped"]] = Field(
        min_length=1, max_length=512
    )
    run_id: str | None = None
    head_sha: str | None = None
    source_url: str | None = None
    repository: str | None = None
    pr_number: int | None = None
    criteria_sha256: str | None = None
    suggested_mappings: dict[str, list[str]] = Field(default_factory=dict)
    failure_details: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


def _source_digest(*parts: str | None) -> str | None:
    if all(part is None for part in parts):
        return None
    return sha256(json.dumps(parts).encode()).hexdigest()


def _junit_id(
    case: JUnitCaseResult,
    source: ElementTree.Element,
    suite_name: str | None,
    suite_source: str | None,
) -> str:
    # The label is only for display. Bind the identity to the supplied attributes
    # before redaction, trimming or shortening. Never display or follow file paths.
    identity = [suite_name, source.get("classname"), source.get("name")]
    if suite_source is not None or source.get("file") is not None:
        identity.extend((suite_source, source.get("file")))
    digest = sha256(json.dumps(identity).encode()).hexdigest()
    label_suite = case.suite_name if suite_name and suite_name.strip() else None
    label = ".".join(filter(None, (label_suite, case.class_name, case.test_name)))
    readable = re.sub(r"[^A-Za-z0-9_.-]+", "_", label)[-120:]
    return f"junit.{readable}.{digest[:24]}"


def _junit_preview(payload: bytes) -> ParsedCIAttempt:
    parsed = parse_junit_artifact(payload)
    if not 1 <= parsed.totals.total <= 512:
        raise ValueError("Choose a JUnit report with 1 to 512 test cases.")
    # Redactions can replace distinct names with ordinal IDs. Inconsistent
    # counters can mean the supplied history is incomplete.
    for warning in parsed.parser_warnings:
        if warning != _DISCARDED_WARNING:
            raise ValueError(f"{warning} Supply consistent counts and stable test names.")
    outcomes = {}
    statuses = {
        JUnitCaseStatus.PASSED: "passed",
        JUnitCaseStatus.SKIPPED: "skipped",
        JUnitCaseStatus.FAILURE: "failed",
        JUnitCaseStatus.ERROR: "failed",
    }
    # Only revisit the same immutable bytes after the bounded JUnit parser has
    # validated their structure. Its public projection intentionally omits files
    # and replaces missing suite names with position-dependent placeholders.
    root = ElementTree.fromstring(payload.decode("utf-8-sig"))
    report_source = None
    if root.tag == "testsuites":
        # A matrix run can distinguish browsers or projects only on the outer report.
        # Keep existing mapping IDs when the report supplies only a file or no scope.
        report_source = _source_digest(root.get("file"))
        if "name" in root.attrib or "package" in root.attrib:
            report_source = _source_digest(report_source, root.get("name"), root.get("package"))
    for suite, raw_suite in zip(parsed.suites, root.iter("testsuite"), strict=True):
        name = raw_suite.get("name")
        if name and len(name) > MAX_JUNIT_NAME_LENGTH:
            raise ValueError("JUnit suite names exceed the supported length.")
        suite_source = _source_digest(
            report_source, raw_suite.get("package"), raw_suite.get("file")
        )
        for case, raw_case in zip(suite.test_cases, raw_suite.iterfind("testcase"), strict=True):
            test_id = _junit_id(case, raw_case, name, suite_source)
            if test_id in outcomes:
                raise ValueError("Duplicate JUnit test identity. Use unique suite, class and name.")
            outcomes[test_id] = statuses[case.status]
    warnings = list(parsed.parser_warnings)
    if parsed.totals.errors:
        warnings.append("JUnit errors count as failed checks. Inspect the original error details.")
    return ParsedCIAttempt(
        format="junit", artifact_sha256=parsed.artifact_sha256, outcomes=outcomes, warnings=warnings
    )


def _example_manifest(payload: bytes) -> tuple[CIStatusManifest, dict[str, str]]:
    """Reconstruct the pinned example's one run, never its earlier history."""
    record = json.loads(payload)
    checks = record["checks"]
    run = CIStatusRun(
        run_id=record["label"],
        head_sha=record["head"],
        source_url=f"https://ci.example.invalid/builds/{record['label']}",
        outcomes={
            c["test"]: "skipped" if c["outcome"] == "not_run" else c["outcome"] for c in checks
        },
    )
    manifest = CIStatusManifest(
        schema_version="criterion-ci-status-v1",
        repository="constructed/export",
        pr_number=1,
        criteria_sha256=_EXAMPLE_CRITERIA,
        expected_tests={c["criterion"]: [c["test"]] for c in checks},
        runs=[run],
    )
    return manifest, {c["test"]: c["observed"] for c in checks if c["outcome"] == "failed"}


def parse_ci_attempt(payload: bytes) -> ParsedCIAttempt:
    """Accept JUnit XML, a single-run ScopeProof manifest, or an original walkthrough run."""
    if not isinstance(payload, bytes) or not payload or len(payload) > MAX_CI_STATUS_BYTES:
        raise ValueError("Choose a nonempty CI result file up to 1 MiB.")
    if payload.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        return _junit_preview(payload)
    digest = sha256(payload).hexdigest()
    constructed = digest in _EXAMPLE_DIGESTS
    failure_details = {}
    if constructed:
        manifest, failure_details = _example_manifest(payload)
    else:
        try:
            manifest = load_ci_status_manifest(payload)
        except ValueError:
            # Never echo raw user-supplied fields or validation tracebacks in a preview.
            raise ValueError(
                "Use a valid ScopeProof CI manifest, JUnit XML or an original walkthrough run."
            ) from None
    if len(manifest.runs) != 1:
        raise ValueError("Choose one run per file or use the existing multi-run manifest viewer.")
    run = manifest.runs[0]
    if not run.outcomes:
        raise ValueError("Choose a run with at least one reported outcome or explicit skip.")
    return ParsedCIAttempt(
        format="constructed" if constructed else "manifest",
        artifact_sha256=digest,
        outcomes=run.outcomes,
        run_id=run.run_id,
        head_sha=run.head_sha,
        source_url=run.source_url,
        repository=manifest.repository,
        pr_number=manifest.pr_number,
        criteria_sha256=manifest.criteria_sha256,
        suggested_mappings=manifest.expected_tests,
        failure_details=failure_details,
    )
