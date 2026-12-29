import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import WORKBENCH_STORAGE_ENV
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_resolution_history import _history_filter
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app
from tests.cli.test_requirement_timeline import timeline_state


def test_final_brief_matches_cli_and_expires_with_filter_or_save(tmp_path, monkeypatch):
    from scopeproof_core.cli import main

    storage = tmp_path / "saved"
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    store = JsonReviewStore(storage)
    state = timeline_state()
    path = store.save(state)
    original = path.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download final decision brief")
    app = _reopen(new_app(), state.review.review_id)
    assert not downloads
    _history_filter(app).select("Event 7 · revision 2 · Final acceptance").run()
    assert not app.exception and any("AC-01 · Event 3 · accepted" in t.value for t in app.text)
    plain = downloads[-1]
    output = tmp_path / "acceptance.html"
    assert main([
        "decision-history", state.review.review_id, "--storage-dir", str(storage),
        "--expected-state-fingerprint", store.state_fingerprint(state),
        "--decision-event", "7", "--output", str(output),
    ]) == 0
    assert plain().encode() == output.read_bytes()
    next(c for c in app.checkbox if c.label == "Include the note for event 7").check().run()
    private = downloads[-1]
    assert "Constructed final flag true" in private()
    with pytest.raises(DeferredExportUnavailable):
        plain()
    _history_filter(app).select("Event 8 · revision 2 · Final acceptance").run()
    with pytest.raises(DeferredExportUnavailable):
        private()
    revoked = downloads[-1]
    assert "Event 8 · revocation" in revoked() and "Constructed final flag" not in revoked()
    assert path.read_bytes() == original
    path.unlink()
    with pytest.raises(DeferredExportUnavailable):
        revoked()


def test_saved_history_download_is_bound_to_filter_note_and_save(tmp_path, monkeypatch):
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(tmp_path))
    store = JsonReviewStore(tmp_path)
    state = timeline_state()
    path = store.save(state)
    before = path.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download requirement timeline")
    app = _reopen(new_app(), state.review.review_id)
    assert not downloads
    _history_filter(app).select("Criterion AC-01").run()
    assert not app.exception
    plain = downloads[-1]
    assert "PRIVATE" not in plain() and "Wording changed" in plain()
    selector = next(box for box in app.selectbox if box.label == "Include one saved note")
    selector.select("Event 2").run()
    included = downloads[-1]
    assert "PRIVATE" in included()
    with pytest.raises(DeferredExportUnavailable):
        plain()
    _history_filter(app).select("Event 3 · revision 2 · AC-01").run()
    assert "PRIVATE" not in downloads[-1]()
    _history_filter(app).select("Criterion AC-02").run()
    with pytest.raises(DeferredExportUnavailable):
        included()
    removed = downloads[-1]
    assert "AC-02 is absent" in removed() and "PRIVATE" not in removed()
    assert path.read_bytes() == before
    path.unlink()
    with pytest.raises(DeferredExportUnavailable):
        removed()
    path.write_bytes(before)
    with pytest.raises(DeferredExportUnavailable):
        removed()
