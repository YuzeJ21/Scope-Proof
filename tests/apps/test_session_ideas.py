"""A returned question is chosen individually and never converted to a result."""

import json

from apps.web.deferred_exports import DeferredExportUnavailable
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_session_capture import _click, _field
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.verification.test_session_ideas import fixture_reply


def test_selected_rule_cases_travel_through_capture_and_return_without_filling_results(monkeypatch):
    import pytest

    from tests.verification.test_session_scenarios import scenario_state

    downloads = _capture_downloads(monkeypatch, "Download verification session")
    state = scenario_state()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    next(m for m in app.multiselect if m.label == "Checks to take offline").set_value(
        ["AC-01"],
    ).run()
    plain = downloads[-1]
    next(t for t in app.toggle if t.label == "Add scenario guides").set_value(True).run()
    selector, = [m for m in app.multiselect if m.label == "Cases to include"]
    selector.set_value(["AC-01.1", "AC-01.2"]).run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        plain()
    check, = json.loads(downloads[-1]())["checks"]
    assert len(check["scenarios"]) == 2 and not any(check["observation"].values())
    _click(app, "Fill these checks here")
    assert any("Count 11" in t.value for t in app.text)
    assert any("inconclusive" in t.value for t in app.text)
    assert not _field(app, "What did you observe?").value
    for field, value in [
        ("What did you check?", "9, 10 and 11 rows plus retry"),
        ("Where did you run it?", "Local fixture"),
        ("Artifact reference", "fixture-12"), ("What did you observe?", "11 were exported"),
    ]:
        _field(app, field).set_value(value).run()
    _click(app, "Prepare return file")
    _click(app, "Review these observations")
    assert any("Count 11" in t.value for t in app.text)
    _click(app, "Stage AC-01 observation")
    assert _field(app, "Observed result (required)").value == "11 were exported"
    assert path.read_bytes() == before
    assert not app.session_state["review_state"].review.final_acceptance


def test_scope_a_session_to_a_reviewed_pair_without_preparing_observations(monkeypatch):
    import pytest

    from tests.verification.test_interactions import pairing

    downloads = _capture_downloads(monkeypatch, "Download verification session")
    guides = _capture_downloads(monkeypatch, "Download interaction guide")
    state = ci_comparison_inputs()[0]
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    checks = next(m for m in app.multiselect if m.label == "Checks to take offline")
    checks.set_value(["AC-01", "AC-02", "AC-03"]).run()
    next(t for t in app.toggle if t.label == "Explore interactions").set_value(True).run()
    next(t for t in app.toggle if t.label.startswith("Ask a local assistant to pair")).set_value(
        True,
    ).run()
    prompt = next(c.value for c in app.code if "pairs of requirements" in c.value)
    raw = pairing(json.loads(prompt.splitlines()[-1]))
    _field(app, "Proposed pairs (JSON)").set_value(raw).run()
    assert not app.exception and len(json.loads(downloads[-1]())["checks"]) == 3
    assert "reverse the order" in guides[-1]()
    next(c for c in app.checkbox if c.label.startswith("Use only this pair")).check().run()
    chosen, guide = downloads[-1], guides[-1]
    rows = json.loads(chosen())["checks"]
    assert [c["criterion_id"] for c in rows] == ["AC-03", "AC-01"]
    assert all(not any(c["observation"].values()) for c in rows)
    _field(app, "Proposed pairs (JSON)").set_value(raw + " ").run()
    assert len(json.loads(downloads[-1]())["checks"]) == 3
    for expired in (chosen, guide):
        with pytest.raises(DeferredExportUnavailable):
            expired()
    assert path.read_bytes() == before


def test_reviewer_selects_one_supplement_and_changing_reply_expires_it(monkeypatch):
    import pytest

    downloads = _capture_downloads(monkeypatch, "Download verification session")
    state = ci_comparison_inputs()[0]
    path = JsonReviewStore(default_local_review_directory()).save(state)
    original = path.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    checks, = (m for m in app.multiselect if m.label == "Checks to take offline")
    checks.set_value(["AC-01", "AC-02", "AC-03"]).run()
    toggle, = [t for t in app.toggle if t.label == "Plan these checks with a local AI assistant"]
    toggle.set_value(True).run()
    prompt, = [c.value for c in app.code if "one additional question" in c.value]
    request = json.loads(prompt.splitlines()[-1])
    assert "export_query.py" not in prompt and "AC-02" not in prompt
    raw = fixture_reply(request)
    _field(app, "Session suggestions (JSON)").set_value(raw).run()
    assert not app.exception
    assert any("No suggestion" in t.value and "AC-03" in t.value for t in app.text)
    assert all("extra" not in c for c in json.loads(downloads[-1]())["checks"])

    def include():
        return next(w for w in app.checkbox if w.label == "Include this question for AC-02")

    include().check().run()
    chosen = downloads[-1]
    a, b, c = json.loads(chosen())["checks"]
    assert b["extra"]["focus"] == "permission" and "extra" not in a and "extra" not in c
    _field(app, "Session suggestions (JSON)").set_value(raw + " ").run()
    with pytest.raises(DeferredExportUnavailable):
        chosen()
    assert not include().value
    include().check().run()
    _click(app, "Fill these checks here")
    _click(app, "Next check")
    assert any("denied" in t.value for t in app.text)
    assert not _field(app, "What did you observe?").value
    assert not _field(app, "What did you check?").value
    for field, value in [
        ("What did you check?", "Different access scopes"),
        ("Where did you run it?", "Local QA"), ("Artifact reference", "fixture-12"),
        ("What did you observe?", "A restricted row was exported"),
    ]:
        _field(app, field).set_value(value).run()
    _click(app, "Prepare return file")
    _click(app, "Review these observations")
    if app.selectbox(key="selected_criterion").value != "AC-02":
        _click(app, "Inspect AC-02")
    assert any("denied" in t.value for t in app.text)
    _click(app, "Stage AC-02 observation")
    assert _field(app, "Observed result (required)").value == "A restricted row was exported"
    assert _field(app, "Runtime scenario (required)").value == "Different access scopes"
    assert path.read_bytes() == original
