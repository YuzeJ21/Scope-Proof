"""Locate original reports without using names, timestamps or upload order."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import export_ci_continuation
from scopeproof_core.reviews.ci_note import NoteReference
from scopeproof_core.reviews.decision_inputs import DecisionInputs, locate_decision_inputs
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.cli.test_ci_snapshot_comparison import _decision_inputs, _retain_decision


def retained_files(tmp_path):
    _, record, previous, current = _decision_inputs(tmp_path, revoke=True)
    state = _retain_decision(record, active=True)
    a, b = previous.read_bytes(), current.read_bytes()
    saved = export_ci_continuation(compare_ci_status(state.analysis_history[0], a, b)).encode()
    return record, state, a, b, saved


def test_locate_across_revisions_and_keep_revocation_visible(tmp_path, capsys):
    record, state, a, b, saved = retained_files(tmp_path)
    before = record.read_bytes()
    inputs = (b, a, b, saved)
    result = locate_decision_inputs(state, inputs)
    assert result.unreferenced == ()
    old, last = result.events
    assert old.action == "acceptance" and old.event_number == 2 and old.history_position == 1
    assert old.status == "prior_revision" and old.lookup == "located"
    assert [item.role for item in old.inputs] == ["previous", "current"]
    assert [item.files for item in old.inputs] == [(2,), (1, 3)]
    assert old.comparisons == (4,) and any("Conflicting" in s for s in old.warnings)
    assert last.action == "revocation" and last.lookup == "no_reference"
    assert "private" not in result.export().lower()
    files = []
    for n, raw in enumerate(inputs):
        path = tmp_path / f"private-{n}.json"
        path.write_bytes(raw)
        files.append(str(path))
    cmd = ["locate-decision-ci", record.stem, *files, "--storage-dir", str(record.parent)]
    assert main(cmd) == 0
    exported = capsys.readouterr().out
    assert result.export() == exported
    assert DecisionInputs.model_validate_json(exported) == result
    assert "https:" not in exported and sha256(b).hexdigest() not in exported
    with pytest.raises(SystemExit):
        main([*cmd, "--expected-state-fingerprint", "0" * 64])
    assert record.read_bytes() == before


def test_partial_wrong_context_and_invalid_files_are_distinct(tmp_path):
    _, state, a, b, saved = retained_files(tmp_path)
    forged = json.loads(saved)
    forged["review"]["criteria_revision_number"] = state.criteria_revision.number
    search = locate_decision_inputs(
        state, (b, a + b" ", json.dumps(forged).encode(), b'{"PRIVATE": true}'),
    )
    assert search.unreadable == (3, 4) and search.unreferenced == (2,)
    assert search.events[0].lookup == "missing_inputs"
    assert [item.files for item in search.events[0].inputs] == [(), (1,)]
    assert not search.events[0].warnings and "PRIVATE" not in search.export()
    restored = locate_decision_inputs(state, (saved,)).events[0]
    assert restored.lookup == "located" and restored.comparisons == (1,)
    with pytest.raises(ValueError):
        locate_decision_inputs(state, (b,) * 11)


def test_require_change_sources_and_never_validate_a_stale_head_from_a_note(tmp_path):
    _, record, _, current = _decision_inputs(tmp_path, pair=False)
    state = JsonReviewStore(record.parent).load(record.stem)
    raw = current.read_bytes()
    digest = sha256(raw).hexdigest()
    original = NoteReference.for_inputs(state.bundle, (digest,), links_sha256="f" * 64)
    for note in (original, original.model_copy(update={"head": "0" * 40})):
        state = append_resolution(state, ResolutionEvent(
            final_acceptance=False, comment=note.text(),
        ))
    changed = json.loads(raw)
    changed["runs"][0]["head_sha"] = "e" * 40
    wrong = json.dumps(changed).encode()
    cited = NoteReference.for_inputs(state.bundle, (sha256(wrong).hexdigest(),))
    state = append_resolution(state, ResolutionEvent(final_acceptance=False, comment=cited.text()))
    result = locate_decision_inputs(state, (raw, wrong))
    assert [r.lookup for r in result.events] == [
        "located", "mapping_sources_required", "context_mismatch", "invalid_reports",
    ]
    assert result.events[-1].action == "final acceptance flag set to false"
    assert result.events[0].status == "superseded"
    assert result.events[-1].status == "current"


def test_trace_decision_at_event_and_redact_clashing_outcomes(tmp_path):
    from scopeproof_core.schemas.models import HumanDecision

    _, state, a, b, saved = retained_files(tmp_path)
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED, comment="Private change",
    ))
    state = append_resolution(state, ResolutionEvent(final_acceptance=False))
    before = state.model_dump_json()
    result = locate_decision_inputs(state, (b, a), criterion_id="AC-01")
    old, revoked, fresh = (e.trace for e in result.events)
    assert old.decision_event == revoked.decision_event == 1
    assert old.decision == "accepted_exception" and "text" in old.changed_fields
    assert old.definition == "changed" and old.head == state.analysis_history[0].review.head_sha
    assert fresh.decision_event == 4 and fresh.decision == "change_required"
    assert fresh.definition == "active_revision" and not fresh.reports
    assert not revoked.reports
    previous, current = old.reports
    assert previous.tests[0].failed == (1,) and current.tests[0].passed == (1,)
    assert previous.disputed == current.disputed == (1,)
    assert current.tests[0].status == previous.tests[0].status == "conflict"
    pair = locate_decision_inputs(state, (saved,), criterion_id="AC-01")
    assert pair.events[0].trace == old
    assert DecisionInputs.model_validate_json(result.export()) == result
    for private in ("private", "export csv", "https:", sha256(a).hexdigest()):
        assert private not in result.export().lower()
    assert state.model_dump_json() == before


def test_trace_requires_complete_inputs_and_resolved_link_citations(tmp_path):
    _, record, _, current = _decision_inputs(tmp_path, pair=False)
    state = JsonReviewStore(record.parent).load(record.stem)
    raw = current.read_bytes()
    digest = sha256(raw).hexdigest()
    note = NoteReference.for_inputs(state.bundle, (digest,), links_sha256="f" * 64)
    state = append_resolution(state, ResolutionEvent(final_acceptance=False, comment=note.text()))
    result = locate_decision_inputs(state, (raw,), criterion_id="AC-01")
    assert result.events[0].trace.reports[0].tests[0].passed == (1,)
    assert not result.events[1].trace.reports
    assert result.events[1].lookup == "mapping_sources_required"
    with pytest.raises(ValueError):
        locate_decision_inputs(state, (raw,), criterion_id="AC-99")
    mismatch = locate_decision_inputs(state, (raw + b" ",), criterion_id="AC-01")
    assert not mismatch.events[0].trace.reports
