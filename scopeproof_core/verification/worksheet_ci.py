"""Inspect worksheet reports locally without an active review or network."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field, computed_field

from scopeproof_core.reviews.ci_comparison import ConflictingObservation, report_conflicts
from scopeproof_core.reviews.ci_continuation import parse_ci_continuation
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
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
    ReportArchive,
    ReportCandidates,
    ReportScan,
    find_reports,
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


def _positions(
    manifest: CIStatusManifest, other: CIStatusManifest | None, cid: str, head: str,
) -> tuple[TestPosition, ...]:
    indexes = {
        test: n for n, test in enumerate(other.expected_tests.get(cid, []), 1)
    } if other else {}
    rows = []
    for i, test in enumerate(manifest.expected_tests.get(cid, []), 1):
        reports: dict[str, list[int]] = {"passed": [], "failed": [], "skipped": [], "other": []}
        for n, run in enumerate(manifest.runs, 1):
            if test in run.outcomes:
                reports[run.outcomes[test] if run.head_sha == head else "other"].append(n)
        rows.append(TestPosition(
            position=i, passed_rows=tuple(reports["passed"]), failed_rows=tuple(reports["failed"]),
            skipped_rows=tuple(reports["skipped"]), other_commit_rows=tuple(reports["other"]),
            corresponding_position=indexes.get(test),
        ))
    return tuple(rows)


@dataclass(frozen=True)
class _Reports:
    previous: CIStatusManifest | None
    current: CIStatusManifest
    sources: tuple[RecoverySource, ...]
    conflicts: tuple[ConflictingObservation, ...]

    def recovery(self, sheet: VerificationSheet, cid: str) -> RecoveryChecklist:
        statuses = project_ci_statuses([cid], sheet.context.head_sha, self.current)
        return recovery_checklist(sheet, self.sources, tuple(statuses), self.conflicts, only=cid)


def _reports(sheet: VerificationSheet, payloads: Sequence[bytes]) -> _Reports:
    pins = sheet.planned_ci
    if not 1 <= len(payloads) <= 2 or any(len(data) > MAX_CI_STATUS_BYTES for data in payloads):
        raise ValueError("Select one or two original CI files up to 1 MiB each.")
    raw = {sha256(data).hexdigest(): data for data in payloads}
    if len(raw) != len(payloads) or raw.keys() != set(pins):
        raise ValueError("Choose each original CI file exactly once. Check the fingerprints.")
    context = sheet.context
    head = context.head_sha
    try:
        manifests = [load_ci_status_manifest(raw[digest]) for digest in pins]
        if any(
            m.repository.casefold() != context.repository.casefold()
            or m.pr_number != context.pr_number or m.criteria_sha256 != context.criteria_sha256
            or not any(run.head_sha == head for run in m.runs)
            for m in manifests
        ):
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
    reports = _reports(sheet, payloads)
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
    reports = _reports(sheet, payloads)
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


@dataclass(frozen=True)
class WorkbookInputs:
    """Ephemeral, matched bytes are never part of the queue or returned archive."""

    summary: WorkbookCI
    files: tuple[tuple[bytes, ...], ...] = field(repr=False)


def _offline_pair(book: WorksheetArchive, raw: bytes) -> tuple[int, tuple[bytes, ...]]:
    saved = parse_ci_continuation(raw)
    review = saved.review
    for index, sheet in enumerate(book.sheets):
        context = sheet.context
        if (
            context.review_id == review.review_id and context.repository == review.repository
            and context.pr_number == review.pr_number and context.head_sha == review.head_sha
            and context.revision == review.criteria_revision_number
            and context.criteria_sha256 == review.criteria_sha256
            and sheet.planned_ci == (saved.previous.sha256, saved.current.sha256)
            and saved.previous.sha256 != saved.current.sha256
        ):
            return index, (saved.previous.decode(), saved.current.decode())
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
    for index, sheet in enumerate(book.sheets):
        planned = sheet.planned_ci
        if index in pairs and set(planned).intersection(loose):
            raise ValueError("Use either the comparison or its original files. Avoid duplicates.")
        missing = tuple(
            n for n, pin in enumerate(planned, 1) if pin not in loose and index not in pairs
        )
        inputs = pairs.get(index) or (() if missing else tuple(loose[p] for p in planned))
        reports = _reports(sheet, inputs) if inputs else None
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
    return WorkbookInputs(WorkbookCI(items=tuple(items)), tuple(files))


_Number = Annotated[int, Field(ge=1, le=10)]
_Member = Annotated[int, Field(ge=1, le=32)]
_Checks = Annotated[
    tuple[Annotated[str, Field(pattern=r"^AC-\d{2,}$")], ...], Field(max_length=MAX_CHECKS),
]


class WorksheetLead(BaseModel, frozen=True, strict=True, extra="forbid"):
    sheet_number: _Number
    current: _Checks
    previous: _Checks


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
        "across builds. JUnit cannot identify a commit. Inspect each worksheet separately "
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
        reports = _reports(sheet, files)
        head = sheet.context.head_sha
        ids = tuple(check.criterion_id for check in sheet.checks)
        targets[n] = _SearchTarget(ids, head, reports)
        # Use the same exclusions as single-check inspection. Retain no outcome matrix.
        current: list[list[str]] = [[] for _ in leads]
        previous: list[list[str]] = [[] for _ in leads]
        for cid in ids:
            detail = archive.detail(cid, head, reports.current, reports.previous)
            for i, row in enumerate(detail.reports):
                if _matched(row.current):
                    current[i].append(cid)
                if _matched(row.previous):
                    previous[i].append(cid)
        for i, matches in enumerate(leads):
            if current[i] or previous[i]:
                matches.append(WorksheetLead(
                    sheet_number=n, current=tuple(current[i]), previous=tuple(previous[i]),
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
