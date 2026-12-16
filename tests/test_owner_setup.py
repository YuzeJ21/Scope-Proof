"""Owner setup refuses unsafe or incomplete inputs before changing the Mac."""

from __future__ import annotations

import errno
import hashlib
import os
import runpy
import shutil
import socket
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


def test_preflight_explains_older_python_before_loading_digest_helper(
    tmp_path, monkeypatch, capsys,
):
    owner = tmp_path / "owner"
    script = str(ROOT / "scripts/prepare_owner_pilot.py")
    # Start from the entry point to catch imports that precede the host check.
    with monkeypatch.context() as patch:
        patch.delattr(hashlib, "file_digest")
        patch.setattr(sys, "version_info", (3, 10, 0))
        patch.setattr(sys, "argv", [script, "--preflight", "--root", str(owner)])
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(script, run_name="__main__")
    assert stopped.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "Python 3.10" in output.err
    assert "Python 3.11 or newer" in output.err
    assert "Traceback" not in output.err
    assert not owner.exists()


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
    monkeypatch.setattr(setup, "LEGACY_WHEEL_SHA256", sha256(wheel.read_bytes()).hexdigest())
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
    result, wheel_hash, report_hash = setup.validate_setup(alias / "new-owner", **inputs)
    assert (wheel_hash, report_hash) == (setup.LEGACY_WHEEL_SHA256, setup.LEGACY_REPORT_SHA256)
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


@pytest.mark.parametrize("preflight", [True, False], ids=["preflight", "setup"])
def test_mkcert_requires_the_full_trust_approval_flag(preflight, monkeypatch):
    calls = []

    def capture(**kwargs):
        calls.append(kwargs["approve_local_trust"])
        return 0

    monkeypatch.setattr(setup, "preflight", capture)
    monkeypatch.setattr(setup, "prepare", capture)
    args = ["--tls-method", "mkcert"]
    if preflight:
        args.append("--preflight")
    flag = "--approve-local-trust"
    for length in range(3, len(flag)):
        with pytest.raises(SystemExit) as stopped:
            setup.main([*args, flag[:length]])
        assert stopped.value.code == 2
    assert calls == []
    assert setup.main([*args, flag]) == 0
    assert calls == [True]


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


def test_wrong_localhost_certificate_stops_preflight_and_installation(
    tmp_path, inputs, monkeypatch, capsys,
):
    certificate = tmp_path / "different-host.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-new", "-key", str(inputs["private_key"]),
         "-days", "1", "-subj", "/CN=example.invalid", "-out", str(certificate)],
        check=True, capture_output=True, timeout=15,
    )
    owner = tmp_path / "owner"
    arguments = {**inputs, "certificate": certificate}
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("must not install"),
    )

    assert setup.preflight(owner, **arguments) == 2
    output = capsys.readouterr().out
    assert "Blocked — Local TLS method" in output
    assert "localhost" in output
    with pytest.raises(ValueError, match="localhost"):
        setup.prepare(owner, **arguments)
    assert not owner.exists()


@pytest.mark.parametrize("method", ["provided", "mkcert"])
@pytest.mark.parametrize("wrong_host", [True, False], ids=["wrong-host", "localhost"])
def test_installed_tls_pair_is_checked_before_owner_prompt(
    tmp_path, inputs, monkeypatch, method, wrong_host,
):
    owner = tmp_path / "owner"
    certificate = tmp_path / "provided.pem"
    certificate.write_bytes(inputs["certificate"].read_bytes())
    staged = inputs["certificate"]
    if wrong_host:
        staged = tmp_path / "other-host.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-new", "-key", str(inputs["private_key"]),
             "-days", "1", "-subj", "/CN=example.invalid", "-out", str(staged)],
            check=True, capture_output=True, timeout=15,
        )
    arguments = {**inputs, "certificate": certificate}
    if method == "mkcert":
        arguments.update(
            tls_method="mkcert", approve_local_trust=True, certificate=None, private_key=None,
        )
        monkeypatch.setattr(shutil, "which", lambda name: "/fixture/mkcert")

    def simulate_install(command, **kwargs):
        if "pip" in command and method == "provided":
            # The supplied file can change while dependencies are being installed.
            certificate.write_bytes(staged.read_bytes())
        elif "-cert-file" in command:
            cert = Path(command[command.index("-cert-file") + 1])
            key = Path(command[command.index("-key-file") + 1])
            cert.write_bytes(staged.read_bytes())
            key.write_bytes(inputs["private_key"].read_bytes())
        elif "init" in command:
            if wrong_host:
                pytest.fail("must reject the installed TLS pair before requesting a password")
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)
    monkeypatch.setattr(subprocess, "run", simulate_install)
    if wrong_host:
        with pytest.raises(ValueError, match="localhost"):
            setup.prepare(owner, **arguments)
    else:
        with pytest.raises(subprocess.CalledProcessError) as stopped:
            setup.prepare(owner, **arguments)
        assert stopped.value.cmd[1] == "init"
    assert (owner / "tls/cert.pem").read_bytes() == staged.read_bytes()
    assert not (owner / "config/owner.json").exists()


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


def test_cli_preflight_accepts_portable_kit_without_creating_owner_files(
    tmp_path, inputs, monkeypatch, capsys,
):
    artifacts = tmp_path / "owner recovery media" / "artifacts"
    artifacts.mkdir(parents=True)
    wheel = artifacts / setup.DEFAULT_WHEEL.name
    packet = artifacts / setup.DEFAULT_PACKET.name
    wheel.write_bytes(inputs["wheel"].read_bytes())
    packet.write_bytes(inputs["packet"].read_bytes())
    monkeypatch.setattr(setup, "DEFAULT_PACKET", tmp_path / "missing-checkout-packet.zip")
    owner = tmp_path / "must-not-exist"
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("preflight must not install"),
    )
    code = setup.main([
        "--preflight", "--root", str(owner), "--wheel", str(wheel), "--packet", str(packet),
        "--tls-method", "provided", "--certificate", str(inputs["certificate"]),
        "--private-key", str(inputs["private_key"]),
    ])

    assert code == 0
    assert not owner.exists()
    output = capsys.readouterr().out
    assert "Passed — Verified wheel" in output
    assert "Passed — Constructed packet" in output


def test_preflight_reports_independent_blockers_without_creating_owner_files(
    tmp_path, inputs, monkeypatch, capsys,
):
    owner = tmp_path / "must-not-exist"
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(os, "access", lambda *args: False)

    def denied_socket(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(socket, "socket", denied_socket)
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("preflight must not install"),
    )
    assert setup.main([
        "--preflight", "--root", str(owner), "--wheel", str(inputs["wheel"]),
    ]) == 2

    assert not owner.exists()
    output = capsys.readouterr().out
    assert "Blocked — Interactive Terminal" in output
    assert "Blocked — New owner directory" in output
    assert "Passed — Verified wheel" in output
    assert "Passed — Constructed packet" in output
    assert "Blocked — Local TLS method" in output
    assert "Blocked — Loopback port 127.0.0.1:8443. Operation not permitted" in output
    assert "--root" in output and "--tls-method provided" in output
    assert "Terminal that permits local connections" in output
    assert "already in use" not in output
    assert "No files were installed" in output


def test_preflight_distinguishes_a_busy_port_from_denied_access(
    tmp_path, inputs, monkeypatch, capsys,
):
    def busy():
        raise OSError(errno.EADDRINUSE, "Address in use")

    monkeypatch.setattr(setup, "_socket_preflight", busy)
    owner = tmp_path / "new-owner"
    assert setup.preflight(owner, **inputs) == 2
    output = capsys.readouterr().out
    assert "already in use" in output
    assert "Terminal that permits local connections" not in output
    assert not owner.exists()


def test_preflight_distinguishes_missing_and_unverified_installers(
    tmp_path, inputs, monkeypatch, capsys,
):
    owner = tmp_path / "new-owner"
    wheel = tmp_path / "private-name.whl"
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)
    args = {**inputs, "wheel": wheel}
    assert setup.preflight(owner, **args) == 2
    missing = capsys.readouterr().out
    assert "--wheel" in missing and "extracted kit" in missing
    assert "differs" not in missing
    wheel.write_bytes(b"CONSTRUCTED unverified installer")
    assert setup.preflight(owner, **args) == 2
    mismatched = capsys.readouterr().out
    assert "differs" in mismatched and "missing" not in mismatched
    for output in (missing, mismatched):
        assert "Blocked — Verified wheel" in output
        assert "Passed — Constructed packet" in output
        assert wheel.name not in output
        assert "Expected Build B comparison" not in output
    assert not owner.exists()


@pytest.mark.parametrize("pin", [
    "CURRENT_WHEEL_SHA256", "PREVIOUS_WHEEL_SHA256", "REVISION_WHEEL_SHA256",
    "LEGACY_WHEEL_SHA256",
])
def test_preflight_identifies_earlier_installers_even_for_identical_reports(
    tmp_path, inputs, monkeypatch, capsys, pin,
):
    wheel = tmp_path / setup.DEFAULT_WHEEL.name
    wheel.write_bytes(pin.encode())
    monkeypatch.setattr(setup, pin, sha256(wheel.read_bytes()).hexdigest())
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    owner = tmp_path / "new-owner"
    assert setup.preflight(owner, **{**inputs, "wheel": wheel}) == 0
    output = capsys.readouterr().out
    earlier = pin != "CURRENT_WHEEL_SHA256"
    assert ("Earlier pilot installer" in output) is earlier
    assert ("matching recovery kit" in output) is earlier
    assert "browser trust" in output and "No files were installed" in output
    assert not owner.exists()


def test_preflight_rejects_wrong_wheel_and_unapproved_local_trust(tmp_path, inputs, capsys):
    damaged = tmp_path / "other.whl"
    damaged.write_bytes(b"CONSTRUCTED different wheel")
    owner = tmp_path / "must-not-exist"
    assert setup.main([
        "--preflight", "--root", str(owner), "--wheel", str(damaged),
        "--tls-method", "mkcert",
    ]) == 2

    assert not owner.exists()
    output = capsys.readouterr().out
    assert "Blocked — Verified wheel" in output
    assert "local trust changes need explicit approval" in output


def test_cli_setup_rejects_changed_portable_packet_before_creating_owner_files(
    tmp_path, inputs, monkeypatch, capsys,
):
    damaged = tmp_path / "constructed-ci-walkthrough.zip"
    damaged.write_bytes(inputs["packet"].read_bytes() + b"CONSTRUCTED tampering")
    owner = tmp_path / "must-not-exist"
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(
        setup, "_socket_preflight", lambda: pytest.fail("must validate the packet first"),
    )
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("must not start installation"),
    )

    assert setup.main([
        "--root", str(owner), "--wheel", str(inputs["wheel"]), "--packet", str(damaged),
        "--tls-method", "provided", "--certificate", str(inputs["certificate"]),
        "--private-key", str(inputs["private_key"]),
    ]) == 2

    assert not owner.exists()
    message = capsys.readouterr().err
    assert "constructed packet is missing or differs from its pinned SHA-256" in message


@pytest.mark.parametrize("other_approved", [False, True])
def test_changed_wheel_is_refused_at_install_path_before_execution(
    tmp_path, inputs, monkeypatch, other_approved,
):
    owner = tmp_path / "partial-owner"
    source = inputs["wheel"]
    original_copy = setup._copy_new
    replacement = b"CONSTRUCTED replacement before copy"
    if other_approved:
        monkeypatch.setattr(setup, "CURRENT_WHEEL_SHA256", sha256(replacement).hexdigest())

    def change_and_copy(path, destination):
        if path == source:
            path.write_bytes(replacement)
        original_copy(path, destination)

    monkeypatch.setattr(setup, "_copy_new", change_and_copy)
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: pytest.fail("must not execute changed wheel"),
    )
    with pytest.raises(ValueError, match=r"copied wheel.*pinned SHA-256"):
        setup.prepare(owner, **inputs)

    artifact = owner / "artifacts" / setup.DEFAULT_WHEEL.name
    assert artifact.read_bytes() == b"CONSTRUCTED replacement before copy"
    assert not (owner / "runtime").exists()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("crossed_report", [False, True])
def test_owner_install_checks_report_for_the_wheel_selected_at_preflight(
    tmp_path, inputs, monkeypatch, capsys, legacy, crossed_report,
):
    owner = tmp_path / "owner"
    legacy_report, current_report = b"earlier report", b"current report"
    current_wheel = b"CONSTRUCTED current installer"
    monkeypatch.setattr(setup, "CURRENT_WHEEL_SHA256", sha256(current_wheel).hexdigest())
    monkeypatch.setattr(setup, "LEGACY_REPORT_SHA256", sha256(legacy_report).hexdigest())
    monkeypatch.setattr(setup, "CURRENT_REPORT_SHA256", sha256(current_report).hexdigest())
    if not legacy:
        inputs["wheel"].write_bytes(current_wheel)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)

    def simulate_install(command, **kwargs):
        if "import-review" in command:
            source = Path(command[command.index("--input") + 1])
            shutil.copyfile(source, owner / "reviews" / f"{setup.REVIEW_ID}.json")
        if "ci-snapshot" in command:
            output = Path(command[command.index("--output") + 1])
            output.write_bytes(legacy_report if legacy != crossed_report else current_report)

    monkeypatch.setattr(subprocess, "run", simulate_install)
    assert setup.preflight(owner, **inputs) == 0
    expected = legacy_report if legacy else current_report
    output = capsys.readouterr().out
    assert sha256(expected).hexdigest() in output
    digest = sha256(inputs["wheel"].read_bytes()).hexdigest()
    assert digest in output
    if crossed_report:
        with pytest.raises(ValueError, match="constructed comparison"):
            setup.prepare(owner, **inputs)
    else:
        setup.prepare(owner, **inputs)
    inventory = (owner / "artifacts/SHA256SUMS.txt").read_text().splitlines()
    assert inventory[0] == f"{digest}  {setup.DEFAULT_WHEEL.name}"


def test_portable_wheel_is_staged_under_its_verified_install_name(tmp_path, inputs, monkeypatch):
    owner = tmp_path / "new-owner"
    portable = tmp_path / "scopeproof recovery copy.whl"
    portable.write_bytes(inputs["wheel"].read_bytes())
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(setup, "_socket_preflight", lambda: None)
    commands = []

    def stop_at_install(command, **kwargs):
        commands.append(command)
        if "pip" in command:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", stop_at_install)
    with pytest.raises(subprocess.CalledProcessError):
        setup.prepare(owner, **{**inputs, "wheel": portable})

    artifact = owner / "artifacts" / setup.DEFAULT_WHEEL.name
    assert artifact.read_bytes() == portable.read_bytes()
    assert commands[-1][-1] == f"{artifact}[pilot]"
    assert setup.DEFAULT_WHEEL.name in (owner / "artifacts/SHA256SUMS.txt").read_text()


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
