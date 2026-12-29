"""Reconcile a single assignment with the selected PRs sharing its source issue."""

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, Field

from scopeproof_core.reviews.historical_analysis import Fingerprint
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    HumanDecision,
    LocalReviewId,
    ReviewState,
)
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES, handoff_from_sources
from scopeproof_core.storage.shared_issues import IssueBuild, shared_issues
from scopeproof_core.verification.assignment_progress import (
    AssignmentProgress,
    AssignmentRerun,
    CurrentStatus,
    ResponseStatus,
    assignment_progress,
)
from scopeproof_core.verification.plan import verification_plans
from scopeproof_core.verification.sheet_pack import SheetPlan, sheet_plan


class _Row(BaseModel, strict=True, frozen=True, extra="forbid", hide_input_in_errors=True):
    pass


class IssueCheck(_Row):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    decision: HumanDecision | None
    assignment: Literal["In ZIP", "Not in ZIP", "Other context", "Unrequested return"]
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


class IssueAssignments(_Row):
    format: Literal["scopeproof-issue-assignments-v1"] = "scopeproof-issue-assignments-v1"
    issued_sha256: Fingerprint
    issues: tuple[IssueGroup, ...]
    excluded: tuple[LocalReviewId, ...]
    guidance: str = (
        "Only the supplied ZIP and selected saved builds are compared. Other assignments may "
        "exist. Matching text does not transfer evidence or decisions. Absent wording may be "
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


def issue_assignments(
    sources: Mapping[str, ReviewState], progress: AssignmentProgress,
) -> IssueAssignments:
    packet = handoff_from_sources(sources)
    pins = {r.review_id: r.state_fingerprint for r in packet.records}
    if any(pins.get(k) != v for k, v in progress.saved_fingerprints.items()):
        raise ValueError("Reload the current saved records and the original assignment.")
    index = {(r.review_id, r.criterion_id): r for r in progress.checks}
    stale = {
        r.review_id for r in progress.checks
        if r.current in ("Context changed", "Different review context")
    }
    groups = []
    included = set()
    for issue in shared_issues(packet, sources).issues:
        keys = {b.review_id for b in issue.builds}
        if not keys.intersection(progress.saved_fingerprints):
            continue
        included.update(keys)
        changes = tuple(sorted(keys & stale))
        open_ids = {k: verification_plans(sources[k].bundle) for k in keys}
        rules = []
        for rule in issue.rules:
            checks = []
            for match in rule.matches:
                rid, cid = match.review_id, match.check.criterion_id
                row = index.get((rid, cid))
                if not row:
                    scope = "Not in ZIP"
                elif row.current == "Outside assignment":
                    scope = "Unrequested return"
                elif row.current in ("Context changed", "Different review context"):
                    scope = "Other context"
                else:
                    scope = "In ZIP"
                # A reused local ID must not attach a historical observation to new wording.
                assigned = row if scope == "In ZIP" else None
                checks.append(IssueCheck(
                    review_id=rid, criterion_id=cid, decision=match.check.decision,
                    assignment=scope, response=assigned.response if assigned else None,
                    current=assigned.current if assigned else None,
                    rerun=assigned.rerun if assigned else None,
                    can_assign=not changes and not row and cid in open_ids[rid],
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
        issued_sha256=progress.issued_sha256, issues=tuple(groups),
        excluded=tuple(sorted(sources.keys() - included)),
    )


def plan_unassigned(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes,
    files: Sequence[bytes], choices: Sequence[tuple[str, str]], *,
    manifests: Mapping[str, Sequence[bytes]] | None = None,
) -> SheetPlan:
    """Recompute eligibility from original inputs. Never trust a portable status report."""
    current = assignment_progress(sources, reviewer, issued, files)
    available = issue_assignments(sources, current).available()
    if not choices or len(set(choices)) != len(choices) or set(choices) - set(available):
        raise ValueError("Choose open shared issue checks outside the ZIP and received files.")
    pin = sha256(b"issue-assignment-v1\0" + bytes.fromhex(current.issued_sha256))
    for raw in files:
        pin.update(sha256(raw).digest())
    return sheet_plan(
        sources, reviewer, choices, manifests=manifests, assignment_sha256=pin.hexdigest(),
    )
