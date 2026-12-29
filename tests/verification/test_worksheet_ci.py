"""Read-only CI context beside one offline check without loading a review store."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.verification.session import export_session
from tests.verification.test_recovery_checklist import gap_sources


def offline_inputs():
    state, previous, current = gap_sources()
    earlier, later = json.loads(previous), json.loads(current)
    earlier["runs"][1]["outcomes"]["category_filter"] = "failed"
    later["runs"][0]["outcomes"]["category_filter"] = "passed"
    files = [json.dumps(data).encode() for data in (earlier, later)]
    worksheet = export_session(
        state.bundle, "QA", ["AC-01", "AC-03"],
        planned_ci=tuple(sha256(data).hexdigest() for data in files),
    ).encode()
    return worksheet, files


def offline_zip():
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_return_manifests import planned_returns

    state, _, _ = gap_sources()
    worksheet, files = offline_inputs()
    pair = export_ci_continuation(compare_ci_status(state.bundle, *files)).encode()
    (_, other), _, (_, single, _) = planned_returns()
    second = export_session(
        other.bundle, "QA", ["AC-01"], planned_ci=(sha256(single).hexdigest(),),
    )
    book = WorksheetArchive(sheets=(read_sheet(worksheet), read_sheet(second.encode())))
    return book.return_zip(), pair, single


def test_offline_zip_routes_by_context_and_digest_before_inspection(tmp_path, capsys):
    book, pair, single = offline_zip()
    source = tmp_path / "batch.zip"
    source.write_bytes(book)
    args = ["worksheet-ci", str(source), "--reviewer", "QA"]
    for n, data in enumerate((single, pair)):
        path = tmp_path / f"input{n}.json"
        path.write_bytes(data)
        args.extend(["--manifest", str(path)])
    assert main(args[:-2]) == 0
    pending = json.loads(capsys.readouterr().out)["items"]
    assert pending[0]["missing_inputs"] == [1, 2] and pending[2]["missing_inputs"] == []
    assert main(args) == 0
    preview = capsys.readouterr().out
    assert not any(s in preview for s in ("category_filter", "private_other", "https:", "QA"))
    a, b, c = json.loads(preview)["items"]
    assert "Conflicting outcomes" in str(a["follow_up"]) and a["attempt_gaps"]
    assert b["criterion_id"] == "AC-03" and c["sheet_number"] == 2
    assert "failed" in str(c["follow_up"]) and not c["attempt_gaps"]
    detail = ["--criterion", "AC-01", "--sheet-number", "1"]
    assert main([*args, *detail]) == 0
    assert json.loads(capsys.readouterr().out)["current"][0]["passed_rows"] == [1]
    for invalid in ([*args, "--criterion", "AC-01"], [*args, "--reviewer", "Other"],
                    [*args, *args[-2:]], [*args[:-2], *detail]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    data = json.loads(pair)
    data["review"]["criteria_revision_number"] += 1
    path.write_text(json.dumps(data))
    with pytest.raises(SystemExit):
        main(args)
    assert not capsys.readouterr().out and source.read_bytes() == book


def test_single_report_requires_matching_commit_even_with_a_matching_fingerprint():
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_ci import inspect_worksheet_ci

    state, _, current = gap_sources()
    for matching in (True, False):
        manifest = json.loads(current)
        if not matching:
            for row in manifest["runs"]:
                row["head_sha"] = "a" * 40
        raw = json.dumps(manifest).encode()
        sheet = read_sheet(export_session(
            state.bundle, "QA", ["AC-01"], planned_ci=(sha256(raw).hexdigest(),),
        ).encode())
        if matching:
            view = inspect_worksheet_ci(sheet, "AC-01", [raw])
            assert not view.previous and view.current[0].skipped_rows == (1, 2)
        else:
            with pytest.raises(ValueError, match="commit"):
                inspect_worksheet_ci(sheet, "AC-01", [raw])


def test_offline_ci_inspection_has_positions_and_requires_all_bound_reports(tmp_path, capsys):
    worksheet, files = offline_inputs()
    source = tmp_path / "verification.json"
    source.write_bytes(worksheet)
    args = ["worksheet-ci", str(source), "--reviewer", "QA", "--criterion", "AC-01"]
    for index in (1, 0):
        path = tmp_path / f"{index}.json"
        path.write_bytes(files[index])
        args.extend(["--manifest", str(path)])
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(word not in raw for word in (
        "category_filter", "csv_header", "https:", "private-", "AC-03", "Local reviewer",
    ))
    data = json.loads(raw)
    assert data["recovery"]["manifest_sha256"] == json.loads(worksheet)["planned_ci"]
    assert data["recovery"]["missing_attempts"][0]["first"] == 2
    follow_up = data["recovery"]["current_follow_up"]
    assert "AC-01 · Conflicting outcomes. Inspect both inputs." in follow_up
    test = data["current"][0]
    assert test["passed_rows"] == [1] and test["skipped_rows"] == [2]
    assert data["previous"][0]["failed_rows"] == [2]
    assert data["previous"][0]["other_commit_rows"] == [1]
    for invalid in (args[:-2], [*args, *args[-2:]], [*args, "--reviewer", "Other"],
                    [*args, "--criterion", "AC-02"]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    path.write_bytes(files[0] + b"\n")
    with pytest.raises(SystemExit):
        main(args)
    assert not capsys.readouterr().out and source.read_bytes() == worksheet
