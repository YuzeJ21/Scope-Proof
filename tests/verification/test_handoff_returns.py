"""Two PRs can use the same criterion identifiers and return files with the same name."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import export_session
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.saved_comparison_fixture import saved_requirements_states
from tests.verification.test_session import filled_sheet


def returned_reviews():
    first = ci_comparison_inputs()[0]
    other = saved_requirements_states()[0]
    one = filled_sheet(export_session(first.bundle, "Fixture QA", ["AC-03", "AC-01"]))
    two = filled_sheet(export_session(other.bundle, "Fixture QA", ["AC-01"]))
    return (
        (first, one.replace(b"Observed a missing header", b"Private first")),
        (other, two.replace(b"Observed a missing header", b"Private other")),
    )


def test_shared_artifact_references_exclude_stale_work_and_private_text():
    from scopeproof_core.verification.handoff_returns import reconcile_returns

    (first, one), (second, two) = returned_reviews()
    sources = {s.review.review_id: s for s in (first, second)}
    two = two.replace(b"local-run-15", b" local-run-15 ")
    summary = reconcile_returns(sources, "Fixture QA", [two, one])
    group, = summary.shared_references
    assert [(p.file_number, p.criterion_id) for p in group.checks] == [(1, "AC-01"), (2, "AC-03")]
    assert group.different_builds and group.different_results
    assert all(t not in summary.model_dump_json() for t in (
        "local-run-15", "Private first", "Private other", "Fixture QA",
    ))
    assert not reconcile_returns(sources, "Other", [two, one]).shared_references
    stale = json.loads(two)
    stale["checks"][0]["requirement"] += " Edited"
    for payload in (json.dumps(stale).encode(), two.replace(b"local-run-15", b"local-run-16"),
                    two.replace(b"local-run-15", b"LOCAL-RUN-15")):
        assert not reconcile_returns(sources, "Fixture QA", [payload, one]).shared_references


def test_handoff_reconciles_by_selected_record_and_never_exports_observations(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    (first, one), (other, two) = returned_reviews()
    paths = [store.save(s) for s in (first, other)]
    before = [p.read_bytes() for p in paths]
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(one)
    b.write_bytes(two)
    args = [
        "handoff", first.review.review_id, other.review.review_id,
        "--storage-dir", str(store.directory), "--reviewer", "Fixture QA",
    ]

    def inspect(*files):
        assert main([*args, *(arg for f in files for arg in ("--return-sheet", str(f)))]) == 0
        raw = capsys.readouterr().out
        for word in ("Private", "Fixture QA", "local-run-15", "requirement", "scenario"):
            assert word not in raw
        return json.loads(raw)["reviews"]

    first_row, second_row = inspect(b, a)
    assert first_row["review_id"] == first.review.review_id and first_row["file_number"] == 2
    assert second_row["review_id"] == other.review.review_id and second_row["file_number"] == 1
    assert [row["status"] for row in first_row["checks"]] == ["Inspect observation", "Open"]
    assert inspect(b)[0]["status"] == "No return"
    stale = json.loads(two)
    stale["context"]["revision"] += 1
    b.write_text(json.dumps(stale))
    current, stale_row = inspect(a, b)
    assert current == {**first_row, "file_number": 1}
    assert stale_row["status"] == "Review changed" and not stale_row["checks"]
    with pytest.raises(SystemExit):
        main([*args, "--return-sheet", str(a), "--return-sheet", str(a)])
    assert not capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([args[0], *args[2:], "--return-sheet", str(a)])
    assert not capsys.readouterr().out
    assert [p.read_bytes() for p in paths] == before


def test_batch_keeps_ci_recovery_and_does_not_match_other_reviewers():
    from scopeproof_core.verification.handoff_returns import reconcile_returns

    (first, _), (other, two) = returned_reviews()
    one = filled_sheet(export_session(
        first.bundle, "Fixture QA", ["AC-03"], planned_ci=("1" * 64,),
    ))
    sources = {s.review.review_id: s for s in (first, other)}
    rows = reconcile_returns(sources, "Fixture QA", [one, two]).reviews
    assert rows[0].checks[0].status == "Restore CI inputs"
    assert rows[1].checks[0].status == "Inspect observation"
    wrong = reconcile_returns(sources, "Other", [one, two])
    assert all(r.status == "Reviewer differs" and not r.checks for r in wrong.reviews)
    with pytest.raises(ValueError):
        reconcile_returns(sources, "Fixture QA", [one, b"{" + two])
