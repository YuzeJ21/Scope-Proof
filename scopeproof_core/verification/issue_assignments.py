"""Reconcile issued work with the selected PRs sharing its source issue."""

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, Field

from scopeproof_core.reviews.ci_shared_sources import SharedCISource
from scopeproof_core.reviews.historical_analysis import Fingerprint
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    HumanDecision,
    LocalReviewId,
    ReviewState,
)
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES, handoff_from_sources
from scopeproof_core.storage.shared_issues import IssueBuild, shared_issues
from scopeproof_core.verification.assignment_progress import (
    AssignmentProgress,
    AssignmentRerun,
    CurrentStatus,
    ResponseStatus,
    _track_reruns,
    assignment_progress,
)
from scopeproof_core.verification.plan import verification_plans
from scopeproof_core.verification.sheet_pack import SheetPlan, sheet_plan
from scopeproof_core.verification.worksheet_archive import MAX_WORKBOOK_BYTES, WorksheetArchive
from scopeproof_core.verification.worksheet_ci import (
    RerunChoice,
    compare_workbook_reruns,
    workbook_inputs,
)


class _Row(BaseModel, strict=True, frozen=True, extra="forbid", hide_input_in_errors=True):
    pass


class IssueCheck(_Row):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    decision: HumanDecision | None
    assignment: Literal[
        "In ZIP", "Not in ZIP", "Other context", "Unrequested return", "Overlapping ZIPs",
    ]
    zip_numbers: tuple[int, ...] = Field(default=(), max_length=DISCOVERY_PAGE_SIZE)
    response: ResponseStatus | None
    current: CurrentStatus | None
    rerun: AssignmentRerun | None
    can_assign: bool


class IssueWork(_Row):
    checks: tuple[IssueCheck, ...] = Field(min_length=1)
    missing_verbatim: tuple[LocalReviewId, ...]
    definitions_differ: bool
    decisions_differ: bool


class IssueGroup(_Row):
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    issue_number: int = Field(gt=0)
    builds: tuple[IssueBuild, ...] = Field(min_length=2)
    rules: tuple[IssueWork, ...] = Field(min_length=1)
    changed_contexts: tuple[LocalReviewId, ...]


class IssueInputs(_Row):
    reviewer_selected: bool = Field(default=False, exclude_if=lambda value: not value)
    zip_number: int = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    sheet_number: int = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    review_id: LocalReviewId
    planned_ci: tuple[Fingerprint, ...] = Field(max_length=2)
    missing_originals: bool
    file_number: int | None = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    proposed_sha256: Fingerprint | None


class IssueAssignments(_Row):
    ci_inputs: tuple[IssueInputs, ...] = Field(
        default=(), max_length=DISCOVERY_PAGE_SIZE, exclude_if=lambda v: not v,
    )
    shared_sources: tuple[SharedCISource, ...] = Field(default=(), exclude_if=lambda v: not v)
    format: Literal["scopeproof-issue-assignments-v1"] = "scopeproof-issue-assignments-v1"
    issued_sha256: Fingerprint
    additional_sha256: tuple[Fingerprint, ...] = Field(
        default=(), max_length=DISCOVERY_PAGE_SIZE - 1,
    )
    issues: tuple[IssueGroup, ...]
    excluded: tuple[LocalReviewId, ...]
    guidance: str = (
        "ZIP 1 is the original. Other ZIPs follow selection order. Number sheets across ZIPs "
        "in that order. Proposed file numbers follow upload order. Missing reports leave "
        "verification open. Check overlapping ZIPs separately. Other assignments may exist. "
        "Matching text cannot transfer evidence or decisions. Absent wording may be "
        "rewritten or out of scope. Check changed contexts and unrequested returns separately. "
        "A returned observation does not establish verification."
    )

    def available(self) -> list[tuple[str, str]]:
        return [
            (c.review_id, c.criterion_id) for issue in self.issues for rule in issue.rules
            for c in rule.checks if c.can_assign
        ]

    def export(self) -> str:
        text = self.model_dump_json(indent=2)
        if len(text.encode()) + 1 > MAX_HANDOFF_BYTES:
            raise ValueError("Issue assignments exceed 1 MiB. Select fewer saved reviews.")
        return text


def compare_issued(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes, files: Sequence[bytes],
    progress: AssignmentProgress, others: Sequence[bytes], *,
    manifests: Sequence[bytes] = (), reruns: Sequence[bytes] = (),
    choices: Sequence[RerunChoice] = (),
) -> IssueAssignments:
    """Preserve the total blank worksheet budget. Match each return to each original separately."""
    if (
        len(others) >= DISCOVERY_PAGE_SIZE
        or len(issued) + sum(map(len, others)) > MAX_WORKBOOK_BYTES
        or sha256(issued).hexdigest() != progress.issued_sha256
    ):
        raise ValueError("Choose up to ten blank worksheets within the original ZIP size limit.")
    summaries = [progress]
    seen = {progress.issued_sha256}
    count = len(progress.saved_fingerprints)
    for raw in others:
        digest = sha256(raw).hexdigest()
        if digest in seen:
            raise ValueError("Choose each distinct assignment ZIP only once.")
        seen.add(digest)
        extra = assignment_progress(sources, reviewer, raw, files)
        count += len(extra.saved_fingerprints)
        if count > DISCOVERY_PAGE_SIZE:
            raise ValueError("Choose at most ten blank worksheets across all ZIPs.")
        summaries.append(extra)
    if not manifests and not reruns and not choices:
        return issue_assignments(sources, *summaries)
    if not manifests or not reruns or progress.reruns:
        raise ValueError("Compare the original CI inputs and proposals together across all ZIPs.")

    # Match against every sheet before considering which originals the reviewer supplied.
    # A repeated review cannot be disambiguated by filename or by omitting a report.
    members = [
        (n, sheet) for n, data in enumerate((issued, *others), 1)
        for sheet in WorksheetArchive.read(data, issued_only=True).sheets
    ]
    if len({s.context.review_id for _, s in members}) != len(members):
        raise ValueError("Select one sheet per review for CI. Inspect overlapping ZIPs separately.")
    book = WorksheetArchive(sheets=tuple(s for _, s in members))
    comparison = compare_workbook_reruns(
        book, workbook_inputs(book, manifests), reruns, choices=choices,
    )
    checks = [
        c for batch in summaries for c in batch.checks if c.current != "Outside assignment"
    ]
    linked = _track_reruns(book, sources, checks, comparison)
    matched = {r.sheet_number: r for r in comparison.matches}
    inputs = tuple(IssueInputs(
        zip_number=n, sheet_number=i, review_id=sheet.context.review_id,
        planned_ci=sheet.planned_ci, missing_originals=i in comparison.missing_originals,
        file_number=matched[i].file_number if i in matched else None,
        proposed_sha256=matched[i].report.proposed_sha256 if i in matched else None,
        reviewer_selected=i in matched and matched[i].reviewer_selected,
    ) for i, (n, sheet) in enumerate(members, 1))
    return issue_assignments(
        sources, *summaries, ci_inputs=inputs, shared_sources=comparison.shared_sources,
        follow_ups={(r.review_id, r.criterion_id): r.rerun for r in linked if r.rerun},
    )


def issue_assignments(
    sources: Mapping[str, ReviewState], progress: AssignmentProgress,
    *additional: AssignmentProgress, ci_inputs: tuple[IssueInputs, ...] = (),
    shared_sources: tuple[SharedCISource, ...] = (),
    follow_ups: Mapping[tuple[str, str], AssignmentRerun] | None = None,
) -> IssueAssignments:
    packet = handoff_from_sources(sources)
    pins = {r.review_id: r.state_fingerprint for r in packet.records}
    assigned_ids = set()
    index = {}
    stale = set()
    for number, batch in enumerate((progress, *additional), 1):
        if any(pins.get(k) != v for k, v in batch.saved_fingerprints.items()):
            raise ValueError("Reload the current saved records and the original assignment.")
        assigned_ids.update(batch.saved_fingerprints)
        for r in batch.checks:
            if r.current in ("Context changed", "Different review context"):
                stale.add(r.review_id)
            entries = index.setdefault((r.review_id, r.criterion_id), [])
            # An extra response is unrequested only when no supplied ZIP asked for it.
            if r.current != "Outside assignment":
                entries.append((number, r))
    groups = []
    included = set()
    for issue in shared_issues(packet, sources).issues:
        keys = {b.review_id for b in issue.builds}
        if not keys.intersection(assigned_ids):
            continue
        included.update(keys)
        changes = tuple(sorted(keys & stale))
        open_ids = {k: verification_plans(sources[k].bundle) for k in keys}
        rules = []
        for rule in issue.rules:
            checks = []
            for match in rule.matches:
                rid, cid = match.review_id, match.check.criterion_id
                found = index.get((rid, cid))
                assigned = None
                if found is None:
                    scope = "Not in ZIP"
                elif not found:
                    scope = "Unrequested return"
                elif len(found) > 1:
                    scope = "Overlapping ZIPs"
                elif found[0][1].current in ("Context changed", "Different review context"):
                    scope = "Other context"
                else:
                    scope = "In ZIP"
                    assigned = found[0][1]
                checks.append(IssueCheck(
                    review_id=rid, criterion_id=cid, decision=match.check.decision,
                    zip_numbers=tuple(n for n, _ in found or ()),
                    assignment=scope, response=assigned.response if assigned else None,
                    current=assigned.current if assigned else None,
                    rerun=(follow_ups or {}).get((rid, cid), assigned.rerun) if assigned else None,
                    can_assign=not changes and found is None and cid in open_ids[rid],
                ))
            rules.append(IssueWork(
                checks=tuple(checks), missing_verbatim=rule.missing_verbatim,
                definitions_differ=rule.definitions_differ, decisions_differ=rule.decisions_differ,
            ))
        groups.append(IssueGroup(
            repository=issue.repository, issue_number=issue.issue_number, builds=issue.builds,
            rules=tuple(rules), changed_contexts=changes,
        ))
    return IssueAssignments(
        ci_inputs=ci_inputs, shared_sources=shared_sources,
        issued_sha256=progress.issued_sha256, issues=tuple(groups),
        additional_sha256=tuple(item.issued_sha256 for item in additional),
        excluded=tuple(sorted(sources.keys() - included)),
    )


def plan_unassigned(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes,
    files: Sequence[bytes], choices: Sequence[tuple[str, str]], *,
    manifests: Mapping[str, Sequence[bytes]] | None = None, others: Sequence[bytes] = (),
) -> SheetPlan:
    """Recompute eligibility from original inputs. Never trust a portable status report."""
    current = assignment_progress(sources, reviewer, issued, files)
    summary = compare_issued(sources, reviewer, issued, files, current, others)
    available = summary.available()
    if not choices or len(set(choices)) != len(choices) or set(choices) - set(available):
        raise ValueError("Choose open shared issue checks outside the ZIP and received files.")
    pin = sha256(b"issue-assignment-v1\0" + bytes.fromhex(current.issued_sha256))
    for raw in files:
        pin.update(sha256(raw).digest())
    if others:
        pin.update(b"also-issued-v1")
        for digest in summary.additional_sha256:
            pin.update(bytes.fromhex(digest))
    return sheet_plan(
        sources, reviewer, choices, manifests=manifests, assignment_sha256=pin.hexdigest(),
    )
