"""Preview a single reported CI attempt without running tests or following links."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from hashlib import sha256
from typing import Literal
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.importers.junit import (
    _DISCARDED_WARNING,
    _REDACTED_NAME_WARNING,
    MAX_JUNIT_NAME_LENGTH,
    ZERO_ASSERTIONS_WARNING,
    JUnitImportError,
    ParsedJUnitArtifact,
    parse_junit_artifact,
    reports_zero_assertions,
)
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CIStatusRun,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import (
    JUnitCaseResult,
    JUnitCaseStatus,
    junit_name_is_path_or_url_like,
)

# The three archived examples have no repository or review fields. Only the exact
# published files can inherit the simulated pipeline's identity and observation text.
_EXAMPLE_DIGESTS = {
    "983e0a1c1addaabccd1f6f318c52db47be4a34c6e448b6d556991ef8070ceeba",
    "0807f4aee54414567887045e8e62009029309e75b0d1d1bb9fc282640b4680a9",
    "aae1fa152f3bea3e5537b9b75d642bca46c2fa15178c62fb72190c6b5a506549",
}
_EXAMPLE_CRITERIA = "6d91bc9a2bd6f7a2ae8df11b71740a4d2262246e008b98fafad440083b5ada89"


_OPAQUE_NAME = re.compile(r"scopeproof_opaque_[a-f0-9]{64}")
_OPAQUE_ID = re.compile(rf"junit\.(?:[a-zA-Z0-9_.-]+\.)?{_OPAQUE_NAME.pattern}\.[a-f0-9]{{24}}")
_PARAMETER_CASE = re.compile(r"([A-Za-z_]\w*)\[([^\[\]\r\n]+)\]")
_PYTEST_FUNCTION = re.compile(r"test(?:_|(?=[A-Z]))\w+")


SYMBOLIC_LIMIT = re.compile(r"(?<![<>=!≤≥≠-])(?:[<>]=?|[≤≥]|={2,3})(?=\s*[-\u2212]?[0-9])")
NUMERIC_EXCLUSION = re.compile(r"(?<![<>=!≤≥≠-])(?:!==?|≠|<>)(?=\s*[-\u2212]?[0-9])")
# ASCII hyphens survive the display label. The Unicode minus is lost alongside
# comparators, so retain its offset only while inspecting the original report.
_TITLE_OPERATOR = re.compile(
    SYMBOLIC_LIMIT.pattern + "|" + NUMERIC_EXCLUSION.pattern + r"|\u2212(?=[0-9])"
)
JUnitOperators = tuple[
    tuple[int, Literal[
        "<", "<=", "≤", ">", ">=", "≥", "==", "===", "!=", "!==", "≠", "<>", "\u2212",
    ]], ...
]


class JUnitVariant(BaseModel, frozen=True, extra="forbid", strict=True):
    """A bracketed suffix can veto a name match without establishing a pytest family."""

    pytest_style: bool
    function_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    group_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    suffix_length: int = Field(ge=1, le=120)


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
    # Only available during inspection of this upload. Never part of a handoff or a test ID.
    zero_assertion_digests: tuple[str, ...] = Field(
        default=(), max_length=512, exclude=True, repr=False,
    )
    junit_name_sha256: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    junit_variants: dict[str, JUnitVariant] = Field(default_factory=dict, exclude=True, repr=False)
    junit_title_lengths: dict[str, int] = Field(default_factory=dict, exclude=True, repr=False)
    junit_uncertain_parameters: frozenset[str] = Field(
        default=frozenset(), max_length=512, exclude=True, repr=False,
    )
    junit_title_operators: dict[str, JUnitOperators] = Field(
        default_factory=dict, exclude=True, repr=False,
    )


_REPORT_FIELDS = {
    "testsuites": ("name", "package"),
    "testsuite": ("name", "package"),
    "testcase": ("name", "classname"),
    "failure": (), "error": (), "skipped": (),
}


def _source_digest(*parts: str | None) -> str | None:
    if all(part is None for part in parts):
        return None
    return sha256(json.dumps(parts).encode()).hexdigest()


_DISPLAY_SEPARATOR = re.compile(r"[^A-Za-z0-9_.-]+")


def junit_display_label(label: str) -> str:
    """Lossy display text only. Never use it as a case identity."""
    return _DISPLAY_SEPARATOR.sub("_", label)[-120:]


def is_opaque_junit_id(test_id: str) -> bool:
    return _OPAQUE_ID.fullmatch(test_id) is not None


def _junit_digest(
    source: ElementTree.Element,
    suite_name: str | None,
    suite_source: str | None,
) -> str:
    # The label is only for display. Bind the identity to the supplied attributes
    # before redaction, trimming or shortening. Never display or follow file paths.
    identity = [suite_name, source.get("classname"), source.get("name")]
    if suite_source is not None or source.get("file") is not None:
        identity.extend((suite_source, source.get("file")))
    return sha256(json.dumps(identity).encode()).hexdigest()


def _validated_junit(payload: bytes, *, opaque_ids: bool = False) -> ParsedJUnitArtifact:
    parsed = parse_junit_artifact(payload)
    if not 1 <= parsed.totals.total <= 512:
        raise ValueError("Choose a JUnit report with 1 to 512 test cases.")
    # Only explicit preparation hashes raw identities instead of displaying
    # sanitized names. Inconsistent counters are always grounds to stop.
    for warning in parsed.parser_warnings:
        if warning in {_DISCARDED_WARNING, ZERO_ASSERTIONS_WARNING} or (
            opaque_ids and warning == _REDACTED_NAME_WARNING
        ):
            continue
        raise ValueError(f"{warning} Supply consistent counts and stable test names.")
    return parsed


def _junit_sources(
    payload: bytes, parsed: ParsedJUnitArtifact,
) -> Iterator[tuple[JUnitCaseResult, ElementTree.Element, str | None, str | None]]:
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
            yield case, raw_case, name, suite_source


class JUnitIdentityError(JUnitImportError):
    """One CI test identity has multiple case rows in a single report."""


def _register_case(
    seen: dict[str, JUnitCaseResult], identity: str, case: JUnitCaseResult,
) -> None:
    if first := seen.get(identity):
        raise JUnitIdentityError(
            f"Duplicate JUnit test identity at {first.test_case_id} ({first.status.value}) "
            f"and {case.test_case_id} ({case.status.value}). "
            "Give distinct tests unique suite, class or case names. "
            "For retries, supply separate reports for each attempt."
        )
    seen[identity] = case


def _junit_preview(payload: bytes) -> ParsedCIAttempt:
    parsed = _validated_junit(payload)
    seen: dict[str, JUnitCaseResult] = {}
    outcomes = {}
    zero_assertions = []
    name_sha256 = {}
    title_lengths = {}
    title_operators = {}
    variants = {}
    uncertain_parameters = set()
    statuses = {
        JUnitCaseStatus.PASSED: "passed",
        JUnitCaseStatus.SKIPPED: "skipped",
        JUnitCaseStatus.FAILURE: "failed",
        JUnitCaseStatus.ERROR: "failed",
    }
    for case, raw_case, name, suite_source in _junit_sources(payload, parsed):
        digest = _junit_digest(raw_case, name, suite_source)
        label_suite = case.suite_name if name and name.strip() else None
        label = ".".join(filter(None, (label_suite, case.class_name, case.test_name)))
        test_id = f"junit.{junit_display_label(label)}.{digest[:24]}"
        _register_case(seen, test_id, case)
        outcomes[test_id] = statuses[case.status]
        if reports_zero_assertions(raw_case):
            zero_assertions.append(sha256(test_id.encode()).hexdigest())
        if is_opaque_junit_id(test_id):
            continue
        if title := raw_case.get("name"):
            name_sha256[test_id] = sha256(title.encode()).hexdigest()
            # A period in a title is indistinguishable from a suite separator
            # after import. Measure the sanitized title before display truncation.
            title_lengths[test_id] = len(_DISPLAY_SEPARATOR.sub("_", case.test_name))
            # Keep only signs and their offsets in the display label. A shortened
            # title is already ineligible, and the historical ID must never change.
            if title_lengths[test_id] <= 120:
                operators = tuple(
                    (len(_DISPLAY_SEPARATOR.sub("_", case.test_name[:m.end()])), m[0])
                    for m in _TITLE_OPERATOR.finditer(case.test_name)
                )
                if operators:
                    title_operators[test_id] = operators
            variant = _PARAMETER_CASE.fullmatch(title)
            if variant and variant[2].strip() and title.isprintable():
                group = [suite_source, name, raw_case.get("classname"),
                         raw_case.get("file"), variant[1]]
                variants[test_id] = JUnitVariant(
                    pytest_style=_PYTEST_FUNCTION.fullmatch(variant[1]) is not None,
                    function_sha256=sha256(variant[1].encode()).hexdigest(),
                    group_sha256=sha256(json.dumps(group).encode()).hexdigest(),
                    suffix_length=len(junit_display_label(title[len(variant[1]):])),
                )
            elif "[" in title or "]" in title:
                # Display normalization erases these boundaries. Do not infer a
                # function, group or positive wording match from the input text.
                uncertain_parameters.add(test_id)
    warnings = list(parsed.parser_warnings)
    if any(is_opaque_junit_id(key) for key in outcomes):
        warnings.append(
            "This report uses opaque IDs. Check the original cases locally before mapping. "
            "Use the prepared XML to recheck this report."
        )
    if parsed.totals.errors:
        warnings.append("JUnit errors count as failed checks. Inspect the original error details.")
    return ParsedCIAttempt(
        format="junit", artifact_sha256=parsed.artifact_sha256, outcomes=outcomes,
        warnings=warnings, junit_name_sha256=name_sha256, junit_variants=variants,
        zero_assertion_digests=tuple(sorted(zero_assertions)),
        junit_title_lengths=title_lengths, junit_title_operators=title_operators,
        junit_uncertain_parameters=frozenset(uncertain_parameters),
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


def _opaque_junit_report(raw: bytes) -> str:
    """Rebuild from validated results in document order. No original labels leave this step."""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_CI_STATUS_BYTES:
        raise ValueError("Choose a nonempty CI result file up to 1 MiB.")
    if not looks_like_junit(raw):
        raise ValueError("Supply one JUnit XML report.")
    parsed = _validated_junit(raw, opaque_ids=True)
    seen: dict[str, JUnitCaseResult] = {}
    root = ElementTree.Element("testsuite")
    expected = {}
    for case, source, name, suite_source in _junit_sources(raw, parsed):
        if _OPAQUE_NAME.fullmatch(case.test_name):
            raise ValueError(
                "This report already contains opaque IDs. Leave opaque preparation off "
                "or supply the original XML for every case."
            )
        token = "scopeproof_opaque_" + _junit_digest(source, name, suite_source)
        _register_case(seen, token, case)
        expected[token] = case.status
        node = ElementTree.SubElement(root, "testcase", name=token)
        if reports_zero_assertions(source):
            node.set("assertions", "0")
        if case.status != JUnitCaseStatus.PASSED:
            ElementTree.SubElement(node, case.status.value)
    payload = ElementTree.tostring(root, encoding="utf-8")
    # Require compatibility with ordinary CI import and preserve errors separately from failures.
    parse_ci_attempt(payload)
    cases = parse_junit_artifact(payload).suites[0].test_cases
    if [(case.test_name, case.status) for case in cases] != list(expected.items()):
        raise ValueError("Preparing opaque IDs would change the reported cases or outcomes.")
    return payload.decode("utf-8")


def prepare_junit_report(raw: bytes, *, opaque_ids: bool = False) -> str:
    """Remove diagnostics, retaining ordinary IDs unless pseudonyms are explicitly requested."""
    if opaque_ids:
        return _opaque_junit_report(raw)
    parsed = parse_ci_attempt(raw)
    if parsed.format != "junit":
        raise ValueError("Supply one JUnit XML report.")
    # Revisit only the exact bytes checked by the bounded parser.
    root = ElementTree.fromstring(raw.decode("utf-8-sig"))
    for node in root.iter():
        node.text = node.tail = None
        zero = reports_zero_assertions(node)
        node.attrib = {k: node.attrib[k] for k in _REPORT_FIELDS[node.tag] if k in node.attrib}
        if zero:
            node.set("assertions", "0")
        # Outer names and packages are hashed for import but copied literally here.
        # Dropping just one could merge cases or break existing mappings.
        if any(junit_name_is_path_or_url_like(value) for value in node.attrib.values()):
            raise ValueError(
                "A retained JUnit name or package resembles a path or URL. "
                "Use --opaque-ids to replace all case identities."
            )
        node[:] = [child for child in node if child.tag in _REPORT_FIELDS]
    payload = ElementTree.tostring(root, encoding="utf-8")
    if parse_ci_attempt(payload).outcomes != parsed.outcomes:
        raise ValueError("Removing metadata would change test identities or outcomes.")
    return payload.decode("utf-8")


def looks_like_junit(payload: bytes) -> bool:
    return payload.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<")


def parse_ci_attempt(payload: bytes) -> ParsedCIAttempt:
    """Accept JUnit XML, a single-run ScopeProof manifest, or an original walkthrough run."""
    if not isinstance(payload, bytes) or not payload or len(payload) > MAX_CI_STATUS_BYTES:
        raise ValueError("Choose a nonempty CI result file up to 1 MiB.")
    if looks_like_junit(payload):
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
