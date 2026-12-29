"""Find exact mapped test IDs across a validated ZIP without importing any results."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.importers.ci_artifact import iter_ci_reports
from scopeproof_core.importers.ci_attempt import ParsedCIAttempt
from scopeproof_core.reviews.ci_history import saved_actions_runs
from scopeproof_core.reviews.ci_preparation import (
    conflicting_assignments,
    extended_attempt_history,
    github_attempt_link,
    github_numbered_job_link,
)
from scopeproof_core.reviews.ci_status import (
    MAX_GUIDED_ATTEMPTS,
    MAX_TESTS_PER_CRITERION,
    CIStatusManifest,
    CIStatusRun,
    github_actions_identity,
    project_ci_statuses,
)

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_MemberNumber = Annotated[int, Field(gt=0, le=32)]
_Position = Annotated[int, Field(ge=1, le=MAX_TESTS_PER_CRITERION)]
_Context = Literal[
    "Unverified JUnit", "Matching PR, criteria and head fields", "Other PR or requirements",
    "Other commit", "Unsupported report", "Constructed example",
]


class _Entry(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class Positions(_Entry):
    passed: tuple[_Position, ...]
    failed: tuple[_Position, ...]
    skipped: tuple[_Position, ...]


class Member(_Entry):
    member: _MemberNumber
    context: _Context
    same_bytes_as: _MemberNumber | None
    check_warnings: bool


class Candidate(Member):
    name: str = Field(default="", exclude=True, repr=False)
    mapping_differs: bool
    previous: Positions | None
    current: Positions | None


class ReportCandidates(_Entry):
    archive_sha256: _Digest
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    reports: tuple[Candidate, ...] = Field(min_length=1, max_length=32)
    previous_conflicts: tuple[_Position, ...]
    current_conflicts: tuple[_Position, ...]
    guidance: str = (
        "Leads only. Test numbers follow the original mappings. Member numbers follow the "
        "unfiltered ZIP listing. Exact identifiers can recur across builds. Check the original "
        "job, attempt, checkout, assertions and mappings separately. Nothing was imported."
    )


def _positions(tests: list[str], outcomes: dict[str, str]) -> Positions:
    def matches(status: str) -> tuple[int, ...]:
        return tuple(i for i, test in enumerate(tests, 1) if outcomes.get(test) == status)

    return Positions(passed=matches("passed"), failed=matches("failed"), skipped=matches("skipped"))


def _conflicts(rows: list[Positions | None]) -> tuple[int, ...]:
    passed = {pos for row in rows if row for pos in row.passed}
    failed = {pos for row in rows if row for pos in row.failed}
    return tuple(sorted(passed & failed))


@dataclass(frozen=True, repr=False)
class ReportArchive:
    """Bounded in-memory lookup. Keep names and parsed reports out of exported indexes."""

    digest: str
    parsed: tuple[tuple[str, ParsedCIAttempt | None], ...]

    @classmethod
    def read(cls, payload: bytes) -> "ReportArchive":
        return cls(sha256(payload).hexdigest(), tuple(iter_ci_reports(payload)))

    def detail(
        self, cid: str, head: str, current: CIStatusManifest, previous: CIStatusManifest | None,
    ) -> ReportCandidates:
        return _detail(self.parsed, self.digest, cid, head, current, previous)


def find_reports(
    payload: bytes, cid: str, head: str, current: CIStatusManifest,
    previous: CIStatusManifest | None = None,
) -> ReportCandidates:
    """Compare against caller-validated manifests. Never use candidate mappings as authority."""
    return ReportArchive.read(payload).detail(cid, head, current, previous)


def _detail(
    parsed: tuple[tuple[str, ParsedCIAttempt | None], ...], digest: str, cid: str, head: str,
    current: CIStatusManifest, previous: CIStatusManifest | None,
) -> ReportCandidates:
    reports = []
    seen = {}
    tests = current.expected_tests.get(cid, [])
    for i, (name, report) in enumerate(parsed, 1):
        context: _Context
        earlier = latest = duplicate = None
        warnings = differs = False
        if report is None:
            context = "Unsupported report"
        else:
            duplicate = seen.get(report.artifact_sha256)
            seen.setdefault(report.artifact_sha256, i)
            if report.format == "constructed":
                context = "Constructed example"
            elif report.format == "junit":
                context = "Unverified JUnit"
            elif (
                (report.repository or "").casefold() != current.repository.casefold()
                or report.pr_number != current.pr_number
                or report.criteria_sha256 != current.criteria_sha256
            ):
                context = "Other PR or requirements"
            elif report.head_sha != head:
                context = "Other commit"
            else:
                context = "Matching PR, criteria and head fields"
                differs = set(report.suggested_mappings.get(cid, [])) != set(tests)
            if context in ("Unverified JUnit", "Matching PR, criteria and head fields"):
                warnings = bool(report.warnings or report.zero_assertion_digests)
                latest = _positions(tests, report.outcomes)
                if previous is not None:
                    earlier = _positions(previous.expected_tests.get(cid, []), report.outcomes)
        reports.append(Candidate(
            member=i, name=name, context=context, same_bytes_as=duplicate,
            check_warnings=warnings, mapping_differs=differs, current=latest, previous=earlier,
        ))
    return ReportCandidates(
        archive_sha256=digest, criterion_id=cid, reports=tuple(reports),
        previous_conflicts=_conflicts([r.previous for r in reports]),
        current_conflicts=_conflicts([r.current for r in reports]),
    )


RecoveryTarget = Literal["missing", "later"] | tuple[str, int]


class RecoveryLead(_Entry):
    """A direct citation that could extend one pinned history, considered in isolation."""

    kind: Literal["Missing attempt", "Later rerun", "Parallel job"]
    run: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    attempt: int = Field(gt=0, le=999999)
    job: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")] | None

    def label(self) -> str:
        job = f" · Job {self.job}" if self.job else ""
        return f"{self.kind} · Run {self.run} · Attempt {self.attempt}{job}"


class RecoveryChoice(_Entry):
    """Positions refer only to the saved requirement. Member identity is local to this ZIP."""

    member: _MemberNumber
    run: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    attempt: int = Field(gt=0, le=999999)
    job: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")] | None
    unreported: tuple[_Position, ...]
    disputed: tuple[_Position, ...]
    skipped: tuple[_Position, ...]
    failed: tuple[_Position, ...]
    stale: tuple[_Position, ...]
    opposes_pass: tuple[_Position, ...]
    skip_only: tuple[_Position, ...]


def missing_report_choices(
    archive: ReportArchive, saved: CIStatusManifest, head: str, cid: str,
) -> tuple[RecoveryChoice, ...]:
    return recovery_choices(archive, saved, head, cid, "missing")


def recovery_leads(
    archive: ReportArchive, saved: CIStatusManifest, head: str, members: set[int], *,
    target: RecoveryTarget | None = None, selected: tuple[CIStatusRun, ...] = (),
) -> dict[int, RecoveryLead]:
    """Check each matching member once per history, regardless of the number of gaps."""
    if (
        not members or len(saved.runs) + len(selected) >= MAX_GUIDED_ATTEMPTS
        or any(r.head_sha != head for r in (*saved.runs, *selected))
    ):
        return {}
    histories = {r.run_id: r for r in saved_actions_runs(saved, head)}
    leads = {}
    seen = set()
    for member, (_, report) in enumerate(archive.parsed, 1):
        if not report or report.format != "manifest" or report.artifact_sha256 in seen:
            continue
        seen.add(report.artifact_sha256)
        if (
            member not in members or report.head_sha != head
            or (report.repository or "").casefold() != saved.repository.casefold()
            or report.pr_number != saved.pr_number
            or report.criteria_sha256 != saved.criteria_sha256
            or not report.source_url or any(report.run_id == r.run_id for r in saved.runs)
        ):
            continue
        link = report.source_url
        job = github_numbered_job_link(link, saved.repository)
        source = job[:2] if job else github_attempt_link(link, saved.repository)
        if not source or not github_actions_identity(
            link, include_subpaths=True, run_id=report.run_id,
        ):
            continue
        run, number = source
        history = histories.get(run)
        if not history:
            continue
        mode: RecoveryTarget
        if number > history.latest_saved:
            mode = "later"
        elif number not in history.attempts:
            mode = "missing"
        elif job:
            mode = source
        else:
            continue
        if target is not None and mode != target:
            continue
        if conflicting_assignments(saved.expected_tests, report.suggested_mappings):
            continue
        try:
            incoming = CIStatusRun(
                run_id=report.run_id, head_sha=head, source_url=link, outcomes=report.outcomes,
            )
            extended_attempt_history(
                saved, (*selected, incoming), fill_gap=mode == "missing",
                parallel_to=mode if isinstance(mode, tuple) else None,
            )
        except ValueError:
            continue
        leads[member] = RecoveryLead(
            kind="Missing attempt" if mode == "missing" else
            "Later rerun" if mode == "later" else "Parallel job",
            run=run, attempt=number, job=job[2] if job else None,
        )
    return leads


def recovery_choices(
    archive: ReportArchive, saved: CIStatusManifest, head: str, cid: str,
    target: RecoveryTarget, selected: tuple[CIStatusRun, ...] = (),
) -> tuple[RecoveryChoice, ...]:
    """Suggest only direct citations compatible with this mode and earlier selections."""
    if not saved.expected_tests.get(cid):
        return ()
    detail = archive.detail(cid, head, saved, None)
    leads = recovery_leads(
        archive, saved, head, {row.member for row in detail.reports if row.current},
        target=target, selected=selected,
    )
    if not leads:
        return ()
    status, = project_ci_statuses([cid], head, saved)
    choices = []
    for row in detail.reports:
        matches = row.current
        lead = leads.get(row.member)
        if not lead or not matches:
            continue
        executed = set(matches.failed + matches.passed)
        if not executed and not matches.skipped:
            continue
        by_reason: dict[str, list[int]] = {}
        for pos, test in enumerate(status.tests, 1):
            if pos not in executed:
                continue
            reason = test.status
            if test.status == "unknown":
                reason = "disputed" if test.run_ids else "unreported"
            elif test.status == "passed" and pos not in matches.failed:
                continue
            by_reason.setdefault(reason, []).append(pos)
        choices.append(RecoveryChoice(
            member=row.member, run=lead.run, attempt=lead.attempt, job=lead.job,
            unreported=tuple(by_reason.get("unreported", ())),
            disputed=tuple(by_reason.get("disputed", ())),
            skipped=tuple(by_reason.get("skipped", ())), failed=tuple(by_reason.get("failed", ())),
            stale=tuple(by_reason.get("stale", ())),
            opposes_pass=tuple(by_reason.get("passed", ())),
            skip_only=matches.skipped,
        ))
    return tuple(sorted(choices, key=lambda item: (item.run, item.attempt, item.member)))


class MappingHits(_Entry):
    mapped: int = Field(ge=0, le=MAX_TESTS_PER_CRITERION)
    members: tuple[_MemberNumber, ...]
    failures: tuple[_Position, ...]
    conflicts: tuple[_Position, ...]
    opposes_original: tuple[_Position, ...]
    skipped_only: tuple[_Position, ...]
    missing: tuple[_Position, ...]
    different_mapping_members: tuple[_MemberNumber, ...]


class CheckHits(_Entry):
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    current: MappingHits
    previous: MappingHits | None


class ReportScan(_Entry):
    archive_sha256: _Digest
    members: tuple[Member, ...] = Field(min_length=1, max_length=32)
    checks: tuple[CheckHits, ...] = Field(min_length=1, max_length=512)
    details: dict[str, ReportCandidates] = Field(default_factory=dict, exclude=True, repr=False)
    guidance: str = (
        "Reading leads only. Members are numbered in original ZIP order. Other numbers are "
        "test positions within each named mapping. Conflicts compare ZIP passes and failures. "
        "Opposes original compares these with the opposite outcome on the same head in that "
        "mapping's original file. A skip alone and a missing test leave execution unresolved. "
        "JUnit provenance is unknown. Confirm the job, attempt, checkout and test mapping "
        "before using any report. No result was imported."
    )


def _hits(
    view: ReportCandidates, manifest: CIStatusManifest, head: str,
    parsed: tuple[tuple[str, ParsedCIAttempt | None], ...], *, previous: bool,
) -> MappingHits:
    tests = manifest.expected_tests.get(view.criterion_id, [])
    expected = set(tests)
    members = []
    differs = []
    passed: set[int] = set()
    failed: set[int] = set()
    skips: set[int] = set()
    for row, (_, report) in zip(view.reports, parsed, strict=True):
        positions = row.previous if previous else row.current
        if not positions or not (positions.passed or positions.failed or positions.skipped):
            continue
        members.append(row.member)
        passed.update(positions.passed)
        failed.update(positions.failed)
        skips.update(positions.skipped)
        if (
            report and row.context == "Matching PR, criteria and head fields"
            and set(report.suggested_mappings.get(view.criterion_id, ())) != expected
        ):
            differs.append(row.member)
    opposes = {
        pos for run in manifest.runs if run.head_sha == head
        for pos in passed | failed
        if (
            (pos in failed and run.outcomes.get(tests[pos - 1]) == "passed")
            or (pos in passed and run.outcomes.get(tests[pos - 1]) == "failed")
        )
    }
    return MappingHits(
        mapped=len(tests), members=tuple(members), failures=tuple(sorted(failed)),
        conflicts=tuple(sorted(passed & failed)), opposes_original=tuple(sorted(opposes)),
        skipped_only=tuple(sorted(skips - passed - failed)),
        missing=tuple(sorted(set(range(1, len(tests) + 1)) - passed - failed - skips)),
        different_mapping_members=tuple(differs),
    )


def scan_reports(
    payload: bytes, criteria: tuple[str, ...], head: str, current: CIStatusManifest,
    previous: CIStatusManifest | None = None,
) -> ReportScan:
    """Inspect once, in memory. Never combine different worksheets or untrusted mappings."""
    return scan_parsed(ReportArchive.read(payload), criteria, head, current, previous)


def scan_parsed(
    archive: ReportArchive, criteria: tuple[str, ...], head: str, current: CIStatusManifest,
    previous: CIStatusManifest | None = None,
) -> ReportScan:
    if not 1 <= len(criteria) <= 512 or len(set(criteria)) != len(criteria):
        raise ValueError("Choose distinct requirements from one build.")
    digest, parsed = archive.digest, archive.parsed
    checks = []
    details = {}
    for cid in criteria:
        view = archive.detail(cid, head, current, previous)
        details[cid] = view
        checks.append(CheckHits(
            criterion_id=cid, current=_hits(view, current, head, parsed, previous=False),
            previous=_hits(view, previous, head, parsed, previous=True) if previous else None,
        ))
    return ReportScan(
        archive_sha256=digest, members=tuple(
            Member(
                member=r.member, context=r.context, same_bytes_as=r.same_bytes_as,
                check_warnings=r.check_warnings,
            ) for r in view.reports
        ),
        checks=tuple(checks), details=details,
    )
