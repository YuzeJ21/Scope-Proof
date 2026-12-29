"""An earlier workbook can suggest new checks without reopening an old decision."""

import json
from zipfile import ZipFile

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import export_session, read_sheet
from scopeproof_core.verification.worksheet_archive import WorksheetArchive
from tests.saved_comparison_fixture import _constructed_state
from tests.verification.test_session import filled_sheet
from tests.verification.test_session_replan import scenario_build


def earlier_batch(store):
    earlier = scenario_build("a" * 40)
    now = scenario_build("b" * 40)
    old = _constructed_state("prior", "a" * 40, added_path=False, repository="sample/other")
    updated = _constructed_state(
        "revised", "b" * 40, added_path=False, repository="sample/other",
        requirement_text="Export only visible entries",
    )
    one = read_sheet(filled_sheet(export_session(
        earlier.bundle, "QA", ["AC-01", "AC-02"], planned_ci=("a" * 64,),
    )))
    two = read_sheet(export_session(old.bundle, "QA", ["AC-01"]).encode())
    store.save(now)
    store.save(updated)
    return [now, updated], WorksheetArchive(sheets=(one, two))


def test_replan_from_earlier_zip_rechecks_scope_and_never_carries_work_forward(tmp_path, capsys):
    from scopeproof_core.verification.sheet_pack import compare_sheet_plan

    store = JsonReviewStore(tmp_path / "records")
    states, book = earlier_batch(store)
    before = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    first, second = ids = [s.review.review_id for s in states]
    original = tmp_path / "earlier.zip"
    original.write_bytes(book.return_zip())
    args = ["handoff", *ids, "--storage-dir", str(store.directory), "--reviewer", "QA",
            "--plan-checks", "--from-returns", str(original)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(p not in raw for p in ("local-run-15", "Export CSV", "Observed", "visible entries"))
    routes = json.loads(raw)["options"]
    assert [(r["file_number"], r["target"]) for r in routes] == [(1, first), (2, second)]
    assert routes[0]["matches"] == ["AC-01", "AC-02"]
    assert routes[0]["unfinished_matches"] == ["AC-02"]
    assert routes[1]["checks"][0]["status"] == "Wording changed" and not routes[1]["matches"]
    repeat = [*args, "--repeat-on", "1", first]
    assert main([*repeat, "--unfinished-only"]) == 0
    assert json.loads(capsys.readouterr().out)["sheets"][0]["criteria"] == ["AC-02"]
    both = [*repeat, "--repeat-on", "2", second]
    for bad in (
        both, [*args, "--repeat-on", "1", second], [*repeat, "--repeat-on", "1", first],
        [*args, "--reviewer", "Other"], [*repeat, "--choose", second, "AC-01"],
    ):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    chosen = [*both, "--choose", first, "AC-02", "--choose", second, "AC-01"]
    assert main(chosen) == 0
    receipt = capsys.readouterr().out
    plan = json.loads(receipt)
    assert [s["from_return"]["file_number"] for s in plan["sheets"]] == [1, 2]
    dest = tmp_path / "fresh.zip"
    save = [*chosen, "--sheet-zip", plan["preview_sha256"], "--output", str(dest)]
    new = WorksheetArchive(sheets=(read_sheet(book.sheets[0].export().replace(
        "local-run-15", "local-run-17",
    ).encode()), book.sheets[1]))
    original.write_bytes(new.return_zip())
    with pytest.raises(SystemExit):
        main(save)
    assert not dest.exists()
    original.write_bytes(book.return_zip())
    assert main(save) == 0
    with ZipFile(dest) as z:
        rows = [read_sheet(z.read(n)) for n in z.namelist()]
    assert [row.context.review_id for row in rows] == ids
    assert rows[1].checks[0].requirement == "Export only visible entries"
    assert all(not row.planned_ci and all(not any(check.observation.model_dump().values())
                                         for check in row.checks) for row in rows)
    diff = compare_sheet_plan(dict(zip(ids, states, strict=True)), "QA", receipt.encode(),
                              [rows[0].export().encode()])
    assert diff.missing.sheets[0].from_return.file_number == 2
    assert {p: p.read_bytes() for p in store.directory.glob("*.json")} == before
