"""Related checks remain distinct from planning through offline capture."""

import json

from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_session_capture import _click, _field
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app
from tests.reviews.test_junit_suggestions import declaration_review


def test_choose_a_cited_setup_and_reuse_only_the_environment(monkeypatch):
    downloads = _capture_downloads(monkeypatch, "Download return file")
    state = declaration_review(shared=True)
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    assert not app.exception

    def selected():
        return next(m for m in app.multiselect if m.label == "Checks to take offline").value

    assert selected() == []
    assert any("tests/test_orders.py" in t.value for t in app.text)
    _click(app, "Add AC-01 and AC-02")
    assert selected() == ["AC-01", "AC-02"]
    _click(app, "Fill these checks here")
    for field, value in [
        ("What did you check?", "One scenario"), ("Where did you run it?", "QA sandbox"),
        ("Artifact reference", "private sample"), ("What did you observe?", "First result"),
        ("Limitations (optional)", "A single fixture"),
    ]:
        _field(app, field).set_value(value).run()
    _click(app, "Next check")
    assert _field(app, "Where did you run it?").value == ""
    _click(app, "Reuse environment from AC-01")
    assert _field(app, "Where did you run it?").value == "QA sandbox"
    _field(app, "Where did you run it?").set_value("Separate setup").run()
    assert not any(b.label.startswith("Reuse environment from") for b in app.button)
    _click(app, "Prepare return file")
    first, second = json.loads(downloads[-1]())["checks"]
    assert first["observation"]["environment"] == "QA sandbox"
    assert second["observation"] == {
        "environment": "Separate setup", "artifact_reference": "", "result": "",
        "scenario": "", "limitations": "",
    }
    assert path.read_bytes() == before
