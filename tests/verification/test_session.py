"""A local run sheet can travel without carrying any authority to decide."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.ci_comparison_fixture import ci_comparison_inputs


def filled_sheet(sheet):
    data = json.loads(sheet)
    data["checks"][0]["observation"].update(
        artifact_reference="local-run-15", environment="Constructed test environment",
        scenario="Inspect a synthetic export", result="Observed a missing header",
        limitations="One sample only",
    )
    return json.dumps(data).encode()


def test_cli_reconciles_independent_rows_after_one_decision(tmp_path, capsys):
    state = ci_comparison_inputs()[0]
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    args = [
        "verification-session", state.review.review_id, "--reviewer", "Fixture reviewer",
        "--storage-dir", str(tmp_path),
    ]
    assert main([*args, "--criterion", "AC-01", "--criterion", "AC-03"]) == 0
    raw = capsys.readouterr().out
    assert "Fixture reviewer" not in raw and "runtime_evidence" not in raw
    first, second = json.loads(raw)["checks"]
    assert first["requirement"] == state.bundle.criteria[0].text
    assert first["question"] and not any(first["observation"].values())
    assert second["criterion_id"] == "AC-03"
    sheet = tmp_path / "sheet.txt"
    sheet.write_bytes(filled_sheet(raw))
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-03", decision=HumanDecision.ACCEPTED, comment="Separate assessment",
    ))
    store.save(state)
    original = path.read_bytes()
    assert main([*args, "--inspect", str(sheet)]) == 0
    summary = capsys.readouterr().out
    assert "Observed a missing header" not in summary and "local-run-15" not in summary
    assert [row["status"] for row in json.loads(summary)["checks"]] == [
        "Inspect observation", "No longer open",
    ]
    assert path.read_bytes() == original


def test_mismatched_identity_and_ambiguous_or_oversized_inputs_cannot_stage_checks():
    from scopeproof_core.verification.session import (
        MAX_SESSION_BYTES,
        export_session,
        review_session,
    )

    bundle = ci_comparison_inputs()[0].bundle
    raw = export_session(bundle, "QA", ["AC-01", "AC-02"])
    payload = filled_sheet(raw)
    with pytest.raises(ValueError):
        review_session(bundle, "another reviewer", payload)
    for key, value in (("head_sha", "1" * 40), ("revision", 500), ("review_id", "another")):
        data = json.loads(payload)
        data["context"][key] = value
        with pytest.raises(ValueError):
            review_session(bundle, "QA", json.dumps(data).encode())
    copy = json.loads(payload)
    copy["checks"].append(copy["checks"][0])
    for invalid in (
        b" " * (MAX_SESSION_BYTES + 1),
        payload.replace(b'"result":', b'"result":"private", "result":'),
        payload.replace(b'"result":', b'"decision":"accepted", "result":'),
        json.dumps(copy).encode(),
    ):
        with pytest.raises(ValueError) as caught:
            review_session(bundle, "QA", invalid)
        assert "private" not in str(caught.value)
    for ids in ([], ["AC-01", "AC-01"], ["AC-99"]):
        with pytest.raises(ValueError):
            export_session(bundle, "QA", ids)


def test_sheet_is_reconciled_per_requirement_and_edited_prompts_are_never_used():
    from scopeproof_core.verification.session import export_session, review_session

    state = ci_comparison_inputs()[0]
    data = json.loads(export_session(state.bundle, "QA", ["AC-01", "AC-02", "AC-03"]))
    data["checks"][0]["question"] = "Substitute a different check"
    data["checks"][1]["observation"]["scenario"] = "Draft"
    reviewed = review_session(state.bundle, "QA", filled_sheet(json.dumps(data))).checks
    assert [item.status for item in reviewed] == ["Context changed", "Incomplete", "Open"]
    assert all(item.draft is None for item in reviewed)
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.CHANGE_REQUIRED, comment="Revisit export",
    ))
    reviewed = review_session(state.bundle, "QA", json.dumps(data).encode()).checks
    assert reviewed[1].status == "Context changed" and reviewed[2].status == "Open"


def test_session_links_only_the_original_ci_to_a_rerun(tmp_path, capsys):
    from hashlib import sha256

    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.ci_comparison_fixture import revised_job_inputs

    state, previous, current = revised_job_inputs("failed", "passed")
    record = JsonReviewStore(tmp_path).save(state)
    before = record.read_bytes()
    args = [
        "verification-session", state.review.review_id, "--reviewer", "QA",
        "--storage-dir", str(tmp_path),
    ]
    first, second = tmp_path / "first.ci", tmp_path / "second.ci"
    first.write_bytes(previous)
    second.write_bytes(current)
    assert main([*args, "--criterion", "AC-03", "--manifest", str(first)]) == 0
    raw = capsys.readouterr().out
    assert json.loads(raw)["planned_ci"] == [sha256(previous).hexdigest()]
    assert "csv_header" not in raw and "https://" not in raw
    sheet = tmp_path / "session.txt"
    sheet.write_bytes(filled_sheet(raw))
    inspect = [*args, "--inspect", str(sheet)]
    for extra in ([], ["--manifest", str(second)]):
        assert main([*inspect, *extra]) == 0
        summary = json.loads(capsys.readouterr().out)
        assert summary["ci_alignment"] == "Restore the original CI inputs"
        assert summary["checks"][0]["status"] == "Restore CI inputs"
    matched = [*inspect, "--manifest", str(second), "--previous-manifest", str(first)]
    assert main(matched) == 0
    output = capsys.readouterr().out
    summary = json.loads(output)
    assert summary["ci_alignment"] == "Planned input matches the previous report"
    row, = summary["checks"]
    assert row["status"] == "Inspect observation"
    assert "Failed → Current input · Passed" in row["ci_recheck"]
    assert "Report rows" in row["ci_recheck"] and "conflict" in row["ci_recheck"].lower()
    assert all(s not in output for s in ("csv_header", "Observed a missing header", "https://"))
    comparison = tmp_path / "comparison.txt"
    pair = compare_ci_status(state.bundle, previous, current)
    comparison.write_text(export_ci_continuation(pair))
    assert main([*inspect, "--saved-comparison", str(comparison)]) == 0
    assert capsys.readouterr().out == output
    assert record.read_bytes() == before


def test_ordered_comparison_cannot_be_replaced_reversed_or_removed_from_the_sheet():
    from scopeproof_core.verification.session import export_session, review_session

    bundle = ci_comparison_inputs()[0].bundle
    pair = ("1" * 64, "2" * 64)
    raw = export_session(bundle, "QA", ["AC-01"], planned_ci=pair)
    full = filled_sheet(raw)
    match, = review_session(bundle, "QA", full, supplied_ci=pair).checks
    assert match.draft and match.status == "Inspect observation"
    for supplied in (pair[::-1], pair[1:], (pair[1], "3" * 64), ()):
        check, = review_session(bundle, "QA", full, supplied_ci=supplied).checks
        assert not check.draft and check.status == "Restore CI inputs"
    edited = json.loads(full)
    del edited["planned_ci"]
    check, = review_session(bundle, "QA", json.dumps(edited).encode()).checks
    assert not check.draft and check.status == "Context changed"
