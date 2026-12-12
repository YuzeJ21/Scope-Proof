"""Bounded offline backups of one owner's exact saved-review records."""

from __future__ import annotations

import base64
import binascii
import ctypes
import errno
import json
import os
import shutil
import stat
import sys
import tempfile
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from apps.pilot.config import is_in_review_storage
from scopeproof_core.storage.atomic_files import (
    MAX_SAVED_RECORD_BYTES,
    atomic_create_text,
    ensure_safe_directory,
    read_text_no_follow,
)
from scopeproof_core.storage.json_store import JsonReviewStore

MAX_BACKUP_RECORDS = 100
MAX_BACKUP_TOTAL_BYTES = 64 * 1024 * 1024
MAX_BACKUP_FILE_BYTES = 96 * 1024 * 1024
_MAX_ENCODED_RECORD_BYTES = 4 * ((MAX_SAVED_RECORD_BYTES + 2) // 3)
_BOUNDARY = (
    "Copies saved review content and notes only; excludes process environment and authentication "
    "configuration. This backup is not encrypted, signed, or an authentication of recorded claims."
)


class PilotBackupRecord(BaseModel):
    """One complete, unchanged persisted record and its content identity."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    review_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
    record_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_bytes: int = Field(gt=0, le=MAX_SAVED_RECORD_BYTES)
    record_base64: str = Field(min_length=1, max_length=_MAX_ENCODED_RECORD_BYTES)

    def decoded_record(self) -> bytes:
        try:
            raw = base64.b64decode(self.record_base64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("backup record encoding is invalid") from None
        if base64.b64encode(raw).decode("ascii") != self.record_base64:
            raise ValueError("backup record encoding is not canonical")
        if len(raw) != self.record_bytes or sha256(raw).hexdigest() != self.record_sha256:
            raise ValueError("backup record content identity differs")
        try:
            state = JsonReviewStore.decode_record(
                raw.decode("utf-8"), require_recorded_facts=True,
            )
        except (UnicodeError, ValueError):
            raise ValueError("backup contains an invalid saved review") from None
        if state.review.review_id != self.review_id:
            raise ValueError("backup record ID differs from saved review")
        return raw


class PilotBackup(BaseModel):
    """Strict, portable archive of a bounded set of saved records."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal["scopeproof-owner-backup-v1"] = "scopeproof-owner-backup-v1"
    created_at: AwareDatetime
    records: tuple[PilotBackupRecord, ...] = Field(max_length=MAX_BACKUP_RECORDS)
    total_record_bytes: int = Field(ge=0, le=MAX_BACKUP_TOTAL_BYTES)
    boundary_note: Literal[_BOUNDARY] = _BOUNDARY

    @model_validator(mode="after")
    def validate_inventory(self) -> PilotBackup:
        ids = [record.review_id for record in self.records]
        if ids != sorted(set(ids)):
            raise ValueError("backup record IDs must be unique and sorted")
        if sum(record.record_bytes for record in self.records) != self.total_record_bytes:
            raise ValueError("backup byte total differs from inventory")
        for record in self.records:
            record.decoded_record()
        return self


class PilotBackupReceipt(BaseModel):
    """Validated result of publishing a backup or a new restored store."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal["scopeproof-owner-backup-receipt-v1"] = (
        "scopeproof-owner-backup-receipt-v1"
    )
    action: Literal["backed-up", "restored"]
    backup_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_count: int = Field(ge=0, le=MAX_BACKUP_RECORDS)
    total_record_bytes: int = Field(ge=0, le=MAX_BACKUP_TOTAL_BYTES)
    boundary_note: Literal[_BOUNDARY] = _BOUNDARY


def _absolute(path: Path) -> Path:
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("pilot backup paths must be absolute and omit parent traversal")
    return path


def _record_ids(directory: Path) -> list[str]:
    """Do not silently omit damaged or unsafe files bearing a saved-record suffix."""
    ensure_safe_directory(directory, create=False)
    ids = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.endswith(".json"):
                continue
            metadata = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(metadata.st_mode) or (
                getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                & getattr(metadata, "st_file_attributes", 0)
            ):
                raise ValueError("review storage contains an unsafe saved record")
            ids.append(JsonReviewStore._validate_review_id(Path(entry.name).stem))
            if len(ids) > MAX_BACKUP_RECORDS:
                raise ValueError("pilot backup record limit exceeded")
    ensure_safe_directory(directory, create=False)
    return sorted(ids)


def _receipt(
    archive: PilotBackup, raw: bytes, action: Literal["backed-up", "restored"],
) -> PilotBackupReceipt:
    return PilotBackupReceipt(
        action=action, backup_sha256=sha256(raw).hexdigest(),
        record_count=len(archive.records), total_record_bytes=archive.total_record_bytes,
    )


def backup_reviews(storage_dir: Path, output: Path) -> PilotBackupReceipt:
    """Copy an offline store; stop the pilot before invoking this operation."""
    storage_dir, output = _absolute(storage_dir), _absolute(output)
    ensure_safe_directory(storage_dir, create=False)
    ensure_safe_directory(output.parent, create=False)
    if is_in_review_storage(output, storage_dir):
        raise ValueError("backup output must be outside review storage")
    ids = _record_ids(storage_dir)
    store = JsonReviewStore(storage_dir)
    records = []
    total_bytes = 0
    with store.locked_review_ids(ids):
        for review_id in ids:
            remaining = MAX_BACKUP_TOTAL_BYTES - total_bytes
            if remaining <= 0:
                raise ValueError("pilot backup byte limit exceeded")
            text = read_text_no_follow(
                store._existing_record_path(review_id),
                max_bytes=min(MAX_SAVED_RECORD_BYTES, remaining),
                preserve_newlines=True,
            )
            raw = text.encode("utf-8")
            total_bytes += len(raw)
            records.append(PilotBackupRecord(
                review_id=review_id, record_sha256=sha256(raw).hexdigest(),
                record_bytes=len(raw), record_base64=base64.b64encode(raw).decode("ascii"),
            ))
        if _record_ids(storage_dir) != ids:
            raise ValueError("review inventory changed during backup; stop the pilot first")
        archive = PilotBackup(
            created_at=datetime.now(UTC), records=tuple(records), total_record_bytes=total_bytes,
        )
        rendered = archive.model_dump_json(indent=2) + "\n"
        raw_backup = rendered.encode("utf-8")
        if len(raw_backup) > MAX_BACKUP_FILE_BYTES:
            raise ValueError("pilot backup file limit exceeded")
        receipt = _receipt(archive, raw_backup, "backed-up")
        atomic_create_text(output, rendered)
    return receipt


def _unique_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate backup JSON field")
        result[key] = value
    return result


def read_backup(path: Path) -> tuple[PilotBackup, bytes]:
    """Validate the whole bounded archive before creating a restore directory."""
    path = _absolute(path)
    text = read_text_no_follow(path, max_bytes=MAX_BACKUP_FILE_BYTES, preserve_newlines=True)
    try:
        json.loads(text, object_pairs_hook=_unique_json_pairs)
        archive = PilotBackup.model_validate_json(text)
    except ValueError:
        raise ValueError("pilot backup is malformed or invalid") from None
    return archive, text.encode("utf-8")


def _publish_directory(source: Path, target: Path) -> None:
    """Atomically rename a complete sibling directory without replacing any target."""
    if os.name == "nt":
        # Windows rename refuses an existing target directory.
        os.rename(source, target)
        return
    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = getattr(library, "renamex_np", None)
        if rename is None:
            raise OSError(errno.ENOTSUP, "exclusive directory restore is unsupported")
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        result = rename(os.fsencode(source), os.fsencode(target), 0x00000004)  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        rename = getattr(library, "renameat2", None)
        if rename is None:
            raise OSError(errno.ENOTSUP, "exclusive directory restore is unsupported")
        rename.argtypes = [
            ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        result = rename(-100, os.fsencode(source), -100, os.fsencode(target), 1)  # NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, "exclusive directory restore is unsupported")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


def _sync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(
        directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _require_stage(stage: Path, identity: tuple[int, int]) -> None:
    ensure_safe_directory(stage, create=False)
    metadata = stage.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or (metadata.st_dev, metadata.st_ino) != identity:
        raise ValueError("restore staging directory changed")


def _verify_staged_reviews(stage: Path, archive: PilotBackup) -> None:
    """Read back only the expected files, bounded by their validated archive sizes."""
    expected = {f"{record.review_id}.json": record for record in archive.records}
    with os.scandir(stage) as entries:
        for entry in entries:
            record = expected.pop(entry.name, None)
            if record is None:
                raise ValueError("restore contains an unexpected entry")
            raw = read_text_no_follow(
                stage / entry.name, max_bytes=record.record_bytes, preserve_newlines=True,
            ).encode("utf-8")
            if len(raw) != record.record_bytes or sha256(raw).hexdigest() != record.record_sha256:
                raise ValueError("restored review differs from backup")
    if expected:
        raise ValueError("restore is missing a saved review")


def restore_reviews(backup_path: Path, destination: Path) -> PilotBackupReceipt:
    """Publish a new restored store, preserving all original saved-record bytes."""
    archive, raw_backup = read_backup(backup_path)
    destination = _absolute(destination)
    ensure_safe_directory(destination.parent, create=False)
    try:
        destination.lstat()
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError("restore destination already exists")
    receipt = _receipt(archive, raw_backup, "restored")
    stage = Path(tempfile.mkdtemp(prefix=f".{destination.name}-restore-", dir=destination.parent))
    metadata = stage.lstat()
    identity = (metadata.st_dev, metadata.st_ino)
    try:
        for record in archive.records:
            atomic_create_text(stage / f"{record.review_id}.json", record.decoded_record().decode())
        _require_stage(stage, identity)
        _sync_directory(stage)
        _require_stage(stage, identity)
        _verify_staged_reviews(stage, archive)
        _require_stage(stage, identity)
        _publish_directory(stage, destination)
        # A sync failure after publication leaves the complete recovered store in
        # place. Never erase restored data merely because durability is uncertain.
        _sync_directory(destination.parent)
    finally:
        try:
            metadata = stage.lstat()
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISDIR(metadata.st_mode) and (metadata.st_dev, metadata.st_ino) == identity:
                shutil.rmtree(stage)
    return receipt
