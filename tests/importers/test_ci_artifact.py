"""Report-only artifacts are untrusted, bounded containers for one explicit selection."""

import io
import json
import stat
import struct
import zipfile
import zlib
from hashlib import sha256
from pathlib import Path

import pytest

from scopeproof_core.importers.ci_artifact import (
    MAX_CI_ARTIFACT_BYTES,
    inspect_ci_artifact,
    read_ci_artifact_member,
)
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES

_XML = b'<testsuite><testcase name="filter"><failure/></testcase></testsuite>'
_INPUTS = Path("docs/examples/ci-handoff/reader/inputs")


def archive(*files, compression=zipfile.ZIP_DEFLATED):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as output:
        for name, raw in files:
            output.writestr(name, raw)
    return stream.getvalue()


def test_report_only_producer_preserves_cases_and_strips_diagnostics(tmp_path):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scripts.prepare_junit_report import prepare_report

    raw = (
        b'<testsuites name="pytest"><testsuite name="csv" hostname="private-host">'
        b'<testcase classname="CSV" name="header"/><testcase name="filter">'
        b'<failure message="private message">private trace</failure></testcase>'
        b'<testcase name="access"><skipped>private reason</skipped></testcase>'
        b'<testcase name="export"><error>private log</error></testcase>'
        b'<system-out>private output</system-out></testsuite></testsuites>'
    )
    source, result = tmp_path / "raw.xml", tmp_path / "results.xml"
    source.write_bytes(raw)
    prepare_report(source, result)
    data = archive(("results.xml", result.read_bytes()))
    assert inspect_ci_artifact(data).members == ("results.xml",)
    payload = read_ci_artifact_member(data, "results.xml")
    assert b"private" not in payload and b"<error" in payload
    cases = parse_ci_attempt(payload).outcomes
    assert cases == parse_ci_attempt(raw).outcomes
    assert sorted(cases.values()) == ["failed", "failed", "passed", "skipped"]
    assert source.read_bytes() == raw
    with pytest.raises(FileExistsError):
        prepare_report(source, result)


@pytest.mark.parametrize("raw", [
    _XML.replace(b'name="filter"', b'name="filter" file="src/file.py"'),
    b"x" * (MAX_CI_STATUS_BYTES + 1),
    b"<testsuite/>",
    b'<testsuite><testcase name="filter">FAILED</testcase></testsuite>',
], ids=["identity-change", "oversize", "empty", "ambiguous-outcome"])
def test_report_only_producer_refuses_drift_and_oversize(tmp_path, raw):
    from scripts.prepare_junit_report import prepare_report

    source, result = tmp_path / "raw.xml", tmp_path / "results.xml"
    source.write_bytes(raw)
    with pytest.raises(ValueError):
        prepare_report(source, result)
    assert not result.exists()


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_explicit_member_preserves_bytes_and_separates_same_basename(compression):
    other = _XML.replace(b"<failure/>", b"<skipped/>")
    data = archive(
        ("first/", b""), ("first/test.xml", _XML), ("retry/test.xml", other),
        compression=compression,
    )
    preview = inspect_ci_artifact(data)
    assert preview.members == ("first/test.xml", "retry/test.xml")
    assert preview.archive_sha256 == sha256(data).hexdigest()
    assert "filter" not in preview.model_dump_json()
    assert read_ci_artifact_member(data, "first/test.xml") == _XML
    assert read_ci_artifact_member(data, "retry/test.xml") == other
    assert inspect_ci_artifact(data) == preview
    for unknown in ("", None, "test.xml", "first/", "FIRST/test.xml", "../first/test.xml"):
        with pytest.raises(ValueError, match="select"):
            read_ci_artifact_member(data, unknown)


def test_individual_manifest_and_pinned_example_are_imported_without_modification():
    demo = (_INPUTS / "B-ci.json").read_bytes()
    source = json.loads((_INPUTS / "B-scopeproof-manifest.json").read_bytes())
    source["runs"] = source["runs"][-1:]
    manifest = json.dumps(source, indent=2).encode()
    data = archive(("ScopeProof B.JSON", manifest), ("Build B.json", demo))
    assert read_ci_artifact_member(data, "ScopeProof B.JSON") == manifest
    assert read_ci_artifact_member(data, "Build B.json") == demo


@pytest.mark.parametrize("name, raw", [
    ("mixed.xml", (_INPUTS / "B-ci.json").read_bytes()),
    ("mixed.json", _XML),
    ("private.xml", b"<private>"),
    ("private.json", b'{"private": false}'),
    ("history.json", (_INPUTS / "B-scopeproof-manifest.json").read_bytes()),
])
def test_parse_selected_attempt_only_and_reject_ambiguous_formats(name, raw):
    data = archive((name, raw), ("use.xml", _XML))
    assert read_ci_artifact_member(data, "use.xml") == _XML
    with pytest.raises(ValueError) as error:
        read_ci_artifact_member(data, name)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("name", [
    "../bad.xml", "data/../bad.xml", "data/./bad.xml", "a//bad.xml", "/bad.xml",
    "C:/bad.xml", "dir\\bad.xml", "line\nbreak.xml", "path/case .xml ", "bad\x1b.xml",
    "bad.xml:evil", ".bad.xml", "bad.xml.exe", "bad.sh", "bad.zip", "bad\u202exml.xml",
    "a" * 241 + ".xml", "PRN.xml", "test/COM1.xml",
])
def test_reject_unsafe_or_unsupported_siblings_before_selecting_a_report(name):
    data = archive(("pass.xml", _XML), (name, _XML))
    with pytest.raises(ValueError) as error:
        read_ci_artifact_member(data, "pass.xml")
    assert "bad" not in str(error.value)


@pytest.mark.parametrize("other", ["TEST.xml", "test.xml/retry.xml", "test.xml/"])
def test_reject_ambiguous_member_paths(other):
    data = archive(("test.xml", _XML), (other, b"" if other.endswith("/") else _XML))
    with pytest.raises(ValueError):
        inspect_ci_artifact(data)


def test_duplicate_paths_and_nul_truncation_cannot_hide_entries():
    with pytest.warns(UserWarning):
        data = archive(("test.xml", _XML), ("test.xml", _XML))
    with pytest.raises(ValueError):
        inspect_ci_artifact(data)
    with pytest.raises(ValueError):
        inspect_ci_artifact(archive(("test.xml.extra", _XML)).replace(b".extra", b"\0extra"))


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFREG | 0o755])
def test_links_devices_and_executable_modes_are_never_read(mode):
    info = zipfile.ZipInfo("report.xml")
    info.external_attr = mode << 16
    with pytest.raises(ValueError):
        inspect_ci_artifact(archive((info, _XML)))


@pytest.mark.parametrize("data", [
    b"", b"not a ZIP", archive(), archive(("dir/", b"")), archive(("empty.xml", b"")),
    archive(("dir/", _XML)), archive(("report.xml", _XML), compression=zipfile.ZIP_BZIP2),
    archive(("report.xml", _XML))[:-1], b"prefix" + archive(("report.xml", _XML)),
    archive(("report.xml", _XML)) + b"trailer", archive(("report.xml", _XML)) * 2,
    b" " * (MAX_CI_ARTIFACT_BYTES + 1),
    archive(("large.xml", b" " * (MAX_CI_STATUS_BYTES + 1))),
    archive(("bomb.xml", b" " * MAX_CI_STATUS_BYTES)),
    archive(*((f"{idx}.xml", _XML) for idx in range(33))),
    archive(*((f"{idx}.xml", b"".join(sha256(str(i).encode()).digest() for i in range(512))
               * 52) for idx in range(5))),
], ids=[
    "empty", "invalid", "empty-zip", "only-dir", "empty-report", "directory-with-data",
    "unsupported-compression", "truncated", "self-extracting", "trailing", "concatenation",
    "oversize", "large-member", "ratio", "many", "expanded-total",
])
def test_reject_unsupported_or_excessive_archive(data):
    with pytest.raises(ValueError):
        inspect_ci_artifact(data)


def test_crc_local_name_and_flags_are_checked_even_on_unselected_siblings():
    data = archive(("one.xml", _XML), ("two.xml", _XML), compression=zipfile.ZIP_STORED)
    central = data.index(b"PK\x01\x02")
    for altered in (
        data.replace(b"one.xml", b"new.xml", 1),
        data.replace(b"filter", b"alter!", 1),
        data[:6] + b"\x01" + data[7:],
        data[:central+8] + b"\x01" + data[central+9:],
    ):
        with pytest.raises(ValueError):
            read_ci_artifact_member(altered, "two.xml")


def test_forged_short_lengths_and_matching_prefix_crc_cannot_hide_trailing_content():
    forged = bytearray(archive(("test.xml", _XML + b"hidden")))
    central = forged.index(b"PK\x01\x02")
    for crc, size in ((14, 22), (central + 16, central + 24)):
        struct.pack_into("<I", forged, crc, zlib.crc32(_XML))
        struct.pack_into("<I", forged, size, len(_XML))
    with pytest.raises(ValueError):
        read_ci_artifact_member(bytes(forged), "test.xml")


def test_streaming_report_with_data_descriptor_and_zip64_directory():
    class NonSeekable(io.BytesIO):
        def seek(self, *args):
            raise io.UnsupportedOperation

    stream = NonSeekable()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as out:
        out.writestr("tests/report.xml", _XML)
    data = stream.getvalue()
    assert b"PK\x07\x08" in data
    assert read_ci_artifact_member(data, "tests/report.xml") == _XML
    directory = data.index(b"PK\x01\x02")
    end = len(data) - 22
    extension = (
        struct.pack("<4sQ2H2I4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1, end-directory, directory)
        + struct.pack("<4sIQI", b"PK\x06\x07", 0, end, 1)
        + struct.pack("<4s2H", b"PK\x05\x06", 0, 0) + b"\xff"*12 + b"\x00\x00"
    )
    assert read_ci_artifact_member(data[:end] + extension, "tests/report.xml") == _XML
    damaged = data.replace(b"PK\x07\x08", b"ZZZZ")
    with pytest.raises(ValueError):
        inspect_ci_artifact(damaged)


def test_local_alias_and_broken_extra_fields_are_rejected_even_if_directory_is_clean():
    # A local Unicode filename record could present a different name in another tool.
    entry = zipfile.ZipInfo("report.xml")
    timestamp = struct.pack("<HHBI", 0x5455, 5, 1, 123)
    entry.extra = timestamp
    data = archive((entry, _XML))
    assert read_ci_artifact_member(data, "report.xml") == _XML
    for broken in (b"up", b"UT\x10\x00"):
        with pytest.raises(ValueError):
            inspect_ci_artifact(data.replace(timestamp, broken + timestamp[len(broken):], 1))


def test_truncated_central_comment_is_not_accepted_as_valid_structure():
    raw = bytearray(archive(("report.xml", _XML)))
    struct.pack_into("<H", raw, raw.index(b"PK\x01\x02") + 32, 40)
    with pytest.raises(ValueError):
        inspect_ci_artifact(bytes(raw))
