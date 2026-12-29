"""Constructed saved work sorted by reviewer attention, never by a readiness verdict."""

import json

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.discovery import discover_saved_review_page
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.junit_audit_fixture import junit_audit_state
from tests.reporting.test_junit_correction import CASE1, correct, mappings
from tests.reviews.test_junit_audit_comparison import _withdraw
from tests.reviews.test_runtime_evidence_level import _previous_policy_record
from tests.saved_comparison_fixture import saved_requirements_states


def accepted_report(*, unassigned=False):
    state = junit_audit_state()
    if unassigned:
        state = correct(state, mappings(("AC-01", [CASE1])))
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed reviewer rationale.",
        ))
    return append_resolution(state, ResolutionEvent(final_acceptance=True))


def across_pages(store):
    from tests.saved_comparison_fixture import _constructed_state

    for name, sha in (("a-first", "a"), ("z-last", "b")):
        store.save(_constructed_state(name, sha * 40, added_path=False))
    for i in range(10):
        (store.directory / f"m-{i}.json").write_text("{}")


def test_explicit_inbox_selection_reads_only_named_records(tmp_path, capsys, monkeypatch):
    import pytest

    across_pages(JsonReviewStore(tmp_path))
    seen = []
    load = JsonReviewStore.load

    def record(store, key, *, max_bytes=None):
        seen.append((key, max_bytes))
        return load(store, key, max_bytes=max_bytes)

    monkeypatch.setattr(JsonReviewStore, "load", record)
    args = ["inbox", "--storage-dir", str(tmp_path)]
    choose = ["--review-id", "z-last", "--review-id", "a-first"]
    assert main([*args, *choose]) == 0
    inbox = json.loads(capsys.readouterr().out)
    assert [r["review_id"] for r in inbox["items"]] == ["a-first", "z-last"]
    assert inbox["total_review_count"] == 2
    assert seen == [("a-first", 1024 * 1024), ("z-last", 1024 * 1024)]
    for more in (["--review-id", "a-first"], ["--review-id", "absent"], ["--page", "1"],
                 [s for i in range(9) for s in ("--review-id", f"m-{i}")]):
        with pytest.raises(SystemExit):
            main([*args, *choose, *more])
    assert len(seen) == 2


def test_inbox_prioritizes_rechecks_without_disclosing_private_details(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    for state in [*saved_requirements_states(), accepted_report()]:
        store.save(state)
    (tmp_path / "broken.json").write_text("invalid")
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    assert main(["inbox", "--storage-dir", str(tmp_path)]) == 0
    raw = capsys.readouterr().out
    data = json.loads(raw)
    assert data["total_review_count"] == 4
    assert data["page"] == 1
    accepted, first, second, broken = data["items"]
    assert accepted["work"]["action"] == "Revisit acceptance"
    assert accepted["work"]["criterion_id"] == "AC-02"
    assert "Saved JUnit failure" in accepted["work"]["reason"]
    assert first["work"]["awaiting"] == second["work"]["awaiting"] == 1
    assert broken["review_id"] == "broken" and broken["work"] is None
    for text in ("Constructed reviewer rationale", "CONSTRUCTED", "state_fingerprint", "ready"):
        assert text not in raw
    assert main(["inbox", "--storage-dir", str(tmp_path), "--query", "acme/widget #7"]) == 0
    matches = json.loads(capsys.readouterr().out)["items"]
    assert [m["review_id"] for m in matches] == [first["review_id"], second["review_id"]]
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before


def test_unassigned_issue_remains_at_review_level_until_withdrawn(tmp_path):
    store = JsonReviewStore(tmp_path)
    state = accepted_report(unassigned=True)
    store.save(state)
    work = discover_saved_review_page(store).entries[0].metadata.work
    assert work.action == "Revisit acceptance"
    assert "unassigned" in work.reason.lower()
    assert work.criterion_id is None and not work.rechecks
    store.save(_withdraw(state))
    updated = discover_saved_review_page(store).entries[0].metadata.work
    assert updated.action == "Acceptance recorded" and updated.criterion_id is None


def test_prior_policy_shortfall_still_calls_for_reassessment(tmp_path):
    store = JsonReviewStore(tmp_path)
    store.save(_previous_policy_record(accepted=True))
    work = discover_saved_review_page(store).entries[0].metadata.work
    assert work.action == "Revisit acceptance" and work.criterion_id == "AC-01"
    assert "below" in work.reason and work.rechecks == 1
