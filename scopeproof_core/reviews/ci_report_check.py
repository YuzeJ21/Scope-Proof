"""Compare supplied bytes to a selected saved run without adding evidence."""

from __future__ import annotations

from hashlib import sha256
from typing import Annotated, NamedTuple

from pydantic import BaseModel, Field

from scopeproof_core.importers.ci_artifact import (
    MAX_CI_ARTIFACT_BYTES,
    JUnitPreparationFingerprints,
    normalize_archive_sha256,
    normalize_original_xml_sha256,
    normalize_report_sha256,
    prepare_junit_with_fingerprints,
    read_ci_artifact_member,
)
from scopeproof_core.importers.ci_attempt import (
    JUnitIdentityError,
    JUnitOperators,
    JUnitVariant,
    looks_like_junit,
    parse_ci_attempt,
)
from scopeproof_core.importers.junit import ZERO_ASSERTIONS_WARNING, JUnitRetryError
from scopeproof_core.reviews.ci_history import (
    github_actions_link_label,
    reused_sources_by_run_id,
    selected_report_manifest,
    source_link_warning,
)
from scopeproof_core.reviews.ci_preparation import (
    JUnitJobSummary,
    SuppliedAttempt,
    saved_junit_summary,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CIStatusRun,
    ReportFingerprint,
    _CriterionId,
    _ReportedOutcome,
    criteria_by_test,
    criterion_ci_statuses,
    saved_test_positions,
)
from scopeproof_core.schemas.models import ReviewBundle


class ReportDifference(BaseModel, frozen=True, extra="forbid", strict=True):
    """Positions for local inspection only. Incoming titles and test IDs stay out of the view."""

    positions: dict[_CriterionId, Annotated[int, Field(ge=1, le=512)]] = Field(max_length=512)
    saved: _ReportedOutcome | None
    supplied: _ReportedOutcome | None
    xml_case: int | None = Field(ge=1, le=512)

    @property
    def mapping_label(self) -> str:
        labels = [f"{cid} #{n}" for cid, n in self.positions.items()]
        return ", ".join(labels) or "No saved mapping"

    @property
    def saved_label(self) -> str:
        return CI_STATUS_LABELS[self.saved] if self.saved else "No result"

    @property
    def supplied_label(self) -> str:
        return CI_STATUS_LABELS[self.supplied] if self.supplied else "No result"


class ReportCheck(ReportFingerprint):
    junit: bool
    earlier_preparation: bool = Field(default=False, exclude=True)
    reported_artifact_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    archive_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_archive_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    rebuilt_opaque: bool = False
    original_xml_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_original_xml_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_sha256: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    saved_count: int = Field(ge=1, le=512)
    missing: int = Field(ge=0, le=512)
    extra: int = Field(ge=0, le=512)
    changed: int = Field(ge=0, le=512)
    differences: tuple[ReportDifference, ...] = Field(
        default=(), max_length=1024, exclude=True, repr=False,
    )
    # Reuse the bounded parser's name index only during this report inspection.
    junit_name_sha256: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    junit_variants: dict[str, JUnitVariant] = Field(default_factory=dict, exclude=True, repr=False)
    junit_title_lengths: dict[str, int] = Field(default_factory=dict, exclude=True, repr=False)
    junit_uncertain_parameters: frozenset[str] = Field(
        default=frozenset(), max_length=512, exclude=True, repr=False,
    )
    junit_title_operators: dict[str, JUnitOperators] = Field(
        default_factory=dict, exclude=True, repr=False,
    )

    @property
    def hash_mismatches(self) -> tuple[str, ...]:
        checks = (
            ("Report", self.expected_sha256, self.sha256),
            ("ZIP", self.expected_archive_sha256, self.archive_sha256),
            ("Original XML", self.expected_original_xml_sha256, self.original_xml_sha256),
        )
        return tuple(
            label for label, expected, actual in checks
            if expected is not None and expected != actual
        )

    @property
    def matches(self) -> bool:
        return not (self.hash_mismatches or self.missing or self.extra or self.changed)

    def fingerprint(self) -> ReportFingerprint:
        if not self.matches:
            raise ValueError("Only matching reports can supply fingerprints.")
        return ReportFingerprint(
            run_id=self.run_id, sha256=self.sha256, junit=self.junit,
            zero_assertion_digests=self.zero_assertion_digests,
        )

    @property
    def summary(self) -> str:
        if self.missing or self.extra or self.changed:
            results = (
                f"Compared with saved results, {self.missing} missing, {self.extra} extra, "
                f"{self.changed} changed outcomes."
            )
        elif self.saved_count == 1:
            results = "1 test ID and outcome match."
        else:
            results = f"{self.saved_count} test IDs and outcomes match."
        subject = "The rebuilt XML" if self.original_xml_sha256 else "The file"
        if self.expected_sha256 is None:
            digest = "No prior report SHA-256 supplied."
            if not self.expected_archive_sha256 and not self.expected_original_xml_sha256:
                digest += " Only normalized results were compared."
        elif self.expected_sha256 == self.sha256:
            digest = f"{subject} matches the supplied SHA-256."
        else:
            digest = f"{subject} differs from the supplied SHA-256."
        if self.original_xml_sha256:
            mode = "opaque XML" if self.rebuilt_opaque else "XML with original names"
            digest = f"Rebuilt {mode} in memory. {digest}"
            if self.expected_original_xml_sha256 is None:
                digest += " No prior original XML digest supplied."
            elif self.expected_original_xml_sha256 == self.original_xml_sha256:
                digest += " The original XML matches the supplied digest."
            else:
                digest += " The original XML differs from the supplied digest."
        if self.archive_sha256:
            if self.expected_archive_sha256 is None:
                digest += " No prior ZIP digest supplied."
            elif self.archive_sha256 == self.expected_archive_sha256:
                digest += " The ZIP matches the supplied archive SHA-256."
            else:
                digest += " The ZIP differs from the supplied archive SHA-256."
        if self.reported_artifact_id is not None:
            digest += (
                f" Reported artifact #{self.reported_artifact_id} for the saved attempt."
                " Check the producing job separately."
            )
        if self.earlier_preparation:
            digest += " Earlier preparation omitted the assertion count."
        if self.zero_assertion_digests:
            digest += " " + ZERO_ASSERTIONS_WARNING
        return f"{self.run_id} · {results} {digest}"

    @property
    def boundary(self) -> str:
        source = (
            "JUnit does not establish the job or tested commit."
            if self.junit else "Run metadata is supplied by the JSON report."
        )
        return f"{source} Test links were not checked. Execution was not verified."


class ReportTarget(BaseModel, frozen=True, strict=True, extra="forbid"):
    """Report selection context only. No test names, outcomes, URLs or attachment data."""

    run_id: str
    head_sha: str
    github_link: str
    test_count: int = Field(ge=0, le=512)
    criteria: tuple[_CriterionId, ...]
    problem: str


def report_targets(
    bundle: ReviewBundle, manifest: CIStatusManifest, *, previous: CIStatusManifest | None = None,
    select_previous: bool = False,
) -> tuple[ReportTarget, ...]:
    """Use the same source checks before attachment and when checking a selected file."""
    manifest = CIStatusManifest.model_validate(manifest.model_dump())
    criterion_ci_statuses(bundle, manifest)
    if previous is not None:
        previous = CIStatusManifest.model_validate(previous.model_dump())
        criterion_ci_statuses(bundle, previous)
    head = bundle.review.head_sha
    disputed = reused_sources_by_run_id(
        manifest, head, previous=previous, select_previous=select_previous,
    )
    manifest = selected_report_manifest(manifest, previous, select_previous=select_previous)
    by_test = criteria_by_test(manifest.expected_tests)
    targets = []
    for run in manifest.runs:
        if run.head_sha != head:
            problem = "Other commit"
        elif not run.outcomes:
            problem = "No reported results"
        else:
            problem = source_link_warning(run) or disputed.get(run.run_id, "")
        targets.append(ReportTarget(
            run_id=run.run_id, head_sha=run.head_sha,
            github_link=github_actions_link_label(run.source_url),
            test_count=len(run.outcomes), problem=problem,
            criteria=tuple(sorted({cid for test in run.outcomes for cid in by_test[test]})),
        ))
    return tuple(targets)


def _require_agreement(source: str, *pairs: tuple[str | None, str | None]) -> None:
    """An optional receipt or summary must never replace a different expected digest."""
    for expected, claimed in pairs:
        if expected is not None and claimed is not None and expected.lower() != claimed:
            raise ValueError(f"Supplied digests conflict with the {source}.")


class ReportExpectations(NamedTuple):
    """Local file checks shared by ZIP lookup and the final comparison."""

    report_sha256: str | None
    archive_sha256: str | None
    original_xml_sha256: str | None
    receipt: JUnitPreparationFingerprints | None
    summary: JUnitJobSummary | None


def report_expectations(
    run: CIStatusRun, *, repository: str, in_archive: bool, expected_sha256: str | None,
    expected_archive_sha256: str | None, expected_original_xml_sha256: str | None,
    job_summary: str | None, preparation_receipt: bytes | None,
    rebuild_report: bool = False, opaque_ids: bool = False,
) -> ReportExpectations:
    """Reconcile all supplied hashes before using any of them to identify a file."""
    if expected_sha256 is not None:
        expected_sha256 = normalize_report_sha256(expected_sha256)
    if rebuild_report and opaque_ids:
        raise ValueError("Choose either original names or opaque IDs for the rebuilt XML.")
    receipt = None
    if preparation_receipt is not None:
        if rebuild_report or opaque_ids:
            raise ValueError("The preparation receipt already specifies how to rebuild the XML.")
        receipt = JUnitPreparationFingerprints.from_receipt(preparation_receipt)
    rebuilding = rebuild_report or opaque_ids or receipt is not None
    if expected_original_xml_sha256 is not None:
        if not rebuilding:
            raise ValueError("Only check an original XML digest when rebuilding a JUnit report.")
        expected_original_xml_sha256 = normalize_original_xml_sha256(expected_original_xml_sha256)
    if expected_archive_sha256 is not None:
        if not in_archive:
            raise ValueError("Select an exact ZIP member to check an archive digest.")
        expected_archive_sha256 = normalize_archive_sha256(expected_archive_sha256)
    if receipt is not None:
        if receipt.archive_sha256 and not in_archive:
            raise ValueError("This preparation receipt requires the original ZIP and XML member.")
        _require_agreement(
            "JUnit preparation receipt", (expected_sha256, receipt.report_sha256),
            (expected_original_xml_sha256, receipt.original_xml_sha256),
            (expected_archive_sha256, receipt.archive_sha256),
        )
        expected_sha256 = receipt.report_sha256
        expected_original_xml_sha256 = receipt.original_xml_sha256
        expected_archive_sha256 = receipt.archive_sha256 or expected_archive_sha256
    summary = None
    if job_summary is not None:
        if not in_archive:
            raise ValueError("Select the original JUnit XML inside the job summary ZIP.")
        summary = saved_junit_summary(
            job_summary, repository=repository, run=run,
        )
        xml = expected_original_xml_sha256 if rebuilding else expected_sha256
        _require_agreement(
            "GitHub job summary", (expected_archive_sha256, summary.archive_sha256),
            (xml, summary.xml_sha256),
        )
        expected_archive_sha256 = summary.archive_sha256
        if rebuilding:
            expected_original_xml_sha256 = summary.xml_sha256
        else:
            expected_sha256 = summary.xml_sha256
    return ReportExpectations(
        expected_sha256, expected_archive_sha256, expected_original_xml_sha256, receipt, summary,
    )


def check_ci_report(
    bundle: ReviewBundle, manifest: CIStatusManifest, run_id: str, payload: bytes, *,
    expected_sha256: str | None = None, previous: CIStatusManifest | None = None,
    member: str | None = None, expected_archive_sha256: str | None = None,
    opaque_ids: bool = False, expected_original_xml_sha256: str | None = None,
    job_summary: str | None = None, rebuild_report: bool = False,
    preparation_receipt: bytes | None = None, select_previous: bool = False,
) -> ReportCheck:
    """Require exact saved test identities, including skipped cases and omitted results."""
    targets = report_targets(bundle, manifest, previous=previous, select_previous=select_previous)
    manifest = selected_report_manifest(manifest, previous, select_previous=select_previous)
    target = next((row for row in targets if row.run_id == run_id), None)
    if not target or target.head_sha != bundle.review.head_sha or not target.test_count:
        raise ValueError("Choose a run with reported results for the reviewed commit.")
    if target.problem:
        raise ValueError(target.problem)
    selected = next(run for run in manifest.runs if run.run_id == run_id)
    expected = report_expectations(
        selected, repository=bundle.review.repository, in_archive=member is not None,
        expected_sha256=expected_sha256, expected_archive_sha256=expected_archive_sha256,
        expected_original_xml_sha256=expected_original_xml_sha256, job_summary=job_summary,
        preparation_receipt=preparation_receipt, rebuild_report=rebuild_report,
        opaque_ids=opaque_ids,
    )
    receipt, summary = expected.receipt, expected.summary
    if receipt is not None:
        opaque_ids = receipt.opaque_ids
    original_digest = archive_digest = None
    if member is not None:
        if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_CI_ARTIFACT_BYTES:
            raise ValueError("Choose a report-only ZIP up to 4 MiB.")
        archive_digest = sha256(payload).hexdigest()
    earlier_passes = ()
    if rebuild_report or opaque_ids or receipt is not None:
        report, fingerprints = prepare_junit_with_fingerprints(
            payload, member=member, opaque_ids=opaque_ids,
        )
        original_digest = fingerprints.original_xml_sha256
        payload = report.encode()
        # Only replay the former serializer for an exact original and pinned
        # output. This is generated XML with no bodies and escaped attribute values.
        if (
            receipt and original_digest == receipt.original_xml_sha256
            and fingerprints.report_sha256 != receipt.report_sha256
            and (not receipt.archive_sha256 or archive_digest == receipt.archive_sha256)
        ):
            prior = payload.replace(b' assertions="0"', b"")
            if prior != payload and sha256(prior).hexdigest() == receipt.report_sha256:
                earlier_passes = parse_ci_attempt(payload).zero_assertion_digests
                payload = prior
    elif member is not None:
        payload = read_ci_artifact_member(payload, member)
    if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_CI_STATUS_BYTES:
        raise ValueError("Choose a nonempty report up to 1 MiB.")
    try:
        if looks_like_junit(payload):
            parsed = parse_ci_attempt(payload)
        else:
            parsed, run = SuppliedAttempt(payload=payload).bind(bundle)
            if run.run_id != run_id or run.source_url != selected.source_url:
                raise ValueError
    except (JUnitIdentityError, JUnitRetryError):
        raise
    except ValueError:
        raise ValueError(
            "Check the JUnit file or supply single-run JSON for this review, commit and source."
        ) from None

    if summary is not None and parsed.format != "junit":
        raise ValueError("A GitHub job summary requires an original JUnit XML member.")
    saved, supplied = selected.outcomes, parsed.outcomes
    # Match only by full identity, including when a replacement changes case order.
    # Never let a reattached file supply new assignments or overwrite the saved run.
    positions = saved_test_positions(manifest.expected_tests)
    xml_cases = (
        {test: i for i, test in enumerate(supplied, 1)} if parsed.format == "junit" else {}
    )
    differences = tuple(
        ReportDifference(
            positions=positions.get(test, {}), saved=saved.get(test),
            supplied=supplied.get(test), xml_case=xml_cases.get(test),
        )
        for test in saved | supplied if saved.get(test) != supplied.get(test)
    )
    result = ReportCheck(
        differences=differences, reported_artifact_id=summary.artifact_id if summary else None,
        run_id=run_id, sha256=parsed.artifact_sha256, junit=parsed.format == "junit",
        zero_assertion_digests=earlier_passes or parsed.zero_assertion_digests,
        earlier_preparation=bool(earlier_passes),
        expected_sha256=expected.report_sha256,
        archive_sha256=archive_digest, expected_archive_sha256=expected.archive_sha256,
        rebuilt_opaque=opaque_ids, original_xml_sha256=original_digest,
        expected_original_xml_sha256=expected.original_xml_sha256,
        saved_count=len(saved), missing=len(saved.keys() - supplied.keys()),
        extra=len(supplied.keys() - saved.keys()),
        changed=sum(saved[key] != supplied[key] for key in saved.keys() & supplied.keys()),
    )
    if result.junit and result.matches:
        return ReportCheck(
            **result.model_dump(), junit_name_sha256=parsed.junit_name_sha256,
            earlier_preparation=result.earlier_preparation,
            junit_variants=parsed.junit_variants, junit_title_lengths=parsed.junit_title_lengths,
            junit_title_operators=parsed.junit_title_operators,
            junit_uncertain_parameters=parsed.junit_uncertain_parameters,
        )
    return result
