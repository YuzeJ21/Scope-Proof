"""Join disjoint work only after checking every private input against a saved review."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.handoff_returns import reconcile_returns
from scopeproof_core.verification.session import export_session, read_sheet
from tests.verification.test_handoff_returns import returned_reviews
from tests.verification.test_session import filled_sheet


def separate_returns():
    (state, a), _ = returned_reviews()
    b = filled_sheet(export_session(state.bundle, "Fixture QA", ["AC-02"]))
    return state, a, b.replace(b"Observed a missing header", b"Private second")


def test_cli_combines_only_after_a_private_review_bound_preview(tmp_path, capsys):
    state, first, second = separate_returns()
    saved = JsonReviewStore(tmp_path).save(state)
    original = saved.read_bytes()
    a, b = tmp_path / "first", tmp_path / "second"
    a.write_bytes(first)
    b.write_bytes(second)
    args = [
        "handoff", state.review.review_id, "--storage-dir", str(tmp_path),
        "--reviewer", "Fixture QA", "--return-sheet", str(a), "--return-sheet", str(b),
    ]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert "Private" not in raw and "local-run" not in raw
    row, = json.loads(raw)["reviews"]
    assert row["check_files"] == [1, 1, 2]
    assert [c["criterion_id"] for c in row["checks"]] == ["AC-03", "AC-01", "AC-02"]
    combine = [*args, "--combine-returns", row["combine_sha256"]]
    assert main(combine) == 0
    restored = read_sheet(capsys.readouterr().out.encode())
    assert restored.checks == (*read_sheet(first).checks, *read_sheet(second).checks)
    b.write_bytes(second.replace(b"Private second", b"Private revised"))
    with pytest.raises(SystemExit):
        main(combine)
    assert not capsys.readouterr().out and saved.read_bytes() == original


def test_combination_requires_every_planned_input_and_retains_observations():
    from hashlib import sha256

    from tests.ci_comparison_fixture import ci_comparison_inputs

    state, _, _, previous, current = ci_comparison_inputs()
    sources = {state.review.review_id: state}
    planned = tuple(sha256(data).hexdigest() for data in (previous, current))
    files = [
        filled_sheet(export_session(state.bundle, "QA", [cid], planned_ci=planned))
        for cid in ("AC-01", "AC-03")
    ]
    missing, = reconcile_returns(sources, "QA", files, manifests=[previous]).reviews
    assert not missing.combine_sha256
    assert all(check.status == "Restore CI inputs" for check in missing.checks)
    with pytest.raises(ValueError):
        missing.export_combined("")
    row, = reconcile_returns(sources, "QA", files, manifests=[current, previous]).reviews
    restored = read_sheet(row.export_combined(row.combine_sha256).encode())
    assert restored.planned_ci == planned
    assert all(c.observation.result == "Observed a missing header" for c in restored.checks)


def test_no_collisions_or_blending_across_people_inputs_or_revisions():
    state, a, b = separate_returns()
    sources = {state.review.review_id: state}
    altered = json.loads(b)
    altered["context"]["revision"] += 1
    for bad in (
        a, json.dumps(altered).encode(),
        export_session(state.bundle, "Other", ["AC-02"]).encode(),
        export_session(state.bundle, "Fixture QA", ["AC-02"], planned_ci=("b" * 64,)).encode(),
    ):
        with pytest.raises(ValueError):
            reconcile_returns(sources, "Fixture QA", [a, bad])
    changed = json.loads(b)
    changed["checks"][0]["question"] += " Or approve?"
    with pytest.raises(ValueError):
        reconcile_returns(sources, "Fixture QA", [a, json.dumps(changed).encode()])
