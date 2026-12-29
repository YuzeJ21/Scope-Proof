"""Bounded, in-memory exchange of the exact stored ZIPs produced by ScopeProof."""

from __future__ import annotations

import re
import struct
from collections.abc import Sequence
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from pydantic import BaseModel, Field, model_validator

from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.verification.session import MAX_SESSION_BYTES, VerificationSheet, read_sheet

MAX_WORKBOOK_BYTES = DISCOVERY_PAGE_SIZE * (MAX_SESSION_BYTES + 1024)
_INVALID = "Use one unmodified ScopeProof worksheet or return ZIP with up to ten separate reviews."
_NAME = re.compile(rb"(checks|return)-([0-9]{2})-pr-[0-9]+-[a-f0-9]{12}\.json")


def _name(role: str, number: int, sheet: VerificationSheet, raw: bytes) -> str:
    return f"{role}-{number:02d}-pr-{sheet.context.pr_number}-{sha256(raw).hexdigest()[:12]}.json"


def worksheet_zip(members: Sequence[tuple[str, bytes]]) -> bytes:
    """Deterministic, stored entries with fixed metadata. Never extract an uploaded path."""
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_STORED) as archive:
        for filename, raw in members:
            info = ZipInfo(filename)
            info.create_system = 3
            info.external_attr = 0o600 << 16
            archive.writestr(info, raw)
    return buffer.getvalue()


class WorksheetArchive(
    BaseModel, frozen=True, strict=True, extra="forbid", hide_input_in_errors=True,
):
    sheets: tuple[VerificationSheet, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)

    @model_validator(mode="after")
    def coherent(self) -> WorksheetArchive:
        ids = {s.context.review_id for s in self.sheets}
        reviewers = {s.context.reviewer_sha256 for s in self.sheets}
        if len(ids) != len(self.sheets) or len(reviewers) != 1:
            raise ValueError("Choose separate reviews with one worksheet reviewer.")
        return self

    def return_zip(self) -> bytes:
        members = []
        for number, sheet in enumerate(self.sheets, 1):
            raw = sheet.export().encode()
            members.append((_name("return", number, sheet, raw), raw))
        return worksheet_zip(members)

    @classmethod
    def read(
        cls, payload: bytes, *, returns_only: bool = False, issued_only: bool = False,
    ) -> WorksheetArchive:
        """Read bounded local records and require byte-for-byte reconstruction of the whole ZIP.

        No general-purpose archive reader or decompression. This also rejects unreferenced
        members, path aliases, metadata, inconsistent directory records and trailing bytes.
        Matching the format cannot authenticate a sender.
        """
        if len(payload) > MAX_WORKBOOK_BYTES:
            raise ValueError(_INVALID)
        members = []
        sheets = []
        pos, last = 0, 0
        if returns_only and issued_only:
            raise ValueError(_INVALID)
        role = b"return" if returns_only else b"checks" if issued_only else None
        while payload.startswith(b"PK\x03\x04", pos):
            if len(payload) - pos < 30 or len(sheets) >= DISCOVERY_PAGE_SIZE:
                raise ValueError(_INVALID)
            flags, method, size, raw_size, length, extra = struct.unpack_from(
                "<6xHH8xIIHH", payload, pos,
            )
            if (
                flags or method != ZIP_STORED or extra or not 0 < length <= 240
                or size != raw_size or not 0 < size <= MAX_SESSION_BYTES
            ):
                raise ValueError(_INVALID)
            start = pos + 30 + length
            match = _NAME.fullmatch(payload[pos + 30:start])
            if not match or (role and match[1] != role):
                raise ValueError(_INVALID)
            role, number = match[1], int(match[2])
            if not last < number <= DISCOVERY_PAGE_SIZE:
                raise ValueError(_INVALID)
            last, pos = number, start + size
            body = payload[start:pos]
            sheet = read_sheet(body)
            if issued_only and any(
                any(check.observation.model_dump().values()) for check in sheet.checks
            ):
                raise ValueError("Use the blank worksheet ZIP from assignment time.")
            name = _name(role.decode("ascii"), number, sheet, body)
            if name.encode() != match[0] or sheet.export().encode() != body:
                raise ValueError(_INVALID)
            sheets.append(sheet)
            members.append((name, body))
        if not members or worksheet_zip(members) != payload:
            raise ValueError(_INVALID)
        return cls(sheets=tuple(sheets))


def returned_files(files: Sequence[bytes]) -> tuple[bytes, ...]:
    """Accept separate JSON files or one complete return ZIP, never a partial expansion."""
    if len(files) == 1 and files[0].startswith(b"PK"):
        batch = WorksheetArchive.read(files[0], returns_only=True)
        return tuple(sheet.export().encode() for sheet in batch.sheets)
    if len(files) > DISCOVERY_PAGE_SIZE or any(
        len(raw) > MAX_SESSION_BYTES or raw.startswith(b"PK") for raw in files
    ):
        raise ValueError("Choose individual JSON sheets up to 512 KiB or one return ZIP.")
    return tuple(files)
