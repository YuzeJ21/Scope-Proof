"""Compare two summaries of the same issued work. Never open a review named by an upload."""

import json
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, Field

from scopeproof_core.schemas.models import HumanDecision, LocalReviewId, ReviewState
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES
from scopeproof_core.verification.assignment_progress import (
    AssignmentProgress,
    CurrentStatus,
    ResponseStatus,
    TrackedCheck,
    assignment_progress,
)
from scopeproof_core.verification.session import ObservationDraft, read_sheet


class _Row(BaseModel, frozen=True, strict=True, extra="forbid", hide_input_in_errors=True):
    pass


class ProgressStatus(_Row):
    response: ResponseStatus
    check: CurrentStatus
    decision: HumanDecision | None

    @classmethod
    def capture(cls, row: TrackedCheck) -> "ProgressStatus":
        return cls(response=row.response, check=row.current, decision=row.decision)

    def label(self) -> str:
        result = self.decision.value.replace("_", " ") if self.decision else "No decision"
        return f"{self.response} · {self.check} · {result}"


class ProgressChange(_Row):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    previous: ProgressStatus
    current: ProgressStatus
    reasons: tuple[str, ...] = Field(min_length=1)


class ProgressChanges(_Row):
    format: Literal["scopeproof-assignment-changes-v1"] = "scopeproof-assignment-changes-v1"
    issued_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    changed_records: tuple[LocalReviewId, ...]
    changes: tuple[ProgressChange, ...]
    unchanged: int = Field(ge=0)
    previous_unrequested: int = Field(ge=0)
    current_unrequested: int = Field(ge=0)
    guidance: str = (
        "The earlier file is an unauthenticated reference. Compare assigned checks only. "
        "File order and private wording are ignored. Unchanged statuses cannot establish "
        "identical observations or verification. Missing inputs cannot resolve a dispute. "
        "A record fingerprint can change outside these checks. No decision is changed."
    )


def _assigned(progress: AssignmentProgress) -> dict[tuple[str, str], TrackedCheck]:
    rows = {}
    for check in progress.checks:
        if check.response == "Unrequested":
            continue
        key = check.review_id, check.criterion_id
        if key in rows or check.current == "Outside assignment":
            raise ValueError("Choose a progress report with each issued check once.")
        rows[key] = check
    return rows


def _proposals(
    progress: AssignmentProgress, sheets: dict[str, int],
) -> dict[int, str]:
    comparisons = progress.reruns
    if comparisons is None:
        if any(row.rerun for row in progress.checks):
            raise ValueError
        return {}
    proposals = {m.sheet_number: m for m in comparisons.matches}
    if len(proposals) != len(comparisons.matches) or not proposals.keys() <= set(sheets.values()):
        raise ValueError
    for row in progress.checks:
        if row.response == "Unrequested":
            continue
        n = sheets[row.review_id]
        match = proposals.get(n)
        if (
            not row.rerun or row.rerun.sheet_number != n
            or row.rerun.file_number != (match.file_number if match else None)
            or row.rerun.reviewer_selected != bool(match and match.reviewer_selected)
            or (match and not any(r.criterion_id == row.criterion_id for r in match.report.checks))
        ):
            raise ValueError
    return {n: match.report.proposed_sha256 for n, match in proposals.items()}


def _differences(
    old: TrackedCheck, now: TrackedCheck, before: str | None, after: str | None,
) -> tuple[str, ...]:
    reasons = []
    if old.response != now.response:
        if now.response == "Missing":
            reasons.append("Return no longer supplied")
        elif old.response == "Missing":
            reasons.append("Return supplied")
        else:
            reasons.append("Response status changed")
    elif len(old.files) != len(now.files):
        reasons.append("Number of responses changed")
    if old.current != now.current:
        reasons.append("Check status changed")
    if old.decision != now.decision:
        reasons.append("Saved decision changed")
    # Only compare exported field names and linkage metadata. Never hash private text.
    if (old.observation_review and old.observation_review.model_dump()) != (
        now.observation_review and now.observation_review.model_dump()
    ):
        reasons.append("Observation comparison changed")
    if old.rerun and not now.rerun:
        reasons.append("CI comparison no longer supplied")
    elif now.rerun and not old.rerun:
        reasons.append("CI comparison supplied")
    elif old.rerun and now.rerun:
        if before != after:
            if before and after:
                reasons.append("Proposed report changed")
            else:
                reasons.append("Proposed report supplied" if after else "Proposed report missing")
        if old.rerun.reviewer_selected != now.rerun.reviewer_selected:
            reasons.append("Worksheet selection method changed")
        if old.rerun.signals != now.rerun.signals or old.rerun.action != now.rerun.action:
            reasons.append("CI follow-up changed")
    return tuple(reasons)


def compare_progress(current: AssignmentProgress, raw: bytes) -> ProgressChanges:
    """Only emit current local identifiers, fixed descriptions and validated status values."""
    try:
        if not 0 < len(raw) <= MAX_HANDOFF_BYTES:
            raise ValueError
        require_unique_json_fields(raw, artifact="Assignment progress")
        earlier = AssignmentProgress.model_validate_json(raw)
        if (
            earlier.issued_sha256 != current.issued_sha256
            or earlier.reassessment != current.reassessment
            or earlier.saved_fingerprints.keys() != current.saved_fingerprints.keys()
            or json.loads(raw) != json.loads(earlier.model_dump_json())
        ):
            raise ValueError
        previous, rows = _assigned(earlier), _assigned(current)
        if previous.keys() != rows.keys():
            raise ValueError
        sheets = {rid: i for i, rid in enumerate(current.saved_fingerprints, 1)}
        before, after = _proposals(earlier, sheets), _proposals(current, sheets)
    except (ValueError, RecursionError, KeyError):
        raise ValueError(
            "Choose a complete assignment progress report up to 1 MiB for this exact blank ZIP."
        ) from None
    changes = []
    for key, now in rows.items():
        old = previous[key]
        n = sheets[now.review_id]
        reasons = _differences(old, now, before.get(n), after.get(n))
        if reasons:
            changes.append(ProgressChange(
                review_id=now.review_id, criterion_id=now.criterion_id, reasons=reasons,
                previous=ProgressStatus.capture(old), current=ProgressStatus.capture(now),
            ))
    return ProgressChanges(
        issued_sha256=current.issued_sha256,
        changed_records=tuple(
            k for k, pin in current.saved_fingerprints.items()
            if earlier.saved_fingerprints[k] != pin
        ),
        previous_unrequested=len(earlier.checks) - len(previous),
        current_unrequested=len(current.checks) - len(rows),
        changes=tuple(changes), unchanged=len(rows) - len(changes),
    )


_AnswerField = Literal["artifact_reference", "scenario", "environment", "result", "limitations"]


_Match = Literal["Earlier only", "Latest only", "Both", "Neither"]


def _saved_matches(
    first: TrackedCheck, last: TrackedCheck, names: list[str],
) -> dict[str, _Match]:
    """Use the decision comparison's missing-field and limitation normalization rules."""
    left, right = first.observation_review, last.observation_review
    if not (left and right and left.saved and left.saved == right.saved):
        return {}
    results = {}
    for name in names:
        a = name not in left.missing_fields and name not in left.different_fields
        b = name not in right.missing_fields and name not in right.different_fields
        results[name] = (
            ("Both" if b else "Earlier only") if a else ("Latest only" if b else "Neither")
        )
    return results


class ResponseChange(_Row):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    decision: HumanDecision | None
    current: CurrentStatus
    earlier: ResponseStatus
    latest: ResponseStatus
    earlier_files: tuple[int, ...]
    latest_files: tuple[int, ...]
    action: Literal["Inspect separately", "Revisit decision", "Inspect response"]
    added_fields: tuple[_AnswerField, ...]
    changed_fields: tuple[_AnswerField, ...]
    cleared_fields: tuple[_AnswerField, ...]
    matches_saved: dict[_AnswerField, _Match] = Field(default_factory=dict)
    saved: dict[str, str] | None = Field(default=None, exclude=True, repr=False)
    before: ObservationDraft | None = Field(default=None, exclude=True, repr=False)
    after: ObservationDraft | None = Field(default=None, exclude=True, repr=False)

    def reminder(self) -> str:
        if self.matches_saved:
            summary = "Matches the linked observation · " + ", ".join(
                f"{k.replace('_', ' ')} ({v})" for k, v in self.matches_saved.items()
            )
        else:
            fields = (*self.changed_fields, *self.added_fields, *self.cleared_fields)
            summary = (
                "Changed fields · " + ", ".join(f.replace("_", " ") for f in fields)
                if fields else f"{self.earlier} → {self.latest}"
            )
            summary += ". No comparison with a linked observation"
        return (
            f"Opened response comparison · {self.criterion_id} · {summary}. "
            "Check the selected returns before deciding. Timing and execution are unverified."
        )


class ResponseChanges(_Row):
    format: Literal["scopeproof-response-changes-v1"] = "scopeproof-response-changes-v1"
    issued_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    saved_fingerprints: dict[LocalReviewId, str]
    unchanged: int = Field(ge=0)
    absent_from_both: int = Field(ge=0)
    earlier_unrequested: int = Field(ge=0)
    latest_unrequested: int = Field(ge=0)
    changes: tuple[ResponseChange, ...]
    guidance: str = (
        "Earlier and latest follow your selections. File numbers count from one within each "
        "set. Only unique responses matching the issued check are compared field by field. "
        "A missing file does not mean fields were cleared. The saved decision is current. "
        "Matches compare changed fields with the linked observation where available. "
        "Required fields left blank cannot match. Neither response proves what ran, "
        "when it ran or which version informed a decision."
    )

    def export(self) -> str:
        text = self.model_dump_json(indent=2)
        if len(text.encode()) + 1 > MAX_HANDOFF_BYTES:
            raise ValueError("Response changes exceed the 1 MiB handoff limit.")
        return text


def compare_responses(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes,
    earlier: Sequence[bytes], latest: Sequence[bytes],
) -> ResponseChanges:
    """Identify changes after a return, including checks that can no longer be staged."""
    if not earlier or not latest:
        raise ValueError("Choose both earlier and latest response files.")
    prior = assignment_progress(sources, reviewer, issued, earlier)
    current = assignment_progress(sources, reviewer, issued, latest)
    old, new = _assigned(prior), _assigned(current)
    before, after = ([read_sheet(raw) for raw in files] for files in (earlier, latest))
    changes = []
    absent = unchanged = 0
    for key, row in new.items():
        first = old[key]
        if not row.files and not first.files:
            absent += 1
            continue
        disputed = (
            first.response in ("Repeated", "Changed plan")
            or row.response in ("Repeated", "Changed plan")
            or row.current in ("Context changed", "Different review context")
        )
        a = b = None
        added, changed, cleared = [], [], []
        if not disputed and first.files and row.files:
            a, b = (
                next(c.observation for c in sheets[item.files[0] - 1].checks
                     if c.criterion_id == row.criterion_id)
                for sheets, item in ((before, first), (after, row))
            )
            for name, value in b.model_dump().items():
                previous = getattr(a, name)
                if value == previous:
                    continue
                if not value.strip() and previous.strip():
                    cleared.append(name)
                elif value.strip() and not previous.strip():
                    added.append(name)
                else:
                    changed.append(name)
            if not (added or changed or cleared):
                unchanged += 1
                continue
        action = "Inspect response"
        if disputed:
            action = "Inspect separately"
        elif row.decision or row.current == "Review closed":
            action = "Revisit decision"
        matches = _saved_matches(first, row, [*changed, *added, *cleared])
        changes.append(ResponseChange(
            matches_saved=matches, saved=row.observation_review.saved if matches else None,
            review_id=row.review_id, criterion_id=row.criterion_id, current=row.current,
            decision=row.decision, earlier=first.response, latest=row.response, action=action,
            earlier_files=first.files, latest_files=row.files, before=a, after=b,
            added_fields=tuple(added), changed_fields=tuple(changed), cleared_fields=tuple(cleared),
        ))
    return ResponseChanges(
        issued_sha256=current.issued_sha256, saved_fingerprints=current.saved_fingerprints,
        unchanged=unchanged, absent_from_both=absent, changes=tuple(changes),
        earlier_unrequested=len(prior.checks) - len(old),
        latest_unrequested=len(current.checks) - len(new),
    )
