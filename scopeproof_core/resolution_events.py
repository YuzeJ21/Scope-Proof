"""Derive current human review state from append-only resolution events."""

from scopeproof_core.schemas.models import HumanResolution, ResolutionEvent


def current_resolutions(
    events: list[ResolutionEvent], criteria_revision_number: int | None = None
) -> list[HumanResolution]:
    """Return the latest criterion decision for the selected criteria revision."""
    if criteria_revision_number is None:
        revision_numbers = [event.criteria_revision_number for event in events]
        criteria_revision_number = max(revision_numbers, default=1)
    latest: dict[str, ResolutionEvent] = {}
    for event in events:
        if event.criteria_revision_number != criteria_revision_number or event.criterion_id is None:
            continue
        latest[event.criterion_id] = event
    return [
        HumanResolution(
            criterion_id=event.criterion_id,
            decision=event.decision,
            comment=event.comment,
            evidence_url=event.evidence_url,
            claimed_evidence_level=event.claimed_evidence_level,
            runtime_evidence_id=event.runtime_evidence_id,
            change_observation_id=event.change_observation_id,
            reviewer=event.reviewer,
            timestamp=event.timestamp,
        )
        for _, event in sorted(latest.items())
    ]


def acceptance_order_notes(events: list[ResolutionEvent]) -> dict[int, str]:
    """Explain older append orders without treating timestamps as decision order."""
    accepted: dict[int, int] = {}
    later: dict[int, list[str]] = {}
    notes = {}
    for position, event in enumerate(events, 1):
        revision = event.criteria_revision_number
        if event.criterion_id is None:
            if event.final_acceptance:
                accepted[revision] = position
            else:
                accepted.pop(revision, None)
        elif revision in accepted:
            prior = accepted[revision]
            later.setdefault(prior, []).append(f"{event.criterion_id} at event {position}")
            notes[position] = (
                f"This decision was recorded after final acceptance at event {prior} "
                "in the same criteria revision."
            )
    for prior, changes in later.items():
        examples = ", ".join(changes[:3])
        if len(changes) > 3:
            examples += f" and {len(changes) - 3} more"
        notes[prior] = f"Final acceptance at event {prior} predates {examples}."
    return notes


def final_acceptance(events: list[ResolutionEvent], criteria_revision_number: int) -> bool:
    """Return the latest final-acceptance decision for a criteria revision."""
    final_events = [
        event
        for event in events
        if event.criteria_revision_number == criteria_revision_number
        and event.criterion_id is None
    ]
    return final_events[-1].final_acceptance if final_events else False
