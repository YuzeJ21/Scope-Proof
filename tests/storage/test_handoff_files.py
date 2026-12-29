"""Offline handoffs are unverified claims, even if their fingerprints agree."""

import json
from hashlib import sha256
from unittest.mock import patch

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.review_handoff import handoff_from_sources
from tests.storage.test_review_handoff import changed_selection


def comparison_inputs(directory):
    store = JsonReviewStore(directory)
    left, removed, added, kept = changed_selection(store)
    right = handoff_from_sources({k: store.load(k) for k in (added, kept)}).export().encode()
    return left, right, removed, added, kept


def test_portable_change_report_keeps_decisions_separate_without_a_store(tmp_path, capsys):
    left, right, removed, added, kept = comparison_inputs(tmp_path / "source")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(left)
    b.write_bytes(b" " + right)
    with patch.object(JsonReviewStore, "__init__", side_effect=AssertionError):
        assert main(["compare-handoffs", str(a), str(b)]) == 0
    raw = capsys.readouterr().out
    assert "Confidential" not in raw and "matches_saved_record" not in raw
    report = json.loads(raw)
    assert report["a_sha256"] == sha256(left).hexdigest()
    assert report["b_sha256"] == sha256(b.read_bytes()).hexdigest()
    rows = {r["review_id"]: r for r in report["records"]}
    assert rows[removed]["status"] == "only_a" and rows[removed]["b"] is None
    assert rows[added]["status"] == "only_b" and rows[added]["a"] is None
    row = rows[kept]
    assert row["status"] == "changed"
    change, = row["checks"]
    assert change["criterion_id"] == "AC-01"
    assert change["a"]["decision"] is None
    assert change["b"]["decision"] == "accepted_exception"
    assert change["follow_up_changed"]


def test_untrusted_changes_never_pair_checks_across_scope_or_echo_commentary(tmp_path):
    from scopeproof_core.storage.handoff_files import compare_handoffs

    left, right, _, _, kept = comparison_inputs(tmp_path / "source")
    data = json.loads(right)
    record = next(r for r in data["records"] if r["review_id"] == kept)
    record.update(head_sha="sensitive head string", cautions=["sensitive comment"],
                  recorded_final_acceptance=True)
    record["criteria"][0]["follow_up"] = ["sensitive text"]
    result = compare_handoffs(left, json.dumps(data).encode())
    assert "sensitive" not in result.export()
    row = next(r for r in result.records if r.review_id == kept)
    assert row.status == "scope_changed" and not row.checks
    assert "head_sha" in row.scope_changes
    assert not row.a.recorded_final_acceptance and row.b.recorded_final_acceptance
    assert row.b.head_sha is None
    original = next(r for r in json.loads(left)["records"] if r["review_id"] == kept)
    record["head_sha"] = original["head_sha"]
    check = record["criteria"][0]
    check["required_level"] = "E4" if check["required_level"] != "E4" else "E1"
    result = compare_handoffs(left, json.dumps(data).encode())
    row = next(r for r in result.records if r.review_id == kept)
    assert row.scope_changes == ("different_evidence_requirements",) and not row.checks
    assert all(r.status == "identical" for r in compare_handoffs(left, left).records)


def test_changes_to_unassigned_reports_and_inconsistent_files(tmp_path, capsys):
    from scopeproof_core.storage.handoff_files import compare_handoffs
    from tests.storage.test_review_inbox import accepted_report

    state = accepted_report(unassigned=True)
    raw = handoff_from_sources({state.review.review_id: state}).export().encode()
    data = json.loads(raw)
    record = data["records"][0]
    record["unassigned_reports"] = []
    with pytest.raises(ValueError):
        compare_handoffs(raw, json.dumps(data).encode())
    record["state_fingerprint"] = "0" * 64
    row, = compare_handoffs(raw, json.dumps(data).encode()).records
    assert row.status == "changed" and not row.checks
    assert row.a.unassigned_reports and not row.b.unassigned_reports
    assert "unassigned_reports" in row.changed_fields
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(raw)
    for invalid in (b'{"records":[],' + raw[1:], raw + b" " * 2**20, b'{"secret": 1}'):
        b.write_bytes(invalid)
        with pytest.raises(SystemExit):
            main(["compare-handoffs", str(a), str(b)])
        output = capsys.readouterr()
        assert not output.out and "secret" not in output.err


def test_offline_build_inspection_separates_decisions_across_ids(tmp_path, capsys):
    left, right, first, second, kept = comparison_inputs(tmp_path / "source")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(left)
    data = json.loads(right)
    new = next(r for r in data["records"] if r["review_id"] == second)
    new["criteria"][0]["follow_up"] = ["Confidential text"]
    new["criteria"][0]["report_issues"] = [{
        "import_id": "import-1", "artifact_sha256": "a" * 64, "failures": 1,
        "errors": 0, "skipped": 2, "counts_differ": False, "check_assertions": True,
    }]
    b.write_bytes(json.dumps(data).encode())
    args = ["compare-handoffs", str(a), str(b), "--inspect-builds"]
    with patch.object(JsonReviewStore, "__init__", side_effect=AssertionError):
        assert main([*args, first, second]) == 0
    raw = capsys.readouterr().out
    assert "Confidential" not in raw and kept not in raw
    report = json.loads(raw)
    assert report["a_sha256"] == sha256(left).hexdigest()
    assert report["b_sha256"] == sha256(b.read_bytes()).hexdigest()
    assert "head_sha" in report["scope_changes"]
    old, current = report["a"], report["b"]
    assert old["review_id"] == first and current["review_id"] == second
    assert old["checks"][0]["decision"] == "accepted"
    assert [c["decision"] for c in current["checks"]] == [None, None]
    assert current["checks"][0]["report_issues"][0]["failures"] == 1
    assert current["checks"][0]["follow_up_count"] == 1
    assert "changes" not in report and "checks" not in report
    with pytest.raises(SystemExit):
        main([*args, second, first])
    assert not capsys.readouterr().out


def test_build_choices_require_same_pr_and_origin_and_consistent_files(tmp_path):
    from scopeproof_core.storage.handoff_files import compare_handoffs, inspect_handoff_builds

    left, right, first, second, _ = comparison_inputs(tmp_path / "source")
    data = json.loads(right)
    new = next(r for r in data["records"] if r["review_id"] == second)
    another = dict(new, review_id="another-build", state_fingerprint="e" * 64)
    data["records"].append(another)
    other = json.dumps(data).encode()
    choices = compare_handoffs(left, other).build_pairs()
    assert (first, second) in choices and (first, "another-build") in choices
    for change in (
        {"pr_number": 50000}, {"repository": "another/project"},
        {"input_origin": "live_public_github"},
    ):
        modified = json.dumps({"format": data["format"], "scope": data["scope"],
                               "records": [dict(new, **change)]}).encode()
        assert (first, second) not in compare_handoffs(left, modified).build_pairs()
        with pytest.raises(ValueError):
            inspect_handoff_builds(left, modified, first, second)
    another["state_fingerprint"] = new["state_fingerprint"]
    with pytest.raises(ValueError, match="fingerprint"):
        inspect_handoff_builds(left, json.dumps(data).encode(), first, second)
    new["criteria_confirmed"] = False
    data["records"] = [new]
    result = inspect_handoff_builds(left, json.dumps(data).encode(), first, second)
    assert not result.b.checks and not result.b.criteria_confirmed
