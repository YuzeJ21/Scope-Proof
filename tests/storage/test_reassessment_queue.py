"""Selected records are independent snapshots. Never transfer a recorded decision."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.junit_audit_fixture import junit_audit_state
from tests.storage.test_review_inbox import accepted_report
from tests.verification.test_reassessment import revised_ticket


def same_head(store, *, accepted=False):
    before = accepted_report(unassigned=True)
    after = accepted_report() if accepted else junit_audit_state()
    after.review.review_id = after.bundle.review.review_id = "relinked-report"
    store.save(before)
    store.save(after)
    return before, after


def test_find_decisions_affected_across_prs_and_report_unpaired_records(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    old, current = same_head(store)
    earlier, updated = revised_ticket(store)
    ids = [s.review.review_id for s in (current, updated, old, earlier)]
    saved = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    args = ["handoff", "--storage-dir", str(tmp_path), "--reassess"]
    assert main([*args, *ids]) == 0
    raw = capsys.readouterr().out
    for private in ("Confidential", "CONSTRUCTED", "export behavior", "Constructed reviewer"):
        assert private not in raw
    report = json.loads(raw)
    assert len(report["comparisons"]) == 2 and not report["unpaired"]
    by_id = {row["baseline"]: row for row in report["comparisons"]}
    change = by_id[old.review.review_id]
    assert change["target"] == current.review.review_id and change["scope"] == "analysis"
    assert change["baseline_accepted"] and not change["target_accepted"]
    assert "AC-02" in change["open_checks"]
    affected = next(a for a in change["affected"] if a["criterion_id"] == "AC-02")
    assert affected["previous_decision"] == "accepted"
    assert any("JUnit" in reason for reason in affected["reasons"])
    assert change["target_reports"]["AC-02"][0]["failures"] == 1
    definition = by_id[earlier.review.review_id]
    assert definition["scope"] == "requirements_only" and not definition["target_reports"]
    assert "not compared" in definition["guidance"]
    assert main([*args, *reversed(ids)]) == 0
    assert capsys.readouterr().out == raw
    assert main([*args, ids[0], ids[3]]) == 0
    separate = json.loads(capsys.readouterr().out)
    assert not separate["comparisons"] and len(separate["unpaired"]) == 2
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == saved


def test_mutually_accepted_builds_never_offer_a_replacement_decision(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    old, current = same_head(store, accepted=True)
    ids = [s.review.review_id for s in (old, current)]
    args = ["handoff", *ids, "--storage-dir", str(tmp_path), "--reassess"]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert len(report["comparisons"]) == 2
    for change in report["comparisons"]:
        assert change["target_accepted"] and not change["open_checks"]
        assert any("JUnit" in reason for a in change["affected"] for reason in a["reasons"])
    assert all(store.load(s).review.final_acceptance for s in ids)
    with pytest.raises(SystemExit):
        main([*args, "--check", "something"])
    with pytest.raises(SystemExit):
        main([*args, "unavailable"])
    assert not capsys.readouterr().out
