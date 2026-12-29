"""An offline reviewer can keep only unchanged work after recording a decision."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import export_session, review_session
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.verification.test_session import filled_sheet


def observations():
    state, _, _, _, current = ci_comparison_inputs()
    blank = export_session(
        state.bundle, "QA", ["AC-03", "AC-02", "AC-01"], planned_ci=(sha256(current).hexdigest(),),
    )
    data = json.loads(filled_sheet(blank))
    first, second, partial = data["checks"]
    second["observation"].update(first["observation"], result="Second result")
    partial["observation"]["scenario"] = "Keep this partial scenario"
    return state, json.dumps(data).encode(), current


def test_unfinished_export_is_private_bound_and_excludes_completed_notes(tmp_path, capsys):
    state, raw, current = observations()
    record = JsonReviewStore(tmp_path).save(state)
    before = record.read_bytes()
    sheet = tmp_path / "returned"
    sheet.write_bytes(raw)
    manifest = tmp_path / "current"
    manifest.write_bytes(current)
    args = [
        "verification-session", state.review.review_id, "--reviewer", "QA",
        "--storage-dir", str(tmp_path), "--inspect", str(sheet),
    ]
    ci = ["--manifest", str(manifest)]
    assert main(args) == 0
    assert "unfinished_sha256" not in json.loads(capsys.readouterr().out)
    assert main([*args, *ci]) == 0
    preview = capsys.readouterr().out
    assert "Keep this partial scenario" not in preview and "Second result" not in preview
    option = ["--unfinished", json.loads(preview)["unfinished_sha256"]]
    assert main([*args, *ci, *option]) == 0
    private = capsys.readouterr().out
    assert "Second result" not in private and "Observed a missing header" not in private
    check, = json.loads(private)["checks"]
    assert check == json.loads(raw)["checks"][-1]
    assert json.loads(private)["planned_ci"] == [sha256(current).hexdigest()]
    with pytest.raises(SystemExit):
        main([*args, *option])
    sheet.write_bytes(raw.replace(b"Second result", b"Revised"))
    with pytest.raises(SystemExit):
        main([*args, *ci, *option])
    assert not capsys.readouterr().out and record.read_bytes() == before


def test_remaining_export_is_opt_in_and_pinned_to_review_inputs_and_unedited_sheet(
    tmp_path, capsys,
):
    state, raw, current = observations()
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-03", reviewer="QA", decision=HumanDecision.ACCEPTED,
        comment="Separate reviewer explanation",
    ))
    record = JsonReviewStore(tmp_path).save(state)
    before = record.read_bytes()
    sheet = tmp_path / "observations"
    sheet.write_bytes(raw)
    manifest = tmp_path / "current"
    manifest.write_bytes(current)
    args = [
        "verification-session", state.review.review_id, "--reviewer", "QA",
        "--storage-dir", str(tmp_path), "--inspect", str(sheet),
    ]
    files = ["--manifest", str(manifest)]
    assert main([*args, *files]) == 0
    output = capsys.readouterr().out
    assert "Second result" not in output and "partial scenario" not in output
    pin = json.loads(output)["remaining_sha256"]
    option = ["--remaining", pin]
    assert main([*args, *files, *option]) == 0
    subset = capsys.readouterr().out
    assert json.loads(subset)["checks"] == json.loads(raw)["checks"][1:]
    assert "Observed a missing header" not in subset and "Separate reviewer" not in subset
    review = review_session(
        state.bundle, "QA", subset.encode(), supplied_ci=(sha256(current).hexdigest(),),
    )
    assert [c.status for c in review.checks] == ["Inspect observation", "Incomplete"]
    with pytest.raises(SystemExit):
        main([*args, *option])
    assert not capsys.readouterr().out
    sheet.write_bytes(raw.replace(b"Second result", b"Edited result"))
    with pytest.raises(SystemExit):
        main([*args, *files, *option])
    assert not capsys.readouterr().out
    assert record.read_bytes() == before
