"""Operator commands keep credentials out of output and recovery out of active stores."""

import json
import os
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.pilot import cli, config, server
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.version import __version__

pytestmark = pytest.mark.skipif(os.name != "posix", reason="owner pilot requires POSIX permissions")
_ROOT = Path(__file__).resolve().parents[2]
_PASSWORD = "CONSTRUCTED-owner-password-123456789"


@pytest.fixture
def initialized(tmp_path):
    path, storage = tmp_path / "owner.json", tmp_path / "reviews"
    value = config.initialize_pilot(path, storage, password=_PASSWORD)
    return path, storage, value


def _interactive_passwords(monkeypatch, *passwords):
    prompts = []
    values = iter(passwords)
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))

    def hidden_prompt(prompt):
        prompts.append(prompt)
        return next(values)

    monkeypatch.setattr(cli.getpass, "getpass", hidden_prompt)
    return prompts


def _assert_refused(capsys, *secrets):
    result = capsys.readouterr()
    assert result.out == ""
    assert "Pilot operation refused." in result.err
    for secret in secrets:
        assert secret not in result.err


def test_init_uses_hidden_password_prompts_and_prints_only_setup_receipt(
    tmp_path, monkeypatch, capsys,
):
    prompts = _interactive_passwords(monkeypatch, _PASSWORD, _PASSWORD)
    path, storage = tmp_path / "owner.json", tmp_path / "reviews"
    assert cli.main([
        "init", "--config", str(path), "--storage-dir", str(storage),
        "--owner", "constructed-owner", "--origin", "https://localhost:9443",
    ]) == 0
    output = capsys.readouterr()
    receipt = json.loads(output.out)
    assert len(prompts) == 2
    assert output.err == ""
    assert set(receipt) == {"schema_version", "config_file", "storage_id", "origin"}
    loaded = config.load_config(path)
    assert receipt["storage_id"] == loaded.storage_id
    assert receipt["config_file"] == str(path)
    assert receipt["origin"] == "https://localhost:9443"
    assert loaded.owner_username == "constructed-owner"
    assert loaded.verify_password(_PASSWORD)
    assert all(value not in output.out for value in (
        _PASSWORD, loaded.password_hash, loaded.password_salt,
    ))


def test_non_tty_initialization_refuses_without_reading_password_or_creating_state(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(cli.getpass, "getpass", lambda *_: pytest.fail("must not read stdin"))
    path, storage = tmp_path / "owner.json", tmp_path / "reviews"
    assert cli.main([
        "init", "--config", str(path), "--storage-dir", str(storage),
    ]) == 2
    _assert_refused(capsys, _PASSWORD)
    assert not path.exists() and not storage.exists()


def test_password_confirmation_mismatch_leaves_no_initialized_state(
    tmp_path, monkeypatch, capsys,
):
    _interactive_passwords(monkeypatch, _PASSWORD, "CONSTRUCTED-mismatched-password-1234")
    path, storage = tmp_path / "owner.json", tmp_path / "reviews"
    assert cli.main([
        "init", "--config", str(path), "--storage-dir", str(storage),
    ]) == 2
    _assert_refused(capsys, _PASSWORD, "CONSTRUCTED-mismatched-password-1234")
    assert not path.exists() and not storage.exists()


def test_existing_configuration_is_preserved_by_repeat_init(
    initialized, tmp_path, monkeypatch, capsys,
):
    path, _, value = initialized
    original = path.read_bytes()
    _interactive_passwords(monkeypatch, _PASSWORD, _PASSWORD)
    other = tmp_path / "other-reviews"
    assert cli.main([
        "init", "--config", str(path), "--storage-dir", str(other),
    ]) == 2
    _assert_refused(capsys, _PASSWORD, value.password_hash)
    assert path.read_bytes() == original
    assert not other.exists()


def test_malformed_configuration_error_does_not_render_its_contents(
    initialized, tmp_path, capsys,
):
    path, _, _ = initialized
    marker = "CONSTRUCTED_SECRET_MUST_NOT_BE_IN_DIAGNOSTICS"
    path.write_text(json.dumps({"client_secret": marker}))
    output = tmp_path / "backup.json"
    assert cli.main(["backup", "--config", str(path), "--output", str(output)]) == 2
    _assert_refused(capsys, marker)
    assert not output.exists()


def test_backup_and_restore_commands_preserve_the_complete_build_b_record(
    initialized, tmp_path, capsys,
):
    path, storage, value = initialized
    original = (_ROOT / "docs/examples/ci-handoff/source/inputs/B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(original.decode(), require_recorded_facts=True)
    name = f"{state.review.review_id}.json"
    (storage / name).write_bytes(original)
    archive = tmp_path / "backup.json"
    assert cli.main(["backup", "--config", str(path), "--output", str(archive)]) == 0
    exported = capsys.readouterr()
    receipt = json.loads(exported.out)
    assert receipt["action"] == "backed-up" and receipt["record_count"] == 1
    assert receipt["backup_sha256"] == sha256(archive.read_bytes()).hexdigest()
    assert exported.err == ""
    assert _PASSWORD not in exported.out and value.password_hash not in exported.out

    target = tmp_path / "recovered"
    assert cli.main([
        "restore", "--backup", str(archive), "--destination", str(target),
    ]) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["action"] == "restored"
    assert restored["backup_sha256"] == receipt["backup_sha256"]
    assert (storage / name).read_bytes() == (target / name).read_bytes() == original
    assert JsonReviewStore(target).load(state.review.review_id) == state
    assert not JsonReviewStore(target).load(state.review.review_id).review.final_acceptance
    assert cli.main([
        "restore", "--backup", str(archive), "--destination", str(target),
    ]) == 2
    _assert_refused(capsys, _PASSWORD, value.password_hash)
    assert (target / name).read_bytes() == original


def test_backup_command_refuses_an_active_pilot_lease(initialized, tmp_path, capsys):
    path, _, value = initialized
    archive = tmp_path / "must-not-exist.json"
    with config.exclusive_pilot_store(value):
        assert cli.main([
            "backup", "--config", str(path), "--output", str(archive),
        ]) == 2
    _assert_refused(capsys, _PASSWORD, value.password_hash)
    assert not archive.exists()


@pytest.mark.parametrize("filename", ["backup.json", "nested/backup.json"])
def test_backup_command_refuses_an_output_inside_review_storage(
    initialized, capsys, filename,
):
    path, storage, value = initialized
    output = storage / filename
    assert cli.main(["backup", "--config", str(path), "--output", str(output)]) == 2
    _assert_refused(capsys, _PASSWORD, value.password_hash)
    assert not output.exists() and not (storage / "nested").exists()


def test_version_prints_without_loading_configuration_or_starting_service(monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda *_: pytest.fail("must not load a store"))
    monkeypatch.setattr(server, "serve", lambda *_: pytest.fail("must not launch a listener"))
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"scopeproof-pilot {__version__}\n"


@pytest.mark.parametrize("command", ["check", "serve"])
def test_check_and_serve_receive_only_explicit_configuration_and_tls_paths(
    initialized, tmp_path, monkeypatch, capsys, command,
):
    path, _, value = initialized
    certificate, key = tmp_path / "explicit-cert.pem", tmp_path / "explicit-key.pem"
    calls = []

    def checked(actual_certificate, actual_key, actual_config):
        calls.append((actual_config, actual_certificate, actual_key))
        with (
            pytest.raises(ValueError, match="stop the active pilot"),
            config.exclusive_pilot_store(actual_config),
        ):
            pytest.fail("check must hold the pilot maintenance lease")

    def served(actual_config, *, certificate, private_key):
        calls.append((actual_config, certificate, private_key))

    monkeypatch.setattr(server, "validate_tls", checked)
    monkeypatch.setattr(server, "serve", served)
    assert cli.main([
        command, "--config", str(path), "--certificate", str(certificate),
        "--private-key", str(key),
    ]) == 0
    assert calls == [(value, certificate, key)]
    output = capsys.readouterr()
    assert output.err == ""
    assert _PASSWORD not in output.out and value.password_hash not in output.out
    if command == "check":
        assert json.loads(output.out)["storage_id"] == value.storage_id
    else:
        assert output.out == ""


@pytest.mark.parametrize("failure", [ValueError, OSError, RuntimeError, ImportError])
def test_server_startup_failure_is_generic_and_does_not_echo_exception_values(
    initialized, tmp_path, monkeypatch, capsys, failure,
):
    path, _, value = initialized
    marker = "CONSTRUCTED_STARTUP_CREDENTIAL_MUST_NOT_APPEAR"

    def failed(*args, **kwargs):
        raise failure(marker)

    monkeypatch.setattr(server, "serve", failed)
    assert cli.main([
        "serve", "--config", str(path), "--certificate", str(tmp_path / "cert.pem"),
        "--private-key", str(tmp_path / "key.pem"),
    ]) == 2
    _assert_refused(capsys, marker, _PASSWORD, value.password_hash)


def test_password_arguments_and_incomplete_tls_options_fail_without_echoing_values(
    initialized, capsys,
):
    path, storage, _ = initialized
    marker = "CONSTRUCTED_ARGV_PASSWORD_MUST_NOT_APPEAR"
    for arguments in (
        ["init", "--config", str(path), "--storage-dir", str(storage), "--password", marker],
        ["serve", "--config", str(path)],
        ["check", "--config", str(path), "--private-key", marker],
    ):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(arguments)
        assert exit_info.value.code == 2
        output = capsys.readouterr()
        assert output.out == ""
        assert marker not in output.err
        assert output.err.strip()


def test_interrupted_password_prompt_does_not_initialize_or_print_credentials(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))

    def interrupted(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.getpass, "getpass", interrupted)
    path, storage = tmp_path / "owner.json", tmp_path / "reviews"
    assert cli.main([
        "init", "--config", str(path), "--storage-dir", str(storage),
    ]) == 130
    output = capsys.readouterr()
    assert output.out == output.err == ""
    assert not path.exists() and not storage.exists()
