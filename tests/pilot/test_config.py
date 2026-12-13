"""One owner's credential and volume boundary fails closed before serving data."""

import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from apps.pilot import backup, config, server
from scopeproof_core.storage import atomic_files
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


def test_conflicting_configuration_is_refused_without_exposing_values(initialized):
    path, _, _ = initialized
    conflicting = '{"password_hash":"CONSTRUCTED_PRIVATE_VALUE",' + path.read_text()[1:]
    path.write_text(conflicting)

    with pytest.raises(ValueError, match="duplicate JSON field") as error:
        config.load_config(path)
    assert "CONSTRUCTED_PRIVATE_VALUE" not in str(error.value)
    assert path.read_text() == conflicting


def test_ambiguous_store_owner_blocks_startup_and_credential_rotation(initialized, tmp_path):
    path, store, _ = initialized
    marker = store / config.MARKER
    conflicting = '{"owner_username":"another-owner",' + marker.read_text()[1:]
    marker.write_text(conflicting)
    rotated = tmp_path / "rotated.json"

    with pytest.raises(ValueError, match="duplicate JSON field"):
        config.load_config(path)
    with pytest.raises(ValueError, match="duplicate JSON field"):
        config.initialize_pilot(rotated, store, password=_PASSWORD)
    assert not rotated.exists()
    assert marker.read_text() == conflicting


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


def _alternate_review_path(store, monkeypatch):
    alias = store.with_name(store.name.upper())
    probe = store.parent / "case-probe"
    probe.mkdir()
    if not probe.with_name(probe.name.upper()).exists():
        # Model the same directory identity on a case-sensitive test volume.
        alias.mkdir()
        samefile = Path.samefile

        def same_file(path, other):
            return (path == alias and other == store and store.exists()) or samefile(path, other)

        monkeypatch.setattr(Path, "samefile", same_file)
    return alias


@pytest.mark.parametrize("existing_store", [False, True])
def test_configuration_cannot_use_an_alias_of_review_storage(
    tmp_path, monkeypatch, existing_store,
):
    store = tmp_path / "reviews"
    if existing_store:
        store.mkdir(mode=0o700)
    path = _alternate_review_path(store, monkeypatch) / "config" / "owner.json"

    with pytest.raises(ValueError, match="configuration must be outside review storage"):
        config.initialize_pilot(path, store, password=_PASSWORD)

    assert not path.parent.exists()
    assert not (store / config.MARKER).exists()


@pytest.mark.parametrize("alias_file", ["certificate.pem", "key.pem"])
def test_tls_cannot_use_an_alias_of_review_storage(initialized, tmp_path, monkeypatch, alias_file):
    _, store, value = initialized
    aliased = _alternate_review_path(store, monkeypatch)
    certificate = (aliased if alias_file == "certificate.pem" else tmp_path) / "certificate.pem"
    key = (aliased if alias_file == "key.pem" else tmp_path) / "key.pem"
    for path in (certificate, key):
        path.write_text("constructed TLS fixture")
        path.chmod(0o600)
    monkeypatch.setattr(server.ssl, "SSLContext", lambda *_: pytest.fail("aliased TLS was loaded"))

    with pytest.raises(ValueError, match="TLS files must be absolute and outside review storage"):
        server.validate_tls(certificate, key, value)


def test_tls_checks_the_configured_hostname_for_a_ca_issued_leaf(initialized, tmp_path):
    if shutil.which("openssl") is None:
        pytest.skip("TLS fixture generation requires OpenSSL")
    _, _, value = initialized
    commands = (
        (
            "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=Constructed pilot authority", "-keyout", "authority.key",
            "-out", "authority.pem",
        ),
        (
            "req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
            "-keyout", "pilot.key", "-out", "pilot.csr",
        ),
        (
            "x509", "-req", "-in", "pilot.csr", "-CA", "authority.pem", "-CAkey", "authority.key",
            "-CAcreateserial", "-out", "pilot.pem", "-days", "1",
        ),
    )
    for command in commands:
        subprocess.run(
            ["openssl", *command], cwd=tmp_path, capture_output=True, check=True, timeout=15,
        )
    certificate, private_key = tmp_path / "pilot.pem", tmp_path / "pilot.key"
    private_key.chmod(0o600)
    assert server.validate_tls(certificate, private_key, value).minimum_version is (
        ssl.TLSVersion.TLSv1_2
    )
    different_origin = config.PilotConfig.model_validate({
        **value.model_dump(), "origin": "https://other-pilot.invalid:8443",
    })
    with pytest.raises(ValueError, match="configured pilot hostname"):
        server.validate_tls(certificate, private_key, different_origin)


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


@pytest.mark.parametrize("damage", ["symlink", "directory", "name", "suffix"])
def test_adoption_refuses_reviews_that_would_disappear_from_the_store(tmp_path, damage):
    storage = tmp_path / "recovered"
    storage.mkdir(mode=0o700)
    original = (_ROOT / "docs/examples/ci-handoff/source/inputs/B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(original.decode(), require_recorded_facts=True)
    record = storage / f"{state.review.review_id}.json"
    if damage == "symlink":
        outside = tmp_path / "outside.json"
        outside.write_bytes(original)
        record.symlink_to(outside)
    elif damage == "directory":
        record.mkdir()
    elif damage == "name":
        record.with_name(".invalid.json").write_bytes(original)
    else:
        record.with_suffix(".JSON").write_bytes(original)
    before = set(storage.iterdir())
    path = tmp_path / "owner.json"
    with pytest.raises(ValueError):
        config.initialize_pilot(path, storage, password=_PASSWORD)
    assert not path.exists()
    assert set(storage.iterdir()) == before


def test_adoption_rechecks_inventory_after_reading_saved_reviews(tmp_path, monkeypatch):
    storage = tmp_path / "recovered"
    storage.mkdir(mode=0o700)
    original = (_ROOT / "docs/examples/ci-handoff/source/inputs/B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(original.decode(), require_recorded_facts=True)
    record = storage / f"{state.review.review_id}.json"
    record.write_bytes(original)
    load = JsonReviewStore.load

    def changing(store, review_id):
        review = load(store, review_id)
        (storage / "later.json").write_text("{}")
        return review

    monkeypatch.setattr(JsonReviewStore, "load", changing)
    path = tmp_path / "owner.json"
    with pytest.raises(ValueError, match="inventory changed"):
        config.initialize_pilot(path, storage, password=_PASSWORD)
    assert not path.exists() and not (storage / config.MARKER).exists()
    assert record.read_bytes() == original
    assert (storage / "later.json").read_text() == "{}"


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


@pytest.mark.parametrize("refused_part", ["configuration", "marker"])
def test_initial_setup_write_failure_leaves_the_restored_store_unclaimed(
    tmp_path, monkeypatch, refused_part,
):
    storage = tmp_path / "recovered"
    storage.mkdir(mode=0o700)
    original = (_ROOT / "docs/examples/ci-handoff/source/inputs/B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(original.decode(), require_recorded_facts=True)
    record = storage / f"{state.review.review_id}.json"
    record.write_bytes(original)
    path = tmp_path / "configuration" / "owner.json"
    marker = storage / config.MARKER
    refused = path if refused_part == "configuration" else marker
    publish = atomic_files._atomic_create_text_with_receipt_unclaimed

    def deny_one_publication(target, text):
        if target == refused:
            raise PermissionError("Constructed publication refusal")
        return publish(target, text)

    with monkeypatch.context() as patch:
        patch.setattr(
            atomic_files, "_atomic_create_text_with_receipt_unclaimed", deny_one_publication,
        )
        with pytest.raises(PermissionError, match="Constructed publication refusal"):
            config.initialize_pilot(path, storage, password=_PASSWORD, owner_username="first-owner")

    assert not path.parent.exists()
    assert not marker.exists()
    assert record.read_bytes() == original
    result = config.initialize_pilot(
        path, storage, password=_PASSWORD, owner_username="corrected-owner",
    )
    assert config.load_config(path) == result
    assert result.owner_username == "corrected-owner"
    assert record.read_bytes() == original


def test_concurrent_initializers_publish_only_the_winning_configuration(tmp_path, monkeypatch):
    storage = tmp_path / "reviews"
    storage.mkdir(mode=0o700)
    marker = storage / config.MARKER
    publish = atomic_files._atomic_create_text_with_receipt_unclaimed
    both_ready = Barrier(2)

    def publish_competing_marker(target, text):
        if target == marker:
            both_ready.wait(timeout=10)
        return publish(target, text)

    monkeypatch.setattr(
        atomic_files, "_atomic_create_text_with_receipt_unclaimed", publish_competing_marker,
    )
    paths = {owner: tmp_path / f"{owner}.json" for owner in ("owner-one", "owner-two")}
    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = {
            owner: executor.submit(
                config.initialize_pilot, path, storage, password=_PASSWORD, owner_username=owner,
            )
            for owner, path in paths.items()
        }
    winners = [owner for owner, attempt in attempts.items() if attempt.exception() is None]
    winner, = winners
    loser, = paths.keys() - {winner}
    assert isinstance(attempts[loser].exception(), FileExistsError)
    assert not paths[loser].exists()
    result = config.load_config(paths[winner])
    assert result == attempts[winner].result()
    assert result.owner_username == winner


def test_reissuing_credentials_requires_a_stopped_pilot(initialized, tmp_path):
    path, store, value = initialized
    original = path.read_bytes()
    rotated = tmp_path / "rotated.json"
    replacement = "CONSTRUCTED-replacement-password-1234"
    with config.exclusive_pilot_store(value):
        with pytest.raises(ValueError, match="stop the active pilot"):
            config.initialize_pilot(rotated, store, password=replacement)
        assert not rotated.exists()
        assert path.read_bytes() == original

    reissued = config.initialize_pilot(rotated, store, password=replacement)
    assert reissued.storage_id == value.storage_id
    assert config.load_config(rotated).verify_password(replacement)
    assert not reissued.verify_password(_PASSWORD)
    assert path.read_bytes() == original


def test_rotation_holds_store_until_publication_and_rolls_back_on_marker_loss(
    initialized, tmp_path, monkeypatch,
):
    path, store, value = initialized
    rotated = tmp_path / "rotated.json"
    publish = config.atomic_create_text_with_receipt

    def lose_marker(target, text):
        with (
            pytest.raises(ValueError, match="stop the active pilot"),
            config.exclusive_pilot_store(value),
        ):
            pytest.fail("rotation released the store before publication")
        receipt = publish(target, text)
        (store / config.MARKER).unlink()
        return receipt

    monkeypatch.setattr(config, "atomic_create_text_with_receipt", lose_marker)
    with pytest.raises(FileNotFoundError):
        config.initialize_pilot(rotated, store, password=_PASSWORD)
    assert path.exists()
    assert not rotated.exists()


def test_missing_active_store_marker_cannot_be_reclaimed_as_a_restore(initialized, tmp_path):
    _, store, value = initialized
    marker = store / config.MARKER
    other = tmp_path / "other.json"
    with config.exclusive_pilot_store(value):
        marker.unlink()
        with pytest.raises(ValueError, match="missing its owner marker"):
            config.initialize_pilot(other, store, password=_PASSWORD, owner_username="other")
    assert not other.exists() and not marker.exists()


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
