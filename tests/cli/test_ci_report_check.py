"""Inspect one supplied report without granting it execution or decision authority."""

from hashlib import sha256
from zipfile import ZipFile

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import export_ci_continuation
from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, load_ci_status_manifest
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.reviews.test_ci_preparation import INITIAL, TARGETED, _all_mappings, _junit_attempt


@pytest.fixture
def check_case(tmp_path):
    state = ci_comparison_inputs()[0]
    record = JsonReviewStore(tmp_path / "reviews").save(state)
    first = _junit_attempt(state.bundle, 1, '<testcase name="x" file="private"/>')
    second = _junit_attempt(
        state.bundle, 2, '<testcase name="x" file="private"><failure/></testcase>'
        '<testcase name="y"><skipped/></testcase>',
    )
    prepared = prepare_ci_inputs(
        state.bundle, first, second, expected_tests=_all_mappings(first, second),
    )
    manifest = tmp_path / "current.json"
    manifest.write_bytes(prepared.combined)
    report = tmp_path / "report.xml"
    report.write_bytes(second.payload)
    args = [
        "check-ci-report", state.review.review_id, "--storage-dir", str(record.parent),
        "--run-id", "77/attempts/2", "--report", str(report),
    ]
    return state, record, args, manifest, report, prepared


@pytest.mark.parametrize("saved", [True, False])
def test_check_distinguishes_normalized_results_from_bytes(check_case, tmp_path, capsys, saved):
    state, record, args, manifest, report, prepared = check_case
    original = record.read_bytes()
    if saved:
        pair = compare_ci_status(state.bundle, prepared.initial, prepared.combined)
        path = tmp_path / "pair.json"
        path.write_text(export_ci_continuation(pair))
        args += ["--saved-comparison", str(path)]
    else:
        args.insert(2, str(manifest))
    digest = sha256(report.read_bytes()).hexdigest()
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "2 test IDs and outcomes match" in output and "No prior report" in output
    assert "Execution was not verified" in output and "private" not in output
    assert "77/attempts/2" in output and digest in output
    assert main([*args, "--check-junit-wording"]) == 0
    advisory = capsys.readouterr().out
    assert "lack comparable wording" in advisory and "cannot confirm" in advisory
    assert "private" not in advisory
    args += ["--report-sha256", digest.upper()]
    assert main(args) == 0
    assert "matches the supplied SHA-256" in capsys.readouterr().out
    report.write_bytes(report.read_bytes().replace(b"failure", b"error"))
    assert main(args) == 1
    output = capsys.readouterr().out
    assert "2 test IDs and outcomes match" in output and "differs" in output
    assert "private" not in output and record.read_bytes() == original
    assert manifest.read_bytes() == prepared.combined


@pytest.mark.parametrize("old,new,counts", [
    (b"private", b"another", "1 missing, 1 extra, 0 changed"),
    (b"<failure/>", b"", "0 missing, 0 extra, 1 changed"),
    (b'<testcase name="y"><skipped/></testcase>', b"", "1 missing, 0 extra, 0 changed"),
])
def test_check_requires_the_complete_set_even_with_matching_digest(
    check_case, capsys, old, new, counts,
):
    _, _, args, manifest, report, _ = check_case
    report.write_bytes(report.read_bytes().replace(old, new))
    digest = sha256(report.read_bytes()).hexdigest()
    assert main([*args[:2], str(manifest), *args[2:], "--report-sha256", digest]) == 1
    output = capsys.readouterr().out
    assert counts in output and "private" not in output


@pytest.mark.parametrize("bad", ["head", "source", "reused", "unknown", "digest", "size", "raw"])
def test_check_rejects_ambiguous_or_invalid_inputs(check_case, capsys, bad):
    _, _, args, manifest, report, _ = check_case
    current = load_ci_status_manifest(manifest.read_bytes())
    selected = current.runs[-1]
    if bad == "head":
        selected.head_sha = "a" * 40
    elif bad == "source":
        selected.source_url = "https://github.com/constructed/export/issues/5"
    elif bad == "reused":
        selected.source_url = current.runs[0].source_url
    elif bad == "unknown":
        args[args.index("77/attempts/2")] = "77/attempts/3"
    elif bad == "digest":
        args += ["--report-sha256", "private"]
    elif bad == "size":
        report.write_bytes(b"x" * (MAX_CI_STATUS_BYTES + 1))
    else:
        report.write_bytes(b"<bad>private</bad>")
    manifest.write_bytes(current.model_dump_json().encode())
    with pytest.raises(SystemExit) as error:
        main([*args[:2], str(manifest), *args[2:]])
    result = capsys.readouterr()
    assert error.value.code == 2 and not result.out and "private" not in result.err


def test_run_check_keeps_name_hints_out_of_serialized_results(check_case):
    from scopeproof_core.reviews.ci_report_check import check_ci_report

    state, _, _, manifest, report, _ = check_case
    current = load_ci_status_manifest(manifest.read_bytes())
    run = current.runs[-1]
    result = check_ci_report(state.bundle, current, run.run_id, report.read_bytes())
    assert set(result.junit_name_sha256) == set(run.outcomes)
    assert "junit_name_sha256" not in result.model_dump()
    assert "junit_variants" not in result.model_dump()
    assert result.junit_title_lengths
    for key in ("junit_title_lengths", "junit_title_operators", "junit_uncertain_parameters"):
        assert key not in result.model_dump() and key not in repr(result)
    for digest in result.junit_name_sha256.values():
        assert digest not in repr(result) and digest not in result.model_dump_json()
    mismatch = check_ci_report(
        state.bundle, current, run.run_id, report.read_bytes(), expected_sha256="1" * 64,
    )
    assert not mismatch.matches and not mismatch.junit_name_sha256
    assert not mismatch.junit_title_lengths and not mismatch.junit_title_operators
    assert not mismatch.junit_uncertain_parameters
    with pytest.raises(ValueError, match="matching reports"):
        mismatch.fingerprint()
    assert result.fingerprint().junit


@pytest.mark.parametrize("saved", [False, True])
def test_opt_in_wording_check_only_shows_matching_saved_positions(
    check_case, tmp_path, capsys, saved,
):
    state, record, args, manifest, report, _ = check_case
    before = record.read_bytes()
    negative = '<testcase name="without_category_filter" file="private/path"/>'
    plain = '<testcase name="category_filter"/>'
    initial = _junit_attempt(state.bundle, 1, '<testcase name="never_category_filter"/>')
    current = _junit_attempt(state.bundle, 2, negative + plain)
    tests = _all_mappings(initial, current)["AC-01"]
    other, = [t for t in tests if "without" in t]
    prepared = prepare_ci_inputs(
        state.bundle, initial, current, expected_tests={"AC-01": tests, "AC-02": [other]},
    )
    if saved:
        pair = compare_ci_status(state.bundle, prepared.initial, prepared.combined)
        path = tmp_path / "pair.json"
        path.write_text(export_ci_continuation(pair), encoding="utf-8")
        args.extend(["--saved-comparison", str(path)])
    else:
        manifest.write_bytes(prepared.combined)
        args.insert(2, str(manifest))
    report.write_bytes(_junit_attempt(state.bundle, 2, plain + negative).payload)
    assert main(args) == 0
    assert "Check negation" not in capsys.readouterr().out
    args.append("--check-junit-wording")
    assert main(args) == 0
    output = capsys.readouterr().out
    assert f"AC-01 #{tests.index(other) + 1} · Check negation" in output
    assert output.count("Check negation") == 1 and "AC-02" not in output
    assert "Execution was not verified" in output and "cannot confirm" in output
    assert all(value not in output for value in ("category_filter", "private", "junit.", "never"))
    assert main([*args, "--report-sha256", "0" * 64]) == 1
    mismatch = capsys.readouterr().out
    assert "Check negation" not in mismatch and "Wording check skipped" in mismatch
    assert record.read_bytes() == before


def test_uncertain_parameter_warning_uses_only_current_checked_positions(check_case, capsys):
    state, record, args, manifest, report, _ = check_case
    original = record.read_bytes()
    current = _junit_attempt(
        state.bundle, 2, '<testcase name="module.private[category_filter]"/>',
    )
    first = _junit_attempt(state.bundle, 1, '<testcase name="category_filter"/>')
    prepared = prepare_ci_inputs(
        state.bundle, first, current, expected_tests=_all_mappings(first, current),
    )
    manifest.write_bytes(prepared.combined)
    args.insert(2, str(manifest))
    report.write_bytes(current.payload)
    assert main([*args, "--check-junit-wording"]) == 0
    result = capsys.readouterr().out
    assert "AC-01 #2 · Bracketed inputs" in result
    assert all(t not in result for t in ("category_filter", "private", "junit.", "AC-01 #1"))
    assert record.read_bytes() == original


@pytest.mark.parametrize("same_file", [False, True])
def test_cli_name_collisions_never_print_saved_case_ids_or_names(check_case, capsys, same_file):
    state, record, args, manifest, report, _ = check_case
    original = record.read_bytes()
    name = "without_private_category_filter"
    first = f'<testcase name="{name}" file="first.xml"/>'
    other = f'<testcase name="{name}" file="second.xml"/>'
    initial = _junit_attempt(state.bundle, 1, first)
    current = _junit_attempt(state.bundle, 2, (first if same_file else "") + other)
    links = _all_mappings(initial, current)
    prepared = prepare_ci_inputs(state.bundle, initial, current, expected_tests=links)
    manifest.write_bytes(prepared.combined)
    args.insert(2, str(manifest))
    report.write_bytes(current.payload)
    assert main([*args, "--check-junit-wording"]) == 0
    output = capsys.readouterr()
    assert not output.err
    assert not any(term in output.out for term in ("private", "junit.", "category_filter"))
    assert not any(test[-24:] in output.out for test in links["AC-01"])
    for test in _all_mappings(current)["AC-01"]:
        position = links["AC-01"].index(test) + 1
        assert f"AC-01 #{position} · 2 distinct IDs share this displayed name" in output.out
    assert output.out.count("Check negation") == (2 if same_file else 1)
    assert record.read_bytes() == original and manifest.read_bytes() == prepared.combined


def test_json_check_matches_source_but_never_confirms_links(check_case, capsys):
    state, _, args, manifest, report, _ = check_case
    links = {"AC-01": ["csv_header"], "AC-02": ["row_entitlement"], "AC-03": ["category_filter"]}
    pair = prepare_ci_inputs(state.bundle, INITIAL, TARGETED, expected_tests=links)
    manifest.write_bytes(pair.combined)
    args.insert(2, str(manifest))
    run = load_ci_status_manifest(pair.combined).runs[-1]
    args[args.index("77/attempts/2")] = run.run_id
    report.write_bytes(TARGETED.payload)
    assert main(args) == 0
    assert "Test links were not checked" in capsys.readouterr().out
    assert main([*args, "--check-junit-wording"]) == 0
    assert "Wording check skipped" in capsys.readouterr().out
    report.write_bytes(INITIAL.payload)
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2 and "source" in capsys.readouterr().err


@pytest.mark.parametrize("saved", [True, False])
def test_report_checks_respect_job_coordinates_across_inputs(tmp_path, capsys, saved):
    from tests.ci_comparison_fixture import job_check_inputs

    state, previous, current, first, other = job_check_inputs()
    record = JsonReviewStore(tmp_path / "reviews").save(state)
    before = record.read_bytes()

    def write(name, data):
        path = tmp_path / name
        path.write_bytes(data)
        return str(path)

    def inputs(prior):
        if saved:
            pair = compare_ci_status(state.bundle, prior, current)
            data = export_ci_continuation(pair).encode()
            return ["--saved-comparison", write("saved.json", data)]
        return [
            write("current.json", current), "--previous-manifest", write("previous.json", prior),
        ]

    def run(prior, run_id, report, export=False):
        args = [state.review.review_id, *inputs(prior), "--storage-dir", str(record.parent)]
        filename = write("report.json", report)
        if export:
            return main(["ci-snapshot", *args, "--run-report", run_id, filename,
                         "--output", str(tmp_path / "export.html")])
        return main(["check-ci-report", *args, "--run-id", run_id, "--report", filename])

    for export in (False, True):
        with pytest.raises(SystemExit) as error:
            run(previous, "header", first, export)
        assert error.value.code == 2 and "job 42" in capsys.readouterr().err
        assert not (tmp_path / "export.html").exists()
    assert run(previous, "filter", other) == 0
    compatible = job_check_inputs("77/attempts/1/job/42")[1]
    assert run(compatible, "header", first) == 0
    assert record.read_bytes() == before


def test_cli_rebuilds_prepared_html_only_with_the_matching_reports(check_case, tmp_path):
    from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html

    state, _, args, manifest, report, prepared = check_case
    pair = compare_ci_status(state.bundle, prepared.initial, prepared.combined)
    out = tmp_path / "grouped.html"
    previous = tmp_path / "before.json"
    previous.write_bytes(prepared.initial)
    first = tmp_path / "first.xml"
    case = _junit_attempt(state.bundle, 1, '<testcase name="x" file="private"/>')
    first.write_bytes(case.payload)
    command = [
        "ci-snapshot", args[1], str(manifest), *args[2:4], "--previous-manifest", str(previous),
        "--format", "grouped-html", "--output", str(out),
        "--run-report", "77/attempts/2", str(report),
        "--run-report", "77/attempts/1", str(first),
    ]
    assert main(command) == 0
    assert out.read_text() == export_ci_comparison_html(
        pair, group_by_requirement=True, report_fingerprints=prepared.report_fingerprints,
    )
    assert "private" not in out.read_text()
    out.unlink()
    with pytest.raises(SystemExit):
        main(command + command[-3:])
    assert not out.exists()
    report.write_bytes(first.read_bytes())
    with pytest.raises(SystemExit):
        main(command)
    assert not out.exists()


@pytest.mark.parametrize("option", ["too-many", "comparison-json", "changed-links"])
def test_run_reports_never_override_limits_or_other_source_hashes(check_case, tmp_path, option):
    state, _, args, manifest, report, _ = check_case
    out = tmp_path / ("pair.json" if option == "comparison-json" else "report.html")
    command = ["ci-snapshot", args[1], str(manifest), *args[2:4], "--output", str(out)]
    if option == "too-many":
        command += ["--run-report", "77/attempts/2", str(report)] * 6
    elif option == "comparison-json":
        command += ["--run-report", "77/attempts/2", str(report), "--format", option,
                    "--previous-manifest", str(manifest)]
    else:
        links = {
            "AC-01": ["csv_header"], "AC-02": ["row_entitlement"], "AC-03": ["category_filter"],
        }
        prepared = prepare_ci_inputs(state.bundle, INITIAL, None, expected_tests=links)
        manifest.write_bytes(prepared.combined)
        link = tmp_path / "links.json"
        link.write_bytes(INITIAL.payload)
        report.write_bytes(manifest.read_bytes())
        run = load_ci_status_manifest(manifest.read_bytes()).runs[0]
        command += ["--run-report", run.run_id, str(report), "--link-report", str(link)]
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2 and not out.exists()


@pytest.mark.parametrize("opaque", [False, True])
def test_recheck_binds_job_summary_to_saved_attempt_and_original_bytes(
    check_case, tmp_path, capsys, opaque,
):
    from scopeproof_core.importers.ci_attempt import prepare_junit_report

    state, record, args, manifest, report, _ = check_case
    before = record.read_bytes()
    current = load_ci_status_manifest(manifest.read_bytes())
    xml = report.read_bytes()
    attempt = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/2"
    if opaque:
        rebuilt = prepare_junit_report(xml, opaque_ids=True).encode()
        supplied = _junit_attempt(state.bundle, 2, "").model_copy(update={"payload": rebuilt})
        prepared = prepare_ci_inputs(
            state.bundle, supplied, None, expected_tests=_all_mappings(supplied),
        )
        current = load_ci_status_manifest(prepared.combined)
    saved = current.runs[-1]
    saved.source_url = attempt + ("/job/42" if opaque else "")
    manifest.write_text(current.model_dump_json())
    archive = tmp_path / "attempt.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("results.xml", xml)
    summary = tmp_path / "job.txt"
    zip_hash = sha256(archive.read_bytes()).hexdigest()
    xml_hash = sha256(xml).hexdigest()
    text = (
        f"PR head tested · {state.review.head_sha}\nAttempt · {attempt}\n"
        f"ZIP SHA-256 · sha256:{zip_hash}\nArtifact ID · 88\nJUnit XML SHA-256 · {xml_hash}"
    )
    summary.write_text(text)
    cmd = [*args[:2], str(manifest), *args[2:-1], str(archive), "--member", "results.xml",
           "--job-summary", str(summary)]
    if opaque:
        cmd += ["--opaque-ids", "--report-sha256", sha256(rebuilt).hexdigest()]
    assert main(cmd) == 0
    out = capsys.readouterr().out
    assert "Reported artifact #88" in out and "Execution was not verified" in out
    assert "ZIP matches" in out and "private" not in out and attempt not in out
    xml_warning = "original XML differs" if opaque else "file differs"
    for digest, message in ((zip_hash, "ZIP differs"), (xml_hash, xml_warning)):
        summary.write_text(text.replace(digest, "0" * 64))
        assert main(cmd) == 1
        mismatch = capsys.readouterr().out
        assert message in mismatch and "2 test IDs and outcomes match" in mismatch
    for bad in (
        text.replace("attempts/2", "attempts/1"), text.replace("runs/77", "runs/78"),
        text.replace(state.review.head_sha, "0" * 40), text.replace(attempt, "private"),
        text.rsplit("\n", 1)[0], "private" * 2000,
    ):
        summary.write_text(bad)
        with pytest.raises(SystemExit) as error:
            main(cmd)
        output = capsys.readouterr()
        assert error.value.code == 2 and not output.out and "private" not in output.err
    summary.write_text(text)
    for flag in ("--archive-sha256", "--original-xml-sha256" if opaque else "--report-sha256"):
        with pytest.raises(SystemExit) as error:
            main([*cmd, flag, "0" * 64])
        assert error.value.code == 2 and "conflict" in capsys.readouterr().err
    summary.write_bytes(b"private\xff")
    with pytest.raises(SystemExit) as error:
        main(cmd)
    assert error.value.code == 2 and "private" not in capsys.readouterr().err
    summary.write_text(text)
    saved.source_url = attempt.removesuffix("/attempts/2")
    manifest.write_text(current.model_dump_json())
    with pytest.raises(SystemExit) as error:
        main(cmd)
    assert error.value.code == 2 and record.read_bytes() == before


@pytest.mark.parametrize("marker", ["flakyError", "flakyFailure", "rerunError", "rerunFailure"])
def test_embedded_junit_retries_need_separate_reports_without_diagnostics(
    check_case, tmp_path, capsys, marker,
):
    _, record, args, manifest, report, _ = check_case
    before = record.read_bytes()
    body = "<failure/>" if marker.startswith("rerun") else ""
    report.write_text(
        '<testsuites><testsuite/><testsuite><testcase name="ok"/><testcase name="private">'
        f'{body}<{marker} message="private"><stackTrace>private</stackTrace></{marker}>'
        '</testcase></testsuite></testsuites>'
    )
    args.insert(2, str(manifest))
    output = tmp_path / "prepared.xml"
    for cmd in (
        args, ["prepare-junit-report", str(report), "--output", str(output)],
        ["prepare-junit-report", str(report), "--opaque-ids", "--output", str(output)],
    ):
        with pytest.raises(SystemExit) as error:
            main(cmd)
        result = capsys.readouterr()
        assert error.value.code == 2 and not result.out and "private" not in result.err
        assert "suite-0002-case-0002" in result.err and "separate reports" in result.err
        assert not output.exists() and record.read_bytes() == before


@pytest.mark.parametrize("second,outcome", [
    ("<failure/>", "failure"), ("<error/>", "error"), ("<skipped/>", "skipped"), ("", "passed"),
])
def test_duplicate_junit_identifies_both_rows_without_selecting_an_outcome(
    check_case, tmp_path, capsys, second, outcome,
):
    _, record, args, manifest, report, _ = check_case
    before = record.read_bytes()
    report.write_text(
        '<testsuites><testsuite name="private"><testcase name="first"/>'
        '<testcase name="private"/></testsuite><testsuite name="private">'
        f'<testcase name="private">{second}</testcase></testsuite></testsuites>'
    )
    args.insert(2, str(manifest))
    output = tmp_path / "prepared.xml"
    prepare = ["prepare-junit-report", str(report), "--output", str(output)]
    for cmd in (args, prepare, [*prepare, "--opaque-ids"]):
        with pytest.raises(SystemExit) as error:
            main(cmd)
        result = capsys.readouterr()
        assert error.value.code == 2 and not result.out and "private" not in result.err
        assert "suite-0001-case-0002 (passed)" in result.err
        assert f"suite-0002-case-0001 ({outcome})" in result.err
        assert "separate reports" in result.err
        assert not output.exists() and record.read_bytes() == before


def test_check_zip_keeps_archive_and_report_hashes_separate(check_case, tmp_path, capsys):
    _, record, args, manifest, report, _ = check_case
    original = record.read_bytes()
    archive = tmp_path / "download.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("a/check.xml", report.read_bytes())
        z.writestr("b/check.xml", report.read_bytes().replace(b"<failure/>", b""))
    cmd = [*args[:2], str(manifest), *args[2:-1], str(archive), "--member", "a/check.xml"]
    report_hash = sha256(report.read_bytes()).hexdigest()
    zip_hash = sha256(archive.read_bytes()).hexdigest()
    exact = [*cmd, "--report-sha256", report_hash, "--archive-sha256", "sha256:" + zip_hash]
    assert main(exact) == 0
    out = capsys.readouterr().out
    assert f"Archive SHA-256 · {zip_hash}" in out and f"Report SHA-256 · {report_hash}" in out
    assert "ZIP matches" in out and "Execution was not verified" in out
    assert main([*cmd, "--archive-sha256", report_hash]) == 1
    assert "ZIP differs" in capsys.readouterr().out
    assert main([*cmd, "--report-sha256", zip_hash]) == 1
    assert "differs from the supplied SHA-256" in capsys.readouterr().out
    assert main([*cmd[:-1], "b/check.xml"]) == 1
    assert "1 changed" in capsys.readouterr().out
    for bad in ([*cmd[:-1], "check.xml"], [*cmd, "--archive-sha256", "private"],
                [*cmd[:-2], "--archive-sha256", zip_hash]):
        with pytest.raises(SystemExit) as error:
            main(bad)
        assert error.value.code == 2
        output = capsys.readouterr()
        assert not output.out and "private" not in output.err
    assert record.read_bytes() == original
    assert sha256(archive.read_bytes()).hexdigest() == zip_hash
    assert not (tmp_path / "a").exists()


@pytest.mark.parametrize("opaque", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_receipt_for_a_pass_with_zero_assertions_keeps_the_original_warning(
    check_case, tmp_path, capsys, opaque, legacy,
):
    from scopeproof_core.importers.ci_artifact import prepare_junit_with_fingerprints

    state, record, args, manifest, report, _ = check_case
    before = record.read_bytes()
    attempt = _junit_attempt(
        state.bundle, 2, '<testcase name="privateCase" assertions="0"/>',
    )
    report.write_bytes(attempt.payload)
    xml, fingerprints = prepare_junit_with_fingerprints(attempt.payload, opaque_ids=opaque)
    if legacy:
        xml = xml.replace(' assertions="0"', "")
        fingerprints = fingerprints.model_copy(update={
            "report_sha256": sha256(xml.encode()).hexdigest(),
        })
    receipt = tmp_path / "receipt.json"
    receipt.write_text(fingerprints.model_dump_json())
    bound = attempt.model_copy(update={"payload": xml.encode()})
    current = prepare_ci_inputs(state.bundle, bound, None, expected_tests=_all_mappings(bound))
    manifest.write_bytes(current.combined)
    command = [*args[:2], str(manifest), *args[2:], "--preparation-receipt", str(receipt)]
    assert main(command) == 0
    output = capsys.readouterr().out
    assert "zero assertions" in output and "privateCase" not in output
    assert ("Earlier preparation" in output) == legacy
    from scopeproof_core.reviews.ci_report_check import check_ci_report
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest

    supplied = load_ci_status_manifest(current.combined)
    restored = check_ci_report(
        state.bundle, supplied, supplied.runs[0].run_id, report.read_bytes(),
        preparation_receipt=receipt.read_bytes(),
    ).fingerprint()
    test_id, = supplied.runs[0].outcomes
    assert restored.zero_assertion_digests == (sha256(test_id.encode()).hexdigest(),)
    assert "privateCase" not in restored.model_dump_json()
    assert fingerprints.report_sha256 in output and "Execution was not verified" in output
    report.write_bytes(attempt.payload.replace(b'assertions="0"', b'assertions="1"'))
    assert main(command) == 1
    assert "original XML differs" in capsys.readouterr().out
    assert record.read_bytes() == before


@pytest.mark.parametrize(("opaque", "zipped"), [(True, True), (False, False)])
def test_preparation_receipt_replays_the_original_input_without_manual_hashes(
    check_case, tmp_path, capsys, opaque, zipped,
):
    import json

    state, record, args, manifest, report, _ = check_case
    before = record.read_bytes()
    attempt = _junit_attempt(
        state.bundle, 2, '<testcase name="rows"><error>private</error></testcase>',
    )
    report.write_bytes(attempt.payload)
    supplied = [str(report)]
    if zipped:
        archive = tmp_path / "attempt.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("input.xml", report.read_bytes())
        supplied = [str(archive), "--member", "input.xml"]
    prepared = tmp_path / "prepared.xml"
    flags = ["--opaque-ids"] if opaque else []
    assert main(["prepare-junit-report", *supplied, "--output", str(prepared),
                 "--show-fingerprints", *flags]) == 0
    receipt = tmp_path / "receipt.json"
    raw = capsys.readouterr().out
    receipt.write_text(raw)
    fingerprints = json.loads(raw)
    bound = attempt.model_copy(update={"payload": prepared.read_bytes()})
    current = prepare_ci_inputs(state.bundle, bound, None, expected_tests=_all_mappings(bound))
    manifest.write_bytes(current.combined)
    cmd = [*args[:2], str(manifest), *args[2:-1], *supplied, "--preparation-receipt", str(receipt)]
    assert main(cmd) == 0
    output = capsys.readouterr().out
    assert "original XML matches" in output and "rebuilt XML matches" in output
    assert "Execution was not verified" in output and "private" not in output
    if zipped:
        assert "ZIP matches" in output
        with pytest.raises(SystemExit) as error:
            main([*args[:2], str(manifest), *args[2:], "--preparation-receipt", str(receipt)])
        assert error.value.code == 2 and "original ZIP" in capsys.readouterr().err
    for key in ("report_sha256", "original_xml_sha256", "archive_sha256"):
        if fingerprints[key] is not None:
            receipt.write_text(json.dumps({**fingerprints, key: "0" * 64}))
            assert main(cmd) == 1
            assert "differs" in capsys.readouterr().out
    for invalid in (
        raw.replace("{", '{"opaque_ids":true,'), raw.replace("{", '{"private":true,'),
        json.dumps({**fingerprints, "opaque_ids": 1}), raw[:-4], "private" * 1000,
    ):
        receipt.write_text(invalid)
        with pytest.raises(SystemExit) as error:
            main(cmd)
        response = capsys.readouterr()
        assert error.value.code == 2 and not response.out and "private" not in response.err
    receipt.write_text(raw)
    for flag in ("--report-sha256", "--original-xml-sha256"):
        with pytest.raises(SystemExit) as error:
            main([*cmd, flag, "0" * 64])
        assert error.value.code == 2 and "conflict" in capsys.readouterr().err
    assert record.read_bytes() == before and receipt.read_text() == raw


def test_rebuild_named_junit_preserves_two_distinct_hashes_and_readable_hints(
    check_case, tmp_path, capsys,
):
    from scopeproof_core.importers.ci_attempt import prepare_junit_report

    state, record, args, manifest, report, _ = check_case
    before = record.read_bytes()
    raw = _junit_attempt(
        state.bundle, 2, '<testcase name="rows"><failure>private message</failure></testcase>',
    )
    report.write_bytes(raw.payload)
    prepared = prepare_junit_report(raw.payload).encode()
    xml_hash = sha256(raw.payload).hexdigest()
    digest = sha256(prepared).hexdigest()
    current = prepare_ci_inputs(state.bundle, raw, None, expected_tests=_all_mappings(raw))
    manifest.write_bytes(current.combined)
    cmd = [*args[:2], str(manifest), *args[2:], "--report-sha256", digest]
    assert main(cmd) == 1 and "file differs" in capsys.readouterr().out
    check = [*cmd, "--rebuild-report", "--original-xml-sha256", xml_hash, "--check-junit-wording"]
    assert main(check) == 0
    result = capsys.readouterr().out
    assert "rebuilt XML matches" in result and "original XML matches" in result
    assert "JUnit name hints available for 1 of 1" in result and "private" not in result
    report.write_bytes(raw.payload.replace(b"private message", b"other private diagnostic"))
    assert main(check) == 1
    result = capsys.readouterr().out
    assert "rebuilt XML matches" in result and "original XML differs" in result
    assert "Wording check skipped" in result and "private" not in result
    with pytest.raises(SystemExit) as error:
        main([*check, "--opaque-ids"])
    assert error.value.code == 2 and record.read_bytes() == before
    assert {p.name for p in tmp_path.iterdir()} == {"reviews", manifest.name, report.name}


@pytest.mark.parametrize("zipped", [False, True])
def test_check_opaque_report_rebuilds_only_when_explicit(check_case, tmp_path, capsys, zipped):
    from scopeproof_core.importers.ci_attempt import prepare_junit_report

    state, record, args, manifest, report, _ = check_case
    original = record.read_bytes()
    attempt = _junit_attempt(state.bundle, 2, '<testcase name="private/path"><error/></testcase>')
    prepared = prepare_junit_report(attempt.payload, opaque_ids=True).encode()
    opaque = attempt.model_copy(update={"payload": prepared})
    inputs = prepare_ci_inputs(state.bundle, opaque, None, expected_tests=_all_mappings(opaque))
    manifest.write_bytes(inputs.combined)
    cmd = [*args[:2], str(manifest), *args[2:-1]]
    if zipped:
        archive = tmp_path / "download.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("test.xml", attempt.payload)
        cmd += [str(archive), "--member", "test.xml"]
    else:
        report.write_bytes(attempt.payload)
        cmd += [str(report)]
    with pytest.raises(SystemExit):
        main(cmd)
    assert "private" not in capsys.readouterr().err
    digest = sha256(prepared).hexdigest()
    assert main([*cmd, "--opaque-ids", "--report-sha256", digest]) == 0
    output = capsys.readouterr().out
    assert "Rebuilt opaque XML" in output and "private" not in output
    assert digest in output and "Execution was not verified" in output
    original_hash = sha256(attempt.payload).hexdigest()
    assert f"Original XML SHA-256 · {original_hash}" in output
    other = attempt.payload.replace(b"<error/>", b"<error>private diagnostic</error>")
    assert other != attempt.payload and prepare_junit_report(other, opaque_ids=True).encode() == (
        prepared
    )
    check = [*cmd, "--opaque-ids", "--report-sha256", digest, "--original-xml-sha256"]
    assert main([*check, sha256(other).hexdigest()]) == 1
    mismatch = capsys.readouterr().out
    assert "original XML differs" in mismatch and "rebuilt XML matches" in mismatch
    assert "private" not in mismatch
    assert main([*check, original_hash.upper()]) == 0
    assert "original XML matches" in capsys.readouterr().out
    for bad in ([*check, "private"], [*cmd, "--original-xml-sha256", original_hash]):
        with pytest.raises(SystemExit) as exc:
            main(bad)
        assert exc.value.code == 2 and "private" not in capsys.readouterr().err
    assert main([*cmd, "--opaque-ids", "--check-junit-wording"]) == 0
    hidden = capsys.readouterr().out
    assert "Wording check skipped" in hidden and "private" not in hidden
    assert main([*cmd, "--opaque-ids", "--report-sha256", sha256(attempt.payload).hexdigest()]) == 1
    assert "differs" in capsys.readouterr().out
    assert record.read_bytes() == original


def test_recheck_locates_changed_skipped_missing_and_extra_without_incoming_names(
    check_case, capsys,
):
    state, record, args, manifest, report, _ = check_case
    original = record.read_bytes()
    current = load_ci_status_manifest(manifest.read_bytes())
    x, y = current.expected_tests["AC-01"]
    current.expected_tests["AC-02"] = [y, x]
    manifest.write_text(current.model_dump_json())
    prior = manifest.read_bytes()
    raw = report.read_bytes().replace(b"<failure/>", b"").replace(
        b'<testcase name="y"><skipped/>', b'<testcase name="private_new"><failure/>',
    )
    report.write_bytes(raw)
    assert main([*args[:2], str(manifest), *args[2:]]) == 1
    output = capsys.readouterr().out
    assert "1 missing, 1 extra, 1 changed" in output
    assert "AC-01 #1, AC-02 #2 · Failed → Passed · XML case #1" in output
    assert "AC-01 #2, AC-02 #1 · Explicitly skipped → No result" in output
    assert "No saved mapping · No result → Failed · XML case #2" in output
    assert "private" not in output and "junit." not in output
    assert manifest.read_bytes() == prior and record.read_bytes() == original
    assert state.bundle.review.head_sha == current.runs[1].head_sha


def test_json_recheck_uses_saved_assignments_for_tests_absent_from_selected_run(
    check_case, capsys,
):
    from scopeproof_core.reviews.ci_report_check import check_ci_report

    state, _, args, manifest, report, _ = check_case
    current = load_ci_status_manifest(manifest.read_bytes())
    saved = current.runs[-1]
    current.expected_tests["AC-02"] = ["omitted"]
    manifest.write_text(current.model_dump_json())
    replacement = current.model_copy(deep=True)
    replacement.runs = [replacement.runs[-1]]
    replacement.expected_tests["AC-03"] = replacement.expected_tests.pop("AC-02")
    replacement.runs[0].outcomes["omitted"] = "skipped"
    raw = replacement.model_dump_json().encode()
    report.write_bytes(raw)
    assert main([*args[:2], str(manifest), *args[2:]]) == 1
    output = capsys.readouterr().out
    assert "AC-02 #1 · No result → Explicitly skipped" in output
    assert "AC-03" not in output and "XML case" not in output
    result = check_ci_report(state.bundle, current, saved.run_id, raw)
    assert result.extra == len(result.differences) == 1
    assert "differences" not in result.model_dump()
    assert "omitted" not in result.model_dump_json()


def test_reattachment_targets_distinguish_other_commits_and_ambiguous_sources():
    from scopeproof_core.reviews.ci_report_check import report_targets
    from tests.ci_comparison_fixture import ci_comparison_inputs

    state, manifest, *_ = ci_comparison_inputs()
    stale, current = manifest.runs
    manifest.runs.extend([
        current.model_copy(update={"run_id": "extra"}),
        current.model_copy(update={
            "run_id": "empty", "source_url": "https://ci.example.org/other", "outcomes": {},
        }),
    ])
    original = manifest.model_dump_json()
    targets = report_targets(state.bundle, manifest)
    assert [row.run_id for row in targets] == [stale.run_id, current.run_id, "extra", "empty"]
    assert "Other commit" in targets[0].problem
    assert "same source link" in targets[1].problem == targets[2].problem
    assert targets[1].test_count == len(current.outcomes)
    assert targets[1].criteria == ("AC-01", "AC-02", "AC-03")
    assert targets[3].problem == "No reported results"
    assert "ci.example.org" not in repr(targets)
    assert manifest.model_dump_json() == original
    manifest.criteria_sha256 = "a" * 64
    with pytest.raises(ValueError):
        report_targets(state.bundle, manifest)


@pytest.mark.parametrize("saved", [True, False])
def test_list_ci_runs_uses_current_mappings_without_attaching_reports(tmp_path, capsys, saved):
    from tests.ci_comparison_fixture import job_check_inputs

    state, previous, current, *_ = job_check_inputs()
    record = JsonReviewStore(tmp_path / "reviews").save(state)
    original = record.read_bytes()
    args = ["list-ci-runs", state.review.review_id]
    if saved:
        pair = compare_ci_status(state.bundle, previous, current)
        path = tmp_path / "pair.json"
        path.write_text(export_ci_continuation(pair))
        args.extend(["--saved-comparison", str(path)])
    else:
        path, prior = tmp_path / "now.json", tmp_path / "before.json"
        path.write_bytes(current)
        prior.write_bytes(previous)
        args.extend([str(path), "--previous-manifest", str(prior)])
    before = path.read_bytes()
    args.extend(["--storage-dir", str(record.parent)])
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "No report checked" in output and state.review.head_sha in output
    assert "Run ID · header" in output and "job 42" in output
    assert "Run ID · filter" in output and "Job 43" in output
    assert "csv_header" not in output and "category_filter" not in output
    assert "https://" not in output and "passed" not in output.lower()
    assert main([*args, "--criterion", "AC-01"]) == 0
    selected = capsys.readouterr().out
    assert "Run ID · filter" in selected and "AC-01" in selected and "Choose a report" in selected
    assert "header" not in selected and "job 42" not in selected
    assert main([*args, "--criterion", "AC-02"]) == 0
    empty = capsys.readouterr().out
    assert "No supplied runs" in empty and "Run ID ·" not in empty
    assert path.read_bytes() == before and record.read_bytes() == original


@pytest.mark.parametrize("saved", [True, False])
def test_previous_report_selection_keeps_inputs_and_mappings_separate(
    check_case, tmp_path, capsys, saved,
):
    state, record, _, current, report, _ = check_case
    failed = _junit_attempt(
        state.bundle, 1, '<testcase name="without_category_filter"><failure/></testcase>',
    )
    passed = _junit_attempt(state.bundle, 2, '<testcase name="other"/>')
    prepared = prepare_ci_inputs(
        state.bundle, failed, passed, expected_tests=_all_mappings(failed, passed),
    )
    before = load_ci_status_manifest(prepared.initial)
    after = load_ci_status_manifest(prepared.combined)
    # Same run ID, updated outcomes and a different assignment in the new input.
    after.runs[0].outcomes = dict.fromkeys(before.runs[0].outcomes, "passed")
    after.expected_tests = {"AC-02": after.expected_tests["AC-01"]}
    previous = tmp_path / "before.json"
    previous.write_bytes(prepared.initial)
    current.write_text(after.model_dump_json())
    report.write_bytes(failed.payload)
    args = [state.review.review_id]
    if saved:
        pair = compare_ci_status(state.bundle, previous.read_bytes(), current.read_bytes())
        path = tmp_path / "pair.json"
        path.write_text(export_ci_continuation(pair))
        args.extend(["--saved-comparison", str(path)])
    else:
        args.extend([str(current), "--previous-manifest", str(previous)])
    args.extend(["--storage-dir", str(record.parent)])
    original = {f: f.read_bytes() for f in (record, report, previous, current)}
    if saved:
        original[path] = path.read_bytes()
    side = ["--input", "previous"]
    assert main(["list-ci-runs", *args, *side, "--criterion", "AC-01"]) == 0
    listing = capsys.readouterr().out
    assert "Previous input" in listing and "77/attempts/1" in listing
    assert "77/attempts/2" not in listing and "AC-02" not in listing
    check = ["check-ci-report", *args, "--run-id", "77/attempts/1", "--report", str(report)]
    assert main([*check, *side, "--check-junit-wording"]) == 0
    text = capsys.readouterr().out
    test_id, = before.runs[0].outcomes
    position = before.expected_tests["AC-01"].index(test_id) + 1
    assert "Previous input" in text and f"AC-01 #{position} · Check negation" in text
    assert "Execution was not verified" in text and "category_filter" not in text
    assert main(check) == 1
    current_text = capsys.readouterr().out
    assert "Current input" in current_text and "AC-02 #" in current_text
    assert main([*check, "--input", "current"]) == 1
    assert capsys.readouterr().out == current_text
    assert all(f.read_bytes() == data for f, data in original.items())


def test_previous_input_needs_a_pair_and_preserves_source_direction(tmp_path, capsys):
    from tests.ci_comparison_fixture import job_check_inputs

    state, previous, current, *_ = job_check_inputs()
    record = JsonReviewStore(tmp_path / "reviews").save(state)
    prior, now = tmp_path / "prior.json", tmp_path / "now.json"
    prior.write_bytes(previous)
    now.write_bytes(current)
    args = [state.review.review_id, str(now), "--storage-dir", str(record.parent),
            "--input", "previous"]
    both = ["--previous-manifest", str(prior)]
    for command in (["list-ci-runs", *args],
                    ["check-ci-report", *args, "--run-id", "header", "--report", str(prior)]):
        with pytest.raises(SystemExit) as error:
            main(command)
        output = capsys.readouterr()
        assert error.value.code == 2 and "requires" in output.err and not output.out
        if command[0] == "list-ci-runs":
            assert main([*command, *both]) == 0
            text = capsys.readouterr().out
            assert "filter" not in text
        else:
            with pytest.raises(SystemExit):
                main([*command, *both])
            text = capsys.readouterr().err
        assert "job 42" in text and "Previous · run 76" in text and "Current · run 77" in text


def test_missing_actions_attempts_use_only_the_selected_input_and_reviewed_commit(tmp_path, capsys):
    state, manifest, *_ = ci_comparison_inputs()
    record = JsonReviewStore(tmp_path / "reviews").save(state)
    before = record.read_bytes()

    def attempt(number, *, old=False):
        return manifest.runs[-1].model_copy(update={
            "run_id": f"job-{number}",
            "source_url": f"https://github.com/{manifest.repository}/actions/runs/77/attempts/"
                          f"{number}/job/{number + 10}",
            "head_sha": "f" * 40 if old else state.review.head_sha,
            "outcomes": {"csv_header": "passed"},
        })

    def make(*runs):
        return manifest.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one, two, three = attempt(1), attempt(2), attempt(3)
    old = make(one, attempt(2, old=True), three, attempt(2000000000))
    current = make(one, two, three)
    path = tmp_path / "pair.json"
    path.write_text(export_ci_continuation(compare_ci_status(state.bundle, old, current)))
    args = ["list-ci-runs", state.review.review_id, "--saved-comparison", str(path),
            "--storage-dir", str(record.parent), "--missing-attempts"]
    assert main(args) == 0
    assert "No numbered GitHub Actions gaps" in capsys.readouterr().out
    assert main([*args, "--input", "previous", "--criterion", "AC-03"]) == 0
    result = capsys.readouterr().out
    assert "Run 77 · Missing attempt 2" in result and "AC-03" in result
    assert "4 through 1999999999" in result and len(result) < 1200
    assert "passed" not in result and "csv_header" not in result
    assert main([*args, "--input", "previous", "--criterion", "AC-02"]) == 0
    assert "No numbered GitHub Actions gaps" in capsys.readouterr().out
    assert record.read_bytes() == before


def test_list_ci_runs_separates_other_commits_and_unknown_criteria(tmp_path, capsys):
    state, manifest, _, previous, _ = ci_comparison_inputs()
    record = JsonReviewStore(tmp_path / "reviews").save(state)
    path = tmp_path / "input.json"
    path.write_bytes(previous)
    args = ["list-ci-runs", state.review.review_id, str(path), "--storage-dir", str(record.parent)]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "Other commit" in output and manifest.runs[0].head_sha in output
    assert output.count("Choose a report") == 1
    with pytest.raises(SystemExit) as unknown:
        main([*args, "--criterion", "AC-999"])
    assert unknown.value.code == 2
    captured = capsys.readouterr()
    assert "confirmed requirement" in captured.err and not captured.out
    with pytest.raises(SystemExit) as mixed:
        main([*args, "--report", "private.xml"])
    assert mixed.value.code == 2
    assert path.read_bytes() == previous
