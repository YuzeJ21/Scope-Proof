"""Compare two untrusted summary files without loading local records or restoring decisions."""

import re
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.lifecycle import FinalAcceptanceBlocker
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    CheckState,
    EvidenceLevel,
    HumanDecision,
    LocalReviewId,
    ReviewInputOrigin,
)
from scopeproof_core.storage.review_handoff import (
    MAX_HANDOFF_BYTES,
    HandoffCriterion,
    HandoffRecord,
    ReportIssue,
    ReviewHandoff,
    scope_changes,
)

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_HEAD = r"^[a-f0-9]{40}$"


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class FileBuild(_Row):
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN, max_length=255)
    pr_number: int = Field(gt=0)
    input_origin: ReviewInputOrigin
    head_sha: Annotated[str, Field(pattern=_HEAD)] | None
    state_fingerprint: _Digest
    revision: int = Field(gt=0)
    criteria_revision_sha256: _Digest
    criteria_confirmed: bool
    has_active_analysis: bool
    recorded_final_acceptance: bool
    saved_check_state: CheckState
    prerequisites: tuple[FinalAcceptanceBlocker, ...]
    caution_count: int = Field(ge=0)
    unassigned_reports: tuple[ReportIssue, ...]

    @classmethod
    def of(cls, row: HandoffRecord) -> "FileBuild":
        # Saved records also allow free-form source identifiers. Do not echo those here.
        return cls(
            repository=row.repository, pr_number=row.pr_number, input_origin=row.input_origin,
            head_sha=row.head_sha if re.fullmatch(_HEAD, row.head_sha) else None,
            state_fingerprint=row.state_fingerprint, revision=row.criteria_revision_number,
            criteria_revision_sha256=row.criteria_revision_sha256,
            criteria_confirmed=row.criteria_confirmed, has_active_analysis=row.has_active_analysis,
            recorded_final_acceptance=row.recorded_final_acceptance,
            saved_check_state=row.saved_check_state, prerequisites=row.prerequisites,
            caution_count=len(row.cautions), unassigned_reports=row.unassigned_reports,
        )


class FileCheck(_Row):
    decision: HumanDecision | None
    required_level: EvidenceLevel
    follow_up_count: int = Field(ge=0)
    report_issues: tuple[ReportIssue, ...]

    @classmethod
    def of(cls, row: HandoffCriterion) -> "FileCheck":
        return cls(
            decision=row.decision, required_level=row.required_level,
            follow_up_count=len(row.follow_up), report_issues=row.report_issues,
        )


class CheckChange(_Row):
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    a: FileCheck
    b: FileCheck
    follow_up_changed: bool
    reports_changed: bool


class FileRecordChange(_Row):
    review_id: LocalReviewId
    status: Literal["only_a", "only_b", "identical", "changed", "scope_changed"]
    a: FileBuild | None
    b: FileBuild | None
    scope_changes: tuple[str, ...] = ()
    changed_fields: tuple[str, ...] = ()
    checks: tuple[CheckChange, ...] = ()


def _related(a: HandoffRecord | FileBuild, b: HandoffRecord | FileBuild) -> bool:
    return (
        a.repository.casefold() == b.repository.casefold() and a.pr_number == b.pr_number
        and a.input_origin == b.input_origin and a.state_fingerprint != b.state_fingerprint
    )


class _Comparison(_Row):
    def export(self) -> str:
        raw = self.model_dump_json(indent=2) + "\n"
        if len(raw.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("Comparison exceeds 1 MiB. Export smaller selections.")
        return raw


class BuildCheck(FileCheck):
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")


class InspectedBuild(FileBuild):
    review_id: LocalReviewId
    checks: tuple[BuildCheck, ...]

    @classmethod
    def of(cls, row: HandoffRecord) -> "InspectedBuild":
        checks = ()
        if row.criteria_confirmed and row.has_active_analysis:
            checks = tuple(
                BuildCheck(criterion_id=c.criterion_id, **FileCheck.of(c).model_dump())
                for c in row.criteria
            )
        return cls(
            review_id=row.review_id, checks=checks, **FileBuild.of(row).model_dump(),
        )


class BuildInspection(_Comparison):
    format: Literal["scopeproof-handoff-builds-v1"] = "scopeproof-handoff-builds-v1"
    a_sha256: _Digest
    b_sha256: _Digest
    a: InspectedBuild
    b: InspectedBuild
    scope_changes: tuple[str, ...]
    guidance: str = (
        "Unverified summaries in file order. Check IDs belong to each build independently. "
        "Matching numbers cannot establish matching requirements. Reopen each original "
        "record to verify the wording, evidence and decisions. No acceptance transfers."
    )


class FileComparison(_Comparison):
    format: Literal["scopeproof-handoff-files-v1"] = "scopeproof-handoff-files-v1"
    a_sha256: _Digest
    b_sha256: _Digest
    records: tuple[FileRecordChange, ...]
    guidance: str = (
        "Both files are unverified. A and B indicate file order only. "
        "A missing review does not revoke acceptance. A matching fingerprint cannot "
        "prove evidence, identity or freshness. Reopen the original reviews for decisions."
    )

    def build_pairs(self) -> list[tuple[str, str]]:
        return [
            (a.review_id, b.review_id) for a in self.records if a.a
            for b in self.records if b.b and _related(a.a, b.b)
        ]


def _difference(key: str, a: HandoffRecord | None, b: HandoffRecord | None) -> FileRecordChange:
    first, second = FileBuild.of(a) if a else None, FileBuild.of(b) if b else None
    if a is None or b is None:
        return FileRecordChange(
            review_id=key, a=first, b=second, status="only_a" if a else "only_b",
        )
    if a == b:
        return FileRecordChange(review_id=key, a=first, b=second, status="identical")
    scope = list(scope_changes(a, b))
    left = {r.criterion_id: r for r in a.criteria}
    right = {r.criterion_id: r for r in b.criteria}
    if not first.head_sha or not second.head_sha:
        scope.append("incomplete_commit")
    if not (a.criteria_confirmed and b.criteria_confirmed):
        scope.append("unconfirmed_criteria")
    if not (a.has_active_analysis and b.has_active_analysis):
        scope.append("missing_analysis")
    if left.keys() != right.keys():
        scope.append("different_check_ids")
    elif any(c.required_level != right[cid].required_level for cid, c in left.items()):
        scope.append("different_evidence_requirements")
    # Never emit supplied caution, priority or follow-up prose. Even matching IDs
    # are separate observations when the scope is incomplete or has changed.
    checks = () if scope else tuple(
        CheckChange(
            criterion_id=cid, a=FileCheck.of(row), b=FileCheck.of(right[cid]),
            follow_up_changed=row.follow_up != right[cid].follow_up,
            reports_changed=row.report_issues != right[cid].report_issues,
        ) for cid, row in left.items() if row != right[cid]
    )
    changed = tuple(
        name for name in HandoffRecord.model_fields
        if name not in {"review_id", "state_fingerprint", *scope}
        and getattr(a, name) != getattr(b, name)
    )
    return FileRecordChange(
        review_id=key, a=first, b=second, status="scope_changed" if scope else "changed",
        scope_changes=tuple(scope), changed_fields=changed, checks=checks,
    )


def _read_files(
    file_a: bytes, file_b: bytes,
) -> tuple[dict[str, HandoffRecord], dict[str, HandoffRecord]]:
    left = {r.review_id: r for r in ReviewHandoff.read(file_a).records}
    right = {r.review_id: r for r in ReviewHandoff.read(file_b).records}
    seen = {}
    for row in (*left.values(), *right.values()):
        if seen.setdefault(row.state_fingerprint, row) != row:
            raise ValueError("Different records claim the same fingerprint. Check both files.")
    return left, right


def inspect_handoff_builds(
    file_a: bytes, file_b: bytes, id_a: str, id_b: str,
) -> BuildInspection:
    left, right = _read_files(file_a, file_b)
    a, b = left.get(id_a), right.get(id_b)
    if not a or not b or not _related(a, b):
        raise ValueError("Choose distinct records for one repository, PR and origin in A and B.")
    return BuildInspection(
        a_sha256=sha256(file_a).hexdigest(), b_sha256=sha256(file_b).hexdigest(),
        a=InspectedBuild.of(a), b=InspectedBuild.of(b), scope_changes=scope_changes(a, b),
    )


def compare_handoffs(file_a: bytes, file_b: bytes) -> FileComparison:
    left, right = _read_files(file_a, file_b)
    return FileComparison(
        a_sha256=sha256(file_a).hexdigest(), b_sha256=sha256(file_b).hexdigest(),
        records=tuple(
            _difference(k, left.get(k), right.get(k)) for k in sorted(left.keys() | right)
        ),
    )
