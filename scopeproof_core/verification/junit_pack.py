"""Build a deterministic, report-only ZIP from individually bounded JUnit files."""

from collections import defaultdict, deque
from collections.abc import Iterable, Sequence
from hashlib import sha256
from io import BytesIO
from typing import Annotated, Literal
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from pydantic import BaseModel, Field

from scopeproof_core.importers.ci_artifact import (
    _MAX_ENTRIES,
    MAX_CI_ARTIFACT_BYTES,
    prepare_junit_with_fingerprints,
)
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.verification.report_candidates import ReportArchive

MAX_PACK_RECEIPT_BYTES = 32 * 1024

_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_Count = Annotated[int, Field(ge=0, le=512)]


class PreparedMember(BaseModel, strict=True, frozen=True, extra="forbid"):
    member: int = Field(gt=0, le=_MAX_ENTRIES)
    original_xml_sha256: _Digest
    report_sha256: _Digest
    same_bytes_as: int | None = Field(gt=0, le=_MAX_ENTRIES)
    passed: _Count
    failed: _Count
    skipped: _Count
    zero_assertion_passes: _Count
    warnings: bool


class JUnitPackReceipt(BaseModel, strict=True, frozen=True, extra="forbid"):
    format: Literal["scopeproof-junit-pack-v1"] = "scopeproof-junit-pack-v1"
    archive_sha256: _Digest
    opaque_ids: bool
    members: tuple[PreparedMember, ...] = Field(min_length=1, max_length=_MAX_ENTRIES)
    repeated_tests: int = Field(ge=0)
    conflicting_tests: int = Field(ge=0)
    guidance: str = (
        "Members follow the supplied order. Each preserves one report. Counts describe supplied "
        "cases only and include errors in failures. Check repeated IDs, conflicting results, "
        "original jobs, tested commits and mappings separately. This locally prepared archive "
        "cannot establish the origin of an Actions download or verify an execution."
    )

    @classmethod
    def read(cls, raw: bytes) -> "JUnitPackReceipt":
        try:
            if not 0 < len(raw) <= MAX_PACK_RECEIPT_BYTES:
                raise ValueError
            require_unique_json_fields(raw, artifact="JUnit pack receipt")
            result = cls.model_validate_json(raw)
            if result.model_fields_set != cls.model_fields.keys() or any(
                m.member != i for i, m in enumerate(result.members, 1)
            ):
                raise ValueError
            return result
        except (ValueError, RecursionError):
            raise ValueError("Use a complete JUnit pack receipt up to 32 KiB.") from None


class JUnitPack(JUnitPackReceipt):
    payload: bytes = Field(exclude=True, repr=False, max_length=MAX_CI_ARTIFACT_BYTES)
    archive: ReportArchive = Field(exclude=True, repr=False)


def check_report_count(count: int) -> None:
    if not 1 <= count <= _MAX_ENTRIES:
        raise ValueError(f"Choose 1 to {_MAX_ENTRIES} separate JUnit XML files.")


def check_report_sizes(sizes: Sequence[int]) -> None:
    check_report_count(len(sizes))
    if (
        any(not 0 < size <= MAX_CI_STATUS_BYTES for size in sizes)
        or sum(sizes) > MAX_CI_ARTIFACT_BYTES
    ):
        raise ValueError("Choose 1 to 32 JUnit XML reports up to 1 MiB each and 4 MiB in total.")


def pack_junit_reports(files: Iterable[bytes], *, opaque_ids: bool = False) -> JUnitPack:
    """Fail the whole pack on any rejected input. Do not merge cases or accept source paths."""
    buffer = BytesIO()
    pins = []
    sizes = []
    with ZipFile(buffer, "w", compression=ZIP_STORED) as output:
        for n, raw in enumerate(files, 1):
            sizes.append(len(raw))
            check_report_sizes(sizes)
            try:
                text, receipt = prepare_junit_with_fingerprints(raw, opaque_ids=opaque_ids)
            except ValueError:
                raise ValueError(
                    f"Report {n} could not be prepared. Check the original JUnit and ID mode."
                ) from None
            entry = ZipInfo(f"report-{n:02d}.xml")
            entry.create_system = 3
            entry.external_attr = 0o600 << 16
            output.writestr(entry, text.encode())
            if buffer.tell() > MAX_CI_ARTIFACT_BYTES:
                raise ValueError("Prepared reports exceed 4 MiB. Choose a smaller group.")
            pins.append(receipt)
    check_report_sizes(sizes)
    payload = buffer.getvalue()
    # Read the finished ZIP with the same bounded importer used for reviewer uploads.
    archive = ReportArchive.read(payload)
    observed, repeated, conflicts = _summarize(archive)
    members = []
    for pin, row in zip(pins, observed, strict=True):
        if row.report_sha256 != pin.report_sha256:
            raise ValueError("Prepared ZIP could not reproduce the selected reports.")
        members.append(PreparedMember(
            original_xml_sha256=pin.original_xml_sha256, **row.model_dump(),
        ))
    return JUnitPack(
        archive_sha256=archive.digest, opaque_ids=opaque_ids, members=tuple(members),
        repeated_tests=repeated, payload=payload, archive=archive, conflicting_tests=conflicts,
    )


class DeliveredMember(BaseModel, strict=True, frozen=True, extra="forbid"):
    member: int = Field(gt=0, le=_MAX_ENTRIES)
    report_sha256: _Digest
    same_bytes_as: int | None = Field(gt=0, le=_MAX_ENTRIES)
    passed: _Count
    failed: _Count
    skipped: _Count
    zero_assertion_passes: _Count
    warnings: bool


class ReceivedPack(BaseModel, strict=True, frozen=True, extra="forbid"):
    format: Literal["scopeproof-received-pack-v1"] = "scopeproof-received-pack-v1"
    archive_sha256: _Digest
    receipt_sha256: _Digest
    originals_checked: Literal[False] = False
    id_mode_checked: Literal[False] = False
    members: tuple[DeliveredMember, ...] = Field(min_length=1, max_length=_MAX_ENTRIES)
    repeated_tests: int = Field(ge=0)
    conflicting_tests: int = Field(ge=0)
    guidance: str = (
        "The supplied ZIP, member fingerprints and reported counts match the receipt. "
        "Original XML and ID mode were not checked. Both files could have changed together. "
        "Check names before sharing. Verify the source, checkout and execution independently."
    )


def _summarize(archive: ReportArchive) -> tuple[tuple[DeliveredMember, ...], int, int]:
    members = []
    seen = {}
    outcomes: dict[str, set[str]] = {}
    repeated = set()
    for n, (name, parsed) in enumerate(archive.parsed, 1):
        if name != f"report-{n:02d}.xml" or not parsed or parsed.format != "junit":
            raise ValueError("Choose the report ZIP created by pack-junit-reports.")
        for test, status in parsed.outcomes.items():
            if test in outcomes:
                repeated.add(test)
            outcomes.setdefault(test, set()).add(status)
        results = list(parsed.outcomes.values())
        members.append(DeliveredMember(
            member=n, report_sha256=parsed.artifact_sha256,
            same_bytes_as=seen.get(parsed.artifact_sha256), passed=results.count("passed"),
            failed=results.count("failed"), skipped=results.count("skipped"),
            zero_assertion_passes=len(parsed.zero_assertion_digests),
            warnings=bool(parsed.warnings),
        ))
        seen.setdefault(parsed.artifact_sha256, n)
    conflicts = sum({"passed", "failed"} <= values for values in outcomes.values())
    return tuple(members), len(repeated), conflicts


def inspect_received_pack(archive: ReportArchive, receipt: bytes) -> ReceivedPack:
    """Compare delivered bytes only. No absent original can be authenticated by its receipt."""
    saved = JUnitPackReceipt.read(receipt)
    members, repeated, conflicts = _summarize(archive)
    if (
        saved.archive_sha256 != archive.digest or saved.repeated_tests != repeated
        or saved.conflicting_tests != conflicts
        or saved.guidance != JUnitPackReceipt.model_fields["guidance"].default
        or tuple(m.model_dump(exclude={"original_xml_sha256"}) for m in saved.members)
        != tuple(m.model_dump() for m in members)
    ):
        raise ValueError("The receipt differs from the received ZIP. Check the original handoff.")
    return ReceivedPack(
        archive_sha256=archive.digest, receipt_sha256=sha256(receipt).hexdigest(),
        members=members, repeated_tests=repeated, conflicting_tests=conflicts,
    )


def restore_junit_pack(
    files: Sequence[bytes], receipt: bytes, *, opaque_ids: bool,
) -> tuple[JUnitPack, tuple[int, ...]]:
    """Match each original exactly once. The receipt cannot supply names, results or ID mode."""
    check_report_sizes([len(raw) for raw in files])
    saved = JUnitPackReceipt.read(receipt)
    if saved.opaque_ids != opaque_ids:
        raise ValueError("The selected ID mode differs from the receipt. Check the original mode.")
    available = defaultdict(deque)
    for i, raw in enumerate(files, 1):
        available[sha256(raw).hexdigest()].append(i)
    order = []
    missing = []
    for item in saved.members:
        positions = available[item.original_xml_sha256]
        if positions:
            order.append(positions.popleft())
        else:
            missing.append(item)
    unexpected = sorted(n for entries in available.values() for n in entries)
    if missing or unexpected:
        details = []
        if missing:
            details.append("Missing member positions " + ", ".join(str(m.member) for m in missing))
        if unexpected:
            details.append("Unexpected inputs " + ", ".join(map(str, unexpected)))
        if missing and unexpected:
            # Stripping diagnostics can produce identical reports from distinct originals.
            # This extra comparison explains a mismatch and never repairs it.
            unmatched = {m.report_sha256 for m in missing}
            same = []
            for i in unexpected:
                try:
                    _, pin = prepare_junit_with_fingerprints(files[i - 1], opaque_ids=opaque_ids)
                except ValueError:
                    continue
                if pin.report_sha256 in unmatched:
                    same.append(str(i))
            if same:
                details.append("Matching prepared bytes only at inputs " + ", ".join(same))
        raise ValueError(". ".join(details) + ". Choose the exact original XML files.")
    rebuilt = pack_junit_reports((files[n - 1] for n in order), opaque_ids=opaque_ids)
    if rebuilt.model_dump() != saved.model_dump():
        raise ValueError("The original XML matches but the rebuilt ZIP or receipt differs.")
    return rebuilt, tuple(order)
