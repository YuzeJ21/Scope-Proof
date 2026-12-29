"""A reviewer can see what differs and repeat the check without picking a result."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import export_session, read_sheet
from tests.verification.test_combined_returns import separate_returns


def overlapping():
    state, first, _ = separate_returns()
    second = first.replace(b"Private first", b"Different observation")
    second = second.replace(b"One sample only", b"Second limitation")
    data = json.loads(second)
    data["checks"].pop()
    return state, first, json.dumps(data).encode()


def test_cli_comparison_is_redacted_and_only_repeats_a_current_overlapping_check(tmp_path, capsys):
    state, first, second = overlapping()
    store = JsonReviewStore(tmp_path)
    saved = store.save(state)
    before = saved.read_bytes()
    a, b = tmp_path / "first", tmp_path / "second"
    a.write_bytes(first)
    b.write_bytes(second)
    args = [
        "handoff", state.review.review_id, "--storage-dir", str(tmp_path),
        "--reviewer", "Fixture QA", "--return-sheet", str(a), "--return-sheet", str(b),
        "--compare-returns",
    ]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert not any(value in raw for value in (
        "Different observation", "Private first", "local-run-15", "Fixture QA", "Second limitation",
    ))
    preview = json.loads(raw)
    row, = preview["overlaps"]
    assert row["criterion_id"] == "AC-03" and row["files"] == [1, 2]
    assert row["differing_fields"] == ["result", "limitations"]
    repeat = [*args, "--overlap-sha256", preview["preview_sha256"], "--repeat-overlap"]
    with pytest.raises(SystemExit):
        main([*repeat, "AC-01"])
    assert main([*repeat, "AC-03"]) == 0
    raw = capsys.readouterr().out.encode()
    plain = export_session(state.bundle, "Fixture QA", ["AC-03"])
    assert read_sheet(raw) == read_sheet(plain.encode())
    b.write_bytes(second.replace(b"Different observation", b"Edited"))
    with pytest.raises(SystemExit):
        main([*repeat, "AC-03"])
    assert not capsys.readouterr().out and saved.read_bytes() == before


def test_repeat_requires_matching_original_ci_and_preserves_the_plan():
    from hashlib import sha256

    from scopeproof_core.verification.handoff_returns import compare_returns
    from tests.ci_comparison_fixture import ci_comparison_inputs
    from tests.verification.test_session import filled_sheet

    state, _, _, previous, current = ci_comparison_inputs()
    digests = tuple(sha256(data).hexdigest() for data in (previous, current))
    blank = export_session(state.bundle, "QA", ["AC-03"], planned_ci=digests)
    raw = filled_sheet(blank)
    inputs = (raw, raw.replace(b"missing header", b"second observation"))
    with pytest.raises(ValueError):
        compare_returns(state, "QA", inputs, manifests=(previous,))
    checked = compare_returns(state, "QA", inputs, manifests=(current, previous))
    assert checked.repeat("AC-03", checked.preview_sha256) == blank


def test_overlapping_sheets_do_not_compare_changed_context_or_plans():
    from scopeproof_core.verification.handoff_returns import compare_returns

    state, first, second = overlapping()
    stale = json.loads(second)
    stale["context"]["revision"] += 1
    for bad in (
        json.dumps(stale).encode(), second.replace(b'"question": "', b'"question": "changed '),
        export_session(state.bundle, "Other", ["AC-03"]).encode(),
        export_session(state.bundle, "Fixture QA", ["AC-02"]).encode(),
        export_session(state.bundle, "Fixture QA", ["AC-03"], planned_ci=("a" * 64,)).encode(),
    ):
        with pytest.raises(ValueError):
            compare_returns(state, "Fixture QA", (first, bad))
