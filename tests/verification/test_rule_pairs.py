"""Ground optional comparisons in the two confirmed texts without assigning lineage."""

import json

import pytest

from scopeproof_core.cli import main
from tests.verification.test_session_replan import scenario_build


def paired_rules(store):
    left = scenario_build("a" * 40)
    right = scenario_build("b" * 40, "Only managers may export. Export at most 20 rows.")
    for name, state in (("earlier-record", left), ("later-record", right)):
        state.review.review_id = state.bundle.review.review_id = name
        store.save(state)
    ids = [s.review.review_id for s in (left, right)]
    return ids, ["handoff", *ids, "--storage-dir", str(store.directory),
                 "--compare-checks", ids[0], "AC-01", ids[1], "AC-02"]


def test_plan_one_compared_rule_and_check_its_return(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.sheet_pack import compare_sheet_plan, restore_sheet_plan
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive, returned_files
    from tests.verification.test_session import filled_sheet

    store = JsonReviewStore(tmp_path)
    ids, args = paired_rules(store)
    sources = {key: store.load(key) for key in ids}
    args += ["--reviewer", "Private QA", "--rule-pair", "1", "2", "--plan-side", "other"]
    assert main(args) == 0
    receipt = capsys.readouterr().out
    assert "Private QA" not in receipt and "Export" not in receipt
    preview = json.loads(receipt)
    assert preview["sheets"][0]["criteria"] == ["AC-02"]
    file = tmp_path / "one.zip"
    write = ["--sheet-zip", preview["preview_sha256"], "--output", str(file)]
    for change in (["--plan-side", "anchor"], ["--rule-pair", "2", "2"],
                   ["--reviewer", "Someone else"], ["--rule-pair", "1", "9"]):
        with pytest.raises(SystemExit):
            main([*args, *change, *write])
        assert not file.exists()
    assert main([*args, *write]) == 0
    sheet, = WorksheetArchive.read(file.read_bytes(), issued_only=True).sheets
    raw = sheet.export().encode()
    assert b"Count 21" in raw and b"Count 11" not in raw and b"Never resend" not in raw
    data = json.loads(raw)
    assert data["context"]["head_sha"] == "b" * 40
    check, = data["checks"]
    assert not any(check["observation"].values())
    assert {s["sentence"] for s in check["scenarios"]} == {2}
    returned = WorksheetArchive(sheets=(read_sheet(filled_sheet(raw)),)).return_zip()
    comparison = compare_sheet_plan(
        sources, "Private QA", receipt.encode(), returned_files([returned]),
    )
    row, = comparison.checks
    assert (row.review_id, row.status) == (ids[1], "Inspect observation")
    preview["rule"]["side"] = "anchor"
    with pytest.raises(ValueError):
        restore_sheet_plan(sources, "Private QA", json.dumps(preview).encode())
    assert all(store.load(k) == s for k, s in sources.items())


def test_discover_changed_rules_beyond_a_reused_id_with_optional_local_pointers(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    ids, compare = paired_rules(JsonReviewStore(tmp_path))
    before = {p: p.read_bytes() for p in tmp_path.glob("*.json")}
    args = [*compare[:-5], "--trace", ids[0], "AC-01", "--find-rules", ids[1]]
    assert main(args) == 0
    manual = capsys.readouterr().out
    assert "AC-01 · sentence 1" in manual and "AC-02 · sentence 2" in manual
    assert "Export at most 20 rows." in manual and "Count 21" not in manual
    assert main([*args, "--rule-request", "--reviewer", "Private reviewer"]) == 0
    request = capsys.readouterr().out
    data = json.loads(request.splitlines()[-1])
    assert set(data) == {"context", "anchor", "requirements"}
    assert data["requirements"][1][0] == "Only managers may export."
    assert all(name not in request for name in (*ids, "Private reviewer", "AC-01", "a" * 40))
    reply = tmp_path / "reply.txt"
    choice = {"anchor": 3, "requirement": 2, "other": 1}
    use = [*args, "--reviewer", "Private reviewer", "--rule-reply", str(reply)]
    for invalid in ([choice, choice], [dict(choice, other=3)], [dict(choice, requirement=True)],
                    [dict(choice, decision="accepted")]):
        reply.write_text(json.dumps({"context": data["context"], "matches": invalid}))
        with pytest.raises(SystemExit):
            main(use)
        assert not capsys.readouterr().out
    reply.write_text(json.dumps({"context": data["context"], "matches": [choice]}))
    assert main(use) == 0
    results = capsys.readouterr().out
    assert "Local suggestion" in results and "AC-02 · sentence 1" in results
    assert "Export only if approved." in results and "Only managers may export." in results
    for invalid in ([*use, "--reviewer", "Other QA"], [*args, "--find-rules", ids[0]],
                    [*use, "--trace", ids[0], "AC-02"]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    assert all(p.read_bytes() == raw for p, raw in before.items())


def test_compare_distant_limits_in_two_explicit_rules(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    ids, args = paired_rules(JsonReviewStore(tmp_path))
    originals = {p: p.read_bytes() for p in tmp_path.glob("*.json")}
    assert main([*args, "--rule-pair", "1", "2"]) == 0
    manual = capsys.readouterr().out
    assert all(label in manual for label in (
        "Export at most 10 rows.", "Export at most 20 rows.", "Count 9", "Count 21",
    ))
    assert "Only managers" not in manual and "Never resend" not in manual
    assert main([*args, "--reviewer", "Private name", "--rule-request"]) == 0
    prompt = capsys.readouterr().out
    data = json.loads(prompt.splitlines()[-1])
    assert set(data) == {"context", "anchor", "other"}
    assert not any(value in prompt for value in (*ids, "Private name", "AC-01", "EV-one",
                                                  "src/export", "a" * 40))
    assert data["other"][1] == "Export at most 20 rows."
    suggestion = {"anchor": 1, "other": 2}
    reply = tmp_path / "local.txt"
    use = [*args, "--reviewer", "Private name", "--rule-reply", str(reply)]
    for invalid in (
        [suggestion, suggestion], [{"anchor": True, "other": 2}],
        [{"anchor": 1, "other": 3}], [dict(suggestion, decision="ready")],
    ):
        reply.write_text(json.dumps({"context": data["context"], "pairs": invalid}))
        with pytest.raises(SystemExit):
            main(use)
        assert not capsys.readouterr().out
    reply.write_text(json.dumps({"context": data["context"], "pairs": [suggestion]}))
    assert main(use) == 0
    preview = capsys.readouterr().out
    assert "1 · Export at most 10 rows." in preview and "2 · Export at most 20 rows." in preview
    assert "Count 21" not in preview
    for bad in ([*use, "--reviewer", "Another"], [*args, "--rule-pair", "1", "9"],
                [*args, "--rule-request"], [*args[:-1], "AC-01", *use[len(args):]]):
        with pytest.raises(SystemExit):
            main(bad)
    assert all(p.read_bytes() == raw for p, raw in originals.items())
