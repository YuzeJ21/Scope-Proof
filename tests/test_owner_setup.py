"""Owner setup refuses unsafe or incomplete inputs before changing the Mac."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import prepare_owner_pilot as setup

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "posix", reason="owner setup requires POSIX")


@pytest.fixture(scope="module")
def tls_pair(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("requires local OpenSSL for the constructed certificate")
    directory = tmp_path_factory.mktemp("owner-setup-tls").resolve()
    certificate, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-out", str(certificate), "-keyout", str(key)],
        check=True, capture_output=True, timeout=15,
    )
    key.chmod(0o600)
    return certificate, key


@pytest.fixture
def inputs(tmp_path, monkeypatch, tls_pair):
    # A clean source checkout need not retain the ignored development wheel.
    # Pin constructed artifact bytes here; the real checked-in packet is used.
    wheel = tmp_path / "constructed.whl"
    wheel.write_bytes(b"CONSTRUCTED owner-setup wheel fixture\n")
    monkeypatch.setattr(setup, "VERIFIED_WHEEL_SHA256", sha256(wheel.read_bytes()).hexdigest())
    certificate, private_key = tls_pair
    return {
        "tls_method": "provided",
        "approve_local_trust": False,
        "certificate": certificate,
        "private_key": private_key,
        "wheel": wheel,
        "packet": ROOT / "docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip",
    }


@pytest.mark.parametrize("contains_data", [False, True])
def test_existing_owner_root_is_refused_without_changing_it(tmp_path, inputs, contains_data):
    owner = tmp_path / "owner"
    owner.mkdir(mode=0o700)
    saved = owner / "existing-review.json"
    if contains_data:
        saved.write_bytes(b"CONSTRUCTED existing owner data\n")
    before = {item.name: item.read_bytes() for item in owner.iterdir()}
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, **inputs)
    assert {item.name: item.read_bytes() for item in owner.iterdir()} == before
    assert stat.S_IMODE(owner.stat().st_mode) == 0o700


def test_symlink_owner_root_is_refused_and_target_preserved(tmp_path, inputs):
    real = tmp_path / "existing-owner"
    real.mkdir(mode=0o700)
    saved = real / "keep.txt"
    saved.write_bytes(b"CONSTRUCTED existing owner bytes")
    alias = tmp_path / "owner-link"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(alias, **inputs)
    assert alias.is_symlink()
    assert saved.read_bytes() == b"CONSTRUCTED existing owner bytes"
    assert set(item.name for item in real.iterdir()) == {"keep.txt"}


@pytest.mark.parametrize("git_marker_is_file", [False, True])
def test_owner_root_cannot_be_nested_inside_a_checkout(tmp_path, inputs, git_marker_is_file):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    marker = checkout / ".git"
    if git_marker_is_file:
        marker.write_text("gitdir: /CONSTRUCTED/unavailable\n")
    else:
        marker.mkdir()
    owner = checkout / "nested" / "owner"
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, **inputs)
    assert not (checkout / "nested").exists()
    assert marker.exists()


def test_parent_alias_is_canonicalized_without_creating_owner_data(tmp_path, inputs):
    real_parent = tmp_path / "canonical-parent"
    real_parent.mkdir()
    alias = tmp_path / "parent-alias"
    alias.symlink_to(real_parent, target_is_directory=True)
    result = setup.validate_setup(alias / "new-owner", **inputs)
    assert result == real_parent.resolve() / "new-owner"
    assert not result.exists()


@pytest.mark.parametrize("name", ["wheel", "packet"])
def test_tampered_artifact_is_refused_before_creating_root(tmp_path, inputs, name):
    original = inputs[name]
    damaged = tmp_path / f"tampered-{name}"
    damaged.write_bytes(original.read_bytes() + b"CONSTRUCTED tampering")
    arguments = {**inputs, name: damaged}
    owner = tmp_path / "must-not-exist"
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, **arguments)
    assert not owner.exists()
    assert damaged.read_bytes().endswith(b"CONSTRUCTED tampering")


def test_noninteractive_setup_is_refused_without_creating_root(tmp_path, inputs):
    owner = tmp_path / "must-not-exist"
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, interactive=False, **inputs)
    assert not owner.exists()


def test_mkcert_needs_explicit_local_trust_approval(tmp_path, inputs):
    owner = tmp_path / "must-not-exist"
    arguments = {**inputs, "tls_method": "mkcert", "approve_local_trust": False}
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, **arguments)
    assert not owner.exists()


@pytest.mark.parametrize("missing", [("certificate",), ("private_key",),
    ("certificate", "private_key")])
def test_provided_certificate_requires_the_complete_pair(tmp_path, inputs, missing):
    arguments = {**inputs, **dict.fromkeys(missing)}
    owner = tmp_path / "must-not-exist"
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, **arguments)
    assert not owner.exists()


def test_provided_private_key_must_already_be_private(tmp_path, inputs):
    exposed_key = tmp_path / "exposed-key.pem"
    exposed_key.write_bytes(inputs["private_key"].read_bytes())
    exposed_key.chmod(0o644)
    owner = tmp_path / "must-not-exist"
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, **{**inputs, "private_key": exposed_key})
    assert not owner.exists()
    assert stat.S_IMODE(exposed_key.stat().st_mode) == 0o644


def test_unmatched_provided_key_is_refused(tmp_path, inputs):
    wrong_key = tmp_path / "wrong-key.pem"
    subprocess.run(
        ["openssl", "genrsa", "-out", str(wrong_key), "2048"],
        check=True, capture_output=True, timeout=15,
    )
    wrong_key.chmod(0o600)
    owner = tmp_path / "must-not-exist"
    with pytest.raises((ValueError, OSError)):
        setup.validate_setup(owner, **{**inputs, "private_key": wrong_key})
    assert not owner.exists()


def test_socket_failure_precedes_directory_creation_and_installation(tmp_path, inputs, monkeypatch):
    owner = tmp_path / "must-not-exist"
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))

    def unavailable():
        raise OSError("CONSTRUCTED loopback prerequisite denied")

    monkeypatch.setattr(setup, "_socket_preflight", unavailable)
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("must not install or configure"),
    )
    with pytest.raises(OSError, match="CONSTRUCTED loopback prerequisite denied"):
        setup.prepare(owner, **inputs)
    assert not owner.exists()


def test_copy_new_is_private_and_never_replaces_existing_bytes(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.write_bytes(b"CONSTRUCTED original artifact")
    setup._copy_new(source, destination)
    assert destination.read_bytes() == source.read_bytes()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    source.write_bytes(b"CONSTRUCTED replacement artifact")
    with pytest.raises((ValueError, OSError)):
        setup._copy_new(source, destination)
    assert destination.read_bytes() == b"CONSTRUCTED original artifact"


def test_unknown_password_argument_is_rejected_without_echoing_secret(monkeypatch, capsys):
    marker = "CONSTRUCTED-unsupported-password-must-not-be-printed"
    monkeypatch.setattr(
        setup, "prepare", lambda *args, **kwargs: pytest.fail("must reject arguments first"),
    )
    with pytest.raises(SystemExit) as result:
        setup.main(["--tls-method", "provided", "--password", marker])
    assert result.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "Owner setup arguments refused" in output.err
    assert marker not in output.err
