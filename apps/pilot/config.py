"""Private single-owner configuration; credentials never enter review records."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import stat
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.storage.atomic_files import (
    atomic_create_text,
    atomic_create_text_with_receipt,
    ensure_safe_directory,
    read_text_no_follow,
    rollback_created_file,
)
from scopeproof_core.storage.json_store import JsonReviewStore

MARKER = ".scopeproof-pilot-store"
LOCK = ".scopeproof-pilot-server.lock"
MAX_CONFIG_BYTES = 8192


def _absolute_path(value: str) -> str:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("pilot paths must be absolute and omit parent traversal")
    return str(path)


def is_in_review_storage(path: Path, storage_dir: Path) -> bool:
    """Recognize descendants before creation and through existing directory aliases."""
    if path.is_relative_to(storage_dir):
        return True
    if not storage_dir.exists():
        return False
    for component in (path, *path.parents):
        try:
            if component.samefile(storage_dir):
                return True
        except FileNotFoundError:
            continue
    return False


def pilot_review_ids(directory: Path, *, max_records: int | None = None) -> list[str]:
    """Do not silently omit damaged or unsafe files bearing a saved-record suffix."""
    ensure_safe_directory(directory, create=False)
    ids = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.lower().endswith(".json"):
                continue
            if not entry.name.endswith(".json"):
                raise ValueError("saved review filenames must end with lowercase .json")
            metadata = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(metadata.st_mode) or (
                getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                & getattr(metadata, "st_file_attributes", 0)
            ):
                raise ValueError("review storage contains an unsafe saved record")
            ids.append(JsonReviewStore._validate_review_id(Path(entry.name).stem))
            if max_records is not None and len(ids) > max_records:
                raise ValueError("pilot backup record limit exceeded")
    ensure_safe_directory(directory, create=False)
    return sorted(ids)


def _private_directory(path: Path, *, create: bool = False) -> Path:
    path = ensure_safe_directory(path, create=create)
    metadata = path.stat()
    if os.name != "posix":
        raise ValueError("pilot filesystem permissions are currently verified only on POSIX")
    if metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
        raise ValueError("pilot storage must be owner-owned with mode 0700")
    return path


class StoreIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal[1] = 1
    storage_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    owner_username: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class PilotConfig(BaseModel):
    """One credential, one explicit store and one HTTPS origin per process."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal[1] = 1
    owner_username: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    origin: str
    storage_dir: str
    storage_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    password_salt: str = Field(pattern=r"^[0-9a-f]{32}$", repr=False)
    password_hash: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)
    session_seconds: int = Field(default=3600, ge=60, le=3600)

    _validate_path = field_validator("storage_dir")(_absolute_path)

    @field_validator("origin")
    @classmethod
    def validate_origin(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment
            or not value.isascii() or parsed.hostname != parsed.hostname.lower()
            or len(parsed.hostname) > 253
            or not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
                r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*", parsed.hostname,
            )
        ):
            raise ValueError("pilot origin must be an ASCII HTTPS origin without a path")
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("invalid pilot port")
        canonical = f"https://{parsed.hostname}"
        if port is not None and port != 443:
            canonical += f":{port}"
        if value != canonical:
            raise ValueError("pilot origin must use its canonical form")
        return value

    @property
    def port(self) -> int:
        return urlsplit(self.origin).port or 443

    @property
    def hostname(self) -> str:
        return str(urlsplit(self.origin).hostname)

    def verify_password(self, password: str) -> bool:
        if not isinstance(password, str) or not 20 <= len(password) <= 256:
            return False
        try:
            raw = password.encode("utf-8")
        except UnicodeEncodeError:
            return False
        derived = hashlib.scrypt(
            raw, salt=bytes.fromhex(self.password_salt),
            n=16384, r=8, p=1, dklen=32,
        )
        return hmac.compare_digest(derived.hex(), self.password_hash)


def read_store_identity(directory: Path) -> StoreIdentity:
    raw = read_text_no_follow(directory / MARKER, max_bytes=1024)
    require_unique_json_fields(raw, artifact="pilot store marker")
    return StoreIdentity.model_validate_json(raw)


def validate_storage(config: PilotConfig) -> Path:
    """Refuse a missing/replaced volume instead of creating an empty fallback."""
    directory = _private_directory(Path(config.storage_dir))
    marker = read_store_identity(directory)
    if (marker.storage_id, marker.owner_username) != (
        config.storage_id, config.owner_username,
    ):
        raise ValueError("pilot store identity differs from configuration")
    return directory


def load_config(path: Path) -> PilotConfig:
    _absolute_path(str(path))
    ensure_safe_directory(path.parent, create=False)
    raw = read_text_no_follow(path, max_bytes=MAX_CONFIG_BYTES)
    metadata = path.stat(follow_symlinks=False)
    if os.name != "posix" or metadata.st_uid != os.getuid() or (
        stat.S_IMODE(metadata.st_mode) & 0o077
    ):
        raise ValueError("pilot configuration must be owner-owned with mode 0600")
    require_unique_json_fields(raw, artifact="pilot configuration")
    config = PilotConfig.model_validate_json(raw)
    validate_storage(config)
    return config


def initialize_pilot(
    config_path: Path, storage_dir: Path, *, password: str,
    owner_username: str = "owner", origin: str = "https://localhost:8443",
) -> PilotConfig:
    """Create a private configuration without replacing an existing file."""
    _absolute_path(str(config_path))
    _absolute_path(str(storage_dir))
    if is_in_review_storage(config_path, storage_dir):
        raise ValueError("pilot configuration must be outside review storage")
    if not isinstance(password, str) or not 20 <= len(password) <= 256:
        raise ValueError("owner password must contain 20..256 characters")
    if any(ord(character) < 32 or ord(character) == 127 for character in password):
        raise ValueError("owner password must not contain control delimiters")
    if config_path.exists() or config_path.is_symlink():
        raise FileExistsError("pilot configuration already exists")
    salt = secrets.token_bytes(16)
    # Validate all scalar configuration before creating a storage marker.
    config = PilotConfig(
        owner_username=owner_username, origin=origin, storage_dir=str(storage_dir),
        storage_id=uuid4().hex, password_salt=salt.hex(),
        password_hash=hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32,
        ).hex(),
    )
    directory = _private_directory(storage_dir, create=True)
    if is_in_review_storage(config_path, directory):
        raise ValueError("pilot configuration must be outside review storage")
    marker_path = directory / MARKER
    new_marker = None
    if marker_path.exists() or marker_path.is_symlink():
        marker = read_store_identity(directory)
        if marker.owner_username != owner_username:
            raise ValueError("an existing pilot store cannot change owner")
        config = config.model_copy(update={"storage_id": marker.storage_id})
    else:
        # A restored archive never includes a process lock. A lock without its
        # marker may belong to a running pilot that has lost its store identity.
        lock = directory / LOCK
        if lock.exists() or lock.is_symlink():
            raise ValueError("pilot store is missing its owner marker")
        # Adoption of a restored store validates every discovered record first.
        store = JsonReviewStore(directory)
        ids = pilot_review_ids(directory)
        for review_id in ids:
            store.load(review_id)
        if pilot_review_ids(directory) != ids:
            raise ValueError("review inventory changed during owner setup")
        new_marker = StoreIdentity(storage_id=config.storage_id, owner_username=owner_username)
    # New stores use exclusive marker creation. Reissuing credentials instead
    # requires the same stopped-pilot lease as every other maintenance operation.
    with exclusive_pilot_store(config) if new_marker is None else nullcontext():
        receipt = atomic_create_text_with_receipt(
            config_path, config.model_dump_json(indent=2) + "\n",
        )
        try:
            if new_marker is not None:
                atomic_create_text(marker_path, new_marker.model_dump_json() + "\n")
            validate_storage(config)
        except BaseException:
            rollback_created_file(receipt)
            raise
    return config


@contextmanager
def exclusive_pilot_store(config: PilotConfig):
    """One server or offline maintenance command owns the pilot volume."""
    import fcntl

    directory = validate_storage(config)
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(directory / LOCK, flags, 0o600)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("pilot process lock is not a private regular file")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("stop the active pilot before maintenance or another launch") from None
        yield directory
    finally:
        os.close(descriptor)
