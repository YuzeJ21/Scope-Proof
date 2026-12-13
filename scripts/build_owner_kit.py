"""Rebuild the portable owner kit from the current installer and fixed project inputs."""

from __future__ import annotations

import os
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZipInfo

from scopeproof_core.storage.atomic_files import ensure_safe_directory, read_text_no_follow
from scripts import prepare_owner_pilot as setup
from scripts.prepare_evaluation_candidate import Archive
from scripts.verify_owner_recovery import RecoveryParser, _read_artifact

_GUIDES = ("README.md", "OWNER_BROWSER_LIFECYCLE.md")
_HELPERS = (
    "scripts/prepare_owner_pilot.py", "scripts/prepare_owner_recovery.py",
    "scripts/verify_owner_recovery.py",
)


def _archive(name: str, data: bytes) -> Archive:
    return Archive(name=name, bytes=len(data), sha256=sha256(data).hexdigest())


def _kit_bytes(wheel: Path) -> bytes:
    # Never walk a pilot directory or copy an earlier kit. The installer filename
    # alone cannot distinguish the different development builds.
    files: dict[str, bytes] = {}
    for path, filename, expected in (
        (wheel, setup.DEFAULT_WHEEL.name, setup.CURRENT_WHEEL_SHA256),
        (setup.DEFAULT_PACKET, setup.DEFAULT_PACKET.name, setup.PACKET_SHA256),
    ):
        data = _read_artifact(path, label=filename)
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"{filename} differs from the current SHA-256 pin")
        files[f"artifacts/{filename}"] = data
    for name in (*_GUIDES, *_HELPERS):
        source = setup.REPOSITORY / ("docs/pilot/kit" if name in _GUIDES else "") / name
        files[name] = read_text_no_follow(source, max_bytes=64 * 1024).encode()
    inventory = [_archive(name, files[name]) for name in sorted(files)]
    files["SHA256SUMS.txt"] = "".join(
        f"{item.sha256}  {item.name}\n" for item in inventory
    ).encode()

    # Stored entries keep identical bytes across compression library versions.
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name in sorted(files):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            archive.writestr(info, files[name])
    return buffer.getvalue()


def build_kit(wheel: Path, output: Path) -> Archive:
    if output.suffix != ".zip":
        raise ValueError("Choose a new .zip file")
    directory = ensure_safe_directory(output.parent, create=False)
    data = _kit_bytes(wheel)
    receipt = _archive(output.name, data)
    with NamedTemporaryFile(dir=directory) as staged:
        staged.write(data)
        staged.flush()
        os.fsync(staged.fileno())
        if _read_artifact(Path(staged.name), label="staged kit") != data:
            raise ValueError("The staged kit differs from the assembled bytes")
        # Publish the complete file only if the destination is still unused.
        os.link(staged.name, directory / output.name, follow_symlinks=False)
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = RecoveryParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--wheel", type=Path, default=setup.DEFAULT_WHEEL)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = build_kit(args.wheel, args.output)
    except (OSError, ValueError) as exc:
        print(f"Owner kit build stopped. {exc}", file=sys.stderr)
        return 2
    print(f"{result.sha256}  {result.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
