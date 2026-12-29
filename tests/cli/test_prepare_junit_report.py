"""Prepare report-only JUnit locally without granting evidence or writing a review."""

import json
import os
import re
import subprocess
from hashlib import sha256
from zipfile import ZipFile

import pytest

from scopeproof_core.cli import main
from scopeproof_core.importers.ci_attempt import parse_ci_attempt, prepare_junit_report
from scopeproof_core.importers.junit import parse_junit_artifact
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES

_RAW = (
    b'<testsuites name="backend"><testsuite name="csv" hostname="private-host">'
    b'<testcase name="rows"/><testcase name="filter"><failure>private</failure></testcase>'
    b'<testcase name="header"><skipped message="private"/></testcase>'
    b'<testcase name="total"><error>private</error></testcase>'
    b'<system-out>private</system-out></testsuite></testsuites>'
)


@pytest.mark.parametrize("opaque", [False, True])
@pytest.mark.parametrize("attribute,marker,warn", [
    (' assertions="0"', "", True), (' assertions=" 00 "', "", True),
    (' assertions="1"', "", False), ("", "", False),
    (' assertions="private"', "", False), (' assertions="0"', "<skipped/>", False),
    (' assertions="0"', "<failure/>", False), (' assertions="0"', "<error/>", False),
])
def test_only_explicit_zero_assertions_on_a_pass_survive_preparation(
    opaque, attribute, marker, warn,
):
    raw = (
        f'<testsuite name="suite"><testcase name="example"{attribute}>'
        f'{marker}<system-out>private</system-out></testcase></testsuite>'
    ).encode()
    original = parse_ci_attempt(raw)
    output = prepare_junit_report(raw, opaque_ids=opaque).encode()
    assert (b'assertions="0"' in output) == warn
    assert b"private" not in output
    control = prepare_junit_report(raw.replace(attribute.encode(), b""), opaque_ids=opaque)
    result = parse_ci_attempt(output)
    assert result.outcomes == parse_ci_attempt(control.encode()).outcomes
    assert list(result.outcomes.values()) == list(original.outcomes.values())
    for parsed in (original, result):
        assert any("zero assertions" in w for w in parsed.warnings) == warn
    assert prepare_junit_report(output).encode() == output


@pytest.mark.parametrize(("code", "marker", "accepted"), [
    ("0", "", True), ("0", "<skipped/>", True),
    ("1", "<failure/>", True), ("1", "<error/>", True),
    ("1", "", False), ("1", "<skipped/>", False),
    ("0", "<failure/>", False), ("0", "<error/>", False),
    ("2", "<error/>", False), ("5", "", False),
])
@pytest.mark.parametrize("archive", [False, True])
def test_pytest_status_must_agree_with_the_prepared_report(
    tmp_path, capsys, code, marker, accepted, archive,
):
    raw = (
        '<testsuite><testcase name="first"/>'
        f'<testcase name="private_second">{marker}</testcase></testsuite>'
    ).encode()
    source = tmp_path / ("run.zip" if archive else "run.xml")
    output = tmp_path / "prepared.xml"
    args = [
        "prepare-junit-report", str(source), "--output", str(output),
        "--pytest-exit-code", code, "--show-fingerprints",
    ]
    if archive:
        with ZipFile(source, "w") as data:
            data.writestr("run.xml", raw)
        args.extend(["--member", "run.xml", "--opaque-ids"])
    else:
        source.write_bytes(raw)
    before = source.read_bytes()
    if accepted:
        assert main(args) == 0
        report = output.read_bytes()
        assert report == prepare_junit_report(raw, opaque_ids=archive).encode()
        receipt = json.loads(capsys.readouterr().out)
        assert receipt["report_sha256"] == sha256(report).hexdigest()
    else:
        with pytest.raises(SystemExit) as error:
            main(args)
        captured = capsys.readouterr()
        assert error.value.code == 2 and not output.exists() and not captured.out
        assert "private_second" not in captured.err
        if code in {"0", "1"}:
            assert "pytest exit code" in captured.err and "JUnit" in captured.err
    assert source.read_bytes() == before


def test_report_command_matches_the_existing_script_without_touching_inputs(tmp_path, capsys):
    from scripts.prepare_junit_report import prepare_report

    source, output = tmp_path / "raw.xml", tmp_path / "results.xml"
    source.write_bytes(_RAW)
    command = ["prepare-junit-report", str(source), "--output", str(output)]
    assert main(command) == 0
    report = output.read_bytes()
    assert b"private" not in report and b"<error" in report
    assert parse_ci_attempt(report).outcomes == parse_ci_attempt(_RAW).outcomes
    script_output = tmp_path / "script.xml"
    prepare_report(source, script_output)
    assert script_output.read_bytes() == report
    output.write_bytes(b"existing")
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2 and output.read_bytes() == b"existing"
    assert source.read_bytes() == _RAW
    assert "private" not in capsys.readouterr().err


@pytest.mark.parametrize("payload", [
    b'<testsuite><testcase name="ok" file="private.py"/></testsuite>',
    b'<testsuite><testcase name="ok">FAILED private</testcase></testsuite>',
    b'{"private":true}', b"x" * (MAX_CI_STATUS_BYTES + 1),
])
def test_report_command_rejects_ambiguous_or_oversized_input_without_output(
    tmp_path, payload, capsys,
):
    source, output = tmp_path / "untrusted.xml", tmp_path / "results.xml"
    source.write_bytes(payload)
    with pytest.raises(SystemExit) as error:
        main(["prepare-junit-report", str(source), "--output", str(output)])
    assert error.value.code == 2 and not output.exists()
    message = capsys.readouterr().err
    assert "invalid choice" not in message and "private" not in message
    assert source.read_bytes() == payload


def test_installed_report_command_works_without_a_source_checkout(tmp_path):
    interpreter = os.environ.get("SCOPEPROOF_INSTALLED_PYTHON")
    if not interpreter:
        pytest.skip("requires an installed development wheel")
    (tmp_path / "input.xml").write_bytes(_RAW)
    result = subprocess.run(
        [interpreter, "-I", "-B", "-m", "scopeproof_core.cli", "prepare-junit-report",
         "input.xml", "--output", "results.xml"],
        cwd=tmp_path, capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert b"private" not in result.stdout + result.stderr
    report = (tmp_path / "results.xml").read_bytes()
    assert b"private" not in report
    assert parse_ci_attempt(report).outcomes == parse_ci_attempt(_RAW).outcomes
    assert {p.name for p in tmp_path.iterdir()} == {"input.xml", "results.xml"}


_OPAQUE = (
    b'<testsuites name="private-project"><testsuite name="private/path" package="private">'
    b'<testcase file="private-a" classname="private/class" name="private/url"/>'
    b'<testcase file="private-b" classname="private/class" name="private/url">'
    b'<failure message="private">private</failure></testcase>'
    b'<testcase name="secret"><skipped/></testcase><testcase name="oops"><error/></testcase>'
    b'<system-out>private</system-out></testsuite></testsuites>'
)


def test_opaque_report_requires_opt_in_and_keeps_each_distinct_result(tmp_path, capsys):
    source, output = tmp_path / "raw.xml", tmp_path / "out.xml"
    source.write_bytes(_OPAQUE)
    with pytest.raises(ValueError, match="redacted"):
        prepare_junit_report(_OPAQUE)
    with pytest.raises(ValueError, match="redacted"):
        parse_ci_attempt(_OPAQUE)
    cmd = ["prepare-junit-report", str(source), "--opaque-ids", "--output", str(output)]
    assert main(cmd) == 0
    report = output.read_bytes()
    assert source.read_bytes() == _OPAQUE
    assert not any(x in report for x in (b"private", b"secret", b"oops", b"file=", b"classname="))
    assert "private" not in capsys.readouterr().err
    cases = parse_junit_artifact(report).suites[0].test_cases
    assert [c.status.value for c in cases] == ["passed", "failure", "skipped", "error"]
    assert all(re.fullmatch(r"scopeproof_opaque_[a-f0-9]{64}", c.test_name) for c in cases)
    attempt = parse_ci_attempt(report)
    assert list(attempt.outcomes.values()) == ["passed", "failed", "skipped", "failed"]
    assert not attempt.suggested_mappings and not attempt.junit_name_sha256
    assert attempt.head_sha is None and attempt.run_id is None
    assert any("opaque" in msg for msg in attempt.warnings)
    assert prepare_junit_report(_OPAQUE, opaque_ids=True).encode() == report


def test_opaque_ids_follow_source_across_order_and_outcome_changes():
    def outcomes(raw):
        return parse_ci_attempt(prepare_junit_report(raw, opaque_ids=True).encode()).outcomes

    first = b'<testcase name="a/b" file="one"/>'
    second = b'<testcase name="a/b" file="two"/>'
    template = b'<testsuite name="path/to">%s</testsuite>'
    a, b = outcomes(template % (first + second))
    assert outcomes(template % (second + first.replace(b"/>", b"><error/></testcase>"))) == {
        b: "passed", a: "failed",
    }
    assert a not in outcomes(template.replace(b"path/to", b"path/two") % first)
    assert a not in outcomes(template % first.replace(b"a/b", b"a/c"))


@pytest.mark.parametrize("payload", [
    _OPAQUE.replace(b"private-b", b"private-a"),
    _OPAQUE.replace(b"<testsuite ", b'<testsuite tests="5" '),
    _OPAQUE.replace(b"<error/>", b"<error/><failure/>"),
    _OPAQUE.replace(b"secret", b" "),
    _OPAQUE + b" " * MAX_CI_STATUS_BYTES,
    b'<testsuite>' + b'<testcase name="a"/>' * 513 + b'</testsuite>',
    b'<!DOCTYPE x>' + _OPAQUE, b"{}",
])
def test_opaque_preparation_rejects_ambiguous_and_invalid_inputs(payload):
    with pytest.raises(ValueError) as error:
        prepare_junit_report(payload, opaque_ids=True)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("zipped", [False, True])
def test_original_xml_is_distinct_from_prepared_xml_even_when_only_diagnostics_changed(
    tmp_path, capsys, zipped,
):
    source = tmp_path / ("private.zip" if zipped else "private.xml")
    receipts = []
    changed = _OPAQUE.replace(b">private</failure>", b">other diagnostics</failure>")
    for index, xml in enumerate((_OPAQUE, changed)):
        target = tmp_path / f"clean-{index}.xml"
        command = ["prepare-junit-report", str(source), "--opaque-ids", "--output", str(target)]
        if zipped:
            with ZipFile(source, "w") as archive:
                archive.writestr("private/selected.xml", xml)
            command.extend(["--member", "private/selected.xml"])
        else:
            source.write_bytes(xml)
        command.append("--show-fingerprints")
        assert main(command) == 0
        captured = capsys.readouterr()
        assert not captured.err and "private" not in captured.out
        receipt = json.loads(captured.out)
        assert receipt == {
            "archive_sha256": sha256(source.read_bytes()).hexdigest() if zipped else None,
            "original_xml_sha256": sha256(xml).hexdigest(),
            "report_sha256": sha256(target.read_bytes()).hexdigest(),
            "opaque_ids": True,
        }
        receipts.append(receipt)
        with pytest.raises(SystemExit):
            main(command)
        assert not capsys.readouterr().out
    assert receipts[0]["report_sha256"] == receipts[1]["report_sha256"]
    assert receipts[0]["original_xml_sha256"] != receipts[1]["original_xml_sha256"]


@pytest.mark.parametrize("zipped", [True, False])
@pytest.mark.parametrize("opaque", [True, False])
def test_pin_original_xml_before_preparing_a_report(tmp_path, capsys, zipped, opaque):
    source = tmp_path / ("report.zip" if zipped else "report.xml")
    output = tmp_path / "out.xml"
    command = ["prepare-junit-report", str(source), "--output", str(output), "--show-fingerprints"]
    if opaque:
        command.append("--opaque-ids")
    if zipped:
        with ZipFile(source, "w") as archive:
            archive.writestr("chosen.xml", _RAW)
        command.extend(["--member", "chosen.xml", "--archive-sha256",
                        sha256(source.read_bytes()).hexdigest()])
    else:
        source.write_bytes(_RAW)
    before = source.read_bytes()
    other = _RAW.replace(b"private-host", b"changed-host")
    assert prepare_junit_report(other, opaque_ids=opaque) == prepare_junit_report(
        _RAW, opaque_ids=opaque,
    )
    command.append("--original-xml-sha256")
    for wrong in ("private-input", sha256(other).hexdigest()):
        with pytest.raises(SystemExit) as exc:
            main([*command, wrong])
        captured = capsys.readouterr()
        assert exc.value.code == 2 and not output.exists() and not captured.out
        assert "original XML SHA-256" in captured.err and "private" not in captured.err
    expected = sha256(_RAW).hexdigest()
    assert main([*command, expected.upper()]) == 0
    assert json.loads(capsys.readouterr().out)["original_xml_sha256"] == expected
    assert output.read_text() == prepare_junit_report(_RAW, opaque_ids=opaque)
    assert source.read_bytes() == before


def test_filter_candidates_by_original_xml_digest_without_selecting_or_extracting(tmp_path, capsys):
    from scopeproof_core.importers.ci_artifact import CIArtifactPreview

    source = tmp_path / "artifact.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("first/results.xml", _RAW)
        archive.writestr("other/private.xml", _OPAQUE)
        archive.writestr("identical.json", _RAW)
        archive.writestr("second/results.XML", _RAW)
    data = source.read_bytes()
    cmd = ["inspect-ci-artifact", str(source), "--archive-sha256", sha256(data).hexdigest(),
           "--original-xml-sha256"]
    expected = sha256(_RAW).hexdigest()
    assert main([*cmd, expected.upper()]) == 0
    result = CIArtifactPreview.model_validate_json(capsys.readouterr().out)
    assert result.members == ("first/results.xml", "second/results.XML")
    assert result.original_xml_sha256 == expected
    assert result.archive_sha256 == sha256(data).hexdigest()
    for bad in ("0" * 64, "private"):
        with pytest.raises(SystemExit) as exc:
            main([*cmd, bad])
        captured = capsys.readouterr()
        assert exc.value.code == 2 and not captured.out and "private" not in captured.err
    assert set(tmp_path.iterdir()) == {source} and source.read_bytes() == data


@pytest.mark.parametrize("kind", ["json", "xml"])
def test_locate_report_bytes_from_html_without_claiming_original_xml(tmp_path, capsys, kind):
    from scopeproof_core.importers.ci_artifact import CIArtifactPreview, inspect_ci_artifact

    source = tmp_path / "artifact.zip"
    prepared = prepare_junit_report(_RAW).encode()
    report = prepared if kind == "xml" else b'{"runs": []}\n'
    with ZipFile(source, "w") as archive:
        archive.writestr(f"first/report.{kind}", report)
        archive.writestr("other/private.xml", _RAW)
        archive.writestr(f"other/report.{kind}", report + b"\n")
        archive.writestr("wrong.json" if kind == "xml" else "wrong.xml", report)
        archive.writestr(f"second/report.{kind.upper()}", report)
    raw = source.read_bytes()
    expected = sha256(report).hexdigest()
    digest = sha256(raw).hexdigest()
    cmd = ["inspect-ci-artifact", str(source), "--archive-sha256", digest, "--report-sha256"]
    assert main([*cmd, expected.upper()]) == 0
    output = capsys.readouterr().out
    result = CIArtifactPreview.model_validate_json(output)
    assert result.members == (f"first/report.{kind}", f"second/report.{kind.upper()}")
    assert result.archive_sha256 == digest and result.report_sha256 == expected
    assert result.original_xml_sha256 is None and "original_xml_sha256" not in output
    with pytest.raises(ValueError, match="either"):
        CIArtifactPreview.model_validate_json(json.dumps({
            **json.loads(output), "original_xml_sha256": expected,
        }))
    assert "private" not in output and "runs" not in output
    for flags in (["0" * 64], ["private"], [expected, "--original-xml-sha256", expected]):
        with pytest.raises(SystemExit) as exc:
            main([*cmd, *flags])
        captured = capsys.readouterr()
        assert exc.value.code == 2 and not captured.out and "private" not in captured.err
    with pytest.raises(ValueError, match="either"):
        inspect_ci_artifact(
            raw, expected_original_xml_sha256=expected, expected_report_sha256=expected,
        )
    assert set(tmp_path.iterdir()) == {source} and source.read_bytes() == raw


@pytest.mark.parametrize("from_zip", [False, True])
def test_inspect_with_workbench_receipt_locates_original_without_assuming_replay(
    tmp_path, capsys, from_zip,
):
    from scopeproof_core.importers.ci_artifact import (
        CIArtifactPreview,
        prepare_junit_with_fingerprints,
    )

    source, receipt = tmp_path / "input.zip", tmp_path / "local.json"
    changed = _RAW.replace(b">private<", b">updated<")
    assert changed != _RAW and prepare_junit_report(changed) == prepare_junit_report(_RAW)
    with ZipFile(source, "w") as archive:
        archive.writestr("job.xml", _RAW)
        archive.writestr("different.xml", changed)
        archive.writestr("copy.xml", _RAW)
    raw = source.read_bytes()
    _, pins = prepare_junit_with_fingerprints(
        raw if from_zip else _RAW, member="job.xml" if from_zip else None, opaque_ids=True,
    )
    saved = pins.model_dump_json(indent=2)
    receipt.write_text(saved)
    digest = sha256(raw).hexdigest()
    cmd = ["inspect-ci-artifact", str(source), "--preparation-receipt", str(receipt)]
    for args in [cmd, [*cmd, "--archive-sha256", "sha256:" + digest.upper()]]:
        assert main(args) == 0
        output = capsys.readouterr().out
        listed = CIArtifactPreview.model_validate_json(output)
        assert listed.members == ("job.xml", "copy.xml") and listed.archive_sha256 == digest
        assert listed.original_xml_sha256 == pins.original_xml_sha256
        assert listed.report_sha256 is None and pins.report_sha256 not in output
        assert receipt.read_text() == saved and source.read_bytes() == raw

    def rejected(args):
        with pytest.raises(SystemExit) as exc:
            main(args)
        response = capsys.readouterr()
        assert exc.value.code == 2 and not response.out and "private" not in response.err
        assert "job.xml" not in response.err
        return response.err

    rejected([*cmd, "--archive-sha256", "0" * 64])
    rejected([*cmd, "--report-sha256", pins.report_sha256])
    for bad in ('{"private":true}', "private" * 400, saved.replace("{", '{"opaque_ids":false,')):
        receipt.write_text(bad)
        rejected(cmd)
    receipt.write_text(saved)
    if from_zip:
        with ZipFile(source, "a") as archive:
            archive.writestr("another.xml", _RAW)
        assert "ZIP" in rejected(cmd)
    assert set(tmp_path.iterdir()) == {source, receipt}


def test_inspect_candidates_and_pin_the_download_before_selecting_one_member(tmp_path, capsys):
    from scopeproof_core.importers.ci_artifact import CIArtifactPreview

    source, output = tmp_path / "artifact.zip", tmp_path / "out.xml"
    member = "Linux runner/test.xml"
    with ZipFile(source, "w") as archive:
        archive.writestr(member, _RAW)
        archive.writestr("other/test.xml", _OPAQUE)
        archive.writestr("other/untested.json", b"private invalid content")
    data = source.read_bytes()
    digest = sha256(data).hexdigest()
    inspect = ["inspect-ci-artifact", str(source)]
    pin = ["--archive-sha256", "sha256:" + digest.upper()]
    for flags in ([], pin):
        assert main([*inspect, *flags]) == 0
        captured = capsys.readouterr()
        assert not captured.err and "private" not in captured.out
        assert set(json.loads(captured.out)) == {"archive_sha256", "members"}
        preview = CIArtifactPreview.model_validate_json(captured.out)
        assert preview.archive_sha256 == digest
        assert preview.members == (member, "other/test.xml", "other/untested.json")
    assert set(tmp_path.iterdir()) == {source} and source.read_bytes() == data
    prepare = ["prepare-junit-report", str(source), "--member", member, "--output", str(output)]
    with ZipFile(source, "a") as archive:
        archive.writestr("extra.xml", _RAW)
    for command in (inspect, prepare, [*prepare, "--opaque-ids"]):
        with pytest.raises(SystemExit) as exc:
            main([*command, *pin])
        captured = capsys.readouterr()
        assert exc.value.code == 2 and not captured.out and not output.exists()
        assert "archive SHA-256 does not match" in captured.err
        assert "private" not in captured.err and member not in captured.err
    source.write_bytes(data)
    assert main([*prepare, *pin]) == 0
    assert output.read_text() == prepare_junit_report(_RAW)
    assert set(tmp_path.iterdir()) == {source, output} and source.read_bytes() == data


def test_invalid_zip_inspection_never_lists_partial_candidates_or_reads_raw_xml(tmp_path, capsys):
    archive = tmp_path / "archive.zip"
    raw, output = tmp_path / "source.xml", tmp_path / "new.xml"
    raw.write_bytes(_RAW)
    with ZipFile(archive, "w") as source:
        source.writestr("private-first.xml", _RAW)
        source.writestr("../private-second.xml", _RAW)
    inspect = ["inspect-ci-artifact", str(archive)]
    for option in ("--original-xml-sha256", "--report-sha256"):
        with pytest.raises(SystemExit) as exc:
            main([*inspect, option, sha256(_RAW).hexdigest()])
        captured = capsys.readouterr()
        assert exc.value.code == 2 and "simple relative paths" in captured.err
        assert not captured.out and "private" not in captured.err
    for command in (
        [*inspect, "--archive-sha256", "private"],
        ["prepare-junit-report", str(raw), "--archive-sha256", "a" * 64, "--output", str(output)],
    ):
        with pytest.raises(SystemExit) as exc:
            main(command)
        captured = capsys.readouterr()
        assert exc.value.code == 2 and not captured.out and "private" not in captured.err
        assert not output.exists()


def test_prepare_from_artifact_selects_only_an_exact_safe_xml_member(tmp_path, capsys):
    from scopeproof_core.importers.ci_artifact import read_ci_artifact_member

    source, output = tmp_path / "report.zip", tmp_path / "out.xml"
    with ZipFile(source, "w") as archive:
        archive.writestr("first/test.xml", _RAW)
        archive.writestr("second/test.xml", _OPAQUE)
        archive.writestr("other.json", _RAW)
    data = source.read_bytes()
    with pytest.raises(ValueError, match="redacted"):
        read_ci_artifact_member(data, "second/test.xml")
    cli = ["prepare-junit-report", str(source), "--output", str(output)]
    for member in ("", "test.xml", "SECOND/test.xml", "other.json", "../second/test.xml"):
        with pytest.raises(SystemExit) as exc:
            main([*cli, "--member", member, "--opaque-ids"])
        assert exc.value.code == 2 and not output.exists()
    with pytest.raises(SystemExit):
        main([*cli, "--member", "second/test.xml"])
    assert main([*cli, "--member", "second/test.xml", "--opaque-ids"]) == 0
    assert output.read_text() == prepare_junit_report(_OPAQUE, opaque_ids=True)
    assert source.read_bytes() == data
    assert set(tmp_path.iterdir()) == {source, output}
    with pytest.raises(SystemExit):
        main([*cli, "--member", "first/test.xml"])
    assert output.read_text() == prepare_junit_report(_OPAQUE, opaque_ids=True)
    with ZipFile(source, "a") as archive:
        archive.writestr("../unsafe.xml", _RAW)
    with pytest.raises(SystemExit):
        main([*cli[:-1], str(tmp_path / "other.xml"), "--member", "first/test.xml"])
    assert set(tmp_path.iterdir()) == {source, output}
    assert "private" not in capsys.readouterr().err


@pytest.mark.parametrize("mixed", [False, True])
def test_already_opaque_ids_cannot_be_replaced_a_second_time(tmp_path, capsys, mixed):
    once = prepare_junit_report(_OPAQUE, opaque_ids=True).encode()
    if mixed:
        once = once.replace(b"</testsuite>", b'<testcase name="private"/></testsuite>')
    source, output = tmp_path / "prepared.xml", tmp_path / "results.xml"
    source.write_bytes(once)
    original = parse_ci_attempt(once)
    scoped = parse_ci_attempt(once.replace(b"<testsuite>", b'<testsuite name="project">'))
    assert len(scoped.junit_name_sha256) == int(mixed)
    with pytest.raises(SystemExit) as exc:
        main(["prepare-junit-report", str(source), "--opaque-ids", "--output", str(output)])
    assert exc.value.code == 2 and not output.exists()
    error = capsys.readouterr().err
    assert "already contains opaque" in error and "private" not in error
    assert once == source.read_bytes()
    assert parse_ci_attempt(prepare_junit_report(once).encode()).outcomes == original.outcomes


@pytest.mark.parametrize(("report", "suite"), [
    (b'name="/private/workspace"', b""),
    (b'package="https://example.invalid/private"', b""),
    (b"", b'package="C:\\private\\tests"'),
])
@pytest.mark.parametrize("archive", [False, True])
def test_report_only_output_refuses_paths_in_retained_scope(
    tmp_path, capsys, report, suite, archive,
):
    raw = (
        b'<testsuites %s><testsuite %s><testcase name="first"/>'
        b'<testcase name="second"><failure/></testcase></testsuite></testsuites>'
    ) % (report, suite)
    source = tmp_path / ("input.zip" if archive else "input.xml")
    output = tmp_path / "results.xml"
    command = ["prepare-junit-report", str(source), "--output", str(output)]
    if archive:
        with ZipFile(source, "w") as handle:
            handle.writestr("suite/test.xml", raw)
        command.extend(["--member", "suite/test.xml"])
    else:
        source.write_bytes(raw)
    original = source.read_bytes()
    preview = parse_ci_attempt(raw)
    assert "private" not in preview.model_dump_json()
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2 and not output.exists()
    messages = capsys.readouterr()
    assert "--opaque-ids" in messages.err and "private" not in messages.err + messages.out
    assert main([*command, "--opaque-ids"]) == 0
    prepared = output.read_bytes()
    assert b"private" not in prepared and b"first" not in prepared
    assert list(parse_ci_attempt(prepared).outcomes.values()) == ["passed", "failed"]
    assert source.read_bytes() == original


def test_report_only_output_binds_ordinary_package_names_to_existing_case_ids():
    raw = (
        b'<testsuites name="backend" package="com.example"><testsuite package="orders.unit">'
        b'<testcase name="first"/></testsuite></testsuites>'
    )
    prepared = prepare_junit_report(raw).encode()
    assert b"com.example" in prepared and b"orders.unit" in prepared
    assert parse_ci_attempt(raw).outcomes == parse_ci_attempt(prepared).outcomes


@pytest.mark.parametrize("opaque", [False, True])
def test_pack_separate_reports_and_reproduce_exact_zip_without_disclosing_names(
    tmp_path, capsys, opaque,
):
    from scopeproof_core.importers.ci_artifact import iter_ci_reports

    first = tmp_path / "private-one.xml"
    second = tmp_path / "private-two.xml"
    left = _RAW.replace(b'name="rows"', b'name="rows" assertions="0"')
    right = left.replace(b"<failure>private</failure>", b"")
    first.write_bytes(left)
    second.write_bytes(right)
    args = ["pack-junit-reports", str(first), str(second), str(first)]
    if opaque:
        args.append("--opaque-ids")
    path = tmp_path / "prepared.zip"
    assert main([*args, "--output", str(path)]) == 0
    receipt = capsys.readouterr().out
    assert all(term not in receipt for term in ("private", "backend", "csv", "header", "filter"))
    report = json.loads(receipt)
    data = path.read_bytes()
    assert b"private" not in data and (b"backend" not in data) == opaque
    assert report["archive_sha256"] == sha256(data).hexdigest()
    assert report["opaque_ids"] == opaque
    assert report["repeated_tests"] == 4 and report["conflicting_tests"] == 1
    assert report["members"][2]["same_bytes_as"] == 1
    assert report["members"][1]["original_xml_sha256"] == sha256(right).hexdigest()
    items = list(iter_ci_reports(data))
    assert [name for name, _ in items] == ["report-01.xml", "report-02.xml", "report-03.xml"]
    for i, (_, parsed) in enumerate(items):
        row = report["members"][i]
        assert parsed.artifact_sha256 == row["report_sha256"]
        assert len(parsed.zero_assertion_digests) == row["zero_assertion_passes"] == 1
        assert row["failed"] == (1 if i == 1 else 2) and row["skipped"] == 1
    assert main([*args, "--check", str(path)]) == 0
    assert capsys.readouterr().out == receipt
    assert first.read_bytes() == left and second.read_bytes() == right


def test_pack_refuses_invalid_oversized_or_reordered_inputs_without_replacing_files(
    tmp_path, capsys,
):
    first, other = tmp_path / "a.xml", tmp_path / "b.xml"
    output = tmp_path / "new.zip"
    first.write_bytes(_RAW)
    args = ["pack-junit-reports", str(first)]
    for raw in (b"<bad>Private data", b"not XML", b"x" * (MAX_CI_STATUS_BYTES + 1)):
        other.write_bytes(raw)
        with pytest.raises(SystemExit):
            main([*args, str(other), "--output", str(output)])
        assert not output.exists() and "Private data" not in capsys.readouterr().err
    other.write_bytes(_RAW.ljust(MAX_CI_STATUS_BYTES))
    for group in ([str(first)] * 32, [str(other)] * 4):
        with pytest.raises(SystemExit):
            main([*args, *group, "--output", str(output)])
        assert not output.exists()
    other.write_bytes(_RAW.replace(b"filter", b"other_filter"))
    assert main([*args, str(other), "--output", str(output)]) == 0
    before = output.read_bytes()
    with pytest.raises(SystemExit):
        main(["pack-junit-reports", str(other), str(first), "--check", str(output)])
    with pytest.raises(SystemExit):
        main([*args, "--output", str(output)])
    assert output.read_bytes() == before


@pytest.mark.parametrize("opaque", [False, True])
def test_restore_packed_reports_by_unchanged_originals_and_multiplicity(tmp_path, capsys, opaque):
    first, other = tmp_path / "first.xml", tmp_path / "other.xml"
    first.write_bytes(_RAW)
    other.write_bytes(_RAW.replace(b"<failure>private</failure>", b""))
    target = tmp_path / "original.zip"
    source = ["pack-junit-reports", str(first), str(other), str(first)]
    mode = ["--opaque-ids"] if opaque else []
    assert main([*source, *mode, "--output", str(target)]) == 0
    receipt = tmp_path / "receipt.json"
    original = capsys.readouterr().out
    receipt.write_text(original)
    args = ["pack-junit-reports", str(other), str(first), *mode, "--receipt", str(receipt)]
    with pytest.raises(SystemExit):
        main([*args, "--check", str(target)])
    assert "Missing member positions 3" in capsys.readouterr().err
    args[1:3] = [str(first), str(first), str(other)]
    assert main([*args, "--check", str(target)]) == 0
    assert capsys.readouterr().out == original
    rebuilt = tmp_path / "rebuilt.zip"
    assert main([*args, "--output", str(rebuilt)]) == 0
    assert capsys.readouterr().out == original and rebuilt.read_bytes() == target.read_bytes()
    changed = _RAW.replace(b"<system-out>private", b"<system-out>Private edit")
    assert changed != _RAW
    first.write_bytes(changed)
    assert main([*source, *mode, "--check", str(target)]) == 0
    assert capsys.readouterr().out != original
    with pytest.raises(SystemExit):
        main([*args, "--check", str(target)])
    err = capsys.readouterr().err
    assert "Missing member positions 1, 3" in err and "Unexpected inputs 1, 2" in err
    assert "prepared bytes only" in err and "Private edit" not in err


def test_pack_receipt_rejects_changed_counts_and_wrong_modes_without_writing(tmp_path, capsys):
    from scopeproof_core.verification.junit_pack import MAX_PACK_RECEIPT_BYTES

    source = tmp_path / "original.xml"
    source.write_bytes(_RAW)
    receipt, dest = tmp_path / "input.json", tmp_path / "new.zip"
    args = ["pack-junit-reports", str(source), "--output", str(tmp_path / "original.zip")]
    assert main(args) == 0
    original = capsys.readouterr().out
    data = json.loads(original)
    use = ["pack-junit-reports", str(source), "--receipt", str(receipt), "--output", str(dest)]
    for raw in (
        original.replace("{", '{"opaque_ids":false,', 1),
        original.ljust(MAX_PACK_RECEIPT_BYTES + 1),
        json.dumps(dict(data, guidance="Private edit")), json.dumps(dict(data, opaque_ids=True)),
        json.dumps(dict(data, archive_sha256="a" * 64)),
        json.dumps(dict(data, members=[dict(data["members"][0], passed=200)])),
        json.dumps(dict(data, repeated_tests=123)), json.dumps(dict(data, extra="Private edit")),
        json.dumps({k: v for k, v in data.items() if k != "format"}),
    ):
        receipt.write_text(raw)
        with pytest.raises(SystemExit):
            main(use)
        output = capsys.readouterr()
        assert not output.out and "Private edit" not in output.err and not dest.exists()


@pytest.mark.parametrize("opaque", [False, True])
def test_inspect_received_pack_without_the_original_xml(tmp_path, capsys, opaque):
    from scopeproof_core.verification.junit_pack import pack_junit_reports

    left = _RAW.replace(b'name="rows"', b'name="rows" assertions="0"')
    other = left.replace(b"<failure>private</failure>", b"")
    pack = pack_junit_reports([left, other, left], opaque_ids=opaque)
    path, receipt = tmp_path / "received.zip", tmp_path / "receipt.json"
    path.write_bytes(pack.payload)
    receipt.write_text(pack.model_dump_json())
    args = ["inspect-junit-pack", str(path), "--receipt", str(receipt)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert report["archive_sha256"] == sha256(pack.payload).hexdigest()
    assert report["receipt_sha256"] == sha256(receipt.read_bytes()).hexdigest()
    assert report["repeated_tests"] == 4 and report["conflicting_tests"] == 1
    assert report["members"][2]["same_bytes_as"] == 1
    assert report["members"][0]["zero_assertion_passes"] == 1
    assert not report["originals_checked"] and not report["id_mode_checked"]
    assert not any(s in raw for s in (sha256(left).hexdigest(), "backend", "private", "csv"))
    data = json.loads(receipt.read_bytes())
    first, *rest = data["members"]
    for modified in (
        dict(data, guidance="Private new guidance"), dict(data, repeated_tests=2),
        dict(data, conflicting_tests=0), dict(data, archive_sha256="1" * 64),
        dict(data, members=rest), dict(data, members=[dict(first, passed=100), *rest]),
        dict(data, members=[dict(first, report_sha256="b" * 64), *rest]),
        dict(data, members=[dict(first, zero_assertion_passes=0), *rest]),
    ):
        receipt.write_text(json.dumps(modified))
        with pytest.raises(SystemExit):
            main(args)
        output = capsys.readouterr()
        assert not output.out and "Private new guidance" not in output.err
    receipt.write_text(pack.model_dump_json())
    path.write_bytes(pack.payload[:-1])
    with pytest.raises(SystemExit):
        main(args)
    assert not capsys.readouterr().out
