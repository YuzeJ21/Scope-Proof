"""Search by exact mapped positions. A candidate ZIP never changes the CI comparison."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from tests.importers.test_ci_artifact import archive
from tests.verification.test_worksheet_ci import offline_inputs


def candidates(manifest):
    data = json.loads(manifest)

    def entry(result, **fields):
        current = dict(data["runs"][0], outcomes={"category_filter": result}, **fields)
        return json.dumps(dict(data, runs=[current])).encode()

    return archive(
        ("private/a.json", entry("skipped")), ("b.json", entry("passed")),
        ("other.json", entry("passed", head_sha="c" * 40)),
        ("c.json", entry("failed")), ("diagnostic.json", b'{"token":"private"}'),
        ("duplicate.json", entry("passed")),
    )


def triage_reports(manifest):
    data = json.loads(manifest)
    run = data["runs"][0]

    def entry(**outcomes):
        return json.dumps(dict(data, runs=[dict(run, outcomes=outcomes)])).encode()

    shared = entry(csv_header="skipped", category_filter="failed")
    return archive(
        ("private/two.json", shared), ("copy.json", shared),
        ("single.json", entry(category_filter="passed")),
        ("wrong.json", json.dumps(dict(data, runs=[dict(
            run, head_sha="a" * 40, outcomes={"csv_header": "passed"},
        )])).encode()), ("unknown.xml", b"<bad>"),
    )


def test_missing_attempt_choices_follow_saved_mappings_and_exact_actions_sources():
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest
    from scopeproof_core.verification.report_candidates import ReportArchive, missing_report_choices

    _, files = offline_inputs()
    data = json.loads(files[-1])
    url = f"https://github.com/{data['repository']}/actions/runs/12/attempts/"
    tests = ["absent", "flaky", "skipped", "failed", "passed", "not_in_zip"]
    data["expected_tests"] = {"AC-01": tests}
    first = dict(data["runs"][0], run_id="start", source_url=url + "1",
                 outcomes={"flaky": "passed", "skipped": "skipped", "failed": "failed"})
    last = dict(first, run_id="end", source_url=url + "4",
                outcomes={"flaky": "failed", "passed": "passed"})
    saved = load_ci_status_manifest(json.dumps(dict(data, runs=[first, last])).encode())
    head = first["head_sha"]

    def row(link, sha=head, pr=data["pr_number"], outcome="failed"):
        run = dict(first, run_id="proposed", source_url=link, head_sha=sha,
                   outcomes={k: outcome for k in tests[:-1]})
        return json.dumps(dict(data, runs=[run], pr_number=pr)).encode()

    zip_file = archive(
        ("private.json", row(url + "2/job/456")),
        ("skipped.json", row(url + "3", outcome="skipped")),
        ("old.json", row(url + "1")), ("late.json", row(url + "5")),
        ("other.json", row(url.replace("/12/", "/13/") + "2")),
        ("sha.json", row(url + "2", sha="a" * 40)),
        ("pr.json", row(url + "3", pr=data["pr_number"] + 1)),
        ("copy.json", row(url + "2/job/456")), ("malformed.xml", b"<x"),
    )
    index = missing_report_choices(ReportArchive.read(zip_file), saved, head, "AC-01")
    assert [m.member for m in index] == [1, 2]
    job, skipped = index
    assert (job.run, job.attempt, job.job) == ("12", 2, "456")
    assert job.unreported == (1,) and job.disputed == (2,)
    assert job.skipped == (3,) and job.failed == (4,) and job.opposes_pass == (5,)
    assert job.skip_only == () and skipped.skip_only == (1, 2, 3, 4, 5)
    assert not skipped.opposes_pass and not skipped.unreported
    assert all(s not in job.model_dump_json() for s in ("private", "flaky", "github.com"))


def mixed_workbook(*, direct_jobs=False):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.verification.session import export_session, read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_recovery_checklist import gap_sources
    from tests.verification.test_return_manifests import planned_returns

    first, _, original = gap_sources()
    (_, second), _, (_, other, _) = planned_returns()
    xml = b'<testsuite name="private"><testcase name="shared"/></testsuite>'
    test_id, = parse_ci_attempt(xml).outcomes
    sheets, files, reports = [], [], []
    for state, data in ((first, original), (second, other)):
        manifest = json.loads(data)
        if direct_jobs:
            for run in manifest["runs"]:
                run["source_url"] = run["source_url"].split("#")[0]
        manifest["expected_tests"]["AC-01"].append(test_id)
        raw = json.dumps(manifest).encode()
        files.append(raw)
        checks = export_session(
            state.bundle, "QA", ["AC-01"], planned_ci=(sha256(raw).hexdigest(),),
        )
        sheets.append(read_sheet(checks.encode()))
        row = dict(manifest["runs"][0], outcomes={test_id: "failed"})
        reports.append(dict(manifest, runs=[row]))
    wrong = dict(reports[0], runs=[dict(reports[0]["runs"][0], head_sha="a" * 40)])
    return WorksheetArchive(sheets=tuple(sheets)).return_zip(), files, archive(
        ("private/a.json", json.dumps(reports[0]).encode()),
        ("shared.xml", xml), ("other.json", json.dumps(reports[1]).encode()),
        ("copy.xml", xml), ("wrong.json", json.dumps(wrong).encode()), ("bad.xml", b"<x"),
    )


def test_search_several_worksheets_once_without_assigning_shared_junit(
    tmp_path, capsys, monkeypatch,
):
    from scopeproof_core.importers import ci_artifact

    book, files, candidate = mixed_workbook()
    sheet = tmp_path / "book.zip"
    sheet.write_bytes(book)
    artifact = tmp_path / "mixed.zip"
    artifact.write_bytes(candidate)
    args = ["worksheet-ci", str(sheet), "--scan-workbook", "--candidate-zip", str(artifact),
            "--reviewer", "QA"]
    for n, data in enumerate(files):
        path = tmp_path / f"source{n}.json"
        path.write_bytes(data)
        args.extend(["--manifest", str(path)])
    parse = ci_artifact.parse_ci_attempt
    seen = []

    def counted(payload):
        seen.append(payload)
        return parse(payload)

    monkeypatch.setattr(ci_artifact, "parse_ci_attempt", counted)
    assert main(args) == 0
    assert len(seen) == 6
    raw = capsys.readouterr().out
    assert not any(t in raw for t in ("private", "https:", ".xml", ".json", "QA", "passed"))
    data = json.loads(raw)
    assert data["archive_sha256"] == sha256(candidate).hexdigest()
    a, common, b, copy, wrong, broken = data["members"]
    assert [r["sheet_number"] for r in a["leads"]] == [1]
    assert [r["sheet_number"] for r in b["leads"]] == [2]
    assert common["kind"] == "Unverified JUnit" and common["multiple_worksheets"]
    assert [r["sheet_number"] for r in common["leads"]] == [1, 2]
    assert common["leads"][0]["current"] == ["AC-01"]
    assert copy["same_bytes_as"] == 2 and not wrong["leads"] and not broken["leads"]
    assert main(args[:-2]) == 0
    partial = json.loads(capsys.readouterr().out)
    assert partial["not_searched"] == [2] and not partial["members"][2]["leads"]
    for invalid in ([*args, "--sheet-number", "1"], [*args, "--criterion", "AC-01"],
                    [*args, "--reviewer", "Other"]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    artifact.write_bytes(archive(("a.json", files[0]), ("../hidden.xml", b"<x/>")))
    with pytest.raises(SystemExit):
        main(args)
    assert not capsys.readouterr().out and sheet.read_bytes() == book


def test_worksheet_zip_maps_one_parse_to_all_selected_checks_and_keeps_disagreements(
    tmp_path, capsys, monkeypatch,
):
    from scopeproof_core.importers import ci_artifact
    from tests.verification.test_worksheet_ci import offline_zip

    book, pair, _ = offline_zip()
    _, files = offline_inputs()
    candidate = triage_reports(files[-1])
    paths = tmp_path / "checks.zip", tmp_path / "pair.json", tmp_path / "private.zip"
    for path, raw in zip(paths, (book, pair, candidate), strict=True):
        path.write_bytes(raw)
    parse = ci_artifact.parse_ci_attempt
    seen = []

    def counted(payload):
        seen.append(payload)
        return parse(payload)

    monkeypatch.setattr(ci_artifact, "parse_ci_attempt", counted)
    args = [
        "worksheet-ci", str(paths[0]), "--reviewer", "QA", "--manifest", str(paths[1]),
        "--candidate-zip", str(paths[2]),
    ]
    assert main([*args, "--sheet-number", "1"]) == 0
    output = capsys.readouterr().out
    assert len(seen) == 5 and all(s not in output for s in (
        ".json", "https:", "category_filter", "csv_header", "private", "QA", "AC-02",
    ))
    result = json.loads(output)
    assert result["manifest_sha256"] == [sha256(data).hexdigest() for data in files]
    assert result["archive_sha256"] == sha256(candidate).hexdigest()
    assert result["members"][1]["same_bytes_as"] == 1
    assert result["members"][3]["context"] == "Other commit"
    assert result["members"][-1]["context"] == "Unsupported report"
    a, b = result["checks"]
    assert a["criterion_id"] == "AC-01" and b["criterion_id"] == "AC-03"
    assert a["current"]["members"] == [1, 2, 3] and a["current"]["conflicts"] == [1]
    assert a["current"]["opposes_original"] == a["previous"]["opposes_original"] == [1]
    assert b["current"]["members"] == [1, 2] and b["previous"]["skipped_only"] == [1]
    assert b["current"]["missing"] == [] and not b["current"]["conflicts"]
    for invalid in (args, [*args, "--sheet-number", "2"], [*args, "--reviewer", "Other"]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    paths[2].write_bytes(archive(("good.json", files[0]), ("../bad.xml", b"<bad>")))
    with pytest.raises(SystemExit):
        main([*args, "--sheet-number", "1"])
    assert not capsys.readouterr().out and paths[0].read_bytes() == book


def test_single_worksheet_distinguishes_missing_mapping_from_absent_tests(tmp_path, capsys):
    from scopeproof_core.verification.worksheet_ci import WorksheetScan

    worksheet, files = offline_inputs()
    current = json.loads(files[-1])
    current["expected_tests"] = {"AC-01": ["missing", "category_filter"]}
    current["runs"] = current["runs"][:1]
    raw = json.dumps(current).encode()
    sheet = dict(json.loads(worksheet), planned_ci=[sha256(raw).hexdigest()])
    artifact = tmp_path / "report.zip"
    manifest = tmp_path / "current.json"
    path = tmp_path / "sheet.json"
    path.write_text(json.dumps(sheet))
    manifest.write_bytes(raw)
    artifact.write_bytes(triage_reports(files[-1]))
    assert main([
        "worksheet-ci", str(path), "--reviewer", "QA", "--manifest", str(manifest),
        "--candidate-zip", str(artifact),
    ]) == 0
    scan = WorksheetScan.model_validate_json(capsys.readouterr().out)
    a, b = scan.checks
    assert a.previous is None and a.current.missing == (1,) and a.current.conflicts == (2,)
    assert a.current.different_mapping_members == (1, 2, 3)
    assert not b.current.mapped and not b.current.members and not b.current.missing


def test_find_candidates_preserves_current_conflicts_and_hides_private_members(tmp_path, capsys):
    worksheet, files = offline_inputs()
    sheet = tmp_path / "checks.json"
    sheet.write_bytes(worksheet)
    args = ["worksheet-ci", str(sheet), "--reviewer", "QA", "--criterion", "AC-01"]
    for i, raw in enumerate(files):
        path = tmp_path / str(i)
        path.write_bytes(raw)
        args.extend(["--manifest", str(path)])
    assert main(args) == 0
    original = json.loads(capsys.readouterr().out)
    candidate = tmp_path / "candidate.zip"
    candidate.write_bytes(candidates(files[-1]))
    args.extend(["--candidate-zip", str(candidate)])
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(t not in raw for t in ("private", "category_filter", "github.com", ".json"))
    view = json.loads(raw)
    lookup = view.pop("candidates")
    assert view == original
    assert lookup["current_conflicts"] == [1] and lookup["previous_conflicts"] == [1]
    skip, passed, other, failed, invalid, duplicate = lookup["reports"]
    assert skip["current"]["skipped"] == [1] and passed["current"]["passed"] == [1]
    assert failed["previous"]["failed"] == [1]
    assert other["context"] == "Other commit" and other["current"] is None
    assert invalid["context"] == "Unsupported report" and invalid["previous"] is None
    assert duplicate["same_bytes_as"] == 2
    candidate.write_bytes(archive(("good.json", files[0]), ("../escape.xml", b"bad")))
    with pytest.raises(SystemExit):
        main(args)
    assert not capsys.readouterr().out and sheet.read_bytes() == worksheet


def test_junit_leads_follow_an_exact_test_only_in_the_previous_mapping():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_ci import inspect_worksheet_ci

    xml = b'<testsuite name="x"><testcase name="same"><skipped/></testcase></testsuite>'
    different = xml.replace(b'name="x"', b'name="other"')
    _, files = offline_inputs()
    earlier = json.loads(files[0])
    test = next(iter(parse_ci_attempt(xml).outcomes))
    earlier["expected_tests"]["AC-01"].insert(0, test)
    earlier["runs"][1]["outcomes"][test] = "failed"
    files[0] = json.dumps(earlier).encode()
    worksheet = read_sheet(offline_inputs()[0]).model_copy(update={
        "planned_ci": tuple(sha256(f).hexdigest() for f in files),
    })
    lookup = inspect_worksheet_ci(
        worksheet, "AC-01", files, candidate_zip=archive(("a.xml", xml), ("b.xml", different)),
    ).candidates
    match, other = lookup.reports
    assert match.context == "Unverified JUnit" and match.previous.skipped == (1,)
    assert not match.current.skipped and not other.previous.skipped
    assert "testcase" not in lookup.model_dump_json(exclude_none=True)


def test_choose_only_compatible_later_runs_or_unsaved_sibling_jobs():
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest
    from scopeproof_core.verification.report_candidates import ReportArchive, recovery_choices
    from tests.reviews.test_ci_preparation import _actions_job

    def report(attempt, job, **fields):
        data = json.loads(_actions_job(attempt, job, "failed").payload)
        data["runs"][0].update(fields)
        return json.dumps(data).encode()

    base = json.loads(_actions_job(1, 41, "passed").payload)
    base["runs"].extend(json.loads(_actions_job(2, 44, "passed").payload)["runs"])
    saved = load_ci_status_manifest(json.dumps(base).encode())
    head = saved.runs[0].head_sha
    prefix = f"https://github.com/{saved.repository}/actions/runs/"
    later = report(3, 45)
    index = ReportArchive.read(archive(
        ("private.json", later), ("old.json", report(1, 42)),
        ("other.json", report(3, 47, source_url=prefix + "92/attempts/3/job/47")),
        ("already.json", report(1, 44, run_id="renamed")),
        ("wrong.json", report(3, 46, head_sha="f" * 40)),
        ("whole.json", report(1, 49, source_url=prefix + "91/attempts/1")),
        ("copy.json", later), ("also.json", report(3, 50)),
        ("latest.json", report(4, 51, source_url=prefix + "91/attempts/4")),
        ("alias.json", report(4, 45, run_id="relabeled")),
    ))

    def options(target, *selected):
        return recovery_choices(index, saved, head, "AC-03", target, selected)

    assert not options("missing")
    assert [r.member for r in options("later")] == [1, 8, 9, 10]
    sibling, = options(("91", 1))
    assert sibling.member == 2 and sibling.job == "42" and sibling.opposes_pass == (1,)
    assert "private" not in sibling.model_dump_json() and not options(("91", 2))
    picked = load_ci_status_manifest(later).runs[0]
    assert [r.member for r in options("later", picked)] == [8, 9]
    last = load_ci_status_manifest(report(4, 51, source_url=prefix + "91/attempts/4")).runs[0]
    assert not options("later", last)


def recovery_workbook():
    book, files, _ = mixed_workbook(direct_jobs=True)
    current = json.loads(files[0])
    ids = current["expected_tests"]["AC-01"]
    root = f"https://github.com/{current['repository']}/actions/runs/77/attempts/"

    def member(attempt, job, *, different=False, **fields):
        run = dict(current["runs"][0], source_url=root + f"{attempt}/job/{job}",
                   run_id=f"private-{job}", outcomes={ids[-1]: "skipped"})
        run.update(fields)
        mapping = dict(current["expected_tests"])
        if different:
            mapping["AC-01"] = [ids[-1]]
        return json.dumps(dict(current, runs=[run], expected_tests=mapping)).encode()

    missing = member(2, 123)
    reports = archive(
        ("private/gap.json", missing), ("later.json", member(5, 124)),
        ("parallel.json", member(1, 125)), ("copy.json", missing),
        ("saved-job.json", member(1, 14)), ("mapping.json", member(3, 126, different=True)),
        ("unrelated.json", member(2, 127, head_sha="a" * 40)),
        ("shared.xml", b'<testsuite name="private"><testcase name="shared"/></testsuite>'),
    )
    return book, files, reports


def test_locate_recovery_members_across_a_workbook(tmp_path, capsys, monkeypatch):
    from scopeproof_core.importers import ci_artifact

    book, files, reports = recovery_workbook()
    path, artifact = tmp_path / "checks.zip", tmp_path / "reports.zip"
    path.write_bytes(book)
    artifact.write_bytes(reports)
    args = ["worksheet-ci", str(path), "--scan-workbook", "--candidate-zip", str(artifact),
            "--reviewer", "QA"]
    for i, data in enumerate(files[::-1]):
        original = tmp_path / f"{i}.json"
        original.write_bytes(data)
        args.extend(["--manifest", str(original)])
    reads = []
    parse = ci_artifact.parse_ci_attempt

    def counted(payload):
        reads.append(len(payload))
        return parse(payload)

    monkeypatch.setattr(ci_artifact, "parse_ci_attempt", counted)
    assert main(args) == 0
    assert len(reads) == 8
    raw = capsys.readouterr().out
    assert not any(s in raw for s in ("https:", "private", "junit.", ".json", "skipped", ".xml"))
    members = json.loads(raw)["members"]
    for member, kind, attempt, job in zip(
        members[:3], ("Missing attempt", "Later rerun", "Parallel job"),
        (2, 5, 1), ("123", "124", "125"), strict=True,
    ):
        lead, = member["leads"]
        assert lead["sheet_number"] == 1 and lead["current"] == ["AC-01"]
        assert lead["recovery"] == {"kind": kind, "run": "77", "attempt": attempt, "job": job}
    assert members[3]["same_bytes_as"] == 1 and members[7]["multiple_worksheets"]
    assert all(member["leads"] for member in members[3:6])
    assert not members[6]["leads"]
    assert all("recovery" not in lead for member in members[3:] for lead in member["leads"])
    assert path.read_bytes() == book and artifact.read_bytes() == reports


def after_rerun_zip(proposal):
    data = json.loads(proposal)

    def entry(**values):
        return json.dumps(dict(data, runs=[dict(data["runs"][0], **values)])).encode()

    tests = {"clean_case": "passed", "new_skip": "failed", "new_missing": "skipped"}
    one = entry(outcomes=tests)
    moved = json.loads(one)
    moved["expected_tests"]["AC-01"].remove("new_skip")
    return archive(
        ("private/one.json", one), ("again.json", one),
        ("wrong.json", entry(outcomes={"new_missing": "passed"}, head_sha="b" * 40)),
        ("disagree.json", entry(outcomes={"new_skip": "passed"})),
        ("moved.json", json.dumps(moved).encode()), ("malformed.xml", b"<bad>"),
    )


def test_locate_proposed_retests_by_exact_mapping_without_disclosing_archive_content(
    tmp_path, capsys,
):
    from tests.verification.test_worksheet_ci import partial_retest

    sheet, files, proposal = partial_retest()
    artifact = after_rerun_zip(proposal)
    paths = [tmp_path / str(i) for i in range(5)]
    for path, raw in zip(paths, (sheet, *files, proposal, artifact), strict=True):
        path.write_bytes(raw)
    source, a, b, rerun, candidate = map(str, paths)
    args = ["worksheet-ci", source, "--reviewer", "QA", "--manifest", a, "--manifest", b,
            "--compare-rerun", rerun]
    assert main(args) == 0
    comparison = json.loads(capsys.readouterr().out)
    search = [*args, "--candidate-zip", candidate]
    assert main(search) == 0
    text = capsys.readouterr().out
    assert all(s not in text for s in ("private", "new_skip", "new_missing", "https:", "one.json"))
    found = json.loads(text)
    index = found.pop("follow_up_reports")
    assert found == comparison
    assert index["archive_sha256"] == sha256(artifact).hexdigest()
    assert index["plan_sha256"] == comparison["next_retests"]["preview_sha256"]
    assert index["members"][1]["same_bytes_as"] == 1
    assert index["members"][2]["context"] == "Other commit"
    assert index["members"][5]["context"] == "Unsupported report"
    hits = index["tests"]
    assert len(hits) == len(comparison["next_retests"]["tests"])
    assert hits[0]["passed"] == hits[0]["opposes_proposed"] == [1, 2, 5]
    assert hits[2]["failed"] == [1, 2, 5] and hits[2]["passed"] == [4]
    assert hits[2]["conflict"] and hits[2]["mapping_differs"] == [5]
    assert hits[-1]["skipped"] == [1, 2, 5] and not hits[-1]["passed"]
    with pytest.raises(SystemExit):
        main([*search, "--reveal-test-ids", index["plan_sha256"]])
    paths[-1].write_bytes(b"not an archive")
    with pytest.raises(SystemExit):
        main(search)
    assert not capsys.readouterr().out and paths[0].read_bytes() == sheet


def test_route_one_artifact_to_retest_lists_in_reversed_proposal_order(tmp_path, capsys):
    from tests.verification.test_worksheet_ci import pack_reruns

    book, one, two, first, second = pack_reruns()
    zip_bytes = archive(("other.json", second), ("same.json", two))
    paths = [tmp_path / str(i) for i in range(6)]
    for p, raw in zip(paths, (book, one, two, first, second, zip_bytes), strict=True):
        p.write_bytes(raw)
    source, a, b, c, d, candidate = map(str, paths)
    args = ["worksheet-ci", source, "--reviewer", "QA", "--manifest", b, "--manifest", a,
            "--compare-rerun", d, "--compare-rerun", c, "--candidate-zip", candidate]
    assert main(args) == 0
    left, right = json.loads(capsys.readouterr().out)["matches"]
    assert (left["file_number"], right["file_number"]) == (2, 1)
    excluded = left["report"]["follow_up_reports"]["members"]
    assert all(m["context"] == "Other PR or requirements" for m in excluded)
    position, = right["report"]["follow_up_reports"]["tests"]
    assert position["passed"] == [1] and position["failed"] == [2]
    assert position["opposes_assigned"] == [1] and position["opposes_proposed"] == [2]
