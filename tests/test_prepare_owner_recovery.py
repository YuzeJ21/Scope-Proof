"""Exercise the constructed owner handoff with real saved records and backup APIs."""

from __future__ import annotations

import os
import shutil
from hashlib import sha256
from zipfile import ZipFile

import pytest

from apps.pilot.backup import restore_reviews
from apps.pilot.config import exclusive_pilot_store, initialize_pilot, load_config
from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.storage.json_store import JsonReviewStore
from scripts import prepare_owner_pilot as setup
from scripts import prepare_owner_recovery as prepare
from scripts import verify_owner_recovery as verify
from scripts.verify_owner_recovery import verify_recovery

pytestmark = pytest.mark.skipif(os.name != "posix", reason="owner pilot requires POSIX")
_CONFIG = "owner-rotated.json"
_REPORT = "browser-rotated-comparison.html"
_RECORD = f"reviews/{setup.REVIEW_ID}.json"
_ARGS = ["--config", _CONFIG, "--report", _REPORT, "--name", "build-b-001"]


@pytest.mark.parametrize(("command", "args"), [
    (prepare, ["--root", "/owner", *_ARGS]),
    (verify, ["/received", "--inventory-sha256", "a" * 64]),
])
def test_reject_unknown_password_option_without_echoing_it(command, args, capsys):
    marker = "CONSTRUCTED-unsupported-password"
    with pytest.raises(SystemExit) as stopped:
        command.main([*args, "--password", marker])
    assert stopped.value.code == 2
    output = capsys.readouterr()
    assert marker not in output.err + output.out


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "owner"
    root.mkdir(mode=0o700)
    for folder in ("config", "artifacts", "backups", "exports"):
        (root / folder).mkdir(mode=0o700)
    initialize_pilot(
        root / "config" / _CONFIG, root / "reviews", password="CONSTRUCTED-owner-secret",
    )
    wheel = root / "artifacts" / setup.DEFAULT_WHEEL.name
    wheel.write_bytes(b"CONSTRUCTED installer")
    digest = sha256(wheel.read_bytes()).hexdigest()
    monkeypatch.setattr(setup, "CURRENT_WHEEL_SHA256", digest)
    packet = root / "artifacts" / setup.DEFAULT_PACKET.name
    packet.write_bytes(setup.DEFAULT_PACKET.read_bytes())
    (root / "artifacts/SHA256SUMS.txt").write_text(
        f"{digest}  {wheel.name}\n{setup.PACKET_SHA256}  {packet.name}\n",
    )
    with ZipFile(packet) as archive:
        archive.extractall(root / "inputs/constructed-build-b")
    inputs = root / "inputs/constructed-build-b/inputs"
    (inputs / "unrelated.pem").write_bytes(b"CONSTRUCTED exclude me")
    (root / _RECORD).write_bytes((inputs / "B-review.json").read_bytes())
    state = JsonReviewStore.decode_record((root / _RECORD).read_text(), require_recorded_facts=True)
    report = export_ci_comparison_html(compare_ci_status(
        state.bundle, (inputs / "B-scopeproof-manifest.json").read_bytes(),
        (inputs / "B-targeted-scopeproof-manifest.json").read_bytes(),
    ), include_summary=False)
    (root / "exports" / _REPORT).write_bytes(report.encode())
    return root


def test_publish_verified_set_and_restore_separately(pilot, capsys, monkeypatch):
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 0
    target = pilot / "backups/build-b-001"
    digest = sha256((target / "SHA256SUMS.txt").read_bytes()).hexdigest()
    output = capsys.readouterr().out
    assert digest in output and "plaintext" in output
    wheel = pilot / "artifacts" / setup.DEFAULT_WHEEL.name
    assert verify_recovery(target, digest, wheel=wheel) == 17
    assert len([p for p in target.rglob("*") if p.is_file()]) == 18
    restored = pilot.parent / "restored"
    restore_reviews(target / "archive/reviews.json", restored)
    assert (restored / f"{setup.REVIEW_ID}.json").read_bytes() == (pilot / _RECORD).read_bytes()
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 2
    assert verify_recovery(target, digest, wheel=wheel) == 17
    # Two accepted installers produce identical reports. A new set pins the exact wheel.
    wheel.write_bytes(b"CONSTRUCTED same report, different installer")
    monkeypatch.setattr(setup, "PREVIOUS_WHEEL_SHA256", sha256(wheel.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="installer"):
        verify_recovery(target, digest, wheel=wheel)


@pytest.mark.parametrize("relative", [
    "artifacts/SHA256SUMS.txt", "inputs/constructed-build-b/inputs/B-ci.json",
    f"exports/{_REPORT}", _RECORD, "reviews/other.json", "config/owner-rotated.json",
])
def test_refuse_changed_sources_or_other_reviews(pilot, relative, capsys):
    (pilot / relative).write_text("CONSTRUCTED private value")
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 2
    assert not list((pilot / "backups").iterdir())
    assert "CONSTRUCTED private value" not in capsys.readouterr().err


@pytest.mark.parametrize("relative", [
    "inputs/constructed-build-b", "backups", f"exports/{_REPORT}",
])
def test_refuse_linked_sources_and_destinations(pilot, relative):
    original = pilot / relative
    outside = pilot.parent / "outside"
    original.rename(outside)
    original.symlink_to(outside, target_is_directory=outside.is_dir())
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 2
    assert not list((pilot / "backups").iterdir())


def test_refuse_active_pilot_and_unsafe_names(pilot):
    args = ["--root", str(pilot), *_ARGS]
    with exclusive_pilot_store(load_config(pilot / "config" / _CONFIG)):
        assert prepare.main(args) == 2
    for option in ("--config", "--report", "--name"):
        invalid = args.copy()
        invalid[invalid.index(option) + 1] = "../outside"
        assert prepare.main(invalid) == 2
    assert not list((pilot / "backups").iterdir())
    assert not (pilot / "outside").exists()


def test_failed_readback_discards_only_staging(pilot, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("constructed readback failure")

    earlier = pilot / "backups/earlier"
    earlier.mkdir()
    monkeypatch.setattr(prepare, "verify_recovery", fail)
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 2
    assert list((pilot / "backups").iterdir()) == [earlier]


@pytest.mark.parametrize("damage", ["missing", "modified", "extra"])
def test_check_synced_bytes_before_publishing(pilot, monkeypatch, capsys, damage):
    sync = prepare._sync_directory
    backups = pilot / "backups"

    def alter(stage):
        sync(stage)
        if stage == backups:
            return
        if damage == "missing":
            (stage / "archive/reviews.json").unlink()
        elif damage == "modified":
            (stage / "exports/comparison.html").write_bytes(b"changed")
        else:
            (stage / "unexpected.pem").write_bytes(b"extra")

    monkeypatch.setattr(prepare, "_sync_directory", alter)
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 2
    assert not list(backups.iterdir())
    assert not capsys.readouterr().out


def test_preserve_a_replacement_even_if_it_contains_the_same_files(pilot, monkeypatch):
    sync = prepare._sync_directory
    backups = pilot / "backups"
    original = pilot / "original"

    def replace(stage):
        sync(stage)
        if stage != backups:
            stage.rename(original)
            shutil.copytree(original, stage)

    monkeypatch.setattr(prepare, "_sync_directory", replace)
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 2
    replacement, = backups.iterdir()
    assert replacement.name != "build-b-001"
    assert (replacement / "archive/reviews.json").read_bytes() == (
        original / "archive/reviews.json"
    ).read_bytes()


def test_failed_final_readback_preserves_published_files_without_claiming_success(
    pilot, monkeypatch, capsys,
):
    sync = prepare._sync_directory
    backups = pilot / "backups"
    published = backups / "build-b-001"

    def alter(directory):
        sync(directory)
        if directory == backups:
            (published / "exports/comparison.html").unlink()

    monkeypatch.setattr(prepare, "_sync_directory", alter)
    assert prepare.main(["--root", str(pilot), *_ARGS]) == 2
    assert (published / "archive/reviews.json").is_file()
    assert not capsys.readouterr().out
