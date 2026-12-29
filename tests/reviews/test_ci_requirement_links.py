"""Constructed reports for independently confirmed builds of a single PR."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.requirement_links import LinkComparison, compare_test_links
from scopeproof_core.schemas.models import normalized_criteria_sha256
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.storage.test_requirement_trace import trace_selection


def report(state, mapping, *outcomes):
    review = state.review
    return json.dumps({
        "schema_version": "criterion-ci-status-v1",
        "repository": review.repository, "pr_number": review.pr_number,
        "criteria_sha256": normalized_criteria_sha256(state.bundle.criteria),
        "expected_tests": mapping, "runs": [
            {"run_id": f"private-{i}", "head_sha": review.head_sha,
             "source_url": f"https://example.test/private/{i}", "outcomes": results}
            for i, results in enumerate(outcomes, 1)
        ],
    }).encode()


def rewritten_pair(store):
    _, a, b, _ = trace_selection(store)
    old = ["tax_private", "moved", "gone", "missing", "mixed"]
    left = report(a, {"AC-01": old}, dict.fromkeys(old, "passed"))
    right = report(b, {
        "AC-01": ["moved", "mixed"], "AC-02": ["mixed", "missing", "tax_private", "new"],
    }, {"moved": "passed", "tax_private": "failed", "mixed": "passed", "new": "skipped"},
       {"tax_private": "passed", "mixed": "skipped"})
    return a, b, left, right


def test_match_only_exact_test_ids_and_preserve_each_side(tmp_path, capsys):
    a, b, left, right = rewritten_pair(JsonReviewStore(tmp_path))
    before = {p: p.read_bytes() for p in tmp_path.glob("*.json")}
    result = compare_test_links(a.bundle, "AC-01", left, b.bundle, "AC-02", right)
    assert result.a.manifest_sha256 == sha256(left).hexdigest()
    assert result.b.manifest_sha256 == sha256(right).hexdigest()
    assert [item.change for item in result.rows] == [
        "retained", "elsewhere", "absent", "retained", "retained", "added",
    ]
    conflict, elsewhere, absent, missing, mixed, added = result.rows
    assert conflict.a.status == "passed" and conflict.b.status == "conflict"
    assert conflict.b.passed == (2,) and conflict.b.failed == (1,)
    assert elsewhere.b.positions == {"AC-01": 1} and elsewhere.b.status == "passed"
    assert absent.b is None and missing.b.status == "unknown"
    assert mixed.b.positions == {"AC-01": 2, "AC-02": 1}
    assert mixed.b.skipped == (2,) and mixed.b.status == "passed"
    assert added.a is None and added.b.status == "skipped"
    assert result.shared[0].opposing_results
    x, y = tmp_path / "a.ci", tmp_path / "b.ci"
    x.write_bytes(left)
    y.write_bytes(right)
    args = ["handoff", "baseline", "changed", "--storage-dir", str(tmp_path),
            "--compare-checks", "baseline", "AC-01", "changed", "AC-02"]
    assert main([*args, "--test-links", str(x), str(y)]) == 0
    raw = capsys.readouterr().out
    assert raw == result.export()
    assert LinkComparison.model_validate_json(raw).export() == raw
    assert all(text not in raw.lower() for text in ("private", "invoice", "https:", "mixed"))
    assert before == {p: p.read_bytes() for p in tmp_path.glob("*.json")}


def test_reused_criterion_key_does_not_select_the_original_wording(tmp_path):
    a, b, left, right = rewritten_pair(JsonReviewStore(tmp_path))
    result = compare_test_links(a.bundle, "AC-01", left, b.bundle, "AC-01", right)
    assert result.wording_changed
    assert result.rows[0].change == "elsewhere"
    assert result.rows[1].change == "retained"
    assert result.rows[-1].b.positions == {"AC-01": 2, "AC-02": 1}
    alternate = json.loads(right)
    alternate["runs"][0]["head_sha"] = a.review.head_sha
    stale = compare_test_links(
        a.bundle, "AC-01", left, b.bundle, "AC-01", json.dumps(alternate).encode(),
    )
    assert stale.rows[1].b.status == "stale"
    assert stale.rows[1].b.other_head == (1,)


def test_refuse_wrong_side_unknown_pair_and_stale_only_manifest(tmp_path):
    a, b, left, right = rewritten_pair(JsonReviewStore(tmp_path))
    edited = json.loads(right)
    for run in edited["runs"]:
        run["head_sha"] = a.review.head_sha
    for cid, payload in (("AC-02", left), ("AC-03", right), ("AC-02", b"private"),
                         ("AC-02", json.dumps(edited).encode())):
        with pytest.raises(ValueError) as error:
            compare_test_links(a.bundle, "AC-01", left, b.bundle, cid, payload)
        assert "private" not in str(error.value)
    with pytest.raises(ValueError):
        compare_test_links(a.bundle, "AC-01", left, a.bundle, "AC-01", left)
