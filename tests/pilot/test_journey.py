"""Workbench journey and offline recovery; transport auth is tested separately."""

import json
import os
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest
from streamlit.testing.v1 import AppTest

from apps.pilot.backup import backup_reviews, restore_reviews
from apps.pilot.config import exclusive_pilot_store, initialize_pilot, load_config
from apps.pilot.storage import PILOT_BINDING_ENV, bind_store
from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import WORKBENCH_STORAGE_ENV
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_ci_comparison import (
    _capture_downloads,
    _enable,
    _has_download,
    _panel,
    _resume,
    _upload,
    _upload_resume_file,
)
from tests.apps.test_review_transfer import inspect, upload
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import APP_PATH

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "CONSTRUCTED single-owner pilot password"
pytestmark = pytest.mark.skipif(os.name != "posix", reason="pilot requires POSIX permissions")


def _comparison(app, previous, current):
    return _upload(_enable(_upload(app, current)), previous, previous=True)


def test_build_b_import_review_report_restart_and_backup_recovery(tmp_path, monkeypatch):
    with ZipFile(ROOT / "docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip") as packet:
        originals = {name: packet.read(name) for name in packet.namelist()}
    raw = originals["inputs/B-review.json"]
    previous = originals["inputs/B-scopeproof-manifest.json"]
    current = originals["inputs/B-targeted-scopeproof-manifest.json"]
    state = JsonReviewStore.decode_record(raw.decode(), require_recorded_facts=True)
    config_file = tmp_path / "pilot.json"
    config = initialize_pilot(config_file, tmp_path / "reviews", password=PASSWORD)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, config.storage_dir)
    monkeypatch.setenv(PILOT_BINDING_ENV, bind_store(config).model_dump_json())
    callbacks = _capture_downloads(monkeypatch, "Download CI comparison")
    comparison_files = _capture_downloads(monkeypatch, "Download CI comparison file")

    # The owner inspects and confirms the complete upload before it is persisted.
    with exclusive_pilot_store(config):
        app = inspect(upload(AppTest.from_file(str(APP_PATH), default_timeout=30).run(), raw))
        assert not app.exception
        assert not JsonReviewStore(Path(config.storage_dir)).list_review_ids()
        app = app.checkbox(key="confirm_transfer_import").check().run()
        app = app.button(key="import_transfer_upload").click().run()
        assert not app.exception
        app = _reopen(app, state.review.review_id)
        app = _comparison(app, previous, current)
        assert not app.exception
        report = callbacks[-1]()
        assert "Recorded review status (unchanged): <strong>Action required</strong>" in report
        assert "Recorded final acceptance (unchanged): <strong>No</strong>" in report
        assert 'data-test-id="row_entitlement"' in report
        assert "https://ci.example.invalid/builds/B-targeted" in report
        assert sha256(previous).hexdigest() in report
        assert sha256(current).hexdigest() in report
        assert app.session_state["review_state"] == state
        old_download = callbacks[-1]
        old_comparison_file = comparison_files[-1]
        retained_comparison = old_comparison_file().encode("utf-8")
        stale = json.loads(current)
        stale["runs"] = [run for run in stale["runs"] if run["head_sha"] != state.review.head_sha]
        app = _upload(app, json.dumps(stale).encode())
        assert _panel(app).get("table")[0].value["CI status"].tolist() == ["Stale"] * 3
        with pytest.raises(DeferredExportUnavailable):
            old_download()
        with pytest.raises(DeferredExportUnavailable):
            old_comparison_file()
    record = Path(config.storage_dir) / f"{state.review.review_id}.json"
    assert record.read_bytes() == raw

    # A fresh session reopens the same explicit persistent volume.
    config = load_config(config_file)
    with exclusive_pilot_store(config):
        restarted = _reopen(
            AppTest.from_file(str(APP_PATH), default_timeout=30).run(), state.review.review_id,
        )
        restarted = _upload_resume_file(_resume(restarted), retained_comparison)
        assert restarted.session_state["review_state"] == state
        assert _has_download(restarted)
        assert _has_download(restarted, "Download CI comparison file")
        assert callbacks[-1]() == report
        assert comparison_files[-1]().encode("utf-8") == retained_comparison
    backup = tmp_path / "review-backup.json"
    with exclusive_pilot_store(config) as directory:
        backup_reviews(directory, backup)
    recovered = tmp_path / "recovered-reviews"
    restore_reviews(backup, recovered)
    restored_config = initialize_pilot(
        tmp_path / "recovered-pilot.json", recovered, password=PASSWORD,
    )
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, restored_config.storage_dir)
    monkeypatch.setenv(PILOT_BINDING_ENV, bind_store(restored_config).model_dump_json())
    with exclusive_pilot_store(restored_config):
        restored = _reopen(
            AppTest.from_file(str(APP_PATH), default_timeout=30).run(), state.review.review_id,
        )
        restored = _upload_resume_file(_resume(restored), retained_comparison)
        assert _has_download(restored)
        assert _has_download(restored, "Download CI comparison file")
        assert callbacks[-1]() == report
        assert comparison_files[-1]().encode("utf-8") == retained_comparison
        assert restored.session_state["review_state"] == state
    assert (recovered / record.name).read_bytes() == record.read_bytes() == raw
    assert PASSWORD.encode() not in backup.read_bytes()
    with pytest.raises(DeferredExportUnavailable):
        old_download()
    with pytest.raises(DeferredExportUnavailable):
        old_comparison_file()
