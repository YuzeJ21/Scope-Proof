"""Inspect a small, local CI artifact ZIP and read one explicitly selected report in memory."""

from __future__ import annotations

import re
import stat
import struct
import zlib
from collections.abc import Iterator
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scopeproof_core.importers.ci_attempt import (
    ParsedCIAttempt,
    looks_like_junit,
    parse_ci_attempt,
    prepare_junit_report,
)
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.schemas.strict_json import require_unique_json_fields

MAX_CI_ARTIFACT_BYTES = 4 * 1024 * 1024
MAX_JUNIT_RECEIPT_BYTES = 2048
_MAX_ENTRIES = 32
_MAX_RATIO = 200
_INVALID = "Choose an intact, single-volume ZIP containing only XML or JSON reports."
_UNSAFE = (
    "Use unique, simple relative paths and regular XML or JSON files. "
    "Remove links, executables and other files from the ZIP."
)
_LIMIT = "Use up to 32 ZIP entries, 1 MiB per file and 4 MiB total before and after compression."


class CIArtifactPreview(BaseModel):
    """Candidate paths only. The archive identity never establishes the tested commit."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    members: tuple[str, ...] = Field(min_length=1, max_length=_MAX_ENTRIES)
    original_xml_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    report_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def one_file_digest(self) -> CIArtifactPreview:
        if self.original_xml_sha256 and self.report_sha256:
            raise ValueError("Choose either the original XML or the report SHA-256.")
        return self


def _directory(payload: bytes) -> tuple[int, int]:
    """Bound central-directory allocation before ZipFile parses attacker-controlled entries."""
    end = len(payload) - 22
    if end < 0:
        raise ValueError(_INVALID)
    tag, disk, start_disk, on_disk, count, size, offset, comment = struct.unpack_from(
        "<4s4H2IH", payload, end
    )
    if tag != b"PK\x05\x06" or disk or start_disk or comment or on_disk != count:
        raise ValueError(_INVALID)
    # Streaming artifact writers can emit a ZIP64 footer even for small files.
    if end >= 20 and payload[end - 20 : end - 16] == b"PK\x06\x07":
        disk, location, disks = struct.unpack_from("<IQI", payload, end - 16)
        end -= 76
        if end != location or disk or disks != 1:
            raise ValueError(_INVALID)
        tag, length, disk, start_disk, on_disk, count, size, offset = struct.unpack_from(
            "<4sQ4x2I4Q", payload, end
        )
        if tag != b"PK\x06\x06" or length != 44 or disk or start_disk or on_disk != count:
            raise ValueError(_INVALID)
    if offset + size != end or not count:
        raise ValueError(_INVALID)
    if count > _MAX_ENTRIES or size > 32 * 1024:
        raise ValueError(_LIMIT)
    cursor = offset
    for _ in range(count):
        name, extra, note = struct.unpack_from("<3H", payload, cursor + 28)
        _check_extra(payload[cursor + 46 + name : cursor + 46 + name + extra])
        cursor += 46 + name + extra + note
    if cursor != end:
        raise ValueError(_INVALID)
    return offset, count


def _check_extra(metadata: bytes) -> None:
    """Reject alternate names and malformed metadata in either copy of an entry."""
    pos = 0
    while pos < len(metadata):
        kind, length = struct.unpack_from("<HH", metadata, pos)
        pos += 4 + length
        if kind == 0x7075 or pos > len(metadata):
            raise ValueError(_UNSAFE)


def _check_entry(info: ZipInfo, paths: dict[str, bool]) -> None:
    name = info.filename
    directory = info.is_dir()
    parts = name.removesuffix("/").split("/")
    mode = info.external_attr >> 16
    if (
        info.orig_filename != name or len(name) > 240
        or any(
            not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_. -]*", part)
            or part.endswith((" ", "."))
            or re.match(r"(con|prn|aux|nul|com[1-9]|lpt[1-9]) *(?:\.|$)", part, re.I)
            for part in parts
        )
        or stat.S_IFMT(mode) not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
        or info.external_attr & 0x400  # Windows reparse point
        or (not directory and (mode & 0o111 or info.external_attr & 0x10))
        or (not directory and not name.lower().endswith((".xml", ".json")))
    ):
        raise ValueError(_UNSAFE)
    path = name.removesuffix("/").lower()
    if (
        path in paths
        or any(path.startswith(key + "/") and not is_dir for key, is_dir in paths.items())
        or (not directory and any(key.startswith(path + "/") for key in paths))
    ):
        raise ValueError(_UNSAFE)
    paths[path] = directory
    # Permit only the UTF-8, data descriptor and deflate compression option flags.
    allowed = 0x808 | (0x06 if info.compress_type == ZIP_DEFLATED else 0)
    if (
        info.volume or info.flag_bits & ~allowed
        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
    ):
        raise ValueError("Use an unencrypted ZIP with stored or deflated entries.")
    if directory != (info.file_size == 0):
        raise ValueError(_INVALID)
    if info.file_size > MAX_CI_STATUS_BYTES:
        raise ValueError(_LIMIT)
    if info.file_size > info.compress_size * _MAX_RATIO:
        raise ValueError("ZIP compression ratio is too high. Upload the individual report.")


def _read_entry(payload: bytes, info: ZipInfo, boundary: int) -> bytes:
    """Check local and central records agree, with no overlapping entries or hidden data."""
    pos = info.header_offset
    tag, flags, method, crc, compressed, size, length, extra = struct.unpack_from(
        "<4s2xHH4xIIIHH", payload, pos
    )
    pos += 30
    if (
        tag != b"PK\x03\x04" or flags != info.flag_bits or method != info.compress_type
        or payload[pos : pos + length] != info.filename.encode("ascii")
    ):
        raise ValueError(_INVALID)
    start = pos + length + extra
    stop = start + info.compress_size
    if stop > boundary:
        raise ValueError(_INVALID)
    _check_extra(payload[pos + length : start])
    expected = (info.CRC, info.compress_size, info.file_size)
    if flags & 8:  # Data descriptor after streamed file bytes
        descriptor = payload[stop:boundary]
        record = struct.pack("<III", *expected)
        if descriptor not in (record, b"PK\x07\x08" + record):
            raise ValueError(_INVALID)
        if (crc, compressed, size) not in ((0, 0, 0), expected):
            raise ValueError(_INVALID)
    elif stop != boundary or (crc, compressed, size) != expected:
        raise ValueError(_INVALID)

    raw = payload[start:stop]
    if method == ZIP_DEFLATED:
        # ZipExtFile truncates to the claimed size. Bound inflation independently and
        # insist the entire stream ends there even if a prefix happens to match the CRC.
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        raw = inflater.decompress(raw, info.file_size + 1)
        if not inflater.eof or inflater.unused_data:
            raise ValueError(_INVALID)
    if len(raw) != info.file_size or zlib.crc32(raw) != info.CRC:
        raise ValueError(_INVALID)
    return raw


def _reports(payload: bytes) -> dict[str, bytes]:
    if not isinstance(payload, bytes) or len(payload) > MAX_CI_ARTIFACT_BYTES:
        raise ValueError(_LIMIT)
    try:
        offset, count = _directory(payload)
        with ZipFile(BytesIO(payload)) as source:
            entries = sorted(source.infolist(), key=lambda item: item.header_offset)
        if len(entries) != count or entries[0].header_offset != 0:
            raise ValueError(_INVALID)
        if sum(item.file_size for item in entries) > MAX_CI_ARTIFACT_BYTES:
            raise ValueError(_LIMIT)
        paths: dict[str, bool] = {}
        reports = {}
        for i, item in enumerate(entries):
            _check_entry(item, paths)
            boundary = entries[i + 1].header_offset if i + 1 < count else offset
            raw = _read_entry(payload, item, boundary)
            if not item.is_dir():
                reports[item.filename] = raw
        if not reports:
            raise ValueError(_INVALID)
        return reports
    except (BadZipFile, UnicodeError, NotImplementedError, OSError, struct.error, zlib.error):
        raise ValueError(_INVALID) from None


def normalize_archive_sha256(value: str) -> str:
    """Accept a copied provider digest or a bare hash without echoing invalid input."""
    match = re.fullmatch(r"(?:sha256:)?([a-fA-F0-9]{64})", value)
    if not match:
        raise ValueError("Supply the 64 hexadecimal characters of the archive SHA-256.")
    return match[1].lower()


def normalize_original_xml_sha256(value: str) -> str:
    if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ValueError("Supply the 64 hexadecimal characters of the original XML SHA-256.")
    return value.lower()


def normalize_report_sha256(value: str) -> str:
    if not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ValueError("Supply the 64 hexadecimal characters of the report SHA-256.")
    return value.lower()


def inspect_ci_artifact(
    payload: bytes, *, expected_original_xml_sha256: str | None = None,
    expected_report_sha256: str | None = None,
) -> CIArtifactPreview:
    """Validate all members before narrowing candidates. No report is selected or parsed."""
    reports = _reports(payload)
    members = tuple(reports)
    digest = report = None
    if expected_original_xml_sha256 is not None:
        if expected_report_sha256 is not None:
            raise ValueError("Choose either the original XML or the report SHA-256.")
        digest = normalize_original_xml_sha256(expected_original_xml_sha256)
        members = tuple(
            name for name, raw in reports.items()
            if name.lower().endswith(".xml") and sha256(raw).hexdigest() == digest
        )
        if not members:
            raise ValueError("No XML member matches the original XML SHA-256. Check the download.")
    elif expected_report_sha256 is not None:
        report = normalize_report_sha256(expected_report_sha256)
        members = tuple(
            name for name, raw in reports.items()
            if sha256(raw).hexdigest() == report
            and looks_like_junit(raw) == name.lower().endswith(".xml")
        )
        if not members:
            raise ValueError(
                "No member matches the report SHA-256. Check the ZIP and file extensions. "
                "For a prepared report, use the original XML hash or rebuild from the original."
            )
    return CIArtifactPreview(
        members=members, archive_sha256=sha256(payload).hexdigest(),
        original_xml_sha256=digest, report_sha256=report,
    )


def iter_ci_reports(payload: bytes) -> Iterator[tuple[str, ParsedCIAttempt | None]]:
    """Validate the entire ZIP first. Invalid reports cannot supply even partial results."""
    for name, raw in _reports(payload).items():
        try:
            preview = parse_ci_attempt(raw)
        except ValueError:
            yield name, None
            continue
        if (preview.format == "junit") != name.lower().endswith(".xml"):
            yield name, None
        else:
            yield name, preview


def _selected_member(payload: bytes, member: str) -> bytes:
    reports = _reports(payload)
    if not isinstance(member, str) or member not in reports:
        raise ValueError("Please select a report from the current ZIP.")
    return reports[member]


class JUnitPreparationFingerprints(BaseModel, frozen=True, strict=True, extra="forbid"):
    """A local preparation receipt without file paths, names or test output."""

    archive_sha256: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    original_xml_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    opaque_ids: bool

    @classmethod
    def from_receipt(cls, payload: bytes) -> JUnitPreparationFingerprints:
        if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_JUNIT_RECEIPT_BYTES:
            raise ValueError("Supply a JUnit preparation receipt up to 2 KiB.")
        try:
            require_unique_json_fields(payload, artifact="JUnit preparation receipt")
            return cls.model_validate_json(payload)
        except ValueError:
            raise ValueError("Use the complete JSON receipt from prepare-junit-report.") from None


def prepare_junit_with_fingerprints(
    payload: bytes, *, member: str | None = None, opaque_ids: bool = False,
    expected_original_xml_sha256: str | None = None,
) -> tuple[str, JUnitPreparationFingerprints]:
    """Hash the same validated input bytes used to build this report."""
    raw = payload if member is None else _selected_member(payload, member)
    if member is not None and not member.lower().endswith(".xml"):
        raise ValueError("Choose a JUnit report named .xml.")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_CI_STATUS_BYTES:
        raise ValueError("Choose a nonempty JUnit report up to 1 MiB.")
    digest = sha256(raw).hexdigest()
    if (
        expected_original_xml_sha256 is not None
        and digest != normalize_original_xml_sha256(expected_original_xml_sha256)
    ):
        raise ValueError("The original XML SHA-256 does not match. Check the selected report.")
    report = prepare_junit_report(raw, opaque_ids=opaque_ids)
    return report, JUnitPreparationFingerprints(
        archive_sha256=sha256(payload).hexdigest() if member is not None else None,
        original_xml_sha256=digest,
        report_sha256=sha256(report.encode()).hexdigest(),
        opaque_ids=opaque_ids,
    )


def prepare_junit_artifact_member(
    payload: bytes, member: str, *, opaque_ids: bool = False,
) -> str:
    """Prepare only an explicitly chosen XML member after checking the whole archive."""
    if member is None:
        raise ValueError("Please select a report from the current ZIP.")
    return prepare_junit_with_fingerprints(payload, member=member, opaque_ids=opaque_ids)[0]


def read_ci_artifact_member(payload: bytes, member: str) -> bytes:
    """Recheck the supplied archive and return only an exact, supported single attempt."""
    raw = _selected_member(payload, member)
    preview = parse_ci_attempt(raw)
    if (preview.format == "junit") != member.lower().endswith(".xml"):
        raise ValueError("Choose JUnit results named .xml or single-run CI results named .json.")
    return raw
