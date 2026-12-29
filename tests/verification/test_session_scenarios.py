"""Explicit, source-bound case choices remain instructions from planning to return."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import new_review_state
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import read_sheet, review_session
from tests.verification.test_plan import _fixture
from tests.verification.test_session import filled_sheet

RULES = "Export at most 10 rows. Never resend. Export only if approved."


def scenario_state():
    return new_review_state(_fixture(text=RULES))


def case_sheet():
    from scopeproof_core.verification.check_ideas import scenario_guides
    from scopeproof_core.verification.session import export_session

    state = scenario_state()
    sheet = read_sheet(export_session(
        state.bundle, "Local reviewer", ["AC-01"], guides={"AC-01": scenario_guides(RULES)[:2]},
    ).encode())
    return state, sheet


def test_case_notes_keep_actuals_and_omissions_separate_with_no_schema_change():
    from scopeproof_core.verification.session import CaseNote

    state, original = case_sheet()
    starting = original.export()
    skipped = original.with_case_note(0, CaseNote(guide=2, case=1, not_run="No second account"))
    draft = skipped.checks[0].observation
    assert draft.limitations == "Not run · Sentence 2 · Prohibition · Case 1 — No second account"
    assert not draft.scenario and not draft.result and len(draft.missing()) == 4
    observed = skipped.with_case_note(0, CaseNote(
        guide=1, case=2, setup="Exactly ten rows", result="The file contained only nine rows",
    ))
    draft = observed.checks[0].observation
    assert draft.result == "Sentence 1 · Boundary · Case 2 — The file contained only nine rows"
    assert draft.scenario == "Sentence 1 · Boundary · Case 2 — Exactly ten rows"
    assert draft.missing() == ("artifact_reference", "environment")
    assert original.schema_version == observed.schema_version
    assert original.checks[0].plan_sha256 == observed.checks[0].plan_sha256
    assert original.export() == starting
    assert review_session(
        state.bundle, "Local reviewer", observed.export().encode(),
    ).checks[0].status == "Incomplete"
    for unsafe in (
        {"setup": "only an input"}, {"result": "only a claim"}, {"not_run": " "},
        {"setup": "a", "result": "b", "not_run": "c"},
        {"setup": "a", "result": "x" * 4096}, {"setup": "a", "result": "x\ny"},
    ):
        with pytest.raises(ValueError):
            observed.with_case_note(0, CaseNote(guide=1, case=1, **unsafe))
    for guide, case in ((1, 99), (3, 1), (0, 1)):
        with pytest.raises(ValueError):
            observed.with_case_note(0, CaseNote(guide=guide, case=case, not_run="No control"))


def test_select_several_grounded_scenarios_preserving_original_versions(tmp_path, capsys):
    state = scenario_state()
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    args = ["verification-session", state.review.review_id, "--storage-dir", str(tmp_path),
            "--criterion", "AC-01", "--reviewer"]
    assert main([*args, "Fixture reviewer"]) == 0
    plain = json.loads(capsys.readouterr().out)
    assert plain["schema_version"].endswith("-v1") and "scenarios" not in plain["checks"][0]
    assert main([*args, "Fixture reviewer", "--preview-scenarios"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert [item["guide"]["focus"] for item in preview["options"]] == [
        "boundary", "prohibition", "condition",
    ]
    select = ["--scenario", "AC-01.1", "--scenario", "AC-01.2",
              "--scenarios-sha256", preview["preview_sha256"]]
    with pytest.raises(SystemExit):
        main([*args, "Different", *select])
    with pytest.raises(SystemExit):
        main([*args, "Fixture reviewer", *select, "--scenario", "AC-01.1"])
    with pytest.raises(SystemExit):
        main([*args, "Fixture reviewer", *select, "--scenario", "AC-02.1"])
    assert main([*args, "Fixture reviewer", *select]) == 0
    raw = capsys.readouterr().out
    guided = json.loads(raw)
    check, = guided["checks"]
    assert guided["schema_version"].endswith("-v2")
    assert "PRIVATE_TEST_CONTENT" not in raw and "Fixture reviewer" not in raw
    assert check["question"] == plain["checks"][0]["question"]
    assert check["plan_sha256"] != plain["checks"][0]["plan_sha256"]
    assert not any(check["observation"].values())
    first, second = check["scenarios"]
    assert "Count 9" in first["cases"][0] and "Count 11" in first["cases"][-1]
    assert second["quote"] == "Never resend."
    assert "inconclusive" in str(second["setup"])
    payload = filled_sheet(raw)
    returned = review_session(state.bundle, "Fixture reviewer", payload)
    assert returned.checks[0].status == "Inspect observation"
    assert "Count 11" in returned.checks[0].additional_question
    assert "Observed a missing header" not in returned.model_dump_json()
    for tampered in (
        raw.replace("Never resend.", "Always resend.", 1),
        raw.replace("Count 11", "Count 12"),
        raw.replace("-v2", "-v1"),
    ):
        with pytest.raises(ValueError):
            read_sheet(tampered.encode())
    check["scenarios"].pop()
    changed = review_session(state.bundle, "Fixture reviewer", json.dumps(guided).encode())
    assert changed.checks[0].status == "Context changed"
    assert not changed.checks[0].additional_question
    assert path.read_bytes() == before


def test_case_note_review_tracks_label_gaps_without_approving_observations(tmp_path, capsys):
    from scopeproof_core.verification.session import CaseNote

    state, original = case_sheet()
    note = CaseNote(guide=1, case=2, setup="private setup", result="private observation")
    skipped = CaseNote(guide=2, case=1, not_run="private reason")
    entered = original.with_case_note(0, note).with_case_note(0, skipped)
    draft = entered.checks[0].observation
    filled = entered.with_observation(0, draft.model_copy(update={
        "artifact_reference": "private record", "environment": "private setup",
    }))
    assert not filled.checks[0].observation.missing()
    source = JsonReviewStore(tmp_path / "reviews").save(state)
    before = source.read_bytes()
    payload = tmp_path / "returned.json"
    payload.write_text(filled.export())
    args = ["verification-session", state.review.review_id, "--reviewer", "Local reviewer",
            "--storage-dir", str(source.parent), "--inspect", str(payload)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert "private" not in raw
    check, = json.loads(raw)["checks"]
    assert check["status"] == "Inspect observation"
    labels = {(c["guide"], c["case"]): c["status"] for c in check["case_notes"]}
    assert labels[1, 1] == "No label" and labels[1, 2] == "Action and result labels"
    assert labels[1, 3] == "No label" and labels[2, 1] == "Not run label"
    assert source.read_bytes() == before
    assert main(["handoff", state.review.review_id, "--reviewer", "Local reviewer",
                 "--storage-dir", str(source.parent), "--return-sheet", str(payload)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["reviews"][0]["checks"][0]["case_notes"] == check["case_notes"]

    repeated = entered.with_case_note(0, note)
    assert repeated.checks[0].case_notes()[1].status == "Repeated or mixed labels"
    mixed = entered.with_case_note(0, CaseNote(guide=1, case=2, not_run="private"))
    assert mixed.checks[0].case_notes()[1].status == "Repeated or mixed labels"
    edited = entered.with_observation(0, draft.model_copy(update={"result": "general result"}))
    assert edited.checks[0].case_notes()[1].status == "Partial labels"
    assert "case_notes" not in filled.export()
    changed = json.loads(filled.export())
    changed["checks"][0]["plan_sha256"] = "0" * 64
    row, = review_session(
        state.bundle, "Local reviewer", json.dumps(changed).encode(),
    ).checks
    assert row.status == "Context changed" and not row.case_notes
