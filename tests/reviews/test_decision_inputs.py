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


def moved_decision(tmp_path, *, wording=None):
    from scopeproof_core.reviews.lifecycle import attach_analysis, confirm_criteria, revise_criteria
    from scopeproof_core.schemas.models import HumanDecision
    from tests.saved_comparison_fixture import _constructed_state

    _, record, previous, current = _decision_inputs(tmp_path, revoke=True)
    store = JsonReviewStore(record.parent)
    state = store.load(record.stem)
    original = state.bundle.criteria[0]
    shifted = original.model_copy(update={
        "criterion_id": "AC-03", "text": wording or original.text,
    })
    active = _constructed_state(
        record.stem, state.review.head_sha, added_path=True, requirement_text="Export PDF",
        additional_criteria=(shifted,),
    ).bundle
    state = revise_criteria(state, active.criteria, active.source_text)
    source = active.review.criteria_source_provenance.model_copy(
        update={"confirmed_at": state.criteria_revision.created_at},
    )
    state = confirm_criteria(state, source)
    active.review = state.review.model_copy(deep=True)
    state = attach_analysis(state, active)
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-03", decision=HumanDecision.CHANGE_REQUIRED, comment="Private update",
    ))
    state = append_resolution(state, ResolutionEvent(final_acceptance=False))
    store.save(state)
    saved = export_ci_continuation(compare_ci_status(
        state.analysis_history[0], previous.read_bytes(), current.read_bytes(),
    )).encode()
    return record, state, previous, current, saved


def test_follow_a_renumbered_requirement_alongside_the_reused_id(tmp_path, capsys):
    record, state, a, b, saved = moved_decision(tmp_path)
    original = record.read_bytes()
    reports = (b.read_bytes(), a.read_bytes())
    old_index = locate_decision_inputs(state, reports, criterion_id="AC-03")
    assert old_index.events[0].trace.definition == "absent_in_revision"
    assert old_index.events[0].trace.decision is None
    args = ["locate-decision-ci", record.stem, str(b), str(a), "--storage-dir", str(record.parent)]
    command = [*args, "--criterion", "AC-03"]
    assert main([*command, "--previous-options"]) == 0
    options = DecisionInputs.model_validate_json(capsys.readouterr().out)
    match, = options.previous_checks
    assert match.criterion_id == "AC-01" and match.revision == 1
    assert match.changed_fields == ("criterion_id",) and not match.selected
    assert not any(e.compared for e in options.events)
    select = ["--revision-check", "1", "AC-01"]
    assert main([*command, *select]) == 0
    text = capsys.readouterr().out
    assert not any(s in text.lower() for s in ("private", "export csv", "export pdf", "https:"))
    result = DecisionInputs.model_validate_json(text)
    assert result.format == "scopeproof-decision-inputs-v3" and result.previous_checks[0].selected
    assert [e.trace for e in result.events] == [e.trace for e in old_index.events]
    old, revoked, active = result.events
    assert old.compared.criterion_id == "AC-01" and old.compared.decision_event == 1
    assert old.compared.decision == "accepted_exception"
    assert old.compared.changed_fields == ("criterion_id",)
    assert all(r.disputed == (1,) for r in old.compared.reports)
    previous, current = old.compared.reports
    assert previous.tests[0].failed == current.tests[0].passed == (1,)
    assert revoked.action == "revocation" and not revoked.compared.reports
    assert active.compared is None and active.trace.decision == "change_required"
    assert active.trace.decision_event == 4
    for files, expected in [((saved,), old.compared.reports), ((reports[0],), ())]:
        check = locate_decision_inputs(
            state, files, criterion_id="AC-03", revision_checks=((1, "AC-01"),),
        )
        assert check.events[0].compared.reports == expected
    for bad in ([*args, *select], [*command, *select, *select],
                [*command, "--revision-check", "2", "AC-01"],
                [*command, "--revision-check", "1", "AC-03"],
                [*command, *select, "--expected-state-fingerprint", "f" * 64]):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    forged = json.loads(text)
    forged["events"][2]["compared"] = forged["events"][0]["compared"]
    with pytest.raises(ValueError):
        DecisionInputs.model_validate_json(json.dumps(forged))
    assert record.read_bytes() == original


def test_locate_changed_wording_before_recovering_the_missing_reports(tmp_path, capsys):
    record, state, _, _, _ = moved_decision(tmp_path, wording="Download a spreadsheet")
    before = record.read_bytes()
    args = ["locate-decision-ci", record.stem, "--storage-dir", str(record.parent),
            "--criterion", "AC-03"]
    assert main([*args, "--revision-check", "1", "AC-01"]) == 0
    index = DecisionInputs.model_validate_json(capsys.readouterr().out)
    old = index.events[0]
    assert index.file_count == 0 and old.lookup == "missing_inputs"
    assert old.compared.decision == "accepted_exception" and not old.compared.reports
    assert [i.role for i in old.inputs] == ["previous", "current"] and not any(
        i.files for i in old.inputs
    )
    assert not any(e.warnings for e in index.events)
    forged = index.model_dump(mode="json")
    forged["events"][0]["lookup"] = "located"
    with pytest.raises(ValueError):
        DecisionInputs.model_validate_json(json.dumps(forged))
    find = [*args, "--find-earlier", "1"]
    assert main(find) == 0
    assert "No leads" in capsys.readouterr().out
    request = [*find, "--reviewer", "QA"]
    assert main([*request, "--rule-request"]) == 0
    prompt = capsys.readouterr().out
    assert all(value not in prompt for value in (
        "Private", "QA", "AC-01", "AC-03", "acme", "private_test", state.review.head_sha,
    ))
    data = json.loads(prompt.splitlines()[-1])
    assert data["requirements"] == [["Export CSV"]] and data["anchor"] == ["Download a spreadsheet"]
    answer = tmp_path / "reply.json"
    lead = {"anchor": 1, "requirement": 1, "other": 1}
    reply = {"context": data["context"], "matches": [lead]}
    answer.write_text(json.dumps(reply))
    respond = ["--rule-reply", str(answer)]
    assert main([*request, *respond]) == 0
    leads = capsys.readouterr().out
    assert "Local suggestion" in leads and "--revision-check 1 AC-01" in leads
    assert all(s not in leads for s in (
        "accepted_exception", "Private rationale", "Private update", "private_test",
    ))
    for bad in ([*find, *respond], [*find, "--reviewer", "Other", *respond],
                [*args, "--find-earlier", "2"], [*args, "--rule-request"],
                [*request, "--revision-check", "1", "AC-01"],
                [*request, "--rule-request", *respond]):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    answer.write_text(json.dumps({**reply, "matches": [lead, {**lead, "other": 3}]}))
    with pytest.raises(SystemExit):
        main([*request, *respond])
    assert not capsys.readouterr().out and record.read_bytes() == before


def mixed_history(tmp_path, store):
    from tests.github.test_selected_public_sources import ticket_review
    from tests.verification.test_assignment_progress import decision_report

    _, state, a, b, saved = moved_decision(tmp_path)
    other = ticket_review("other-pr", 72)
    report = decision_report(other, "failed")
    note = NoteReference.for_inputs(other.bundle, (sha256(report).hexdigest(),))
    other = append_resolution(other, ResolutionEvent(final_acceptance=False, comment=note.text()))
    for item in (state, other):
        store.save(item)
    raw = (report, b.read_bytes(), saved, report + b" ", b"PRIVATE invalid", report)
    return (state.review.review_id, other.review.review_id), raw, a.read_bytes()


def batch_command(tmp_path, store, ids, raw):
    paths = [tmp_path / f"private-{i}.json" for i in range(len(raw))]
    for path, payload in zip(paths, raw, strict=True):
        path.write_bytes(payload)
    return [
        "locate-decision-ci", ids[0], *map(str, paths), "--storage-dir", str(store.directory),
        "--also-review", ids[1], "--criterion", "AC-03", "--revision-check", "1", "AC-01",
    ]


def test_search_cited_files_across_reviews_without_mixing_their_events(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "selected")
    ids, raw, previous = mixed_history(tmp_path, store)
    before = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    command = batch_command(tmp_path, store, ids, raw)
    assert main(command) == 0
    text = capsys.readouterr().out
    from scopeproof_core.storage.decision_lookup import DecisionLookup

    lookup = DecisionLookup.model_validate_json(text)
    assert all(p not in text.lower() for p in ("private", "https:", "export csv", "export pdf"))
    assert [f.reviews for f in lookup.files] == [
        (ids[1],), (ids[0],), (ids[0],), (), (), (ids[1],),
    ]
    assert lookup.files[3].status == "No citation"
    assert lookup.files[4].status == "Unreadable or outside selection"
    old, peer = lookup.records
    assert old.events[0].lookup == "located" and old.events[1].action == "revocation"
    assert old.events[0].comparisons == (3,)
    assert old.events[0].compared.reports[0].disputed == (1,)
    assert peer.events[-1].inputs[0].files == (1, 6)
    assert peer.events[-1].trace is None and not peer.events[-1].comparisons
    assert 3 in peer.unreadable and lookup.files[2].status == "Cited"
    forged = json.loads(text)
    forged["files"][2]["reviews"] = [ids[1]]
    with pytest.raises(ValueError):
        DecisionLookup.model_validate_json(json.dumps(forged))
    partial = batch_command(tmp_path, store, ids, (raw[1], raw[0]))
    assert main(partial) == 0
    missing = DecisionLookup.model_validate_json(capsys.readouterr().out)
    entry = missing.records[0].events[0]
    assert entry.lookup == "missing_inputs" and not entry.compared.reports
    assert main(batch_command(tmp_path, store, ids, (raw[1], previous))) == 0
    located = DecisionLookup.model_validate_json(capsys.readouterr().out)
    assert located.records[0].events[0].compared == old.events[0].compared
    for bad in ([*command, "--also-review", ids[0]], [*command, "--also-review", "missing"],
                [*command, "--expected-state-fingerprint", "0" * 64]):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    assert {p: p.read_bytes() for p in before} == before
