"""Describe the saved decision sequence at a chosen final event, without replaying a gate."""

from html import escape

from pydantic import BaseModel, ConfigDict

from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.reporting.requirement_timeline import criterion_definition, timeline_header
from scopeproof_core.reviews.history_catalog import (
    DecisionHistoryEntry,
    build_decision_history,
)
from scopeproof_core.reviews.resolution_history import requirement_change
from scopeproof_core.schemas.models import Criterion, ReviewState


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class BasisRow(_Entry):
    criterion: Criterion
    event: DecisionHistoryEntry | None

    def label(self) -> str:
        cid = self.criterion.criterion_id
        if self.event is None:
            return f"{cid} · No preceding decision in this revision"
        return (
            f"{cid} · Event {self.event.event_number} · "
            f"{self.event.decision.value.replace('_', ' ')} · "
            f"{self.event.recorded_at.isoformat()}"
        )


class FinalDecisionBrief(_Entry):
    review_id: str
    state_fingerprint: str
    boundary: str
    selected: DecisionHistoryEntry
    previous: DecisionHistoryEntry | None
    basis: tuple[BasisRow, ...]
    later: tuple[DecisionHistoryEntry, ...]
    current_revision: int
    differences: tuple[str, ...]

    def heading(self) -> str:
        return _event(self.selected)

    def follow_up(self) -> tuple[str, ...]:
        return (
            *(_event(row) for row in self.later),
            *self.differences,
        ) or ("No later recorded decision or changed requirement found in this saved state.",)


def _event(entry: DecisionHistoryEntry) -> str:
    action = (
        f"{entry.criterion_id} · {entry.decision.value.replace('_', ' ')}"
        if entry.criterion_id is not None else entry.checks["Final action"]
    )
    return (
        f"Event {entry.event_number} · {action} · Revision {entry.criteria_revision_number} · "
        f"{entry.recorded_at.isoformat()}"
    )


def final_decision_brief(
    state: ReviewState, *, decision_event: int, expected_state_fingerprint: str,
) -> FinalDecisionBrief:
    if type(decision_event) is not int or not expected_state_fingerprint:
        raise ValueError("Choose a saved final decision and its state fingerprint.")
    history = build_decision_history(state, expected_state_fingerprint=expected_state_fingerprint)
    if not 1 <= decision_event <= len(history.entries):
        raise ValueError("Choose a final decision in this saved history.")
    selected = history.entries[decision_event - 1]
    number = selected.criteria_revision_number
    if (
        selected.event_number != decision_event or selected.criterion_id is not None
        or not number or not history.current_criteria_confirmed
    ):
        raise ValueError("Choose a final decision with a known confirmed revision.")
    current = state.criteria_revision
    if number == current.number:
        criteria = current.criteria
    else:
        retained = [
            b.criteria for b in state.analysis_history
            if b.criteria_revision_number == number and b.review.can_analyze
        ]
        if len(retained) != 1:
            raise ValueError("The original confirmed revision is unavailable or ambiguous.")
        criteria = retained[0]
    earlier = {
        entry.criterion_id: entry for entry in history.entries[:decision_event - 1]
        if entry.criteria_revision_number == number
    }
    basis = tuple(BasisRow(criterion=c, event=earlier.get(c.criterion_id)) for c in criteria)
    prior = {c.criterion_id for c in criteria}
    active = {c.criterion_id: c for c in current.criteria}
    differences = []
    if number != current.number:
        differences.append(
            f"Confirmed revision {current.number} is now active. Recheck the original scope."
        )
        for old in criteria:
            cid = old.criterion_id
            if detail := requirement_change(cid, old, active.get(cid)):
                differences.append(f"{cid} · {detail}" if cid in active else detail)
        for cid in active:
            if cid not in prior:
                differences.append(f"{cid} appears only in the current scope of this comparison.")
    return FinalDecisionBrief(
        review_id=history.review_id, state_fingerprint=history.state_fingerprint,
        boundary=history.boundary, selected=selected, previous=earlier.get(None), basis=basis,
        later=history.entries[decision_event:], current_revision=current.number,
        differences=tuple(differences),
    )


def export_final_decision(
    state: ReviewState, *, decision_event: int, expected_state_fingerprint: str,
    include_note: int | None = None,
) -> str:
    state = validated_review_state(state)
    brief = final_decision_brief(
        state, decision_event=decision_event, expected_state_fingerprint=expected_state_fingerprint,
    )
    note = state.resolution_events[decision_event - 1].comment
    if include_note is not None and (
        type(include_note) is not int or include_note != decision_event or not note.strip()
    ):
        raise ValueError("Choose only this final decision's saved note.")
    parts = [
        *timeline_header(f"Final decision {decision_event}"),
        f"<h1>{escape(brief.heading())}</h1>",
        f"<p>ScopeProof · {escape(brief.review_id)} · Saved state {brief.state_fingerprint}</p>",
        f"<p>{escape(brief.boundary)}</p>",
    ]
    if brief.previous:
        parts.append(f"<p>Previous final decision · {escape(_event(brief.previous))}</p>")
    for label, detail in brief.selected.checks.items():
        if label.startswith((
            "CI inputs to locate", "CI reference check", "CI fingerprints in notes",
        )):
            parts.append(f"<p>{escape(label)} · {escape(detail)}</p>")
    if include_note is not None:
        parts.append(f"<h2>Private note for event {decision_event}</h2><pre>{escape(note)}</pre>")
    else:
        parts.append("<p>Reviewer notes omitted.</p>")
    parts.extend((
        "<h2>Decisions preceding this event</h2>",
        "<p>Latest preceding decision for each requirement, selected by saved order. "
        "Clocks can disagree. These records cannot show which evidence the reviewer saw.</p>",
    ))
    for row in brief.basis:
        parts.append(
            f"<article><h3>{escape(row.label())}</h3>"
            f"{criterion_definition(row.criterion)}</article>"
        )
    parts.extend((
        f"<h2>After event {decision_event}</h2>",
        f"<p>Current confirmed revision {brief.current_revision}. Reused IDs may describe "
        "different requirements. Later decisions do not carry back to the selected event.</p>",
        *(f"<p>{escape(line)}</p>" for line in brief.follow_up()),
        "</body></html>",
    ))
    return "\n".join(parts)
