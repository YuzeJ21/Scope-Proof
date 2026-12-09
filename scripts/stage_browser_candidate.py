"""Stage an explicitly selected ScopeProof wheel for exact-artifact testing."""

from __future__ import annotations

import re
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj

WHEEL_ENV = "SCOPEPROOF_VERIFY_WHEEL"
WHEEL_SHA_ENV = "SCOPEPROOF_VERIFY_WHEEL_SHA256"


def stage_browser_candidate(
    wheel_path: str | None, expected_sha256: str | None, directory: Path,
) -> Path | None:
    if not wheel_path and not expected_sha256:
        return None
    if not wheel_path or not expected_sha256:
        raise ValueError(f"Set both {WHEEL_ENV} and {WHEEL_SHA_ENV} for an exact-wheel check.")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("Expected a 64-character lowercase wheel SHA-256.")

    source = Path(wheel_path)
    if not re.fullmatch(r"scopeproof-[\w.+!-]+\.whl", source.name) or not source.is_file():
        raise ValueError("Select a local ScopeProof wheel file.")
    staged = directory / source.name
    with source.open("rb") as supplied:
        if file_digest(supplied, "sha256").hexdigest() != expected_sha256:
            raise ValueError("The supplied wheel differs from the expected SHA-256.")
        supplied.seek(0)
        directory.mkdir(exist_ok=True)
        with staged.open("xb") as received:
            copyfileobj(supplied, received)
    with staged.open("rb") as received:
        actual_sha256 = file_digest(received, "sha256").hexdigest()
    if actual_sha256 != expected_sha256:
        staged.unlink()
        raise ValueError("The staged wheel differs from the expected SHA-256.")
    return staged
