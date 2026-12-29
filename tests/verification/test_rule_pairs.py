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


def rule_reports():
    from tests.importers.test_ci_artifact import archive

    cases = (
        b'<testsuite name="managers_export">'
        b'<testcase name="test_other[managers_export]"/>'
        b'<testcase name="testManagersExport" assertions="0"/>'
        b'<testcase name="test_supervisor_download"><skipped/></testcase>'
        b'<testcase name="test_other" classname="managers_export"/>'
        b'</testsuite>'
    )
    return archive(
        ("private.json", b"{}"), ("private.xml", cases), ("copy.xml", cases),
        ("private-rerun.xml", cases.replace(b' assertions="0"/>', b'><failure/></testcase>')),
    )


def test_selected_rule_finds_unmapped_cases_and_keeps_worksheet_independent(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore
    from scopeproof_core.verification.sheet_pack import restore_sheet_plan

    store = JsonReviewStore(tmp_path / "records")
    ids, compare = paired_rules(store)
    states = {key: store.load(key) for key in ids}
    plan = [*compare, "--reviewer", "Private QA", "--rule-pair", "1", "1", "--plan-side", "other"]
    file = tmp_path / "reports.zip"
    file.write_bytes(rule_reports())
    args = [*plan, "--candidate-zip", str(file)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(x not in raw for x in (
        "Private QA", "managers", "Managers", "supervisor", ".xml", "private", "Export",
    ))
    found = json.loads(raw)
    a, b, c = found["matches"]
    assert found["unreadable_members"] == [1]
    assert a["member"] == 2 and b["same_bytes_as"] == 2 and c["member"] == 4
    assert a["positions"] == b["positions"] == c["positions"] == [2]
    assert a["zero_assertions"] == [2] and c["failures"] == [2]
    assert a["opposing"] == c["opposing"] == [2]
    assert main([*args, "--name-request"]) == 0
    prompt = capsys.readouterr().out
    selected = json.loads(prompt.splitlines()[-1])
    quote = "Only managers may export."
    assert selected["requirement"] == quote and set(selected) == {"requirement", "context"}
    assert not any(s in prompt for s in ("Private", "private", "rows", "testManagers", *ids))
    reply = tmp_path / "reply.txt"
    proposed = {"context": selected["context"], "names": [
        {"quote": quote, "term": "supervisor_download"},
    ]}
    reply.write_text(json.dumps(proposed))
    use = [*args, "--name-reply", str(reply)]
    assert main(use) == 0
    assisted = capsys.readouterr().out
    assert "supervisor" not in assisted and "managers" not in assisted
    assert json.loads(assisted)["matches"][0]["skipped"] == [3]
    assert main([*args, "--term", "supervisor_download"]) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == json.loads(assisted)["matches"]
    assert main(plan) == 0
    receipt = capsys.readouterr().out
    assert json.loads(receipt)["preview_sha256"] == found["plan_sha256"]
    sheet = restore_sheet_plan(states, "Private QA", receipt.encode()).sheets[0].sheet
    item, = json.loads(sheet.export())["checks"]
    assert item["criterion_id"] == "AC-02" and not item.get("scenarios")
    assert not any(item["observation"].values())
    assert "testManagers" not in sheet.export() and "supervisor" not in sheet.export()
    for change in (["--rule-pair", "2", "1"], ["--reviewer", "Other"], ["--plan-side", "anchor"],
                   ["--sheet-zip", found["plan_sha256"], "--output", str(tmp_path / "bad.zip")]):
        with pytest.raises(SystemExit):
            main([*use, *change])
        assert not capsys.readouterr().out and not (tmp_path / "bad.zip").exists()
    proposed["names"][0]["quote"] = "Export at most 20 rows."
    reply.write_text(json.dumps(proposed))
    with pytest.raises(SystemExit):
        main(use)
    proposed["names"][0]["quote"] = quote
    reply.write_text(json.dumps(proposed))
    file.write_bytes(file.read_bytes() + b"\n")
    with pytest.raises(SystemExit):
        main(use)
    assert all(store.load(k) == s for k, s in states.items())


def title_builds(store):
    requirement = "Only managers may export."
    states = [
        scenario_build("a" * 40, first=requirement + " Save a receipt."),
        scenario_build("b" * 40, second=requirement),
    ]
    for key, pr, state in zip(("first", "second"), (11, 12), states, strict=True):
        for review in (state.review, state.bundle.review):
            review.review_id = key
            review.pr_number = pr
        store.save(state)
    return ["handoff", "first", "second", "--storage-dir", str(store.directory), "--plan-checks",
            "--reviewer", "Private QA", "--choose", "first", "AC-01",
            "--choose", "second", "AC-02"]


def test_search_unmapped_titles_by_sentence_across_selected_checks(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    store = JsonReviewStore(tmp_path / "saved")
    args = title_builds(store)
    before = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    path = tmp_path / "cases.zip"
    path.write_bytes(rule_reports())
    scan = [*args, "--candidate-zip", str(path)]
    assert main(scan) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in ("Private QA", "private.xml", "managers", "testManagers"))
    data = json.loads(raw)
    assert data["unreadable_members"] == [1]
    first, none, second = data["sentences"]
    assert (first["review_id"], second["review_id"]) == ("first", "second")
    assert first["members"] == second["members"] == [2, 3, 4]
    assert first["shared_members"] == second["shared_members"] == [2, 3, 4]
    assert first["opposing_members"] == [2, 3, 4]
    assert not none["members"] and none["sentence"] == 2
    assert main(args) == 0
    preview = capsys.readouterr().out
    assert json.loads(preview)["preview_sha256"] == data["plan_sha256"]
    current = [*scan, "--title-sentence", "first", "AC-01", "1"]
    assert main(current) == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["plan_position"] == 1 and detail["plan_sha256"] == data["plan_sha256"]
    assert [m["positions"] for m in detail["matches"]] == [[2]] * 3
    assert main([*current, "--name-request"]) == 0
    request = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert request["requirement"] == "Only managers may export."
    reply = tmp_path / "names.json"
    reply.write_text(json.dumps({"context": request["context"], "names": [
        {"quote": request["requirement"], "term": "supervisor_download"},
    ]}))
    use = ["--name-reply", str(reply)]
    assert main([*current, *use]) == 0
    assert json.loads(capsys.readouterr().out)["matches"][0]["skipped"] == [3]
    for bad in (
        [*scan, "--title-sentence", "second", "AC-02", "1", *use],
        [*scan, "--title-sentence", "first", "AC-02", "1"],
        [*current, "--reviewer", "Other", *use], [*scan, "--term", "test"],
        [*scan, "--sheet-zip", data["plan_sha256"], "--output", str(tmp_path / "bad.zip")],
    ):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    assert not (tmp_path / "bad.zip").exists()
    assert all(p.read_bytes() == raw for p, raw in before.items())
