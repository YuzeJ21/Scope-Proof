"""A returned check is a proposed draft until explicitly saved in the existing form."""

import json

import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app, runtime_key
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.verification.test_session import filled_sheet


def test_round_trip_checks_stages_only_the_selected_observation(monkeypatch):
    files = _capture_downloads(monkeypatch, "Download verification session")
    state = ci_comparison_inputs()[0]
    path = JsonReviewStore(default_local_review_directory()).save(state)
    original = path.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    choices, = (m for m in app.multiselect if m.label == "Checks to take offline")
    choices.set_value(["AC-02", "AC-03"]).run()
    assert not app.exception
    download = files[-1]
    raw = download()
    assert [c["criterion_id"] for c in json.loads(raw)["checks"]] == ["AC-02", "AC-03"]
    from scopeproof_core.verification.session import export_session

    assert raw == export_session(state.bundle, "Local reviewer", ["AC-02", "AC-03"])
    app.text_input(key="decision_reviewer").set_value("Other reviewer").run()
    with pytest.raises(DeferredExportUnavailable):
        download()
    app.text_input(key="decision_reviewer").set_value("Local reviewer").run()
    uploader, = (u for u in app.get("file_uploader") if u.label == "Return a verification session")
    app = uploader.set_value(("checks.json", filled_sheet(raw), "application/json")).run()
    assert not app.exception and path.read_bytes() == original
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    if app.selectbox(key="selected_criterion").value != "AC-02":
        next(b for b in app.button if b.label == "Inspect AC-02").click().run()
    assert app.selectbox(key="selected_criterion").value == "AC-02"
    next(b for b in app.button if b.label == "Stage AC-02 observation").click().run()
    assert not app.exception
    result = app.text_input(key=runtime_key(app, "runtime_result"))
    assert result.value == "Observed a missing header"
    assert app.text_input(key=runtime_key(app, "runtime_reviewer")).value == "Local reviewer"
    assert app.selectbox(key=runtime_key(app, "runtime_evidence_level")).value.value == "E3"
    assert path.read_bytes() == original
    assert not any(b.label.startswith("Stage AC-") and not b.disabled for b in app.button)
    app.button(key=runtime_key(app, "request_runtime_changes")).click().run()
    assert not app.exception
    updated = app.session_state["review_state"].bundle
    assert not updated.review.final_acceptance
    assert updated.runtime_evidence[-1].criterion_id == "AC-02"
    assert updated.runtime_evidence[-1].result == "Observed a missing header"
    assert any(r.criterion_id == "AC-02" and r.change_observation_id for r in updated.resolutions)
    assert any("AC-02 · Context changed" in t.value for t in app.text)
    assert any("AC-03 · Open" in t.value for t in app.text)


def test_session_reconnects_planned_input_before_offering_a_returned_observation(monkeypatch):
    from hashlib import sha256

    from tests.apps.test_ci_comparison import _enable, _upload
    from tests.ci_comparison_fixture import disputed_retry_inputs

    files = _capture_downloads(monkeypatch, "Download verification session")
    state, earlier, rerun, corrected = disputed_retry_inputs()
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    original = path.read_bytes()
    app = _upload(_reopen(new_app(), state.review.review_id), earlier)
    app.selectbox(key="selected_criterion").set_value("AC-03").run()
    app.checkbox(key="show_verification_session").check().run()
    choices, = (m for m in app.multiselect if m.label == "Checks to take offline")
    choices.set_value(["AC-03"]).run()
    download = files[-1]
    raw = download()
    assert json.loads(raw)["planned_ci"] == [sha256(earlier).hexdigest()]
    _upload(app, rerun)
    with pytest.raises(DeferredExportUnavailable):
        download()
    uploader, = (u for u in app.get("file_uploader") if u.label == "Return a verification session")
    app = uploader.set_value(("checks.json", filled_sheet(raw), "application/json")).run()
    assert not app.exception
    assert any("Restore the original CI inputs" in w.value for w in app.warning)
    assert not any(b.label.startswith("Stage AC-") for b in app.button)
    _upload(_enable(app), earlier, previous=True)
    assert any("Planned input matches the previous report" in t.value for t in app.caption)
    panel, = [box for box in app.expander if box.label == "CI for returned check · AC-03"]
    assert any("Current input · Passed" in t.value for t in panel.text)
    assert any("missing attempt 2" in t.value for t in panel.text)
    assert any(b.label == "Stage AC-03 observation" for b in app.button)
    _upload(app, corrected)
    panel, = [box for box in app.expander if box.label == "CI for returned check · AC-03"]
    assert not any("missing attempt 2" in t.value for t in panel.text)
    assert path.read_bytes() == original
