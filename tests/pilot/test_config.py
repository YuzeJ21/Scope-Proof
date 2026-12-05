"""One owner's credential and volume boundary fails closed before serving data."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from apps.pilot import backup, config
from scopeproof_core.storage.json_store import JsonReviewStore

pytestmark = pytest.mark.skipif(os.name != "posix", reason="owner pilot requires POSIX permissions")
_ROOT = Path(__file__).resolve().parents[2]
_PASSWORD = "CONSTRUCTED-owner-password-123456789"


@pytest.fixture
def initialized(tmp_path):
    path = tmp_path / "owner.json"
    store = tmp_path / "reviews"
    value = config.initialize_pilot(path, store, password=_PASSWORD)
    return path, store, value


def test_initialize_persists_private_hash_and_reloads_exact_volume(initialized):
    path, store, value = initialized
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.stat().st_mode) == 0o700
    payload = json.loads(path.read_bytes())
    assert _PASSWORD not in path.read_text()
    assert payload["password_hash"] != _PASSWORD
    assert len(payload["password_hash"]) == 64
    assert len(payload["password_salt"]) == 32
    assert payload["password_hash"] not in repr(value)
    assert payload["password_salt"] not in repr(value)
    assert config.load_config(path) == value
    assert value.verify_password(_PASSWORD)
    assert not value.verify_password("CONSTRUCTED-wrong-password-123456789")
    assert config.validate_storage(value) == store
    assert value.hostname == "localhost" and value.port == 8443


@pytest.mark.parametrize("candidate", [None, b"not-text", [], "", "x" * 19, "x" * 257,
    "\ud800" * 20, "valid-length-but\x00wrong-password"])
def test_malformed_password_candidate_is_false_without_exception(initialized, candidate):
    assert initialized[2].verify_password(candidate) is False


@pytest.mark.parametrize("password", [None, b"not-text", "x" * 19, "x" * 257,
    "CONSTRUCTED-password\nwith-newline", "CONSTRUCTED-password\rwith-return",
    "CONSTRUCTED-password\x00with-null", "CONSTRUCTED-password\twith-tab",
    "CONSTRUCTED-password\vwith-vertical-tab", "CONSTRUCTED-password\x7fwith-delete",
    "\ud800" * 20])
def test_invalid_initial_password_creates_no_store_or_configuration(tmp_path, password):
    path, store = tmp_path / "owner.json", tmp_path / "reviews"
    with pytest.raises((ValueError, UnicodeError)):
        config.initialize_pilot(path, store, password=password)
    assert not path.exists() and not store.exists()


@pytest.mark.parametrize("origin", [
    "https://localhost:8443", "https://127.0.0.1:8443", "https://pilot.example.test",
    "https://pilot-owner.example.test:9443",
])
def test_explicit_canonical_https_origins_are_accepted(tmp_path, origin):
    value = config.initialize_pilot(
        tmp_path / "owner.json", tmp_path / "reviews", password=_PASSWORD, origin=origin,
    )
    assert value.origin == origin
    assert value.port == (9443 if ":9443" in origin else 8443 if ":8443" in origin else 443)


@pytest.mark.parametrize("origin", [
    "http://localhost:8443", "https://", "https://pilot.example.test/",
    "https://pilot.example.test/review", "https://pilot.example.test?token=x",
    "https://pilot.example.test#fragment", "https://owner:password@pilot.example.test",
    "https://PILOT.example.test", "https://pilot.example.test:443",
    "https://pilot.example.test:0", "https://pilot.example.test:65536",
    "https://pilot.example.test:not-a-port", "https://[::1]:8443",
    "https://pilot_unsafe.example.test", "https://..", "https://-pilot.example.test",
    "https://pilot-.example.test", "https://pilot..example.test",
    "https://" + "x" * 64 + ".example.test", "https://pïlot.example.test",
])
def test_invalid_origins_are_rejected_before_storage_creation(tmp_path, origin):
    path, store = tmp_path / "owner.json", tmp_path / "reviews"
    with pytest.raises(ValueError):
        config.initialize_pilot(path, store, password=_PASSWORD, origin=origin)
    assert not path.exists() and not store.exists()


@pytest.mark.parametrize("mode", [0o500, 0o750, 0o755, 0o770, 0o777])
def test_shared_storage_permissions_are_rejected_without_chmod(initialized, mode):
    path, store, _ = initialized
    store.chmod(mode)
    with pytest.raises(ValueError, match="owner-owned"):
        config.load_config(path)
    assert stat.S_IMODE(store.stat().st_mode) == mode


@pytest.mark.parametrize("mode", [0o640, 0o644, 0o666])
def test_shared_configuration_permissions_are_rejected(initialized, mode):
    path, _, _ = initialized
    path.chmod(mode)
    with pytest.raises(ValueError, match="configuration must be owner-owned"):
        config.load_config(path)
    assert stat.S_IMODE(path.stat().st_mode) == mode


def test_current_os_user_must_own_storage_and_configuration(initialized, monkeypatch):
    path, _, value = initialized
    real_uid = os.getuid()
    monkeypatch.setattr(config.os, "getuid", lambda: real_uid + 1)
    with pytest.raises(ValueError, match="configuration must be owner-owned"):
        config.load_config(path)
    with pytest.raises(ValueError, match="storage must be owner-owned"):
        config.validate_storage(value)


@pytest.mark.parametrize("damage", ["missing", "identity", "owner", "malformed", "extra"])
def test_missing_or_replaced_volume_marker_refuses_launch(initialized, damage):
    path, store, _ = initialized
    marker = store / config.MARKER
    if damage == "missing":
        marker.unlink()
    elif damage == "malformed":
        marker.write_text("{}")
    else:
        payload = json.loads(marker.read_bytes())
        if damage == "identity":
            payload["storage_id"] = "f" * 32
        elif damage == "owner":
            payload["owner_username"] = "different-owner"
        else:
            payload["extra"] = "unrecognized"
        marker.write_text(json.dumps(payload))
    with pytest.raises((ValueError, FileNotFoundError)):
        config.load_config(path)
    if damage == "missing":
        assert not marker.exists()


def test_missing_configured_volume_never_creates_fallback_store(initialized, tmp_path):
    path, store, _ = initialized
    displaced = tmp_path / "displaced-volume"
    store.rename(displaced)
    with pytest.raises(FileNotFoundError):
        config.load_config(path)
    assert not store.exists()
    assert (displaced / config.MARKER).is_file()


def test_existing_configuration_is_never_replaced_or_used_to_create_another_store(
    initialized, tmp_path,
):
    path, _, _ = initialized
    original = path.read_bytes()
    another = tmp_path / "another-store"
    with pytest.raises(FileExistsError):
        config.initialize_pilot(path, another, password="CONSTRUCTED-another-password-1234")
    assert path.read_bytes() == original
    assert not another.exists()


@pytest.mark.parametrize("location", ["inside", "descendant"])
def test_configuration_cannot_be_stored_inside_review_volume(tmp_path, location):
    store = tmp_path / "reviews"
    path = store / "owner.json" if location == "inside" else store / "config/owner.json"
    with pytest.raises(ValueError, match="outside"):
        config.initialize_pilot(path, store, password=_PASSWORD)
    assert not path.exists() and not store.exists()


def test_relative_and_symlinked_storage_or_config_paths_are_rejected(initialized, tmp_path):
    path, store, value = initialized
    with pytest.raises(ValueError, match="absolute"):
        config.load_config(Path("owner.json"))
    linked_config = tmp_path / "linked-owner.json"
    linked_config.symlink_to(path)
    with pytest.raises(ValueError):
        config.load_config(linked_config)
    linked_store = tmp_path / "linked-reviews"
    linked_store.symlink_to(store, target_is_directory=True)
    with pytest.raises(ValueError):
        config.validate_storage(value.model_copy(update={"storage_dir": str(linked_store)}))
    marker = store / config.MARKER
    outside_marker = tmp_path / "saved-marker"
    marker.rename(outside_marker)
    marker.symlink_to(outside_marker)
    with pytest.raises(ValueError):
        config.load_config(path)


def test_configuration_symlinked_ancestor_is_rejected(initialized, tmp_path):
    path, _, _ = initialized
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        config.load_config(linked_parent / path.name)


def test_restored_store_can_be_adopted_without_rewriting_build_b_review(initialized, tmp_path):
    _, store, value = initialized
    original = (_ROOT / "docs/examples/ci-handoff/source/inputs/B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(original.decode(), require_recorded_facts=True)
    name = f"{state.review.review_id}.json"
    (store / name).write_bytes(original)
    archive = tmp_path / "backup.json"
    backup.backup_reviews(store, archive)
    restored = tmp_path / "recovered"
    backup.restore_reviews(archive, restored)
    restored_config = tmp_path / "recovered-owner.json"
    recovered = config.initialize_pilot(
        restored_config, restored, password=_PASSWORD, owner_username=value.owner_username,
    )
    assert config.load_config(restored_config) == recovered
    assert (restored / name).read_bytes() == original
    assert JsonReviewStore(restored).load(state.review.review_id) == state
    # Reissuing credentials for the same marked owner preserves its volume identity.
    reissued = config.initialize_pilot(
        tmp_path / "reissued-owner.json", restored, password="CONSTRUCTED-reissued-password-1234",
        owner_username=value.owner_username,
    )
    assert reissued.storage_id == recovered.storage_id
    assert (restored / name).read_bytes() == original
    with pytest.raises(ValueError, match="cannot change owner"):
        config.initialize_pilot(
            tmp_path / "different-owner.json", restored, password=_PASSWORD,
            owner_username="different-owner",
        )
    assert (restored / name).read_bytes() == original


def test_exclusive_store_lease_blocks_other_maintenance_and_releases_cleanly(initialized):
    _, store, value = initialized
    with (
        config.exclusive_pilot_store(value),
        pytest.raises(ValueError, match="stop the active pilot"),
        config.exclusive_pilot_store(value),
    ):
        pytest.fail("a second process lease must not be granted")
    with config.exclusive_pilot_store(value) as selected:
        assert selected == store


def test_store_lease_prevents_a_second_os_process(initialized, tmp_path):
    path, _, value = initialized
    program = """
from pathlib import Path
import sys
from apps.pilot.config import exclusive_pilot_store, load_config
try:
    with exclusive_pilot_store(load_config(Path(sys.argv[1]))):
        pass
except ValueError:
    raise SystemExit(7)
"""
    environment = {**os.environ, "PYTHONPATH": str(_ROOT)}
    command = [sys.executable, "-B", "-c", program, str(path)]
    with config.exclusive_pilot_store(value):
        child = subprocess.run(
            command, cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=15,
            check=False,
        )
    assert child.returncode == 7, child.stderr
    after = subprocess.run(
        command, cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=15,
        check=False,
    )
    assert after.returncode == 0, after.stderr
