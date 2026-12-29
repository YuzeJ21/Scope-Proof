"""Inspect worksheet reports locally without an active review or network."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field, computed_field

from scopeproof_core.reviews.ci_comparison import ConflictingObservation, report_conflicts
from scopeproof_core.reviews.ci_continuation import parse_ci_continuation
from scopeproof_core.reviews.ci_history import (
    attempt_source_key,
    changed_job_sources,
    missing_actions_attempts,
    reused_sources_by_run_id,
    source_link_warning,
)
from scopeproof_core.reviews.ci_shared_sources import ReportSet, SharedCISource, shared_sources
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    MAX_TESTS_PER_CRITERION,
    CIStatusManifest,
    load_ci_status_manifest,
    project_ci_statuses,
)
from scopeproof_core.verification.ci_files import check_upload_sizes
from scopeproof_core.verification.recovery import (
    RecoveryChecklist,
    RecoverySource,
    recovery_checklist,
)
from scopeproof_core.verification.report_candidates import (
    Positions,
    RecoveryLead,
    ReportArchive,
    ReportCandidates,
    ReportScan,
    find_reports,
    recovery_leads,
    scan_parsed,
    scan_reports,
)
from scopeproof_core.verification.session import MAX_CHECKS, VerificationSheet
from scopeproof_core.verification.worksheet_archive import WorksheetArchive

_Row = Annotated[int, Field(ge=1, le=100)]


class TestPosition(BaseModel, frozen=True, strict=True, extra="forbid"):
    position: int = Field(gt=0)
    passed_rows: tuple[_Row, ...]
    failed_rows: tuple[_Row, ...]
    skipped_rows: tuple[_Row, ...]
    other_commit_rows: tuple[_Row, ...]
    corresponding_position: int | None = Field(gt=0)


class WorksheetCI(BaseModel, frozen=True, strict=True, extra="forbid"):
    format: Literal["scopeproof-worksheet-ci-v1"] = "scopeproof-worksheet-ci-v1"
    guidance: str = (
        "File fingerprints match this worksheet. The worksheet, its wording, mappings and sources "
        "are unverified. Numbers identify tests in each requirement mapping and rows in that "
        "file's runs list, starting at 1. Compare by corresponding position, never by row order. "
        "Other commits cannot verify this build. Record only your own observations."
    )
    previous: tuple[TestPosition, ...]
    current: tuple[TestPosition, ...]
    recovery: RecoveryChecklist
    candidates: ReportCandidates | None = Field(default=None, exclude_if=lambda v: v is None)


def report_rows_for_test(
    manifest: CIStatusManifest, test: str, head: str,
) -> dict[str, tuple[int, ...]]:
    reports: dict[str, list[int]] = {
        "passed_rows": [], "failed_rows": [], "skipped_rows": [], "other_commit_rows": [],
    }
    for n, run in enumerate(manifest.runs, 1):
        if test in run.outcomes:
            outcome = run.outcomes[test] if run.head_sha == head else "other_commit"
            reports[outcome + "_rows"].append(n)
    return {key: tuple(numbers) for key, numbers in reports.items()}


def _positions(
    manifest: CIStatusManifest, other: CIStatusManifest | None, cid: str, head: str,
) -> tuple[TestPosition, ...]:
    indexes = {
        test: n for n, test in enumerate(other.expected_tests.get(cid, []), 1)
    } if other else {}
    rows = []
    for i, test in enumerate(manifest.expected_tests.get(cid, []), 1):
        rows.append(TestPosition(
            position=i, **report_rows_for_test(manifest, test, head),
            corresponding_position=indexes.get(test),
        ))
    return tuple(rows)


@dataclass(frozen=True)
class _Reports:
    previous: CIStatusManifest | None
    current: CIStatusManifest
    sources: tuple[RecoverySource, ...]
    conflicts: tuple[ConflictingObservation, ...]

    def for_comparison(
        self, sheet: VerificationSheet, number: int, proposed: CIStatusManifest | None = None,
    ) -> ReportSet:
        return ReportSet(
            key=number, head=sheet.context.head_sha, previous=self.previous,
            current=self.current, proposed=proposed,
            selected=frozenset(c.criterion_id for c in sheet.checks),
        )

    def recovery(self, sheet: VerificationSheet, cid: str) -> RecoveryChecklist:
        statuses = project_ci_statuses([cid], sheet.context.head_sha, self.current)
        return recovery_checklist(sheet, self.sources, tuple(statuses), self.conflicts, only=cid)


def _matches_sheet(sheet: VerificationSheet, manifest: CIStatusManifest) -> bool:
    context = sheet.context
    return (
        manifest.repository.casefold() == context.repository.casefold()
        and manifest.pr_number == context.pr_number
        and manifest.criteria_sha256 == context.criteria_sha256
        and any(run.head_sha == context.head_sha for run in manifest.runs)
    )


def pinned_reports(sheet: VerificationSheet, payloads: Sequence[bytes]) -> _Reports:
    pins = sheet.planned_ci
    if not 1 <= len(payloads) <= 2 or any(len(data) > MAX_CI_STATUS_BYTES for data in payloads):
        raise ValueError("Select one or two original CI files up to 1 MiB each.")
    raw = {sha256(data).hexdigest(): data for data in payloads}
    if len(raw) != len(payloads) or raw.keys() != set(pins):
        raise ValueError("Choose each original CI file exactly once. Check the fingerprints.")
    head = sheet.context.head_sha
    try:
        manifests = [load_ci_status_manifest(raw[digest]) for digest in pins]
        if any(not _matches_sheet(sheet, m) for m in manifests):
            raise ValueError
    except ValueError:
        raise ValueError(
            "Check the original manifest format, PR, requirements and commit against the worksheet."
        ) from None
    current = manifests[-1]
    previous = manifests[0] if len(manifests) == 2 else None
    if previous:
        sources = RecoverySource.from_pair(previous, current, pins[0], pins[1], head)
        conflicts = report_conflicts(previous, current, head)
    else:
        sources = (RecoverySource.capture(current, pins[0], head),)
        conflicts = ()
    return _Reports(previous, current, sources, conflicts)


def inspect_worksheet_ci(
    sheet: VerificationSheet, cid: str, payloads: Sequence[bytes], *,
    candidate_zip: bytes | None = None,
) -> WorksheetCI:
    """Rebuild a local view from exact original bytes. No edited worksheet fields are imported."""
    pins = sheet.planned_ci
    if cid not in {check.criterion_id for check in sheet.checks} or not pins:
        raise ValueError("Choose a check included in a worksheet planned with CI.")
    reports = pinned_reports(sheet, payloads)
    previous, current = reports.previous, reports.current
    head = sheet.context.head_sha
    return WorksheetCI(
        previous=_positions(previous, current, cid, head) if previous else (),
        current=_positions(current, previous, cid, head),
        candidates=(
            find_reports(candidate_zip, cid, head, current, previous)
            if candidate_zip is not None else None
        ),
        recovery=reports.recovery(sheet, cid),
    )


_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class WorksheetScan(ReportScan):
    format: Literal["scopeproof-worksheet-report-scan-v1"] = "scopeproof-worksheet-report-scan-v1"
    worksheet_sha256: _Digest
    manifest_sha256: tuple[_Digest, ...] = Field(min_length=1, max_length=2)


def scan_worksheet(
    sheet: VerificationSheet, payloads: Sequence[bytes], candidate_zip: bytes,
) -> WorksheetScan:
    reports = pinned_reports(sheet, payloads)
    scan = scan_reports(
        candidate_zip, tuple(check.criterion_id for check in sheet.checks),
        sheet.context.head_sha, reports.current, reports.previous,
    )
    return WorksheetScan(
        worksheet_sha256=sha256(sheet.export().encode()).hexdigest(),
        manifest_sha256=sheet.planned_ci, archive_sha256=scan.archive_sha256,
        members=scan.members, checks=scan.checks, details=scan.details,
    )


class WorkbookCheck(BaseModel, frozen=True, strict=True, extra="forbid"):
    sheet_number: int = Field(ge=1, le=10)
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    planned: bool
    missing_inputs: tuple[int, ...]
    follow_up: tuple[str, ...] = ()
    attempt_gaps: int = Field(default=0, ge=0)
    lost_reports: int = Field(default=0, ge=0)

    def label(self) -> str:
        if not self.planned:
            return "No CI planned"
        if self.missing_inputs:
            return "Missing CI inputs " + ", ".join(map(str, self.missing_inputs))
        hints = []
        if self.follow_up:
            hints.append(self.follow_up[0].removeprefix(f"{self.criterion_id} · "))
            if len(self.follow_up) > 1:
                hints.append(f"{len(self.follow_up) - 1} more")
        if self.attempt_gaps:
            hints.append(f"Attempt gaps {self.attempt_gaps}")
        if self.lost_reports:
            hints.append(f"Lost observations {self.lost_reports}")
        return " · ".join(hints) or "Inspect matching reports"


class WorkbookCI(BaseModel, frozen=True, strict=True, extra="forbid"):
    format: Literal["scopeproof-workbook-ci-v1"] = "scopeproof-workbook-ci-v1"
    guidance: str = (
        "Positions follow the worksheets in this ZIP. Missing inputs prevent inspection "
        "of that worksheet. Check sources and mappings separately. No test or decision is made."
    )
    items: tuple[WorkbookCheck, ...]
    shared_sources: tuple[SharedCISource, ...] = Field(default=(), exclude_if=lambda v: not v)


@dataclass(frozen=True)
class WorkbookInputs:
    """Ephemeral, matched bytes are never part of the queue or returned archive."""

    summary: WorkbookCI
    files: tuple[tuple[bytes, ...], ...] = field(repr=False)


def _review_identity(sheet: VerificationSheet) -> tuple[str, str, int, str, int, str]:
    c = sheet.context
    return c.review_id, c.repository, c.pr_number, c.head_sha, c.revision, c.criteria_sha256


def _read_pair(raw: bytes):
    saved = parse_ci_continuation(raw)
    r = saved.review
    key = (r.review_id, r.repository, r.pr_number, r.head_sha,
           r.criteria_revision_number, r.criteria_sha256)
    return key, saved.previous, saved.current


def _offline_pair(book: WorksheetArchive, raw: bytes) -> tuple[int, tuple[bytes, ...]]:
    identity, previous, current = _read_pair(raw)
    for index, sheet in enumerate(book.sheets):
        if (
            _review_identity(sheet) == identity
            and sheet.planned_ci == (previous.sha256, current.sha256)
            and previous.sha256 != current.sha256
        ):
            return index, (previous.decode(), current.decode())
    raise ValueError("Comparison does not match a worksheet.")


def workbook_inputs(book: WorksheetArchive, uploads: Sequence[bytes]) -> WorkbookInputs:
    """Only exact pinned bytes may travel between checks. Never pool comparison contents."""
    check_upload_sizes([len(raw) for raw in uploads], len(book.sheets))
    pins = {pin for sheet in book.sheets for pin in sheet.planned_ci}
    loose: dict[str, bytes] = {}
    pairs = {}
    for number, raw in enumerate(uploads, 1):
        digest = sha256(raw).hexdigest()
        if digest in pins and digest not in loose and len(raw) <= MAX_CI_STATUS_BYTES:
            loose[digest] = raw
            continue
        try:
            index, reports = _offline_pair(book, raw)
            if index in pairs:
                raise ValueError
            pairs[index] = reports
        except ValueError:
            raise ValueError(
                f"Check file {number}. Select each original manifest once or its exact "
                "saved comparison. Check the worksheet, order and fingerprints."
            ) from None
    files = []
    items = []
    comparisons = []
    for index, sheet in enumerate(book.sheets):
        planned = sheet.planned_ci
        if index in pairs and set(planned).intersection(loose):
            raise ValueError("Use either the comparison or its original files. Avoid duplicates.")
        missing = tuple(
            n for n, pin in enumerate(planned, 1) if pin not in loose and index not in pairs
        )
        inputs = pairs.get(index) or (() if missing else tuple(loose[p] for p in planned))
        reports = pinned_reports(sheet, inputs) if inputs else None
        if reports:
            comparisons.append(reports.for_comparison(sheet, index + 1))
        files.append(inputs)
        for check in sheet.checks:
            view = reports.recovery(sheet, check.criterion_id) if reports else None
            items.append(WorkbookCheck(
                sheet_number=index + 1, criterion_id=check.criterion_id,
                planned=bool(planned), missing_inputs=missing,
                follow_up=view.current_follow_up if view else (),
                attempt_gaps=len(view.missing_attempts) if view else 0,
                lost_reports=len(view.lost_observations) if view else 0,
            ))
    summary = WorkbookCI(items=tuple(items), shared_sources=shared_sources(comparisons))
    return WorkbookInputs(summary, tuple(files))


_Number = Annotated[int, Field(ge=1, le=10)]
_Member = Annotated[int, Field(ge=1, le=32)]
_Checks = Annotated[
    tuple[Annotated[str, Field(pattern=r"^AC-\d{2,}$")], ...], Field(max_length=MAX_CHECKS),
]


class WorksheetLead(BaseModel, frozen=True, strict=True, extra="forbid"):
    sheet_number: _Number
    current: _Checks
    previous: _Checks
    recovery: RecoveryLead | None = Field(default=None, exclude_if=lambda v: v is None)


class WorkbookMember(BaseModel, frozen=True, strict=True, extra="forbid"):
    member: _Member
    kind: Literal["Unverified JUnit", "ScopeProof manifest", "Constructed example",
                  "Unsupported report"]
    same_bytes_as: _Member | None
    leads: tuple[WorksheetLead, ...] = Field(max_length=10)

    @computed_field
    @property
    def multiple_worksheets(self) -> bool:
        return len(self.leads) > 1


class WorkbookReportIndex(BaseModel, frozen=True, strict=True, extra="forbid"):
    format: Literal["scopeproof-workbook-report-index-v1"] = "scopeproof-workbook-report-index-v1"
    archive_sha256: _Digest
    not_searched: tuple[_Number, ...]
    members: tuple[WorkbookMember, ...] = Field(min_length=1, max_length=32)
    guidance: str = (
        "Leads only, in original ZIP order. Worksheet numbers follow the opened pack. "
        "Only sheets with all original CI files were searched. Exact test IDs can recur "
        "across builds. JUnit cannot identify a commit. Each Actions lead is compared "
        "separately with the current assigned history. Inspect each worksheet separately "
        "and confirm the job, attempt, checkout and mapping. Nothing was imported."
    )


@dataclass(frozen=True, repr=False)
class _SearchTarget:
    criteria: tuple[str, ...]
    head: str
    reports: _Reports


@dataclass(frozen=True, repr=False)
class WorkbookSearch:
    index: WorkbookReportIndex
    archive: ReportArchive
    targets: dict[int, _SearchTarget]

    def inspect(self, number: int) -> ReportScan:
        if number not in self.targets:
            raise ValueError("Select a worksheet with all original CI files.")
        target = self.targets[number]
        return scan_parsed(
            self.archive, target.criteria, target.head,
            target.reports.current, target.reports.previous,
        )


def _matched(row: Positions | None) -> bool:
    return bool(row and (row.passed or row.failed or row.skipped))


def scan_workbook(
    book: WorksheetArchive, inputs: WorkbookInputs, candidate_zip: bytes,
) -> WorkbookSearch:
    """Index one ZIP by worksheet without attributing a result to any build."""
    archive = ReportArchive.read(candidate_zip)
    leads: list[list[WorksheetLead]] = [[] for _ in archive.parsed]
    targets = {}
    skipped = []
    for n, (sheet, files) in enumerate(zip(book.sheets, inputs.files, strict=True), 1):
        if not files:
            skipped.append(n)
            continue
        reports = pinned_reports(sheet, files)
        head = sheet.context.head_sha
        ids = tuple(check.criterion_id for check in sheet.checks)
        targets[n] = _SearchTarget(ids, head, reports)
        # Use the same exclusions as single-check inspection. Retain no outcome matrix.
        current: list[list[str]] = [[] for _ in leads]
        previous: list[list[str]] = [[] for _ in leads]
        different = set()
        for cid in ids:
            detail = archive.detail(cid, head, reports.current, reports.previous)
            for i, row in enumerate(detail.reports):
                if _matched(row.current):
                    current[i].append(cid)
                    if row.mapping_differs:
                        different.add(row.member)
                if _matched(row.previous):
                    previous[i].append(cid)
        sources = recovery_leads(
            archive, reports.current, head,
            {member for member, hits in enumerate(current, 1) if hits} - different,
        )
        for i, matches in enumerate(leads):
            if current[i] or previous[i]:
                matches.append(WorksheetLead(
                    sheet_number=n, current=tuple(current[i]), previous=tuple(previous[i]),
                    recovery=sources.get(i + 1),
                ))

    kinds = {"junit": "Unverified JUnit", "manifest": "ScopeProof manifest",
             "constructed": "Constructed example"}
    members = []
    seen = {}
    for number, (_, report) in enumerate(archive.parsed, 1):
        duplicate = None
        if report:
            duplicate = seen.get(report.artifact_sha256)
            seen.setdefault(report.artifact_sha256, number)
        members.append(WorkbookMember(
            member=number, kind=kinds[report.format] if report else "Unsupported report",
            same_bytes_as=duplicate, leads=tuple(leads[number - 1]),
        ))
    index = WorkbookReportIndex(
        archive_sha256=archive.digest, not_searched=tuple(skipped), members=tuple(members),
    )
    return WorkbookSearch(index, archive, targets)


_Test = Annotated[int, Field(ge=1, le=MAX_TESTS_PER_CRITERION)]


class RerunCheck(BaseModel, frozen=True, strict=True, extra="forbid"):
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    proposed_to_assigned: tuple[_Test | None, ...]
    added: tuple[_Test, ...]
    removed: tuple[_Test, ...]
    passed: tuple[_Test, ...]
    failed: tuple[_Test, ...]
    skipped: tuple[_Test, ...]
    missing: tuple[_Test, ...]
    conflicts: tuple[_Test, ...]
    assigned_conflicts: tuple[_Test, ...]
    lost_rows: tuple[_Row, ...]
    proposed_rows: tuple[_Row, ...]
    attempt_gaps: int = Field(ge=0)

    def summary(self) -> str:
        parts = [self.criterion_id]
        if not self.proposed_to_assigned:
            parts.append("No proposed mapping")
        for label, positions in (
            ("Conflicting proposed tests", self.conflicts),
            ("Conflicting assigned tests", self.assigned_conflicts),
            ("Removed assigned tests", self.removed), ("Added proposed tests", self.added),
            ("Reported passes", self.passed), ("Failures", self.failed), ("Skips", self.skipped),
            ("No execution reported", self.missing),
            ("Assigned rows missing original results", self.lost_rows),
            ("Proposed report rows", self.proposed_rows),
        ):
            if positions:
                parts.append(f"{label} " + ", ".join(map(str, positions)))
        if self.attempt_gaps:
            parts.append(f"Attempt gaps {self.attempt_gaps}")
        return " · ".join(parts)


class WorksheetRerun(BaseModel, frozen=True, strict=True, extra="forbid"):
    format: Literal["scopeproof-worksheet-rerun-v1"] = "scopeproof-worksheet-rerun-v1"
    planned_ci: tuple[_Digest, ...] = Field(min_length=1, max_length=2)
    plan_sha256: tuple[_Digest, ...] = Field(min_length=1, max_length=MAX_CHECKS)
    proposed_sha256: _Digest
    check_sources: tuple[_Row, ...]
    checks: tuple[RerunCheck, ...] = Field(min_length=1, max_length=MAX_CHECKS)
    guidance: str = (
        "Preview only. Assigned means the last original CI input. Proposed test numbers use the "
        "new mapping. Compare by corresponding positions. Conflicts include all original files. "
        "A missing original result means the same source no longer reports it here. "
        "Check source, checkout and mappings separately. File order cannot establish chronology. "
        "No evidence, worksheet or decision was updated."
    )


def _proposed_manifest(
    sheets: Sequence[VerificationSheet], raw: bytes,
) -> tuple[int, CIStatusManifest, str]:
    # Match against every worksheet, even if some originals are missing. Supplying fewer
    # original files must never disambiguate two reviews of the same PR and build.
    identity = previous = None
    try:
        try:
            manifest = load_ci_status_manifest(raw)
        except ValueError:
            identity, previous, current = _read_pair(raw)
            previous.decode()
            raw = current.decode()
            manifest = load_ci_status_manifest(raw)
    except ValueError:
        raise ValueError("Choose a valid new manifest or continued CI comparison.") from None
    matches = [
        i for i, sheet in enumerate(sheets) if _matches_sheet(sheet, manifest)
        and (identity is None or (
            _review_identity(sheet) == identity and sheet.planned_ci
            and previous.sha256 == sheet.planned_ci[-1]
        ))
    ]
    if len(matches) > 1:
        raise ValueError(
            "This report matches several worksheets. Choose a specific worksheet or "
            "use a saved comparison starting from the assigned CI file."
        )
    if not matches:
        raise ValueError(
            "Choose a manifest for this PR, commit and criteria or a saved comparison "
            "starting from the assigned CI file."
        )
    return matches[0], manifest, sha256(raw).hexdigest()


def compare_worksheet_rerun(
    sheet: VerificationSheet, originals: Sequence[bytes], raw: bytes,
) -> WorksheetRerun:
    """Inspect proposed evidence separately. Never rewrite the sheet's original input pins."""
    reports = pinned_reports(sheet, originals)
    _, proposed, digest = _proposed_manifest((sheet,), raw)
    return _compare_proposal(sheet, reports, proposed, digest)


def _compare_proposal(
    sheet: VerificationSheet, reports: _Reports, proposed: CIStatusManifest, digest: str,
) -> WorksheetRerun:
    if proposed == reports.current or proposed == reports.previous:
        raise ValueError("Choose a different report from the original worksheet inputs.")
    assigned = reports.current
    head = sheet.context.head_sha
    # Use test identities across all mappings. A moved test can still contradict an old result.
    outcomes: dict[str, set[str]] = {}
    warnings = set(reused_sources_by_run_id(proposed, head))
    for manifest in (reports.previous, assigned, proposed):
        if manifest is None:
            continue
        if manifest is not proposed:
            warnings.update(changed_job_sources(manifest, proposed, head))
        for run in manifest.runs:
            if run.head_sha == head:
                for name, outcome in run.outcomes.items():
                    outcomes.setdefault(name, set()).add(outcome)
    conflicts = {t for t, values in outcomes.items() if {"failed", "passed"} <= values}
    rows = [(i, r) for i, r in enumerate(proposed.runs, 1) if r.head_sha == head]
    observed = {}
    for _, run in rows:
        observed.setdefault(attempt_source_key(run), set()).update(run.outcomes.items())
    changes = {}
    for i, run in enumerate(assigned.runs, 1):
        if run.head_sha == head:
            prior = observed.get(attempt_source_key(run), set())
            changes[i] = {test for test, _ in run.outcomes.items() - prior}
    gaps = missing_actions_attempts(proposed, head)
    checks = []
    for check in sheet.checks:
        cid = check.criterion_id
        old = assigned.expected_tests.get(cid, [])
        latest = proposed.expected_tests.get(cid, [])
        positions = _positions(proposed, assigned, cid, head)
        before, after = set(old), set(latest)
        checks.append(RerunCheck(
            criterion_id=cid,
            proposed_to_assigned=tuple(p.corresponding_position for p in positions),
            added=tuple(p.position for p in positions if not p.corresponding_position),
            removed=tuple(i for i, test in enumerate(old, 1) if test not in after),
            passed=tuple(p.position for p in positions if p.passed_rows),
            failed=tuple(p.position for p in positions if p.failed_rows),
            skipped=tuple(p.position for p in positions if p.skipped_rows),
            missing=tuple(p.position for p in positions if not (p.failed_rows or p.passed_rows)),
            conflicts=tuple(i for i, test in enumerate(latest, 1) if test in conflicts),
            assigned_conflicts=tuple(i for i, test in enumerate(old, 1) if test in conflicts),
            lost_rows=tuple(i for i, tests in changes.items() if not before.isdisjoint(tests)),
            proposed_rows=tuple(i for i, r in rows if not after.isdisjoint(r.outcomes)),
            attempt_gaps=sum(cid in g.reported_criteria for g in gaps),
        ))
    return WorksheetRerun(
        planned_ci=sheet.planned_ci, plan_sha256=tuple(c.plan_sha256 for c in sheet.checks),
        proposed_sha256=digest, checks=tuple(checks),
        check_sources=tuple(
            i for i, r in enumerate(proposed.runs, 1)
            if r.head_sha != head or r.run_id in warnings or source_link_warning(r)
        ),
    )


class RerunMatch(BaseModel, frozen=True, strict=True, extra="forbid"):
    sheet_number: _Number
    file_number: _Number
    report: WorksheetRerun


class WorkbookReruns(BaseModel, frozen=True, strict=True, extra="forbid"):
    format: Literal["scopeproof-workbook-reruns-v1"] = "scopeproof-workbook-reruns-v1"
    matches: tuple[RerunMatch, ...] = Field(min_length=1, max_length=10)
    without_reruns: tuple[_Number, ...]
    missing_originals: tuple[_Number, ...]
    no_ci_planned: tuple[_Number, ...]
    shared_sources: tuple[SharedCISource, ...] = Field(default=(), exclude_if=lambda v: not v)
    guidance: str = (
        "Proposed file numbers follow the order supplied. Worksheet numbers follow the original "
        "ZIP. Missing reports leave verification open. No report is attached to a return."
    )


def compare_workbook_reruns(
    book: WorksheetArchive, inputs: WorkbookInputs, updates: Sequence[bytes],
) -> WorkbookReruns:
    """Match a batch once, failing the entire preview for ambiguous or incompatible inputs."""
    size = len(book.sheets)
    if not 1 <= len(updates) <= size or len(inputs.files) != size:
        raise ValueError("Choose up to one new report for each worksheet in the ZIP.")
    check_upload_sizes([len(raw) for raw in updates], size)
    matches = {}
    comparisons = {}
    for number, raw in enumerate(updates, 1):
        try:
            i, proposed, digest = _proposed_manifest(book.sheets, raw)
            if i in matches:
                raise ValueError("Choose only one new report per worksheet.")
            if not inputs.files[i]:
                raise ValueError(f"Restore the original CI files for worksheet {i + 1} first.")
            sheet = book.sheets[i]
            original = pinned_reports(sheet, inputs.files[i])
            comparisons[i] = original.for_comparison(sheet, i + 1, proposed)
            matches[i] = RerunMatch(
                sheet_number=i + 1, file_number=number,
                report=_compare_proposal(sheet, original, proposed, digest),
            )
        except ValueError as error:
            raise ValueError(f"Proposed input {number} · {error}") from None
    # A proposal may cite a job from another worksheet even when that worksheet
    # has no new report. Include only fully restored originals in this comparison.
    for i, sheet in enumerate(book.sheets):
        if i not in comparisons and inputs.files[i]:
            comparisons[i] = pinned_reports(sheet, inputs.files[i]).for_comparison(sheet, i + 1)
    return WorkbookReruns(
        shared_sources=shared_sources([comparisons[i] for i in sorted(comparisons)]),
        matches=tuple(matches[i] for i in sorted(matches)),
        without_reruns=tuple(i + 1 for i in range(size) if i not in matches),
        missing_originals=tuple(
            i + 1 for i, s in enumerate(book.sheets) if s.planned_ci and not inputs.files[i]
        ),
        no_ci_planned=tuple(i + 1 for i, s in enumerate(book.sheets) if not s.planned_ci),
    )
