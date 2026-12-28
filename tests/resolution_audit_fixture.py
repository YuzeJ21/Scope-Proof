"""Constructed decision audit; product imports only, no storage or application IO."""

from datetime import UTC, datetime, timedelta, timezone

from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
from scopeproof_core.demo import build_demo_review, build_review, load_demo_snapshot
from scopeproof_core.reviews.lifecycle import (
    append_resolution,
    attach_analysis,
    confirm_criteria,
    new_review_state,
    revise_criteria,
)
from scopeproof_core.schemas.models import (
    Criterion,
    EvidenceLevel,
    HumanDecision,
    Priority,
    ResolutionEvent,
    ReviewState,
)


def resolution_audit_state() -> ReviewState:
    bundle = build_demo_review()
    bundle.review.review_id = "constructed-resolution-audit-review"
    state = new_review_state(bundle)
    state = append_resolution(state, ResolutionEvent(
        event_id="r1-old-accept", criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
        reviewer="Constructed prior reviewer", comment="Prior revision candidate review",
        timestamp=datetime(2027, 1, 1, tzinfo=UTC),
    ))
    state = revise_criteria(
        state, state.criteria_revision.criteria, "Constructed revised requirements",
    )
    provenance = build_criteria_source_provenance(
        source_uri="https://example.test/constructed-audit-requirements",
        source_revision="constructed-requirements-v2",
        source_text=state.criteria_revision.source_text,
        criteria=state.criteria_revision.criteria,
        confirmed_by="Constructed criteria owner",
        confirmed_at=state.criteria_revision.created_at + timedelta(seconds=1),
    )
    state = confirm_criteria(state, provenance)
    incoming = build_demo_review()
    incoming.review = state.review.model_copy(deep=True)
    incoming.source_text = state.criteria_revision.source_text
    incoming.criteria = [item.model_copy(deep=True) for item in state.criteria_revision.criteria]
    state = attach_analysis(state, incoming)
    state = append_resolution(state, ResolutionEvent(
        event_id="r2-old-change", criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED,
        reviewer="Constructed earlier reviewer", comment="Earlier request for changes",
        evidence_url="https://example.test/earlier-observation",
        timestamp=datetime(2026, 10, 31, 16, tzinfo=UTC),
    ))
    state = append_resolution(state, ResolutionEvent(
        event_id="r2-current-accept", criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
        reviewer="Constructed current reviewer", comment="Current candidate accepted with note",
        evidence_url="https://example.test/current-observation?case=1&mode=recorded",
        timestamp=datetime(2026, 10, 31, 10, tzinfo=timezone(timedelta(hours=-4))),
    ))
    for position, criterion in enumerate(state.criteria_revision.criteria[1:], start=2):
        state = append_resolution(state, ResolutionEvent(
            event_id=f"r2-ac{position:02d}-accept", criterion_id=criterion.criterion_id,
            decision=HumanDecision.ACCEPTED, reviewer="Constructed current reviewer",
            comment="Constructed candidate review; not independent runtime proof",
            timestamp=datetime(2026, 10, 31, 10 + position, tzinfo=UTC),
        ))
    state = append_resolution(state, ResolutionEvent(
        event_id="r2-final-true", final_acceptance=True,
        reviewer="Constructed final reviewer", comment="Constructed final flag true",
        timestamp=datetime(2026, 10, 31, 15, tzinfo=UTC),
    ))
    return append_resolution(state, ResolutionEvent(
        event_id="r2-final-false", final_acceptance=False,
        reviewer="Constructed final reviewer", comment="Constructed final flag false",
        timestamp=datetime(2026, 10, 31, 9, tzinfo=UTC),
    ))


def legacy_decision_after_acceptance(*, revoked=False) -> ReviewState:
    """Reconstruct an older append order without using it for new decisions."""
    from scopeproof_core.gates.evaluator import evaluate_gate
    from scopeproof_core.resolution_events import current_resolutions
    from tests.reviews.test_lifecycle import _conditionally_accepted_state

    state = _conditionally_accepted_state()
    if revoked:
        state = append_resolution(state, ResolutionEvent(final_acceptance=False))
    state.resolution_events.append(ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
        criteria_revision_number=state.criteria_revision.number,
        # A legacy extra flag on a criterion and an earlier clock cannot revoke the review.
        final_acceptance=False, timestamp=datetime(2001, 1, 1, tzinfo=UTC),
    ))
    bundle = state.bundle
    bundle.resolutions = current_resolutions(
        state.resolution_events, state.criteria_revision.number,
    )
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, bundle.resolutions, bundle.evidence,
    )
    return ReviewState.model_validate(state.model_dump())


def repeated_observation_history() -> ReviewState:
    from scopeproof_core.reviews.lifecycle import append_external_verification
    from tests.reviews.test_lifecycle import linked_manual_event, scoped_runtime_evidence
    from tests.reviews.test_runtime_evidence_level import _review_requiring

    state = _review_requiring(EvidenceLevel.E3)
    for i in range(3):
        rid = f"observation-{i}"
        if i == 1:
            state = append_resolution(state, ResolutionEvent(
                criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED,
                reviewer="QA", comment="Check on another device.",
            ))
        level = EvidenceLevel.E4 if i else EvidenceLevel.E3
        state = append_external_verification(
            state,
            scoped_runtime_evidence(
                head_sha=state.review.head_sha, runtime_evidence_id=rid, evidence_level=level,
                environment="Private environment" if i else "Staging",
                result="Private observation" if i else "Initial result",
                limitations=["Private limitation"] if i else [],
                timestamp=datetime(2026, 11, 4 - i, tzinfo=UTC),
            ),
            linked_manual_event(
                event_id=f"manual-{i}", runtime_evidence_id=rid, claimed_evidence_level=level,
            ),
        )
    state.bundle.runtime_evidence.reverse()
    return state


def changed_requirement_history() -> ReviewState:
    """Reuse an ID, remove one, reorder an unchanged requirement and change priority."""
    state = resolution_audit_state()
    first, _, third, fourth = state.criteria_revision.criteria
    revised = [
        third, first.model_copy(update={
            "text": "Export only the selected rows", "required_evidence_level": EvidenceLevel.E3,
        }), fourth.model_copy(update={"priority": Priority.MUST_HAVE}),
        Criterion(criterion_id="AC-05", text="Include the selection count in the header"),
    ]
    return append_resolution(_analyze_revision_three(state, revised), ResolutionEvent(
        event_id="r3-current-change", criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED,
        comment="Check the selected rows separately",
    ))


def reordered_requirement_history() -> ReviewState:
    state = resolution_audit_state()
    first, second, third, fourth = state.criteria_revision.criteria
    return _analyze_revision_three(state, [first, third, second, fourth])


def unchanged_criteria_history(*, change_source: bool) -> ReviewState:
    state = resolution_audit_state()
    text = state.criteria_revision.source_text
    if change_source:
        text += "\nA new description with unchanged criteria"
    return _analyze_revision_three(state, state.criteria_revision.criteria, text=text)


def _analyze_revision_three(
    state: ReviewState, revised: list[Criterion], *, text: str | None = None,
) -> ReviewState:
    if text is None:
        text = "\n".join(c.text for c in revised)
    state = revise_criteria(state, revised, text)
    state = confirm_criteria(state, build_criteria_source_provenance(
        source_uri="https://example.test/constructed-audit-requirements",
        source_revision="constructed-requirements-v3", source_text=text, criteria=revised,
        confirmed_by="Constructed criteria owner",
        confirmed_at=state.criteria_revision.created_at + timedelta(seconds=1),
    ))
    incoming = build_review(load_demo_snapshot(), {"source_text": text, "criteria": revised})
    incoming.review = state.review.model_copy(deep=True)
    return attach_analysis(state, incoming)


def prior_note_history() -> ReviewState:
    """One matching historical note and one citing newer criteria under an old number."""
    from scopeproof_core.reviews.ci_note import NoteReference
    from scopeproof_core.schemas.models import normalized_criteria_sha256

    state = changed_requirement_history()
    prior = NoteReference(
        head="d" * 40, revision=2, inputs=("1" * 64,),
        criteria=normalized_criteria_sha256(state.analysis_history[1].criteria),
    )
    state.resolution_events[6].comment = prior.text()
    state.resolution_events[7].comment = prior.model_copy(update={
        "criteria": normalized_criteria_sha256(state.criteria_revision.criteria),
    }).text()
    return state


def mixed_legacy_resolution_audit_state() -> ReviewState:
    """A supported legacy mixed field shape; the review-level false flag applies."""
    bundle = build_demo_review()
    bundle.review.review_id = "constructed-mixed-resolution-audit-review"
    return append_resolution(new_review_state(bundle), ResolutionEvent(
        event_id="constructed-mixed-final-false", final_acceptance=False,
        decision=HumanDecision.ACCEPTED, reviewer="Constructed legacy recorder 测试",
        timestamp=datetime(2026, 10, 31, 12, tzinfo=UTC),
    ))
