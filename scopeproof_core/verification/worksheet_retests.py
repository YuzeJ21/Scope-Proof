"""Find tests to investigate within one offline assignment. Never generate runner commands."""

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from scopeproof_core.reviews.ci_status import (
    MAX_TEST_MAPPINGS,
    CIStatusManifest,
    ci_test_ids_text,
    criteria_by_test,
    project_ci_statuses,
)
from scopeproof_core.verification.recovery import RecoveryChecklist, recovery_checklist
from scopeproof_core.verification.report_candidates import (
    Member,
    RecoveryLead,
    ReportArchive,
    recovery_leads,
)
from scopeproof_core.verification.session import VerificationSheet
from scopeproof_core.verification.worksheet_reports import (
    PinnedReports,
    pinned_reports,
    report_rows_for_test,
    worksheet_citation,
)

_Position = Annotated[str, Field(pattern=r"^AC-[0-9]{2,}\.[1-9][0-9]*$")]
_Row = Annotated[int, Field(ge=1, le=100)]
_Reason = Literal[
    "Conflicting outcomes", "Failure", "Skipped", "Skipped alongside a pass",
    "Other commit only", "Missing result", "Earlier execution missing",
]


class _Entry(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class RetestRows(_Entry):
    passed_rows: tuple[_Row, ...]
    failed_rows: tuple[_Row, ...]
    skipped_rows: tuple[_Row, ...]
    other_commit_rows: tuple[_Row, ...]

    def label(self) -> str:
        return " · ".join(
            f"{name} " + ", ".join(map(str, rows))
            for name, rows in (
                ("Pass", self.passed_rows), ("Failure", self.failed_rows),
                ("Skip", self.skipped_rows), ("Other commit", self.other_commit_rows),
            ) if rows
        ) or "No report row"


class RetestItem(_Entry):
    links: tuple[_Position, ...] = Field(min_length=1)
    earlier_links: tuple[_Position, ...]
    reasons: tuple[_Reason, ...] = Field(min_length=1)
    previous: RetestRows | None
    current: RetestRows


class RetestPlan(_Entry):
    format: Literal["scopeproof-worksheet-retests-v1"] = "scopeproof-worksheet-retests-v1"
    tests: tuple[RetestItem, ...] = Field(max_length=MAX_TEST_MAPPINGS)
    removed_links: tuple[_Position, ...] = Field(max_length=MAX_TEST_MAPPINGS)
    recovery: RecoveryChecklist
    guidance: str = (
        "Each test appears once for these checks. AC-01.2 means the second test for AC-01 "
        "in that input. Compare report rows in each original file. Check removed links, "
        "lost reports and missing attempts separately. A short or empty list cannot prove "
        "coverage. Verify the mapping, actual job and checkout before rerunning."
    )

    @computed_field
    @property
    def preview_sha256(self) -> str:
        return sha256(self.model_dump_json(exclude_computed_fields=True).encode()).hexdigest()


@dataclass(frozen=True, repr=False)
class RetestSelection:
    preview: RetestPlan
    _ids: tuple[str, ...]

    def reveal(self, digest: str) -> str:
        if digest != self.preview.preview_sha256 or not self._ids:
            raise ValueError("Preview a nonempty retest list for this worksheet and CI selection.")
        return ci_test_ids_text(list(self._ids))


def _links(manifest: CIStatusManifest, ids: tuple[str, ...]) -> dict[str, list[str]]:
    links: dict[str, list[str]] = {}
    for cid in ids:
        for position, test in enumerate(manifest.expected_tests.get(cid, ()), 1):
            links.setdefault(test, []).append(f"{cid}.{position}")
    return links


def plan_retests(
    sheet: VerificationSheet, files: Sequence[bytes], *, only: str | None = None,
) -> RetestSelection:
    return _selection(sheet, pinned_reports(sheet, files), only=only)


def _reasons(rows: RetestRows, conflicting: bool) -> list[_Reason]:
    reasons = []
    if conflicting or (rows.passed_rows and rows.failed_rows):
        reasons.append("Conflicting outcomes")
    if rows.failed_rows:
        reasons.append("Failure")
    if rows.skipped_rows:
        reasons.append("Skipped alongside a pass" if rows.passed_rows else "Skipped")
    if not (rows.passed_rows or rows.failed_rows or rows.skipped_rows):
        reasons.append("Other commit only" if rows.other_commit_rows else "Missing result")
    return reasons


def _selection(
    sheet: VerificationSheet, reports: PinnedReports, *, only: str | None = None,
) -> RetestSelection:
    current, previous = reports.current, reports.previous
    head = sheet.context.head_sha
    selected = tuple(c.criterion_id for c in sheet.checks)
    statuses = project_ci_statuses(selected, head, current)
    recovery = recovery_checklist(
        sheet, reports.sources, tuple(statuses), reports.conflicts, only=only,
    )
    links = _links(current, recovery.selected)
    earlier = _links(previous, recovery.selected) if previous else {}
    # Compare membership by ID within each check, independent of report and mapping order.
    memberships = {cid: set(current.expected_tests.get(cid, ())) for cid in recovery.selected}
    removed = tuple(
        link for test, refs in earlier.items() for link in refs
        if test not in memberships[link.split(".")[0]]
    )
    lost = {
        previous.expected_tests[row.criterion_id][pos - 1]
        for row in recovery.lost_observations for pos in row.previous_tests
    } if previous else set()
    conflicts = {row.test_id for row in reports.conflicts}
    items, names = [], []
    for test, refs in links.items():
        now = RetestRows(**report_rows_for_test(current, test, head))
        reasons = _reasons(now, test in conflicts)
        if test in lost:
            reasons.append("Earlier execution missing")
        if reasons:
            names.append(test)
            items.append(RetestItem(
                links=tuple(refs), earlier_links=tuple(earlier.get(test, ())),
                reasons=tuple(reasons), current=now,
                previous=(
                    RetestRows(**report_rows_for_test(previous, test, head)) if previous else None
                ),
            ))
    return RetestSelection(
        RetestPlan(tests=tuple(items), removed_links=removed, recovery=recovery), tuple(names),
    )


class RetestTrace(_Entry):
    """Compare one exact test ID with its earlier citations without releasing the ID."""

    assigned_links: tuple[_Position, ...] = Field(min_length=1)
    proposed_links: tuple[_Position, ...]
    reasons: tuple[_Reason, ...] = Field(min_length=1)
    reported: RetestRows
    conflicting: bool
    repeated_rows: tuple[_Row, ...]
    revised_rows: tuple[_Row, ...]
    different_source_rows: tuple[_Row, ...]


class FollowUpTest(_Entry):
    links: tuple[_Position, ...] = Field(min_length=1)
    assigned_links: tuple[_Position, ...]
    original_number: int | None = Field(ge=1, le=MAX_TEST_MAPPINGS)
    reasons: tuple[_Reason | Literal["No distinct pass source"], ...] = Field(min_length=1)
    earlier: RetestRows | None
    assigned: RetestRows
    proposed: RetestRows


class FollowUpPlan(_Entry):
    original_plan_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    proposed_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    tests: tuple[FollowUpTest, ...] = Field(max_length=MAX_TEST_MAPPINGS)
    removed_links: tuple[_Position, ...] = Field(max_length=MAX_TEST_MAPPINGS)
    unmapped: tuple[Annotated[str, Field(pattern=r"^AC-[0-9]{2,}$")], ...]
    guidance: str = (
        "Use proposed positions for the next lookup. Original numbers refer to the assigned "
        "retest list. Check removed assignments, missing attempts and lost rows separately. "
        "A new citation cannot prove execution. No check or decision is closed by this list."
    )

    preview_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    def names(self, proposed: CIStatusManifest) -> tuple[str, ...]:
        """Only for a plan just built from this same validated manifest."""
        return tuple(
            proposed.expected_tests[cid][int(pos) - 1]
            for cid, pos in (item.links[0].split(".") for item in self.tests)
        )


def _follow_up(
    selection: RetestSelection, traces: list[RetestTrace], reports: PinnedReports,
    proposed: CIStatusManifest, digest: str, links: dict[str, list[str]], conflicts: set[str],
) -> FollowUpPlan:
    """Start with the proposed assignments, including tests absent from the original plan."""
    plan = selection.preview
    head = plan.recovery.reviewed_head
    ids = plan.recovery.selected
    assigned = _links(reports.current, ids)
    original = {name: n for n, name in enumerate(selection._ids, 1)}
    memberships = {cid: set(proposed.expected_tests.get(cid, ())) for cid in ids}
    items = []
    for name, refs in links.items():
        n = original.get(name)
        trace = traces[n - 1] if n else None
        rows = trace.reported if trace else RetestRows(**report_rows_for_test(proposed, name, head))
        reasons = _reasons(rows, name in conflicts)
        if not reasons:
            # A changed claim or duplicate pass alone cannot answer a request to retest.
            if trace is None or not set(rows.passed_rows).isdisjoint(trace.different_source_rows):
                continue
            reasons = ["No distinct pass source"]
        items.append(FollowUpTest(
            links=tuple(refs), assigned_links=tuple(assigned.get(name, ())), original_number=n,
            reasons=tuple(reasons), proposed=rows,
            assigned=RetestRows(**report_rows_for_test(reports.current, name, head)),
            earlier=RetestRows(**report_rows_for_test(reports.previous, name, head))
            if reports.previous else None,
        ))
    # The original preview pins the reviewer, scope, selected checks and ordered CI inputs.
    # Recompute from the source files on disclosure. Never trust positions from a saved preview.
    origin = plan.preview_sha256
    pin = sha256(f"worksheet-follow-up-v1:{origin}:{digest}".encode()).hexdigest()
    return FollowUpPlan(
        original_plan_sha256=origin, proposed_sha256=digest, preview_sha256=pin, tests=tuple(items),
        removed_links=tuple(
            f"{cid}.{i}" for cid in ids
            for i, name in enumerate(reports.current.expected_tests.get(cid, ()), 1)
            if name not in memberships[cid]
        ),
        unmapped=tuple(cid for cid in ids if not memberships[cid]),
    )


def trace_retests(
    sheet: VerificationSheet, reports: PinnedReports, proposed: CIStatusManifest,
    conflicts: set[str], digest: str,
) -> tuple[FollowUpPlan, tuple[RetestTrace, ...]]:
    """Follow the assigned list even if a proposal moves, skips or removes its tests."""
    selection = _selection(sheet, reports)
    plan = selection.preview
    head = sheet.context.head_sha
    links = _links(proposed, plan.recovery.selected)
    # A renamed run or a new GitHub step anchor cannot establish an independent source.
    prior = {}
    for source in (reports.previous, reports.current):
        if source:
            for run in source.runs:
                claims = prior.setdefault(worksheet_citation(run), {})
                for name, result in run.outcomes.items():
                    claims.setdefault(name, set()).add((run.head_sha, result))
    rows = [
        (i, run, worksheet_citation(run)) for i, run in enumerate(proposed.runs, 1)
        if run.head_sha == head
    ]
    traces = []
    for item, name in zip(plan.tests, selection._ids, strict=True):
        repeated, revised, different = [], [], []
        for i, run, key in rows:
            if name not in run.outcomes:
                continue
            if key not in prior:
                different.append(i)
            elif prior[key].get(name) == {(head, run.outcomes[name])}:
                repeated.append(i)
            else:
                revised.append(i)
        traces.append(RetestTrace(
            assigned_links=item.links, proposed_links=tuple(links.get(name, ())),
            reasons=item.reasons, conflicting=name in conflicts,
            reported=RetestRows(**report_rows_for_test(proposed, name, head)),
            repeated_rows=tuple(repeated), revised_rows=tuple(revised),
            different_source_rows=tuple(different),
        ))
    follow_up = _follow_up(selection, traces, reports, proposed, digest, links, conflicts)
    return follow_up, tuple(traces)


_Member = Annotated[int, Field(ge=1, le=32)]


class FollowUpMember(Member):
    recovery: RecoveryLead | None


class TestReports(_Entry):
    links: tuple[_Position, ...] = Field(min_length=1)
    passed: tuple[_Member, ...]
    failed: tuple[_Member, ...]
    skipped: tuple[_Member, ...]
    conflict: bool
    mapping_differs: tuple[_Member, ...]
    opposes_proposed: tuple[_Member, ...]
    opposes_assigned: tuple[_Member, ...]
    opposes_earlier: tuple[_Member, ...]


class FollowUpReports(_Entry):
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    members: tuple[FollowUpMember, ...] = Field(min_length=1, max_length=32)
    tests: tuple[TestReports, ...] = Field(max_length=MAX_TEST_MAPPINGS)
    guidance: str = (
        "Matches follow the proposed test positions. Numbers are ZIP members in original order. "
        "Opposing results compare passes with failures only. JUnit cannot identify the tested "
        "commit. Check the job, checkout, mapping and any duplicate bytes before relying on "
        "a report. Recovery leads refer to the proposed history only. No results were imported."
    )


def locate_follow_up(
    archive: ReportArchive, plan: FollowUpPlan, proposed: CIStatusManifest, head: str,
) -> FollowUpReports:
    """Find each exact proposed test once. Never take an assignment from an archive member."""
    # Eligibility is per member, independent of the criterion used for the positions.
    view = archive.detail(next(iter(proposed.expected_tests)), head, proposed, None)
    eligible = {}
    for row, (_, report) in zip(view.reports, archive.parsed, strict=True):
        if row.current is not None and report is not None:
            mapping = (
                criteria_by_test(report.suggested_mappings) if report.format == "manifest" else None
            )
            eligible[row.member] = (report.outcomes, mapping)
    assignments = criteria_by_test(proposed.expected_tests)
    hits, matched = [], set()
    for test, name in zip(plan.tests, plan.names(proposed), strict=True):
        outcomes = {"passed": [], "failed": [], "skipped": []}
        differs = []
        for number, (results, links) in eligible.items():
            if name not in results:
                continue
            matched.add(number)
            outcomes[results[name]].append(number)
            if links is not None and links.get(name) != assignments[name]:
                differs.append(number)
        passed, failed = tuple(outcomes["passed"]), tuple(outcomes["failed"])
        hits.append(TestReports(
            links=test.links, passed=passed, failed=failed, skipped=tuple(outcomes["skipped"]),
            conflict=bool(passed and failed), mapping_differs=tuple(differs),
            opposes_proposed=_opposed(test.proposed, passed, failed),
            opposes_assigned=_opposed(test.assigned, passed, failed),
            opposes_earlier=_opposed(test.earlier, passed, failed),
        ))
    leads = recovery_leads(archive, proposed, head, matched)
    return FollowUpReports(
        archive_sha256=archive.digest, plan_sha256=plan.preview_sha256, tests=tuple(hits),
        members=tuple(FollowUpMember(
            member=r.member, context=r.context, same_bytes_as=r.same_bytes_as,
            check_warnings=r.check_warnings, recovery=leads.get(r.member),
        ) for r in view.reports),
    )


def _opposed(
    rows: RetestRows | None, passed: tuple[int, ...], failed: tuple[int, ...],
) -> tuple[int, ...]:
    if rows is None:
        return ()
    return tuple(sorted(
        (passed if rows.failed_rows else ()) + (failed if rows.passed_rows else ())
    ))
