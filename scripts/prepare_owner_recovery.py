"""Assemble a local plaintext recovery set from a stopped, constructed Build B pilot."""

from __future__ import annotations

import re
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import mkdtemp

from pydantic import ValidationError

from apps.pilot.backup import _publish_directory, _sync_directory, backup_reviews
from apps.pilot.config import (
    _private_directory,
    exclusive_pilot_store,
    load_config,
    pilot_review_ids,
)
from scopeproof_core.storage.atomic_files import (
    UnsafeAtomicPath,
    _assert_directory_identity,
    _directory_identity,
    atomic_create_text,
    read_text_no_follow,
)
from scripts import prepare_owner_pilot as setup
from scripts.verify_owner_recovery import (
    _ARCHIVE,
    _INSTALLER_HEADER,
    _INVENTORY,
    _RECEIPT,
    _REPORT,
    _REVIEW,
    RecoveryParser,
    _artifact_inputs,
    verify_recovery,
)


def _require_original(path: Path, expected: bytes) -> None:
    actual = read_text_no_follow(path, max_bytes=len(expected), preserve_newlines=True)
    if actual.encode() != expected:
        raise ValueError(f"{path.name} differs from the original Build B input")


@contextmanager
def _staging_directory(backups: Path) -> Iterator[tuple[Path, tuple[int, int]]]:
    stage = Path(mkdtemp(prefix=".build-b-", dir=backups))
    identity = _directory_identity(stage)
    try:
        yield stage, identity
    finally:
        # A successful rename leaves no stage. Never remove a replacement.
        try:
            _private_directory(backups)
            _assert_directory_identity(stage, identity)
        except (OSError, UnsafeAtomicPath):
            pass
        else:
            shutil.rmtree(stage)


def prepare_recovery(root: Path, *, config: str, report: str, name: str) -> tuple[Path, str]:
    """Publish only a complete, verified set and return its independent checksum."""
    if not root.is_absolute() or not all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value)
        for value in (config, report, name)
    ):
        raise ValueError("Use an absolute pilot root and simple file and directory names")
    root = _private_directory(root)
    backups = _private_directory(root / "backups")
    destination = backups / name
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a fresh recovery set name")
    owner = load_config(root / "config" / config)
    if Path(owner.storage_dir) != root / "reviews":
        raise ValueError("The configuration must belong to this pilot's review store")

    artifacts = root / "artifacts"
    wheel = artifacts / setup.DEFAULT_WHEEL.name
    packet = artifacts / setup.DEFAULT_PACKET.name
    installer, expected_report, originals = _artifact_inputs(wheel, packet)
    _require_original(
        artifacts / _INVENTORY,
        f"{installer}  {wheel.name}\n{setup.PACKET_SHA256}  {packet.name}\n".encode(),
    )
    for path, expected in originals.items():
        source = root / "inputs/constructed-build-b" / Path(path).relative_to("inputs")
        _require_original(source, expected)
    html = read_text_no_follow(
        root / "exports" / report, max_bytes=128 * 1024, preserve_newlines=True,
    )
    if sha256(html.encode()).hexdigest() != expected_report:
        raise ValueError("The selected comparison differs from the pinned Build B report")

    with exclusive_pilot_store(owner) as store, _staging_directory(backups) as (stage, identity):
        if pilot_review_ids(store, max_records=1) != [setup.REVIEW_ID]:
            raise ValueError("The pilot must contain only the constructed Build B review")
        _require_original(store / f"{setup.REVIEW_ID}.json", originals[_REVIEW])
        (stage / "archive").mkdir(mode=0o700)
        receipt = backup_reviews(store, stage / _ARCHIVE)
        # Only the allowlisted, byte-checked files are eligible for recovery.
        payloads = {
            **originals, _REPORT: html.encode(), _RECEIPT: receipt.model_dump_json().encode(),
        }
        for path, data in payloads.items():
            atomic_create_text(stage / path, data.decode())
        hashes = {path: sha256(data).hexdigest() for path, data in payloads.items()}
        hashes[_ARCHIVE] = receipt.backup_sha256
        inventory = f"{_INSTALLER_HEADER}{installer}\n" + "".join(
            f"{digest}  {path}\n" for path, digest in sorted(hashes.items())
        )
        atomic_create_text(stage / _INVENTORY, inventory)
        digest = sha256(inventory.encode()).hexdigest()
        _assert_directory_identity(stage, identity)
        _sync_directory(stage)
        _assert_directory_identity(stage, identity)
        verify_recovery(stage, digest, wheel=wheel, packet=packet)
        _assert_directory_identity(stage, identity)
        _publish_directory(stage, destination)
        _sync_directory(backups)
        # Leave a published set intact on error, but never report an unverified copy.
        _assert_directory_identity(destination, identity)
        verify_recovery(destination, digest, wheel=wheel, packet=packet)
        _assert_directory_identity(destination, identity)
    return destination, digest


def main(argv: list[str] | None = None) -> int:
    parser = RecoveryParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True, help="Guided owner installation")
    parser.add_argument("--config", required=True, help="Pilot configuration filename under config")
    parser.add_argument("--report", required=True, help="Comparison HTML filename under exports")
    parser.add_argument("--name", required=True, help="New set directory name under backups")
    args = parser.parse_args(argv)
    try:
        destination, digest = prepare_recovery(**vars(args))
    except ValidationError:
        print("Invalid pilot configuration or recovery data.", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"Recovery preparation stopped. {exc}", file=sys.stderr)
        return 2
    print(f"Verified local plaintext Build B recovery set at {destination}")
    print(f"Retain this inventory SHA-256 separately: {digest}")
    print("No encryption, transfer or restore was performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
