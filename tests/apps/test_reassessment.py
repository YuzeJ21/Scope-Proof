"""The selected saved baseline can propose checks without changing the current record."""

import json

import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_session_capture import _click
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app
from tests.verification.test_reassessment import saved_builds


def test_turn_changes_into_a_current_session_and_clear_selection_on_baseline_switch(monkeypatch):
    files = _capture_downloads(monkeypatch, "Download verification session")
    store = JsonReviewStore(default_local_review_directory())
    old, current = saved_builds(store)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = _reopen(new_app(), current.review.review_id)
    app.selectbox(key="saved_comparison_baseline").set_value(f"saved:{old.review.review_id}").run()
    app.button(key="compare_saved_analysis").click().run()
    app.checkbox(key="show_verification_session").check().run()
    assert not app.exception

    def checks():
        return next(m for m in app.multiselect if m.label == "Checks to take offline").value

    assert checks() == []
    assert any("AC-01" in t.value and "Baseline decision" in t.value for t in app.text)
    _click(app, "Add affected open checks")
    assert checks() == ["AC-01"]
    download = files[-1]
    raw = download()
    assert "Confidential baseline comment" not in raw and old.review.review_id not in raw
    check, = json.loads(raw)["checks"]
    assert check["criterion_id"] == "AC-01" and not any(check["observation"].values())
    app.selectbox(key="saved_comparison_baseline").set_value(None).run()
    assert not app.exception and not checks()
    assert not any(b.label == "Add affected open checks" for b in app.button)
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before


def test_download_expires_if_its_saved_baseline_changes_before_click(monkeypatch):
    files = _capture_downloads(monkeypatch, "Download verification session")
    store = JsonReviewStore(default_local_review_directory())
    old, current = saved_builds(store)
    app = _reopen(new_app(), current.review.review_id)
    app.selectbox(key="saved_comparison_baseline").set_value(f"saved:{old.review.review_id}").run()
    app.button(key="compare_saved_analysis").click().run()
    app.checkbox(key="show_verification_session").check().run()
    _click(app, "Add affected open checks")
    assert not app.exception
    download = files[-1]
    assert json.loads(download())["checks"][0]["criterion_id"] == "AC-01"
    changed = old.model_copy(deep=True)
    changed.review.tool_version = changed.bundle.review.tool_version = "0.0.changed"
    store.save(changed)
    with pytest.raises(DeferredExportUnavailable):
        download()
    store.save(old)
    with pytest.raises(DeferredExportUnavailable):
        download()
