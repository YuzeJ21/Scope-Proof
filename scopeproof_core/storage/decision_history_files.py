"""Compare complete decision catalogs without opening a store or trusting free text."""

import re
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.ci_note import final_decision_label
from scopeproof_core.reviews.historical_analysis import Fingerprint
from scopeproof_core.reviews.history_catalog import DecisionHistoryCatalog, DecisionHistoryEntry
from scopeproof_core.reviews.lifecycle import ResolutionEventStatus, resolution_event_statuses
from scopeproof_core.schemas.models import HumanDecision, LocalReviewId
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES

_GUIDANCE = (
    "Compare recorded actions in saved order. A and B are file labels, not chronology. "
    "Matching fields cannot prove common ancestry, identical notes, authorship, tested "
    "commits or current acceptance. Confirm the original reviews before acting."
)
_Target = Annotated[str, Field(pattern=r"^AC-[0-9]{2,}$", max_length=128)]


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class RecordedAction(_Row):
    event_number: int = Field(gt=0)
    revision: int = Field(ge=0)
    criterion_id: _Target | None
    action: HumanDecision | Literal[
        "acceptance", "revocation", "final acceptance flag set to false",
    ]
    recorded_at: datetime
    status: ResolutionEventStatus


class HistorySide(_Row):
    sha256: Fingerprint
    state_fingerprint: Fingerprint
    revision: int = Field(gt=0)
    confirmed: bool
    total_events: int = Field(ge=0)
    last_final: RecordedAction | None
    remainder: tuple[RecordedAction, ...]


class ContextChange(_Row):
    event_number: int = Field(gt=0)
    revision: int = Field(ge=0)
    criterion_id: _Target | None
    a_status: ResolutionEventStatus
    b_status: ResolutionEventStatus
    retention_changed: bool
    checks_changed: bool


class DecisionComparison(_Row):
    report_kind: Literal["scopeproof_decision_comparison"] = "scopeproof_decision_comparison"
    schema_version: Literal[1] = 1
    guidance: Literal[_GUIDANCE] = _GUIDANCE
    review_id: LocalReviewId
    relationship: Literal["same_event_sequence", "additional_in_a", "additional_in_b", "divergent"]
    matching_start: int = Field(ge=0)
    a: HistorySide
    b: HistorySide
    context_changes: tuple[ContextChange, ...]

    def export(self) -> str:
        raw = self.model_dump_json() + "\n"
        if len(raw.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("The comparison exceeds 1 MiB. Inspect the original files separately.")
        return raw


def _read(raw: bytes, side: str) -> tuple[DecisionHistoryCatalog, list[RecordedAction]]:
    if len(raw) > MAX_HANDOFF_BYTES:
        raise ValueError(f"Decision history {side} exceeds 1 MiB.")
    try:
        require_unique_json_fields(raw, artifact="Decision history")
        catalog = DecisionHistoryCatalog.model_validate_json(raw, strict=True)
    except ValueError:
        raise ValueError(f"Choose a valid decision history JSON file for {side}.") from None
    if len(catalog.entries) != catalog.total_events:
        raise ValueError(f"History {side} is incomplete. Export all events without filters.")
    revision = catalog.current_criteria_revision_number
    statuses = resolution_event_statuses(catalog.entries, revision)
    actions = []
    prior: dict[int, DecisionHistoryEntry] = {}
    for event, status in zip(catalog.entries, statuses, strict=True):
        number = event.criteria_revision_number
        target = event.criterion_id
        bad_id = target is not None and (
            len(target) > 128 or not re.fullmatch(r"AC-[0-9]{2,}", target)
        )
        if number > revision or status != event.status or bad_id:
            raise ValueError(f"History {side} has inconsistent revisions, targets or statuses.")
        if event.criterion_id is None:
            label = final_decision_label(event, prior.get(number))
            if event.checks.get("Final action", label) != label:
                raise ValueError(f"History {side} has a contradictory final action.")
            prior[number] = event
        else:
            label = event.decision
        actions.append(RecordedAction(
            event_number=event.event_number, revision=number, criterion_id=event.criterion_id,
            action=label, recorded_at=event.recorded_at, status=status,
        ))
    return catalog, actions


def _side(
    raw: bytes, catalog: DecisionHistoryCatalog, actions: list[RecordedAction], start: int,
) -> HistorySide:
    return HistorySide(
        sha256=sha256(raw).hexdigest(), state_fingerprint=catalog.state_fingerprint,
        revision=catalog.current_criteria_revision_number,
        confirmed=catalog.current_criteria_confirmed, total_events=catalog.total_events,
        last_final=next((row for row in reversed(actions) if row.criterion_id is None
                         and row.status == ResolutionEventStatus.CURRENT), None),
        remainder=tuple(actions[start:]),
    )


def compare_decision_histories(a: bytes, b: bytes) -> DecisionComparison:
    left, first = _read(a, "A")
    right, second = _read(b, "B")
    if left.review_id != right.review_id:
        raise ValueError("Select two complete histories for the same review ID.")
    changes = []
    start = 0
    for x, y in zip(left.entries, right.entries, strict=False):
        # Keep the recorded UTC offset. Status and explanations may change on later exports.
        if (
            x.criteria_revision_number != y.criteria_revision_number
            or x.criterion_id != y.criterion_id or x.decision != y.decision
            or x.final_acceptance != y.final_acceptance
            or x.recorded_at.isoformat() != y.recorded_at.isoformat()
        ):
            break
        start += 1
        retention = x.history_position != y.history_position
        if retention or x.checks != y.checks or x.status != y.status:
            changes.append(ContextChange(
                event_number=start, revision=x.criteria_revision_number,
                criterion_id=x.criterion_id,
                a_status=x.status, b_status=y.status, retention_changed=retention,
                checks_changed=x.checks != y.checks,
            ))
    if left.state_fingerprint == right.state_fingerprint and (
        start != len(first) or start != len(second)
        or left.current_criteria_revision_number != right.current_criteria_revision_number
        or left.current_criteria_confirmed != right.current_criteria_confirmed
        or any(row.retention_changed for row in changes)
    ):
        raise ValueError("One saved-state fingerprint describes contradictory histories.")
    if start < min(len(first), len(second)):
        relationship = "divergent"
    elif len(first) == len(second):
        relationship = "same_event_sequence"
    else:
        relationship = "additional_in_a" if len(first) > len(second) else "additional_in_b"
    return DecisionComparison(
        review_id=left.review_id, relationship=relationship, matching_start=start,
        a=_side(a, left, first, start), b=_side(b, right, second, start),
        context_changes=tuple(changes),
    )
