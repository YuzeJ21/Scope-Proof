"""Verify reconstructed owner recovery inputs without publishing a restored store."""

from __future__ import annotations

import os
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

from apps.pilot.backup import PilotBackupReceipt, backup_reviews
from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.storage.json_store import JsonReviewStore
from scripts import verify_owner_recovery as recovery


def _inventory(root: Path) -> str:
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.name != "SHA256SUMS.txt")
    text = "".join(
        f"{sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root).as_posix()}\n"
        for path in files
    )
    (root / "SHA256SUMS.txt").write_bytes(text.encode())
    return sha256(text.encode()).hexdigest()


@pytest.fixture
def copied_set(tmp_path, monkeypatch):
    workspace = tmp_path.resolve()
    root = workspace / "copied-set"
    for name in ("inputs", "archive", "exports"):
        (root / name).mkdir(parents=True)
    with ZipFile(recovery.setup.DEFAULT_PACKET) as packet:
        packet.extractall(root / "inputs")
    inputs = root / "inputs/inputs"
    original = (inputs / "B-review.json").read_bytes()
    state = JsonReviewStore.decode_record(original.decode(), require_recorded_facts=True)
    store = workspace / "saved"
    store.mkdir()
    (store / f"{state.review.review_id}.json").write_bytes(original)
    receipt = backup_reviews(store, root / "archive/reviews.json")
    (root / "archive/receipt.json").write_bytes(receipt.model_dump_json().encode())
    assert state.bundle is not None
    comparison = compare_ci_status(
        state.bundle, (inputs / "B-scopeproof-manifest.json").read_bytes(),
        (inputs / "B-targeted-scopeproof-manifest.json").read_bytes(),
    )
    report = export_ci_comparison_html(comparison, include_criteria_revision=False).encode()
    (root / "exports/comparison.html").write_bytes(report)
    wheel = workspace / "retained.whl"
    wheel.write_bytes(b"CONSTRUCTED retained installer bytes")
    digest = sha256(wheel.read_bytes()).hexdigest()
    monkeypatch.setattr(recovery.setup, "LEGACY_WHEEL_SHA256", digest)
    return root, _inventory(root), wheel


@pytest.mark.parametrize("legacy_renderer", [False, True], ids=["current", "legacy"])
def test_recipient_readback_verifies_without_writing(
    copied_set, capsys, monkeypatch, legacy_renderer,
):
    if legacy_renderer:
        def render_legacy(comparison, /):
            return export_ci_comparison_html(comparison, include_criteria_revision=False)

        monkeypatch.setattr(recovery, "export_ci_comparison_html", render_legacy)
    root, digest, wheel = copied_set
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert recovery.main([str(root), "--inventory-sha256", digest, "--wheel", str(wheel)]) == 0
    assert "Verified 17 payloads" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == before
    assert {path.name for path in root.parent.iterdir()} == {root.name, wheel.name, "saved"}


@pytest.mark.parametrize("installer", ["LEGACY", "REVISION", "PREVIOUS", "CURRENT"])
@pytest.mark.parametrize("current_report", [False, True])
def test_recovery_pairs_each_installer_with_its_own_report(
    copied_set, monkeypatch, installer, current_report,
):
    root, _, wheel = copied_set
    wheel.write_bytes(f"CONSTRUCTED {installer} installer".encode())
    monkeypatch.setattr(
        recovery.setup, f"{installer}_WHEEL_SHA256", sha256(wheel.read_bytes()).hexdigest(),
    )
    if current_report:
        inputs = root / "inputs/inputs"
        state = JsonReviewStore.decode_record(
            (inputs / "B-review.json").read_text(), require_recorded_facts=True,
        )
        report = export_ci_comparison_html(compare_ci_status(
            state.bundle, (inputs / "B-scopeproof-manifest.json").read_bytes(),
            (inputs / "B-targeted-scopeproof-manifest.json").read_bytes(),
        ), include_summary=False)
        (root / "exports/comparison.html").write_bytes(report.encode())
    digest = _inventory(root)
    if (installer != "LEGACY") != current_report:
        with pytest.raises(ValueError, match="regenerated Build B report"):
            recovery.verify_recovery(root, digest, wheel=wheel)
    else:
        assert recovery.verify_recovery(root, digest, wheel=wheel) == 17


def test_relocated_packet_is_verified_without_the_default_packet(copied_set, capsys, monkeypatch):
    root, digest, wheel = copied_set
    relocated = root.parent / "retained-packet.zip"
    relocated.write_bytes(recovery.setup.DEFAULT_PACKET.read_bytes())
    monkeypatch.setattr(recovery.setup, "DEFAULT_PACKET", root.parent / "missing-packet.zip")

    args = [str(root), "--inventory-sha256", digest, "--wheel", str(wheel)]
    assert recovery.main(args) == 2
    assert "Recovery verification failed" in capsys.readouterr().err
    assert recovery.main([*args, "--packet", str(relocated)]) == 0
    assert "Verified 17 payloads" in capsys.readouterr().out

    relocated.write_bytes(b"Different constructed packet")
    assert recovery.main([*args, "--packet", str(relocated)]) == 2
    assert "constructed packet differs" in capsys.readouterr().err


def test_independently_retained_inventory_digest_is_required(copied_set):
    root, digest, wheel = copied_set
    (root / "exports/comparison.html").write_bytes(b"Modified report")
    _inventory(root)
    with pytest.raises(ValueError, match="independently retained digest"):
        recovery.verify_recovery(root, digest, wheel=wheel)


@pytest.mark.parametrize("damage", ["extra-file", "extra-dir", "missing", "traversal", "duplicate"])
def test_set_rejects_missing_extra_or_dangerous_paths(copied_set, damage):
    root, digest, wheel = copied_set
    if damage == "extra-file":
        (root / "inputs/owner.pem").write_bytes(b"CONSTRUCTED unexpected credential file")
    elif damage == "extra-dir":
        (root / "inputs/unexpected").mkdir()
    elif damage == "missing":
        (root / "exports/comparison.html").unlink()
    else:
        inventory = root / "SHA256SUMS.txt"
        line = f"{'a' * 64}  ../outside\n" if damage == "traversal" else (
            inventory.read_text().splitlines(keepends=True)[0]
        )
        raw = inventory.read_bytes() + line.encode()
        inventory.write_bytes(raw)
        digest = sha256(raw).hexdigest()
    with pytest.raises(ValueError, match=r"unexpected|missing"):
        recovery.verify_recovery(root, digest, wheel=wheel)


@pytest.mark.skipif(os.name != "posix", reason="symlink fixture requires POSIX")
@pytest.mark.parametrize("relative", ["inputs", "archive/reviews.json"])
def test_set_rejects_symlink_even_when_target_bytes_match(copied_set, relative):
    root, digest, wheel = copied_set
    original = root / relative
    outside = root.parent / "copied-file"
    original.rename(outside)
    original.symlink_to(outside, target_is_directory=outside.is_dir())
    with pytest.raises(ValueError, match="symbolic link"):
        recovery.verify_recovery(root, digest, wheel=wheel)


def test_pinned_wheel_is_checked_separately(copied_set):
    root, digest, wheel = copied_set
    wheel.write_bytes(b"Different installer wheel")
    with pytest.raises(ValueError, match="installer wheel differs"):
        recovery.verify_recovery(root, digest, wheel=wheel)


def test_rehashed_receipt_must_still_match_archive(copied_set):
    root, _, wheel = copied_set
    path = root / "archive/receipt.json"
    receipt = PilotBackupReceipt.model_validate_json(path.read_bytes())
    invalid_receipt = receipt.model_copy(update={"backup_sha256": "0" * 64})
    path.write_bytes(invalid_receipt.model_dump_json().encode())
    with pytest.raises(ValueError, match="receipt does not match"):
        recovery.verify_recovery(root, _inventory(root), wheel=wheel)


def test_receipt_duplicate_fields_are_refused(copied_set):
    root, _, wheel = copied_set
    path = root / "archive/receipt.json"
    raw = path.read_bytes()
    path.write_bytes(b'{"record_count":1,' + raw[1:])
    with pytest.raises(ValueError, match="archive or receipt is invalid"):
        recovery.verify_recovery(root, _inventory(root), wheel=wheel)


@pytest.mark.parametrize(("relative", "error"), [
    ("inputs/inputs/B-targeted-scopeproof-manifest.json", "original Build B fixture"),
    ("exports/comparison.html", "regenerated Build B report"),
])
def test_rehashed_payload_must_preserve_evidence(copied_set, relative, error):
    root, _, wheel = copied_set
    path = root / relative
    raw = path.read_bytes()
    path.write_bytes(b"\n" + raw[1:])
    with pytest.raises(ValueError, match=error):
        recovery.verify_recovery(root, _inventory(root), wheel=wheel)
