"""The pilot kit must be reproducible without a previous local installation."""

import os
import subprocess
import sys
from hashlib import sha256
from zipfile import ZipFile

import pytest

from scripts import build_owner_kit as kit
from scripts import prepare_owner_pilot as setup

pytestmark = pytest.mark.skipif(os.name != "posix", reason="owner pilot requires POSIX")


@pytest.fixture
def installer(tmp_path, monkeypatch):
    wheel = tmp_path.resolve() / "retained.whl"
    wheel.write_bytes(b"CONSTRUCTED candidate bytes")
    monkeypatch.setattr(setup, "CURRENT_WHEEL_SHA256", sha256(wheel.read_bytes()).hexdigest())
    return wheel


def test_build_two_identical_kits_with_only_the_portable_inputs(installer):
    base = installer.parent
    (base / "key.pem").write_bytes(b"CONSTRUCTED unrelated owner key")
    first, second = base / "first.zip", base / "second.zip"
    receipt = kit.build_kit(installer, first)
    assert receipt.sha256 == sha256(first.read_bytes()).hexdigest()
    assert receipt.bytes == first.stat().st_size
    assert kit.main(["--wheel", str(installer), "--output", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()
    expected = {
        "README.md", "OWNER_BROWSER_LIFECYCLE.md", "scripts/prepare_owner_pilot.py",
        "scripts/prepare_owner_recovery.py", "scripts/verify_owner_recovery.py",
        f"artifacts/{setup.DEFAULT_PACKET.name}", f"artifacts/{setup.DEFAULT_WHEEL.name}",
    }
    with ZipFile(first) as archive:
        assert sorted(archive.namelist()) == sorted(expected | {"SHA256SUMS.txt"})
        assert archive.read("SHA256SUMS.txt").decode() == "".join(
            f"{sha256(archive.read(name)).hexdigest()}  {name}\n" for name in sorted(expected)
        )
        assert archive.read(f"artifacts/{setup.DEFAULT_WHEEL.name}") == installer.read_bytes()
        assert archive.read(f"artifacts/{setup.DEFAULT_PACKET.name}") == (
            setup.DEFAULT_PACKET.read_bytes()
        )
        assert all(archive.read(path) == (setup.REPOSITORY / path).read_bytes()
                   for path in expected if path.startswith("scripts/"))
        archive.extractall(base / "portable")
    for module in ("prepare_owner_pilot", "prepare_owner_recovery", "verify_owner_recovery"):
        result = subprocess.run(
            [sys.executable, "-m", f"scripts.{module}", "--help"],
            cwd=base / "portable", capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("problem", ["installer", "earlier", "packet", "link", "existing"])
def test_refuse_substituted_inputs_and_preserve_existing_kits(installer, problem, monkeypatch):
    output = installer.parent / "kit.zip"
    if problem in ("installer", "earlier"):
        installer.write_bytes(b"CONSTRUCTED other version")
        if problem == "earlier":
            earlier = sha256(installer.read_bytes()).hexdigest()
            monkeypatch.setattr(setup, "PREVIOUS_WHEEL_SHA256", earlier)
    elif problem == "packet":
        monkeypatch.setattr(setup, "DEFAULT_PACKET", installer)
    elif problem == "link":
        linked = installer.parent / "symlink.whl"
        linked.symlink_to(installer)
        installer = linked
    else:
        output.write_bytes(b"previous")
    before = set(output.parent.iterdir())
    assert kit.main(["--wheel", str(installer), "--output", str(output)]) == 2
    assert set(output.parent.iterdir()) == before
    if problem == "existing":
        assert output.read_bytes() == b"previous"
