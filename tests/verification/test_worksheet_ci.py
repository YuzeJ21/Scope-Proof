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


def proposed_rerun():
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    state, *_ = gap_sources()
    worksheet, files = offline_inputs()
    data = json.loads(files[-1])
    data["expected_tests"]["AC-03"] = ["fresh_private"]
    data["runs"] = [dict(
        data["runs"][0], outcomes={"category_filter": "failed", "fresh_private": "skipped"},
    )]
    proposed = json.dumps(data).encode()
    pair = compare_ci_status(state.bundle, files[-1], proposed)
    return worksheet, files, proposed, export_ci_continuation(pair).encode()


def test_new_rerun_against_original_worksheet_keeps_disputes_and_lost_positions(tmp_path, capsys):
    worksheet, files, proposed, pair = proposed_rerun()
    path = tmp_path / "q.json"
    path.write_bytes(worksheet)
    rerun = tmp_path / "rerun.json"
    args = ["worksheet-ci", str(path), "--reviewer", "QA", "--compare-rerun", str(rerun)]
    for i, raw in enumerate(reversed(files)):
        source = tmp_path / f"planned{i}.json"
        source.write_bytes(raw)
        args.extend(["--manifest", str(source)])
    rerun.write_bytes(pair)
    assert main(args) == 0
    output = capsys.readouterr().out
    assert all(k not in output for k in ["private", "category_filter", "https:", "csv_header"])
    result = json.loads(output)
    assert result["planned_ci"] == json.loads(worksheet)["planned_ci"]
    assert result["proposed_sha256"] == sha256(proposed).hexdigest()
    one, two = result["checks"]
    assert one["criterion_id"] == "AC-01" and one["conflicts"] == [1]
    assert one["lost_rows"] == [1, 2] and one["failed"] == [1]
    assert two["criterion_id"] == "AC-03"
    assert two["removed"] == [1] and two["added"] == [1] and two["skipped"] == [1]
    rerun.write_bytes(proposed)
    assert main(args) == 0 and capsys.readouterr().out == output

    def altered(raw, **fields):
        return json.dumps(dict(json.loads(raw), **fields)).encode()

    invalid = json.loads(pair)
    invalid["review"]["criteria_revision_number"] += 1
    stale = json.loads(proposed)
    stale["runs"][0]["head_sha"] = "c" * 40
    for data in (
        files[0], files[1], altered(proposed, pr_number=1234), json.dumps(invalid).encode(),
        altered(proposed, criteria_sha256="a" * 64), json.dumps(stale).encode(),
        json.dumps(dict(json.loads(pair), previous=json.loads(pair)["current"])).encode(),
    ):
        rerun.write_bytes(data)
        with pytest.raises(SystemExit):
            main(args)
        output = capsys.readouterr()
        assert not output.out and "private" not in output.err
    assert path.read_bytes() == worksheet

    book, issued, other = offline_zip()
    pack, original = tmp_path / "checks.zip", tmp_path / "pair.json"
    pack.write_bytes(book)
    original.write_bytes(issued)
    rerun.write_bytes(pair)
    args = ["worksheet-ci", str(pack), "--reviewer", "QA", "--manifest", str(original),
            "--compare-rerun", str(rerun), "--sheet-number"]
    assert main([*args, "1"]) == 0
    assert json.loads(capsys.readouterr().out) == result
    extra = tmp_path / "other.json"
    extra.write_bytes(other)
    with pytest.raises(SystemExit):
        main([*args, "2", "--manifest", str(extra)])
    assert not capsys.readouterr().out


def pack_reruns():
    book, pair, other = offline_zip()
    _, _, _, continued = proposed_rerun()
    new = json.loads(other)
    new["runs"][0]["outcomes"]["private_other_test"] = "passed"
    return book, pair, other, continued, json.dumps(new).encode()


def test_route_reruns_across_pack_and_reject_ambiguous_or_incomplete_batches(tmp_path, capsys):
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive

    book, first, second, continued, new = pack_reruns()
    paths = [tmp_path / (str(i) + ".json") for i in range(5)]
    for p, raw in zip(paths, (book, first, second, continued, new), strict=True):
        p.write_bytes(raw)
    batch, a, b, c, d = map(str, paths)
    args = ["worksheet-ci", batch, "--reviewer", "QA", "--manifest", a]
    flags = ["--manifest", b, "--compare-rerun", d, "--compare-rerun", c]
    assert main([*args, *flags]) == 0
    raw = capsys.readouterr().out
    assert "private" not in raw and "https:" not in raw and "category_filter" not in raw
    output = json.loads(raw)
    assert not output["without_reruns"]
    left, right = output["matches"]
    assert (left["sheet_number"], left["file_number"]) == (1, 2)
    assert (right["sheet_number"], right["file_number"]) == (2, 1)
    assert left["report"]["checks"][1]["removed"] == [1]
    assert right["report"]["checks"][0]["conflicts"] == [1]
    assert main([*args, "--compare-rerun", c]) == 0
    partial = json.loads(capsys.readouterr().out)
    assert partial["without_reruns"] == [2] and partial["missing_originals"] == [2]
    for bad in (
        ["--compare-rerun", d], [*flags[:-1], d], [*flags, "--sheet-number", "1"],
        [*flags[:-1], a], [*flags, "--compare-rerun", c],
    ):
        with pytest.raises(SystemExit):
            main([*args, *bad])
        assert not capsys.readouterr().out
    # Two distinct saved reviews of the same PR, criteria and commit. A loose manifest
    # cannot identify which one was intended, even when only one has original inputs.
    sheet = WorksheetArchive.read(book).sheets[0]
    clone = json.loads(sheet.export())
    clone["context"]["review_id"] = "another"
    duplicate = read_sheet(json.dumps(clone).encode())
    paths[0].write_bytes(WorksheetArchive(sheets=(sheet, duplicate)).return_zip())
    paths[4].write_bytes(proposed_rerun()[2])
    with pytest.raises(SystemExit):
        main([*args, "--compare-rerun", d])
    assert "several worksheets" in capsys.readouterr().err
    assert main([*args, "--compare-rerun", c]) == 0
    assert json.loads(capsys.readouterr().out)["without_reruns"] == [2]


def offline_shared_jobs():
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.storage.test_ci_queue import cited_run
    from tests.storage.test_shared_issues import split_reviews

    records = split_reviews()
    a, b = records["a"], records["b"]
    root = "https://github.com/constructed/export/actions/runs/77/"
    original = cited_run(a, root + "attempts/1/job/42#step:3", cid="AC-02")
    earlier = cited_run(b, root + "job/42", "skipped")
    current = cited_run(b, root + "job/43")
    proposed = cited_run(b, root + "job/42", "failed")
    unrelated = cited_run(b, root + "job/42", "failed", cid="AC-03")

    def member(state, cid, files):
        return read_sheet(export_session(
            state.bundle, "QA", [cid], planned_ci=tuple(sha256(f).hexdigest() for f in files),
        ).encode())

    book = WorksheetArchive(sheets=(
        member(a, "AC-02", [original]), member(b, "AC-01", [earlier, current]),
    ))
    return book.return_zip(), [original, earlier, current], proposed, unrelated


def test_offline_shared_jobs_compare_pinned_and_proposed_rows_inside_selected_checks(
    tmp_path, capsys,
):
    book, files, proposed, unrelated = offline_shared_jobs()
    path = tmp_path / "assigned.zip"
    path.write_bytes(book)
    args = ["worksheet-ci", str(path), "--reviewer", "QA"]
    for i, raw in enumerate(reversed(files)):
        manifest = tmp_path / f"{i}.json"
        manifest.write_bytes(raw)
        args.extend(["--manifest", str(manifest)])
    assert main(args) == 0
    assigned, = json.loads(capsys.readouterr().out)["shared_sources"]
    assert not assigned["opposing_results"] and assigned["kind"] == "Actions job"
    update = tmp_path / "change.json"
    update.write_bytes(proposed)
    args.extend(["--compare-rerun", str(update)])
    assert main(args) == 0
    raw = capsys.readouterr().out
    for secret in ("private_", "github.com", "job/42", "review_id", "constructed/export"):
        assert secret not in raw
    group, = json.loads(raw)["shared_sources"]
    assert group["opposing_results"]
    assert [(u["sheet_number"], u["role"], u["report_row"], u.get("opposed_criteria"))
            for u in group["uses"]] == [
        (1, "current", 1, ["AC-02"]), (2, "previous", 1, None), (2, "proposed", 1, ["AC-01"]),
    ]
    update.write_bytes(unrelated)
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["shared_sources"] == [assigned]
    assert main([*args[:8], *args[-2:]]) == 0
    assert "shared_sources" not in json.loads(capsys.readouterr().out)
    assert path.read_bytes() == book


def retest_inputs():
    state, previous, current = gap_sources()
    a, b = json.loads(previous), json.loads(current)
    a["expected_tests"] = {"AC-01": ["private_conflict", "removed_case"]}
    failures = {"private_conflict": "failed", "removed_case": "failed"}
    a["runs"] = [dict(a["runs"][1], outcomes=failures)]
    b["expected_tests"] = {
        "AC-01": ["private_conflict", "shared_failure", "clean_case", "skip_and_pass"],
        "AC-03": ["absent_case", "shared_failure", "stale_case", "skipped_case"],
        "AC-04": ["unselected_case"],
    }
    b["runs"][0]["outcomes"] = {
        "private_conflict": "passed", "shared_failure": "failed", "clean_case": "passed",
        "skip_and_pass": "skipped", "unselected_case": "failed",
    }
    b["runs"][1]["outcomes"] = {"skip_and_pass": "passed", "skipped_case": "skipped"}
    b["runs"][2].update(head_sha="1" * 40, outcomes={"stale_case": "passed"})
    files = [json.dumps(m).encode() for m in (a, b)]
    raw = export_session(
        state.bundle, "QA", ["AC-01", "AC-03"],
        planned_ci=tuple(sha256(data).hexdigest() for data in files),
    ).encode()
    return raw, files


def test_plan_retests_without_disclosing_ids_or_replaying_removed_mappings(tmp_path, capsys):
    raw, files = retest_inputs()
    path = tmp_path / "sheet.json"
    path.write_bytes(raw)
    args = ["worksheet-ci", str(path), "--reviewer", "QA", "--plan-retests"]
    for i, data in enumerate(files[::-1]):
        manifest = tmp_path / f"input{i}"
        manifest.write_bytes(data)
        args.extend(["--manifest", str(manifest)])
    assert main(args) == 0
    out = capsys.readouterr().out
    assert all(s not in out for s in ("private", "shared_failure", "removed_case", "https:"))
    report = json.loads(out)
    conflict, shared, skip, missing, stale, skipped = report["tests"]
    assert conflict["previous"]["failed_rows"] == [1] and conflict["current"]["passed_rows"] == [1]
    assert "Conflicting outcomes" in conflict["reasons"]
    assert shared["links"] == ["AC-01.2", "AC-03.2"] and shared["current"]["failed_rows"] == [1]
    assert "Skipped alongside a pass" in skip["reasons"]
    assert "Missing result" in missing["reasons"]
    assert stale["current"]["other_commit_rows"] == [3] and not stale["current"]["passed_rows"]
    assert skipped["current"]["skipped_rows"] == [2]
    assert report["removed_links"] == ["AC-01.2"]
    assert report["recovery"]["missing_attempts"]
    reveal = ["--reveal-test-ids", report["preview_sha256"]]
    assert main([*args, *reveal]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "private_conflict", "shared_failure", "skip_and_pass", "absent_case",
        "stale_case", "skipped_case",
    ]
    for bad in (
        [*args, "--criterion", "AC-03", *reveal], [*args, "--criterion", "AC-04"],
        [*args, "--reviewer", "Another"], [*args[:-2], *reveal],
        [*args, "--reveal-test-ids", "0" * 64], [*args, "--scan-workbook"],
    ):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    assert path.read_bytes() == raw


def test_plan_retests_for_one_sheet_from_a_saved_pair(tmp_path, capsys):
    book, pair, single = offline_zip()
    path = tmp_path / "assigned.zip"
    path.write_bytes(book)
    args = ["worksheet-ci", str(path), "--reviewer", "QA", "--plan-retests"]
    for i, data in enumerate((pair, single)):
        file = tmp_path / f"{i}.json"
        file.write_bytes(data)
        args.extend(["--manifest", str(file)])
    with pytest.raises(SystemExit):
        main(args)
    assert main([*args, "--sheet-number", "1"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert len(plan["recovery"]["manifest_sha256"]) == 2
    token = ["--reveal-test-ids", plan["preview_sha256"]]
    with pytest.raises(SystemExit):
        main([*args, "--sheet-number", "2", *token])
    assert not capsys.readouterr().out
    assert main([*args, "--sheet-number", "1", *token]) == 0
    names = capsys.readouterr().out.splitlines()
    assert "category_filter" in names and "private_other_test" not in names


def retest_follow_up():
    sheet, files = retest_inputs()
    data = json.loads(files[-1])
    initial, later, stale = data["runs"]
    # Reorder the mapping, remove one test, move a shared link and add a new citation.
    data["expected_tests"] = {
        "AC-01": ["skip_and_pass", "private_conflict"],
        "AC-03": ["skipped_case", "stale_case", "shared_failure", "unselected_case"],
    }
    root = f"https://github.com/{data['repository']}/actions/runs/77/attempts/"
    data["runs"] = [
        dict(initial, run_id="repackaged", source_url=root + "1/job/14#step:7",
             outcomes={"private_conflict": "passed", "shared_failure": "passed"}),
        dict(later, run_id="replacement", source_url=root + "4/job/15",
             outcomes={"skipped_case": "passed", "skip_and_pass": "passed"}),
        dict(initial, run_id="extra", source_url=root + "5/job/81",
             outcomes={"shared_failure": "failed", "skip_and_pass": "skipped"}),
        dict(stale, outcomes={"stale_case": "passed"}),
    ]
    return sheet, files, json.dumps(data).encode()


def test_compare_the_retest_list_with_repeated_changed_and_distinct_citations(tmp_path, capsys):
    sheet, files, proposed = retest_follow_up()
    path, rerun = tmp_path / "checks", tmp_path / "rerun"
    path.write_bytes(sheet)
    rerun.write_bytes(proposed)
    args = ["worksheet-ci", str(path), "--reviewer", "QA"]
    for i, data in enumerate(files):
        f = tmp_path / str(i)
        f.write_bytes(data)
        args.extend(["--manifest", str(f)])
    assert main([*args, "--plan-retests"]) == 0
    planned = json.loads(capsys.readouterr().out)
    assert main([*args, "--compare-rerun", str(rerun)]) == 0
    raw = capsys.readouterr().out
    assert not any(s in raw for s in ("shared_failure", "private", "https:", "repackaged", "QA"))
    result = json.loads(raw)
    assert result["retest_plan_sha256"] == planned["preview_sha256"]
    rows = result["retests"]
    assert [row["assigned_links"] for row in rows] == [t["links"] for t in planned["tests"]]
    same, changed, skipped, removed, stale, revised = rows
    assert same["repeated_rows"] == [1] and same["proposed_links"] == ["AC-01.2"]
    assert same["conflicting"] and not same["different_source_rows"]
    assert changed["assigned_links"] == ["AC-01.2", "AC-03.2"]
    assert changed["proposed_links"] == ["AC-03.3"] and changed["conflicting"]
    assert changed["revised_rows"] == [1] and changed["different_source_rows"] == [3]
    assert changed["reported"]["failed_rows"] == [3]
    assert skipped["repeated_rows"] == [2] and skipped["reported"]["skipped_rows"] == [3]
    assert not removed["proposed_links"] and not removed["different_source_rows"]
    assert stale["reported"]["other_commit_rows"] == [4] and not stale["repeated_rows"]
    assert revised["revised_rows"] == [2] and not revised["different_source_rows"]
    assert path.read_bytes() == sheet


def test_whole_attempt_anchor_changes_cannot_make_a_different_execution():
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_ci import compare_worksheet_rerun

    state, _, current = gap_sources()
    data = json.loads(current)
    root = f"https://github.com/{data['repository']}/actions/runs/77/attempts/1"
    data["runs"] = [dict(data["runs"][0], source_url=root + "#old")]
    raw = json.dumps(data).encode()
    sheet = read_sheet(export_session(
        state.bundle, "QA", ["AC-01"], planned_ci=(sha256(raw).hexdigest(),),
    ).encode())
    data["runs"][0].update(source_url=root + "#later", run_id="new-label")
    report = compare_worksheet_rerun(sheet, [raw], json.dumps(data).encode())
    row = report.retests[0]
    assert row.repeated_rows == (1,) and not row.different_source_rows
    assert not report.checks[0].lost_rows


def partial_retest():
    sheet, files = retest_inputs()
    data = json.loads(files[-1])
    data["expected_tests"] = {
        "AC-01": ["clean_case", "private_conflict", "new_skip", "shared_failure"],
        "AC-03": ["new_skip", "absent_case", "stale_case", "skipped_case", "new_missing"],
        "AC-04": ["unselected_case"],
    }
    first, later, stale = data["runs"]
    root = f"https://github.com/{data['repository']}/actions/runs/"
    data["runs"] = [
        dict(first, source_url=root + "79/attempts/1/job/84", outcomes={
            "clean_case": "failed", "private_conflict": "passed", "new_skip": "skipped",
            "absent_case": "passed", "shared_failure": "passed", "unselected_case": "failed",
        }),
        dict(later, outcomes={"skipped_case": "passed"}),
        stale,
    ]
    return sheet, files, json.dumps(data).encode()


def test_proposal_follow_up_groups_new_failures_and_keeps_original_conflicts(tmp_path, capsys):
    sheet, files, proposal = partial_retest()
    path, rerun = tmp_path / "checks", tmp_path / "new"
    path.write_bytes(sheet)
    rerun.write_bytes(proposal)
    args = ["worksheet-ci", str(path), "--reviewer", "QA", "--compare-rerun", str(rerun)]
    for i, data in enumerate(files):
        f = tmp_path / str(i)
        f.write_bytes(data)
        args.extend(["--manifest", str(f)])
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert not any(s in raw for s in ("clean_case", "new_skip", "private", "https:"))
    comparison = json.loads(raw)
    plan = comparison["next_retests"]
    new, disputed, shared, prior, stale, revised, missing = plan["tests"]
    assert new["original_number"] is None and new["assigned"]["passed_rows"] == [1]
    assert new["proposed"]["failed_rows"] == [1] and "Failure" in new["reasons"]
    assert disputed["earlier"]["failed_rows"] == [1]
    assert disputed["original_number"] == 1 and "Conflicting outcomes" in disputed["reasons"]
    assert shared["links"] == ["AC-01.3", "AC-03.1"] and shared["reasons"] == ["Skipped"]
    assert prior["original_number"] == 2 and "Conflicting outcomes" in prior["reasons"]
    assert stale["reasons"] == ["Other commit only"]
    assert revised["reasons"] == ["No distinct pass source"]
    assert missing["reasons"] == ["Missing result"]
    assert plan["removed_links"] == ["AC-01.4", "AC-03.2"]
    reveal = ["--reveal-test-ids", plan["preview_sha256"]]
    assert main([*args, *reveal]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "clean_case", "private_conflict", "new_skip", "shared_failure", "stale_case",
        "skipped_case", "new_missing",
    ]
    with pytest.raises(SystemExit):
        main([*args, "--reveal-test-ids", comparison["retest_plan_sha256"]])
    rerun.write_bytes(proposal + b"\n")
    with pytest.raises(SystemExit):
        main([*args, *reveal])
    assert not capsys.readouterr().out and path.read_bytes() == sheet


def test_partial_rerun_with_no_original_retests_still_finds_a_regression():
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_ci import compare_worksheet_rerun

    state, _, current = gap_sources()
    original = json.loads(current)
    original["expected_tests"] = {"AC-01": ["clean"]}
    original["runs"] = [dict(original["runs"][0], outcomes={"clean": "passed"})]
    data = json.dumps(original).encode()
    sheet = read_sheet(export_session(
        state.bundle, "QA", ["AC-01", "AC-03"], planned_ci=(sha256(data).hexdigest(),),
    ).encode())
    original["runs"][0]["outcomes"]["clean"] = "failed"
    result = compare_worksheet_rerun(sheet, [data], json.dumps(original).encode())
    assert not result.retests
    assert type(result).model_validate_json(result.model_dump_json()) == result
    assert result.next_retests.unmapped == ("AC-03",)
    item, = result.next_retests.tests
    assert "Conflicting outcomes" in item.reasons and item.original_number is None


def ambiguous_pack():
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive

    book, pair, other, _, _ = pack_reruns()
    sheet, separate = WorksheetArchive.read(book).sheets
    clone = json.loads(sheet.export())
    clone["context"]["review_id"] = "another"
    duplicate = read_sheet(json.dumps(clone).encode())
    batch = WorksheetArchive(sheets=(sheet, duplicate, separate))
    return batch.return_zip(), pair, other, proposed_rerun()[2]


def rerun_preview(args, capsys):
    import re

    with pytest.raises(SystemExit):
        main(args)
    output = capsys.readouterr()
    assert not output.out and "several worksheets" in output.err
    assert not any(s in output.err for s in ("private_", "github.com", "another"))
    return re.search(r"preview ([0-9a-f]{64})", output.err).group(1)


def test_choose_only_ambiguous_reruns_with_the_current_batch_digest(tmp_path, capsys):
    book, pair, other, proposed = ambiguous_pack()
    paths = [tmp_path / str(i) for i in range(6)]
    _, originals = offline_inputs()
    for p, data in zip(paths, (book, pair, other, proposed, *originals), strict=True):
        p.write_bytes(data)
    zip_path, original, separate, update, earlier, current = map(str, paths)
    args = ["worksheet-ci", zip_path, "--reviewer", "QA", "--manifest", original,
            "--manifest", separate, "--compare-rerun", update]
    # The saved pair restores sheet 1 alone. Sheet 2 remains a candidate.
    pin = rerun_preview(args, capsys)
    assert main([*args, "--rerun-sheet", "1", "1", pin]) == 0
    report = json.loads(capsys.readouterr().out)
    match, = report["matches"]
    assert match["reviewer_selected"] and match["sheet_number"] == 1
    assert report["missing_originals"] == [2] and report["without_reruns"] == [2, 3]
    loose = [*args[:5], earlier, "--manifest", current, *args[6:]]
    fresh = rerun_preview(loose, capsys)
    assert fresh != pin
    chosen = ["--rerun-sheet", "1", "2", fresh]
    assert main([*loose, *chosen]) == 0
    assert json.loads(capsys.readouterr().out)["matches"][0]["sheet_number"] == 2
    for bad in (
        [*args, "--rerun-sheet", "1", "2", pin], [*loose, *chosen, *chosen],
        [*loose, "--rerun-sheet", "1", "3", fresh], [*loose, *chosen, "--sheet-number", "1"],
        [*loose, "--rerun-sheet", "1", "1", pin], [*loose[:-2], *chosen],
        [*loose, "--rerun-sheet", "2", "1", fresh],
    ):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    extra = tmp_path / "second"
    extra.write_bytes(proposed.replace(b'"failed"', b'"passed"'))
    batch = [*loose, "--compare-rerun", str(extra)]
    both = rerun_preview(batch, capsys)
    selected = ["--rerun-sheet", "1", "2", both, "--rerun-sheet", "2", "1", both]
    assert main([*batch, *selected]) == 0
    items = json.loads(capsys.readouterr().out)["matches"]
    assert {(m["file_number"], m["sheet_number"]) for m in items} == {(1, 2), (2, 1)}
    for invalid in (selected[:4], [*selected[:6], "2", both], selected[:4] * 2):
        with pytest.raises(SystemExit):
            main([*batch, *invalid])
        assert not capsys.readouterr().out
    extra.write_bytes(proposed + b"\n")
    with pytest.raises(SystemExit):
        main(batch)
    assert "each distinct proposal once" in capsys.readouterr().err
    for change in (proposed + b"\n", proposed_rerun()[3]):
        paths[3].write_bytes(change)
        with pytest.raises(SystemExit):
            main([*loose, *chosen])
        assert not capsys.readouterr().out
    assert paths[0].read_bytes() == book
