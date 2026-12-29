"""Offline, descriptive comparisons of constructed decision records."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.reviews.history_catalog import build_decision_history
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import ResolutionEvent
from scopeproof_core.storage.decision_history_files import (
    DecisionComparison,
    compare_decision_histories,
)
from tests.resolution_audit_fixture import changed_requirement_history
from tests.storage.test_review_inbox import accepted_report


def histories():
    first = accepted_report()
    revoked = append_resolution(first, ResolutionEvent(
        final_acceptance=False, comment="PRIVATE reviewer note",
    ))
    last = append_resolution(revoked, ResolutionEvent(final_acceptance=True))
    return tuple(
        build_decision_history(state).model_dump_json().encode() for state in (first, last)
    )


def test_same_final_action_does_not_hide_revocation():
    a, b = histories()
    result = compare_decision_histories(a, b)
    assert result.relationship == "additional_in_b"
    assert result.a.last_final.action == result.b.last_final.action == "acceptance"
    assert result.a.sha256 == sha256(a).hexdigest() and result.b.sha256 == sha256(b).hexdigest()
    assert result.matching_start == result.a.total_events and not result.a.remainder
    assert [r.action for r in result.b.remainder] == ["revocation", "acceptance"]
    assert result.b.remainder[0].event_number == result.matching_start + 1
    changed = next(c for c in result.context_changes if c.event_number == result.matching_start)
    assert (changed.a_status, changed.b_status) == ("current", "superseded")
    assert "PRIVATE" not in result.export()
    assert DecisionComparison.model_validate_json(result.export()) == result
    reversed_pair = compare_decision_histories(b, a)
    assert reversed_pair.relationship == "additional_in_a"
    assert reversed_pair.a.remainder == result.b.remainder


def test_divergence_keeps_both_tails_and_never_pairs_matching_later_actions():
    _, b = histories()
    other = json.loads(b)
    other["entries"][-2]["recorded_at"] = "2001-01-01T00:00:00Z"
    other["entries"][0]["checks"]["arbitrary"] = "PRIVATE untrusted text"
    other["state_fingerprint"] = "f" * 64
    result = compare_decision_histories(b, json.dumps(other).encode())
    assert result.relationship == "divergent"
    assert result.matching_start == result.a.total_events - 2
    assert len(result.a.remainder) == len(result.b.remainder) == 2
    assert result.context_changes[0].checks_changed
    assert "PRIVATE" not in result.export()


def test_standalone_false_flags_and_revised_scope_are_not_revocations():
    state = changed_requirement_history()
    a = build_decision_history(state).model_dump_json().encode()
    for _ in range(2):
        state = append_resolution(state, ResolutionEvent(final_acceptance=False))
    b = build_decision_history(state).model_dump_json().encode()
    result = compare_decision_histories(a, b)
    assert result.a.last_final is None
    assert [r.action for r in result.b.remainder] == ["final acceptance flag set to false"] * 2
    assert compare_decision_histories(a, a).relationship == "same_event_sequence"


def test_inconsistent_or_incomplete_history_is_rejected_without_echo():
    a, b = histories()
    edited = json.loads(b)
    for payload in (
        b'{"total_events":1,' + b[1:],
        b" " * (1024 * 1024) + b,
        json.dumps(dict(edited, entries=edited["entries"][1:])).encode(),
        json.dumps(dict(edited, review_id="other")).encode(),
        json.dumps(dict(edited, state_fingerprint=json.loads(a)["state_fingerprint"])).encode(),
    ):
        with pytest.raises(ValueError):
            compare_decision_histories(a, payload)
    for change in (
        {"status": "superseded"}, {"checks": {"Final action": "PRIVATE"}},
        {"criteria_revision_number": 99}, {"recorded_at": 1234},
    ):
        data = json.loads(b)
        data["entries"][-1].update(change)
        with pytest.raises(ValueError) as error:
            compare_decision_histories(a, json.dumps(data).encode())
        assert "PRIVATE" not in str(error.value)
