"""A multi-PR handoff follows saved records without carrying review authority."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.saved_comparison_fixture import saved_comparison_states, saved_requirements_states
from tests.storage.test_review_inbox import accepted_report


def changed_selection(store):
    from scopeproof_core.storage.review_handoff import handoff_from_sources
    from tests.verification.test_reassessment import saved_builds

    first, second = saved_builds(store)
    stable = saved_requirements_states()[0]
    original = handoff_from_sources({
        s.review.review_id: s for s in (first, stable)
    }).export().encode()
    edited = append_resolution(stable, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Confidential new exception note",
    ))
    store.save(edited)
    return original, first.review.review_id, second.review.review_id, edited.review.review_id


def test_compare_changed_selection_without_loading_unselected_records(tmp_path, capsys):
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_comparison import bundle_with, evidence

    store = JsonReviewStore(tmp_path / "reviews")
    raw, first, second, kept = changed_selection(store)
    previous = tmp_path / "previous.json"
    previous.write_bytes(raw)
    third = new_review_state(bundle_with(evidence("EV-3", sha="c" * 40), head_sha="c" * 40))
    store.save(third)
    alt = third.review.review_id
    prior_path = store.directory / f"{first}.json"
    prior = prior_path.read_bytes()
    prior_path.write_bytes(b"{}")
    args = ["handoff", "--storage-dir", str(store.directory), kept, second, alt]
    flags = ["--reconcile-handoff", str(previous)]
    with pytest.raises(SystemExit):
        main([*args, "--check", str(previous)])
    assert not capsys.readouterr().out
    assert main([*args, *flags]) == 0
    text = capsys.readouterr().out
    result = json.loads(text)
    assert not any(word in text for word in ("Confidential", "example.invalid", "export_csv"))
    changed, = result["retained"]
    assert changed["review_id"] == kept and changed["changed_checks"] == ["AC-01"]
    assert result["local_decisions"][kept] == {"AC-01": "accepted_exception"}
    assert [r["review_id"] for r in result["omitted"]] == [first]
    assert [r["review_id"] for r in result["added"]] == [second, alt]
    assert result["possible_builds"] == {first: [second, alt]}
    assert prior_path.read_bytes() == b"{}"
    prior_path.write_bytes(prior)
    assert main([*args, first, *flags]) == 0
    selected = json.loads(capsys.readouterr().out)
    assert not selected["omitted"] and selected["possible_builds"] == {first: [second, alt]}
    assert selected["retained"][-1]["status"] == "matches_saved_record"
    moved = json.loads(raw)
    moved["records"][0].update(
        state_fingerprint="0" * 64, head_sha="d" * 40, recorded_final_acceptance=True,
    )
    previous.write_text(json.dumps(moved))
    assert main([*args, first, *flags]) == 0
    scope = json.loads(capsys.readouterr().out)["retained"][-1]
    assert scope["status"] == "scope_changed" and scope["recorded_acceptance_differs"]
    assert not scope["changed_checks"]
    changed = json.loads(raw)
    changed["records"][0]["input_origin"] = "local_fixture"
    previous.write_text(json.dumps(changed))
    assert main([*args, *flags]) == 0
    assert not json.loads(capsys.readouterr().out)["possible_builds"]
    for data in (previous.read_bytes(), b'{"records":[],' + raw[1:], b"x" * (2**20 + 1)):
        previous.write_bytes(data)
        with pytest.raises(SystemExit):
            main([*args, first, *flags])
        assert not capsys.readouterr().out
    assert prior_path.read_bytes() == prior


def test_handoff_keeps_heads_and_unassigned_failures_separate_and_finds_changed_work(
    tmp_path, capsys,
):
    store = JsonReviewStore(tmp_path)
    current, other = saved_requirements_states()
    accepted = accepted_report(unassigned=True)
    records = [accepted, current, other]
    for state in records:
        store.save(state)
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    ids = [state.review.review_id for state in records]
    args = ["handoff", "--storage-dir", str(tmp_path), *ids]
    assert main(args) == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    first, second, third = result["records"]
    assert [r["review_id"] for r in result["records"]] == ids
    assert first["recorded_final_acceptance"]
    assert first["work"]["action"] == "Revisit acceptance"
    assert first["unassigned_reports"][0]["failures"] > 0
    assert all(not row["report_issues"] for row in first["criteria"])
    assert second["repository"] == third["repository"] == "acme/widget"
    assert second["head_sha"] != third["head_sha"]
    assert second["criteria"][0]["decision"] is None
    assert second["criteria"][0]["required_level"] == "E2"
    assert "Awaiting a human decision" in second["criteria"][0]["follow_up"]
    for private in ("CONSTRUCTED", "Constructed reviewer rationale", "example.invalid",
                    "export_csv", "source_text", "ready"):
        assert private not in raw
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before

    packet = tmp_path / "prior.txt"
    packet.write_text(raw)
    changed = append_resolution(current, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Confidential new exception note",
    ))
    path = store.save(changed)
    saved = path.read_bytes()
    assert main([*args, "--check", str(packet)]) == 0
    verified = capsys.readouterr().out
    assert "Confidential" not in verified
    match, difference, same = json.loads(verified)["comparisons"]
    assert match["status"] == same["status"] == "matches_saved_record"
    assert difference["status"] == "record_changed"
    assert difference["changed_checks"] == ["AC-01"]
    assert difference["review_id"] == ids[1]
    assert path.read_bytes() == saved

    assert main(args) == 0
    updated = json.loads(capsys.readouterr().out)
    assert updated["records"][1]["criteria"][0]["decision"] == "accepted_exception"
    assert "Inspect recorded exception" in updated["records"][1]["criteria"][0]["follow_up"]

    store.save(saved_comparison_states()[0])
    assert main([*args, "--check", str(packet)]) == 0
    scope = json.loads(capsys.readouterr().out)["comparisons"][1]
    assert scope["status"] == "scope_changed" and not scope["changed_checks"]
    with pytest.raises(SystemExit):
        main([*args[:-1], "--check", str(packet)])


def test_handoff_never_drops_invalid_members_or_trusts_returned_decisions(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    state = accepted_report()
    store.save(state)
    args = ["handoff", "--storage-dir", str(tmp_path), state.review.review_id]
    assert main(args) == 0
    raw = capsys.readouterr().out
    packet = tmp_path / "received.txt"
    altered = json.loads(raw)
    altered["records"][0]["recorded_final_acceptance"] = False
    packet.write_text(json.dumps(altered))
    for tail in (["missing"], [state.review.review_id], ["--check", str(packet)]):
        with pytest.raises(SystemExit):
            main([*args, *tail])
        assert capsys.readouterr().out == ""
    packet.write_text('{"records":[],' + raw.lstrip()[1:])
    with pytest.raises(SystemExit):
        main([*args, "--check", str(packet)])
    assert store.load(state.review.review_id).review.final_acceptance
