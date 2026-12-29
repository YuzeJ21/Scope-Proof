"""Sharing a source line can suggest a setup. It cannot merge requirements."""

import json

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.ci_comparison_fixture import ci_comparison_inputs


def test_shared_lines_do_not_join_unrelated_requirements_or_retired_checks(tmp_path, capsys):
    state = ci_comparison_inputs()[0]
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes()
    args = [
        "verification-session", state.review.review_id, "--storage-dir", str(tmp_path),
        "--reviewer", "Local reviewer", "--related",
    ]
    assert main(args) == 0
    groups = json.loads(capsys.readouterr().out)["groups"]
    assert [g["criterion_ids"] for g in groups] == [["AC-01", "AC-02"], ["AC-01", "AC-03"]]
    first, second = groups
    assert "export_query.py L1" in first["reasons"][0]
    assert "export_query.py L3" in second["reasons"][0]
    assert "test execution" not in json.dumps(groups)
    assert path.read_bytes() == before
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED, comment="Constructed decision",
    ))
    store.save(state)
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["groups"] == []


def test_present_ci_links_recompute_without_reusing_a_previous_assignment(tmp_path, capsys):
    state, source = ci_comparison_inputs()[:2]
    store = JsonReviewStore(tmp_path)
    store.save(state)
    before, after = tmp_path / "before.ci", tmp_path / "after.ci"
    after.write_text(source.model_dump_json())
    source.expected_tests["AC-02"].append("csv_header")
    before.write_text(source.model_dump_json())
    args = [
        "verification-session", state.review.review_id, "--storage-dir", str(tmp_path),
        "--reviewer", "QA", "--related", "--manifest",
    ]
    assert main([*args, str(before)]) == 0
    raw = capsys.readouterr().out
    assert "csv_header" not in raw and "https://" not in raw
    group = json.loads(raw)["groups"][0]
    assert group["criterion_ids"] == ["AC-02", "AC-03"]
    assert "Current CI mapping" in group["reasons"][0]
    assert main([*args, str(after), "--previous-manifest", str(before)]) == 0
    assert "Current CI mapping" not in capsys.readouterr().out
