"""Verify the documented constructed Build B recovery set before restoring it."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from hashlib import sha256
from inspect import signature
from io import BytesIO
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from apps.pilot.backup import PilotBackup, PilotBackupReceipt, _unique_json_pairs
from scopeproof_core.cli import _read_bounded_regular_file
from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.storage.atomic_files import ensure_safe_directory, read_text_no_follow
from scopeproof_core.storage.json_store import JsonReviewStore
from scripts import prepare_owner_pilot as setup

_INVENTORY = "SHA256SUMS.txt"
_INSTALLER_HEADER = "# ScopeProof installer SHA-256 "
_ARCHIVE = "archive/reviews.json"
_RECEIPT = "archive/receipt.json"
_REPORT = "exports/comparison.html"
_REVIEW = "inputs/inputs/B-review.json"
_PREVIOUS = "inputs/inputs/B-scopeproof-manifest.json"
_CURRENT = "inputs/inputs/B-targeted-scopeproof-manifest.json"
_INVENTORY_LINE = re.compile(r"([0-9a-f]{64}) {2}([a-zA-Z0-9./_-]+)")


class RecoveryParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Recovery arguments refused. Use --help for supported options.\n")


def _read_artifact(path: Path, *, label: str) -> bytes:
    ensure_safe_directory(path.parent, create=False)
    if path.is_symlink():
        raise ValueError(f"The {label} must be a regular file")
    return _read_bounded_regular_file(path, max_bytes=4 * 1024 * 1024, label=label)


def _require_exact_layout(root: Path, names: set[str]) -> None:
    entries: dict[Path, set[str]] = {}
    for name in names:
        path = Path(name)
        for child in (path, *path.parents):
            if child.name:
                entries.setdefault(child.parent, set()).add(child.name)
    for directory, expected in sorted(entries.items()):
        target = ensure_safe_directory(root / directory, create=False)
        with os.scandir(target) as children:
            for child in children:
                if child.name not in expected:
                    raise ValueError("The recovery set has an unexpected file or directory")
                expected.remove(child.name)
        if expected:
            raise ValueError("The recovery set has a missing file or directory")


def _read_inventory(
    root: Path, expected: set[str], digest: str, wheel_digest: str,
) -> dict[str, str]:
    text = read_text_no_follow(root / _INVENTORY, max_bytes=4096, preserve_newlines=True)
    if sha256(text.encode("utf-8")).hexdigest() != digest:
        raise ValueError("The inventory SHA-256 differs from the independently retained digest")
    lines = text.splitlines()
    # Earlier hand-assembled sets predate installer binding. Their pinned report
    # still has to match, but two installers can produce the same report.
    header = lines.pop(0) if lines and lines[0].startswith(_INSTALLER_HEADER) else None
    if header is not None and header != _INSTALLER_HEADER + wheel_digest:
        raise ValueError("The inventory was prepared with a different installer")
    inventory = {}
    for line in lines:
        match = _INVENTORY_LINE.fullmatch(line)
        if match is None:
            raise ValueError("The inventory requires SHA-256, two spaces, and a relative path")
        sha, name = match.groups()
        if name not in expected or name in inventory:
            raise ValueError("The inventory lists an unexpected or duplicate relative path")
        inventory[name] = sha
    if set(inventory) != expected:
        raise ValueError("The inventory omits one or more required paths")
    return inventory


def _require_archive_and_report(payloads: dict[str, bytes], report_digest: str) -> None:
    raw_archive, raw_receipt = payloads[_ARCHIVE], payloads[_RECEIPT]
    try:
        json.loads(raw_archive, object_pairs_hook=_unique_json_pairs)
        json.loads(raw_receipt, object_pairs_hook=_unique_json_pairs)
        archive = PilotBackup.model_validate_json(raw_archive)
        receipt = PilotBackupReceipt.model_validate_json(raw_receipt)
    except (ValueError, RecursionError):
        raise ValueError("The saved review archive or receipt is invalid") from None
    if (
        receipt.action != "backed-up"
        or receipt.backup_sha256 != sha256(raw_archive).hexdigest()
        or receipt.record_count != len(archive.records)
        or receipt.total_record_bytes != archive.total_record_bytes
    ):
        raise ValueError("The backup receipt does not match the copied archive")
    if (
        len(archive.records) != 1
        or archive.records[0].review_id != setup.REVIEW_ID
        or archive.records[0].decoded_record() != payloads[_REVIEW]
    ):
        raise ValueError("The backup must include exactly the original Build B saved review")
    state = JsonReviewStore.decode_record(payloads[_REVIEW].decode(), require_recorded_facts=True)
    if state.bundle is None:
        raise ValueError("The original Build B review requires an active analysis")
    comparison = compare_ci_status(state.bundle, payloads[_PREVIOUS], payloads[_CURRENT])
    # Only the original installer omits the criteria revision. Its renderer has no option.
    if (
        report_digest == setup.LEGACY_REPORT_SHA256
        and "include_criteria_revision" in signature(export_ci_comparison_html).parameters
    ):
        report_html = export_ci_comparison_html(comparison, include_criteria_revision=False)
    elif (
        report_digest == setup.CURRENT_REPORT_SHA256
        and "include_summary" in signature(export_ci_comparison_html).parameters
    ):
        # The revision-bearing pinned installers predate the executive summary.
        report_html = export_ci_comparison_html(comparison, include_summary=False)
    else:
        report_html = export_ci_comparison_html(comparison)
    report = report_html.encode()
    if report != payloads[_REPORT] or sha256(report).hexdigest() != report_digest:
        raise ValueError("The copied comparison does not match the regenerated Build B report")


def _artifact_inputs(wheel: Path, packet: Path) -> tuple[str, str, dict[str, bytes]]:
    wheel_digest = sha256(_read_artifact(wheel, label="installer wheel")).hexdigest()
    report_digest = setup.report_digest_for_wheel(wheel_digest)
    packet_bytes = _read_artifact(packet, label="constructed packet")
    if sha256(packet_bytes).hexdigest() != setup.PACKET_SHA256:
        raise ValueError("The constructed packet differs from its recorded SHA-256")
    # Only the immutable, digest-pinned project fixture is opened as a ZIP.
    with ZipFile(BytesIO(packet_bytes)) as archive:
        original = {
            (PurePosixPath("inputs") / item.filename).as_posix(): archive.read(item)
            for item in archive.infolist() if not item.is_dir()
        }
    return wheel_digest, report_digest, original


def verify_recovery(
    root: Path, inventory_sha256: str, *, wheel: Path, packet: Path = setup.DEFAULT_PACKET,
) -> int:
    """Return the number of verified payloads without writing or restoring anything."""
    if not re.fullmatch(r"[0-9a-f]{64}", inventory_sha256):
        raise ValueError("Supply the independently retained lowercase inventory SHA-256")
    root = ensure_safe_directory(root, create=False)
    if wheel.absolute().is_relative_to(root):
        raise ValueError("Keep the installer wheel beside, or apart from, the recovery set")
    if packet.absolute().is_relative_to(root):
        raise ValueError("Keep the constructed packet beside, or apart from, the recovery set")
    wheel_digest, report_digest, original = _artifact_inputs(wheel, packet)
    limits = {_ARCHIVE: 128 * 1024, _RECEIPT: 4096, _REPORT: 128 * 1024}
    limits.update({name: len(data) for name, data in original.items()})
    expected = set(limits)
    paths = expected | {_INVENTORY}
    _require_exact_layout(root, paths)
    inventory = _read_inventory(root, expected, inventory_sha256, wheel_digest)
    payloads = {}
    for name, max_bytes in limits.items():
        try:
            text = read_text_no_follow(root / name, max_bytes=max_bytes, preserve_newlines=True)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot verify recovery payload {name}. {exc}") from None
        data = text.encode("utf-8")
        if sha256(data).hexdigest() != inventory[name]:
            raise ValueError(f"Recovery payload SHA-256 differs for {name}")
        if name in original and data != original[name]:
            raise ValueError(f"Recovery payload differs from the original Build B fixture: {name}")
        payloads[name] = data
    _require_archive_and_report(payloads, report_digest)
    _require_exact_layout(root, paths)
    return len(payloads)


def main(argv: list[str] | None = None) -> int:
    parser = RecoveryParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("recovery_set", type=Path, help="Recovery set read back from chosen medium")
    parser.add_argument("--inventory-sha256", required=True, help="Separately retained digest")
    parser.add_argument(
        "--wheel", type=Path, default=setup.DEFAULT_WHEEL, help="Pinned installer wheel",
    )
    parser.add_argument(
        "--packet", type=Path, default=setup.DEFAULT_PACKET, help="Pinned Build B ZIP",
    )
    args = parser.parse_args(argv)
    try:
        count = verify_recovery(
            args.recovery_set, args.inventory_sha256, wheel=args.wheel, packet=args.packet,
        )
    except (OSError, ValueError) as exc:
        print(f"Recovery verification failed. {exc}", file=sys.stderr)
        return 2
    print(
        f"Verified {count} payloads, a pinned installer, backup receipt, original saved review, "
        "and regenerated Build B comparison (Action required / No)."
    )
    print("Read-back verified. Restore into a new directory to complete the recovery drill.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
