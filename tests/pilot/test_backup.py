"""Recover constructed saved reviews without rewriting claims or existing stores."""

import json
import os
from hashlib import sha256
from pathlib import Path

import pytest

from apps.pilot import backup
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.historical_analysis_fixture import historical_analysis_state

_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def saved(tmp_path):
    source = tmp_path / "reviews"
    source.mkdir(mode=0o700)
    raw = (_ROOT / "docs/examples/ci-handoff/source/inputs/B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(raw.decode(), require_recorded_facts=True)
    record = source / f"{state.review.review_id}.json"
    # Exact preservation includes the envelope's timestamp and non-default newlines.
    record.write_bytes(raw.replace(b"\n", b"\r\n"))
    historical = historical_analysis_state()
    JsonReviewStore(source).save(historical)
    originals = {p.name: p.read_bytes() for p in source.glob("*.json")}
    return source, originals, state, historical


def _archive(saved, tmp_path):
    source, *_ = saved
    path = tmp_path / "backup.json"
    backup.backup_reviews(source, path)
    return path


def test_backup_restore_reopens_exact_review_and_pending_history(saved, tmp_path, monkeypatch):
    source, originals, state, historical = saved
    marker = "CONSTRUCTED_SECRET_NOT_A_SAVED_REVIEW"
    monkeypatch.setenv("SCOPEPROOF_PILOT_CLIENT_SECRET", marker)
    (source / "oidc.toml").write_text(marker)
    path = tmp_path / "backup.json"
    receipt = backup.backup_reviews(source, path)
    assert receipt.action == "backed-up"
    assert receipt.record_count == 2
    assert receipt.total_record_bytes == sum(map(len, originals.values()))
    assert receipt.backup_sha256 == sha256(path.read_bytes()).hexdigest()
    assert marker not in path.read_text()

    target = tmp_path / "recovered"
    restored = backup.restore_reviews(path, target)
    assert restored.action == "restored"
    assert restored.backup_sha256 == receipt.backup_sha256
    assert {p.name: p.read_bytes() for p in target.glob("*.json")} == originals
    # A new store instance represents process restart; no in-memory authority is reused.
    reopened = JsonReviewStore(target)
    assert reopened.load(state.review.review_id) == state
    assert reopened.load(historical.review.review_id) == historical
    assert reopened.load(state.review.review_id).bundle.gate.verdict == state.bundle.gate.verdict
    assert not reopened.load(state.review.review_id).review.final_acceptance
    assert {p.name: p.read_bytes() for p in source.glob("*.json")} == originals
    assert not list(tmp_path.glob(".recovered-restore-*"))


def test_empty_store_is_explicitly_backed_up_and_restored(tmp_path):
    source = tmp_path / "empty"
    source.mkdir()
    archive = tmp_path / "empty-backup.json"
    assert backup.backup_reviews(source, archive).record_count == 0
    target = tmp_path / "restored"
    assert backup.restore_reviews(archive, target).record_count == 0
    assert target.is_dir() and list(target.iterdir()) == []


@pytest.mark.parametrize("damage", ["invalid", "owner", "symlink", "directory", "suffix", "name"])
def test_damaged_saved_record_is_not_silently_omitted(saved, tmp_path, damage):
    source, originals, *_ = saved
    path = source / next(iter(originals))
    if damage == "invalid":
        path.write_text("{}")
    elif damage == "owner":
        path.rename(source / "different-owner.json")
    elif damage == "symlink":
        original = tmp_path / "outside.json"
        original.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(original)
    elif damage == "directory":
        path.unlink()
        path.mkdir()
    elif damage == "suffix":
        path.unlink()
        path.with_suffix(".JSON").write_bytes(originals[path.name])
    else:
        path.rename(source / ".invalid.json")
    output = tmp_path / "must-not-exist.json"
    with pytest.raises((ValueError, OSError)):
        backup.backup_reviews(source, output)
    assert not output.exists()


def test_missing_source_and_relative_paths_fail_before_backup(saved, tmp_path):
    source, *_ = saved
    with pytest.raises(FileNotFoundError):
        backup.backup_reviews(tmp_path / "missing", tmp_path / "backup.json")
    with pytest.raises(ValueError, match="absolute"):
        backup.backup_reviews(Path("reviews"), tmp_path / "backup.json")
    with pytest.raises(ValueError, match="outside"):
        backup.backup_reviews(source, source / "backup.json")
    assert not (tmp_path / "backup.json").exists()


def test_backup_never_overwrites_existing_output(saved, tmp_path):
    path = tmp_path / "backup.json"
    path.write_bytes(b"existing backup")
    with pytest.raises(FileExistsError):
        backup.backup_reviews(saved[0], path)
    assert path.read_bytes() == b"existing backup"


@pytest.mark.parametrize("nested", [False, True])
def test_backup_rejects_another_spelling_of_review_storage(saved, monkeypatch, nested):
    source, originals, *_ = saved
    alias = source.with_name(source.name.upper())
    if alias == source:
        alias = source.with_name("review-alias")
    if not alias.exists():
        # Exercise the physical identity check on case-sensitive test volumes too.
        alias.mkdir()
        samefile = Path.samefile

        def same_file(path, other):
            return (path == alias and other == source) or samefile(path, other)

        monkeypatch.setattr(Path, "samefile", same_file)
    assert alias.samefile(source)
    parent = alias
    if nested:
        parent = alias / "exports"
        parent.mkdir()
    output = parent / "backup.json"
    assert not output.is_relative_to(source)

    with pytest.raises(ValueError, match="outside review storage"):
        backup.backup_reviews(source, output)

    assert not output.exists()
    assert {path.name: path.read_bytes() for path in source.glob("*.json")} == originals


@pytest.mark.parametrize("limit", ["MAX_BACKUP_RECORDS", "MAX_BACKUP_TOTAL_BYTES"])
def test_backup_inventory_limits_fail_before_publication(saved, tmp_path, monkeypatch, limit):
    monkeypatch.setattr(backup, limit, 0)
    path = tmp_path / "backup.json"
    with pytest.raises(ValueError, match="limit"):
        backup.backup_reviews(saved[0], path)
    assert not path.exists()


@pytest.mark.parametrize("remaining", [0, 1])
def test_backup_applies_remaining_budget_before_reading_each_record(
    saved, tmp_path, monkeypatch, remaining,
):
    source, originals, *_ = saved
    first, second = sorted(originals)
    budget = len(originals[first]) + remaining
    assert len(originals[second]) > remaining
    monkeypatch.setattr(backup, "MAX_BACKUP_TOTAL_BYTES", budget)
    raw_reads = []
    parsed_reads = []
    read_record = backup.read_text_no_follow
    load = JsonReviewStore.load

    def track_raw_read(path, **kwargs):
        raw_reads.append((path.name, kwargs.get("max_bytes")))
        return read_record(path, **kwargs)

    def track_load(store, review_id, **kwargs):
        parsed_reads.append(review_id)
        return load(store, review_id, **kwargs)

    monkeypatch.setattr(backup, "read_text_no_follow", track_raw_read)
    monkeypatch.setattr(JsonReviewStore, "load", track_load)
    output = tmp_path / "backup.json"

    with pytest.raises(ValueError, match="limit"):
        backup.backup_reviews(source, output)

    assert parsed_reads == []
    expected_reads = [(first, budget)]
    if remaining:
        expected_reads.append((second, remaining))
    assert raw_reads == expected_reads
    assert {p.name: p.read_bytes() for p in source.glob("*.json")} == originals
    assert not output.exists()


@pytest.mark.parametrize("damage", [
    "schema", "extra", "duplicate-id", "count", "size", "hash", "encoding", "owner",
    "invalid-record", "naive-time", "record-limit", "byte-limit",
])
def test_invalid_archive_is_fully_rejected_before_restore_writes(saved, tmp_path, damage):
    path = _archive(saved, tmp_path)
    payload = json.loads(path.read_bytes())
    record = payload["records"][0]
    if damage == "schema":
        payload["schema_version"] = "future"
    elif damage == "extra":
        payload["client_secret"] = "CONSTRUCTED_MUST_NOT_APPEAR_IN_ERROR"
    elif damage == "duplicate-id":
        payload["records"] = [record, record]
        payload["total_record_bytes"] = record["record_bytes"] * 2
    elif damage == "count":
        payload["total_record_bytes"] += 1
    elif damage == "size":
        record["record_bytes"] += 1
        payload["total_record_bytes"] += 1
    elif damage == "hash":
        record["record_sha256"] = "0" * 64
    elif damage == "encoding":
        record["record_base64"] = "%%%"
    elif damage == "owner":
        record["review_id"] = "wrong-owner"
        payload["records"].sort(key=lambda item: item["review_id"])
    elif damage == "invalid-record":
        record.update(record_base64="e30=", record_sha256=sha256(b"{}").hexdigest())
        payload["total_record_bytes"] += 2 - record["record_bytes"]
        record["record_bytes"] = 2
    elif damage == "naive-time":
        payload["created_at"] = "2026-11-30T00:00:00"
    elif damage == "record-limit":
        payload["records"] = [record] * (backup.MAX_BACKUP_RECORDS + 1)
    else:
        payload["total_record_bytes"] = backup.MAX_BACKUP_TOTAL_BYTES + 1
    path.write_text(json.dumps(payload))
    target = tmp_path / "restored"
    with pytest.raises(ValueError, match="malformed or invalid") as error:
        backup.restore_reviews(path, target)
    assert "CONSTRUCTED_MUST_NOT_APPEAR_IN_ERROR" not in str(error.value)
    assert not target.exists()
    assert not list(tmp_path.glob(".restored-restore-*"))


def test_archive_duplicate_json_keys_and_file_size_are_rejected(saved, tmp_path, monkeypatch):
    path = _archive(saved, tmp_path)
    path.write_text(path.read_text().replace('"records":', '"records": [], "records":', 1))
    with pytest.raises(ValueError, match="malformed"):
        backup.restore_reviews(path, tmp_path / "restored")
    monkeypatch.setattr(backup, "MAX_BACKUP_FILE_BYTES", 1)
    with pytest.raises(ValueError):
        backup.restore_reviews(path, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()


@pytest.mark.parametrize("kind", ["empty", "nonempty", "file", "symlink"])
def test_restore_preserves_every_existing_destination(saved, tmp_path, kind):
    archive = _archive(saved, tmp_path)
    target = tmp_path / "restored"
    if kind == "file":
        target.write_bytes(b"existing")
    elif kind == "symlink":
        target.symlink_to(tmp_path / "missing")
    else:
        target.mkdir()
        if kind == "nonempty":
            (target / "existing.txt").write_text("existing")
    identity = target.lstat()
    with pytest.raises(FileExistsError):
        backup.restore_reviews(archive, target)
    assert target.lstat() == identity
    if kind == "file":
        assert target.read_bytes() == b"existing"
    if kind == "nonempty":
        assert (target / "existing.txt").read_text() == "existing"


@pytest.mark.parametrize("damage", ["changed", "missing", "extra", "symlink"])
def test_restore_checks_staged_contents_before_publication(saved, tmp_path, monkeypatch, damage):
    source, originals, *_ = saved
    archive = _archive(saved, tmp_path)
    original_archive = archive.read_bytes()
    target = tmp_path / "restored"
    sync = backup._sync_directory

    def altered(directory):
        sync(directory)
        if directory == tmp_path:
            return
        record = directory / next(iter(originals))
        if damage == "changed":
            record.write_bytes(b"!" + record.read_bytes()[1:])
        elif damage == "extra":
            (directory / ".unexpected").write_bytes(b"{}")
        else:
            record.unlink()
            if damage == "symlink":
                record.symlink_to(source / record.name)

    monkeypatch.setattr(backup, "_sync_directory", altered)
    with pytest.raises((ValueError, OSError)):
        backup.restore_reviews(archive, target)
    assert not target.exists()
    assert not list(tmp_path.glob(".restored-restore-*"))
    assert archive.read_bytes() == original_archive
    assert {p.name: p.read_bytes() for p in source.glob("*.json")} == originals


def test_restore_leaves_replacement_staging_directory_untouched(saved, tmp_path, monkeypatch):
    archive = _archive(saved, tmp_path)
    sync = backup._sync_directory
    target = tmp_path / "restored"

    def replaced(directory):
        sync(directory)
        if directory != tmp_path:
            directory.rename(tmp_path / "original")
            directory.mkdir()
            for name, raw in saved[1].items():
                (directory / name).write_bytes(raw)

    monkeypatch.setattr(backup, "_sync_directory", replaced)
    with pytest.raises(ValueError, match="staging directory changed"):
        backup.restore_reviews(archive, target)
    assert not target.exists()
    replacement, = tmp_path.glob(".restored-restore-*")
    assert {p.name: p.read_bytes() for p in replacement.iterdir()} == saved[1]


def test_atomic_publication_refuses_a_racing_empty_destination(saved, tmp_path, monkeypatch):
    archive = _archive(saved, tmp_path)
    publish = backup._publish_directory
    target = tmp_path / "restored"

    def raced(stage, destination):
        destination.mkdir()
        publish(stage, destination)

    monkeypatch.setattr(backup, "_publish_directory", raced)
    with pytest.raises(FileExistsError):
        backup.restore_reviews(archive, target)
    assert target.is_dir() and list(target.iterdir()) == []
    assert not list(tmp_path.glob(".restored-restore-*"))


@pytest.mark.parametrize("interruption", [OSError, KeyboardInterrupt])
def test_interrupted_staging_never_publishes_partial_store(
    saved, tmp_path, monkeypatch, interruption,
):
    archive = _archive(saved, tmp_path)
    create = backup.atomic_create_text
    calls = 0

    def interrupted(path, content):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise interruption("CONSTRUCTED interrupted restore")
        return create(path, content)

    monkeypatch.setattr(backup, "atomic_create_text", interrupted)
    target = tmp_path / "restored"
    with pytest.raises(interruption):
        backup.restore_reviews(archive, target)
    assert not target.exists()
    assert not list(tmp_path.glob(".restored-restore-*"))


def test_symlinked_ancestors_and_backup_files_are_rejected(saved, tmp_path):
    archive = _archive(saved, tmp_path)
    parent = tmp_path / "linked"
    parent.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        backup.restore_reviews(archive, parent / "restored")
    linked_archive = tmp_path / "linked-backup.json"
    linked_archive.symlink_to(archive)
    with pytest.raises(ValueError):
        backup.restore_reviews(linked_archive, tmp_path / "restored")
    with pytest.raises(ValueError):
        backup.backup_reviews(parent / "reviews", tmp_path / "another.json")
    assert not (tmp_path / "restored").exists()


def test_parent_sync_failure_keeps_complete_published_recovery(saved, tmp_path, monkeypatch):
    archive = _archive(saved, tmp_path)
    sync = backup._sync_directory

    def interrupted(directory):
        if directory == tmp_path:
            raise OSError("CONSTRUCTED parent sync failure")
        sync(directory)

    monkeypatch.setattr(backup, "_sync_directory", interrupted)
    target = tmp_path / "restored"
    with pytest.raises(OSError, match="parent sync failure"):
        backup.restore_reviews(archive, target)
    assert {p.name: p.read_bytes() for p in target.glob("*.json")} == saved[1]
    assert not list(tmp_path.glob(".restored-restore-*"))


@pytest.mark.skipif(os.name == "nt", reason="Windows uses its native no-replace rename")
def test_unsupported_publication_fails_without_partial_destination(saved, tmp_path, monkeypatch):
    archive = _archive(saved, tmp_path)
    monkeypatch.setattr(backup.sys, "platform", "unsupported-owner-pilot-platform")
    target = tmp_path / "restored"
    with pytest.raises(OSError, match="unsupported"):
        backup.restore_reviews(archive, target)
    assert not target.exists()
    assert not list(tmp_path.glob(".restored-restore-*"))
