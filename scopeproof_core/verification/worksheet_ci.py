"""Inspect worksheet reports locally without an active review or network."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field, computed_field

from scopeproof_core.reviews.ci_continuation import parse_ci_continuation
from scopeproof_core.reviews.ci_history import (
    changed_job_sources,
    missing_actions_attempts,
    reused_sources_by_run_id,
    source_link_warning,
)
from scopeproof_core.reviews.ci_shared_sources import SharedCISource, shared_sources
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    MAX_TESTS_PER_CRITERION,
    CIStatusManifest,
    ci_test_ids_text,
    load_ci_status_manifest,
)
from scopeproof_core.verification.ci_files import check_upload_sizes
from scopeproof_core.verification.recovery import RecoveryChecklist
from scopeproof_core.verification.report_candidates import (
    Positions,
    RecoveryLead,
    ReportArchive,
    ReportCandidates,
    ReportScan,
    find_reports,
    recovery_leads,
    scan_parsed,
)
from scopeproof_core.verification.session import MAX_CHECKS, VerificationSheet
from scopeproof_core.verification.worksheet_archive import WorksheetArchive
from scopeproof_core.verification.worksheet_reports import (
    PinnedReports,
    matches_sheet,
    pinned_reports,
    report_rows_for_test,
    worksheet_citation,
)
from scopeproof_core.verification.worksheet_retests import (
    FollowUpPlan,
    FollowUpReports,
    RetestTrace,
    locate_follow_up,
    trace_retests,
)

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
        rows.append(TestPosition(
            position=i, **report_rows_for_test(manifest, test, head),
            corresponding_position=indexes.get(test),
        ))
    return tuple(rows)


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
    sheet: VerificationSheet, payloads: Sequence[bytes], candidate_zip: bytes | ReportArchive,
) -> WorksheetScan:
    reports = pinned_reports(sheet, payloads)
    scan = scan_parsed(
        ReportArchive.read(candidate_zip) if isinstance(candidate_zip, bytes) else candidate_zip,
        tuple(check.criterion_id for check in sheet.checks),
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
    reports: PinnedReports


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
    book: WorksheetArchive, inputs: WorkbookInputs, candidate_zip: bytes | ReportArchive,
) -> WorkbookSearch:
    """Index one ZIP by worksheet without attributing a result to any build."""
    archive = (
        ReportArchive.read(candidate_zip) if isinstance(candidate_zip, bytes) else candidate_zip
    )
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
    retest_plan_sha256: _Digest | None = Field(default=None, exclude_if=lambda v: v is None)
    next_retests: FollowUpPlan | None = Field(default=None, exclude_if=lambda v: v is None)
    follow_up_reports: FollowUpReports | None = Field(default=None, exclude_if=lambda v: v is None)
    retests: tuple[RetestTrace, ...] = Field(default=(), exclude_if=lambda v: not v)
    check_sources: tuple[_Row, ...]
    checks: tuple[RerunCheck, ...] = Field(min_length=1, max_length=MAX_CHECKS)
    guidance: str = (
        "Preview only. Assigned means the last original CI input. Proposed test numbers use the "
        "new mapping. Compare by corresponding positions. Conflicts include all original files. "
        "A missing original result means the same source no longer reports it here. "
        "Retest rows follow the original worksheet list. Repeated and revised rows cite a "
        "source seen in the original files. A different citation does not prove new execution. "
        "Check source, checkout and mappings separately. File order cannot establish chronology. "
        "No evidence, worksheet or decision was updated."
    )


def _proposed_manifest(
    sheets: Sequence[VerificationSheet], raw: bytes,
) -> tuple[list[int], CIStatusManifest, str]:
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
        i for i, sheet in enumerate(sheets) if matches_sheet(sheet, manifest)
        and (identity is None or (
            _review_identity(sheet) == identity and sheet.planned_ci
            and previous.sha256 == sheet.planned_ci[-1]
        ))
    ]
    if not matches:
        raise ValueError(
            "Choose a manifest for this PR, commit and criteria or a saved comparison "
            "starting from the assigned CI file."
        )
    return matches, manifest, sha256(raw).hexdigest()


def compare_worksheet_rerun(
    sheet: VerificationSheet, originals: Sequence[bytes], raw: bytes, *,
    archive: ReportArchive | None = None,
) -> WorksheetRerun:
    """Inspect proposed evidence separately. Never rewrite the sheet's original input pins."""
    reports = pinned_reports(sheet, originals)
    _, proposed, digest = _proposed_manifest((sheet,), raw)
    return _compare_proposal(sheet, reports, proposed, digest, archive)


def reveal_rerun_tests(
    sheet: VerificationSheet, originals: Sequence[bytes], raw: bytes, expected: str,
) -> str:
    """Resolve only validated, still-mapped positions after an explicit local preview."""
    reports = pinned_reports(sheet, originals)
    _, proposed, digest = _proposed_manifest((sheet,), raw)
    plan = _compare_proposal(sheet, reports, proposed, digest).next_retests
    if not plan or not plan.tests or plan.preview_sha256 != expected:
        raise ValueError("Preview a nonempty follow-up list for this worksheet and proposed CI.")
    return ci_test_ids_text(list(plan.names(proposed)))


def _compare_proposal(
    sheet: VerificationSheet, reports: PinnedReports, proposed: CIStatusManifest, digest: str,
    archive: ReportArchive | None = None,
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
        observed.setdefault(worksheet_citation(run), set()).update(run.outcomes.items())
    changes = {}
    for i, run in enumerate(assigned.runs, 1):
        if run.head_sha == head:
            prior = observed.get(worksheet_citation(run), set())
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
    plan, retests = trace_retests(sheet, reports, proposed, conflicts, digest)
    return WorksheetRerun(
        retest_plan_sha256=plan.original_plan_sha256, retests=retests, next_retests=plan,
        follow_up_reports=locate_follow_up(archive, plan, proposed, head) if archive else None,
        planned_ci=sheet.planned_ci, plan_sha256=tuple(c.plan_sha256 for c in sheet.checks),
        proposed_sha256=digest, checks=tuple(checks),
        check_sources=tuple(
            i for i, r in enumerate(proposed.runs, 1)
            if r.head_sha != head or r.run_id in warnings or source_link_warning(r)
        ),
    )


class RerunChoice(BaseModel, frozen=True, strict=True, extra="forbid", hide_input_in_errors=True):
    file_number: _Number
    sheet_number: _Number
    preview_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class RerunChoicesRequired(ValueError):
    """Local choices only. Keep names, private instructions and results out of the error."""

    def __init__(
        self, preview: str, candidates: dict[int, dict[int, str]], digests: dict[int, str],
    ):
        self.preview = preview
        self.candidates = candidates
        self.digests = digests
        options = ". ".join(
            f"File {n} matches several worksheets ({', '.join(map(str, rows))})"
            for n, rows in candidates.items()
        )
        super().__init__(
            f"{options}. Choose one worksheet per ambiguous file using preview {preview}. "
            "Use --rerun-sheet FILE_NUMBER SHEET_NUMBER PREVIEW_SHA256 or a saved comparison."
        )


def _reviewer_choices(
    book: WorksheetArchive, inputs: WorkbookInputs, updates: Sequence[bytes],
    ambiguous: dict[int, list[int]], choices: Sequence[RerunChoice],
) -> dict[int, int]:
    if not ambiguous and not choices:
        return {}
    # Sheet order and instructions matter. Editing observations cannot redirect a proposal.
    pin = sha256(b"worksheet-reruns-v1")
    for sheet, files in zip(book.sheets, inputs.files, strict=True):
        plan = sheet.model_dump_json(exclude={"checks": {"__all__": {"observation"}}})
        pin.update(sha256(plan.encode()).digest())
        pin.update(bytes([bool(files)]))
    digests = {}
    for n, raw in enumerate(updates, 1):
        digest = sha256(raw)
        pin.update(digest.digest())
        digests[n] = digest.hexdigest()
    preview = pin.hexdigest()
    if not choices:
        candidates = {}
        for n, indexes in ambiguous.items():
            labels = {}
            for i in indexes:
                ctx = book.sheets[i].context
                label = (
                    f"Worksheet {i + 1} · {ctx.review_id} · PR #{ctx.pr_number} · "
                    f"{ctx.head_sha[:12]}"
                )
                labels[i + 1] = label + ("" if inputs.files[i] else " · Missing original CI")
            candidates[n] = labels
        raise RerunChoicesRequired(preview, candidates, digests)
    selected = {c.file_number: c.sheet_number - 1 for c in choices}
    if (
        len(selected) != len(choices) or selected.keys() != ambiguous.keys()
        or any(c.preview_sha256 != preview for c in choices)
        or any(i not in ambiguous[n] for n, i in selected.items())
    ):
        raise ValueError("Reopen the rerun preview and choose each ambiguous file exactly once.")
    return selected


class RerunMatch(BaseModel, frozen=True, strict=True, extra="forbid"):
    reviewer_selected: bool = Field(default=False, exclude_if=lambda value: not value)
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
    book: WorksheetArchive, inputs: WorkbookInputs, updates: Sequence[bytes], *,
    archive: ReportArchive | None = None, choices: Sequence[RerunChoice] = (),
) -> WorkbookReruns:
    """Require a fresh reviewer selection for every ambiguous input before comparing any."""
    size = len(book.sheets)
    if not 1 <= len(updates) <= size or len(inputs.files) != size:
        raise ValueError("Choose up to one new report for each worksheet in the ZIP.")
    check_upload_sizes([len(raw) for raw in updates], size)
    parsed = []
    ambiguous = {}
    for number, raw in enumerate(updates, 1):
        try:
            rows = _proposed_manifest(book.sheets, raw)
        except ValueError as error:
            raise ValueError(f"Proposed input {number} · {error}") from None
        if len(rows[0]) > 1:
            ambiguous[number] = rows[0]
        parsed.append(rows)
    if any(
        parsed[n - 1][1] == row[1]
        for n in ambiguous for m, row in enumerate(parsed, 1) if n != m
    ):
        raise ValueError("Choose each distinct proposal once. Check repeated reports separately.")
    selected = _reviewer_choices(book, inputs, updates, ambiguous, choices)
    matches = {}
    comparisons = {}
    for number, (indexes, proposed, digest) in enumerate(parsed, 1):
        try:
            i = selected.get(number, indexes[0])
            if i in matches:
                raise ValueError("Choose only one new report per worksheet.")
            if not inputs.files[i]:
                raise ValueError(f"Restore the original CI files for worksheet {i + 1} first.")
            sheet = book.sheets[i]
            original = pinned_reports(sheet, inputs.files[i])
            comparisons[i] = original.for_comparison(sheet, i + 1, proposed)
            matches[i] = RerunMatch(
                sheet_number=i + 1, file_number=number, reviewer_selected=number in selected,
                report=_compare_proposal(sheet, original, proposed, digest, archive),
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
