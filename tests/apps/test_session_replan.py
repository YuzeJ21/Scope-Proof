"""Recover a checklist after a build changes while observations remain on the old build."""

import json

import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app
from tests.saved_comparison_fixture import saved_requirements_states
from tests.verification.test_reassessment import saved_builds
from tests.verification.test_session_replan import old_worksheet


def test_return_on_a_new_build_and_edit_a_blank_selection_without_staging(monkeypatch):
    files = _capture_downloads(monkeypatch, "Download fresh verification session")
    store = JsonReviewStore(default_local_review_directory())
    previous, current = saved_builds(store)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = _reopen(new_app(), current.review.review_id)
    app.checkbox(key="show_verification_session").check().run()

    def upload(raw):
        field, = [f for f in app.file_uploader if f.label == "Return a verification session"]
        field.set_value(("old.json", raw, "application/json")).run()
        assert not app.exception

    upload(old_worksheet(previous))
    assert not any(b.label.startswith("Stage AC-") for b in app.button)
    assert all("Observed a missing header" not in t.value for t in app.text)
    choices, = [m for m in app.multiselect if m.label == "Checks for a fresh session"]
    assert choices.value == ["AC-02"]
    first = files[-1]
    sheet = json.loads(first())
    assert not sheet.get("planned_ci") and len(sheet["checks"]) == 1
    assert not any(sheet["checks"][0]["observation"].values())
    choices.set_value(["AC-01", "AC-02"]).run()
    with pytest.raises(DeferredExportUnavailable):
        first()
    latest = files[-1]
    assert len(json.loads(latest())["checks"]) == 2
    upload(old_worksheet(previous, reviewer="Someone else"))
    with pytest.raises(DeferredExportUnavailable):
        latest()
    assert not any(m.label == "Checks for a fresh session" for m in app.multiselect)
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before


def test_repeat_cases_on_a_new_build_by_explicit_choice(monkeypatch):
    from tests.verification.test_session_replan import guided_return, scenario_build

    files = _capture_downloads(monkeypatch, "Download fresh verification session")
    store = JsonReviewStore(default_local_review_directory())
    current = scenario_build("b" * 40)
    saved = store.save(current)
    before = saved.read_bytes()
    app = _reopen(new_app(), current.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    field, = [f for f in app.file_uploader if f.label == "Return a verification session"]
    field.set_value(("earlier.json", guided_return(), "application/json")).run()
    assert not app.exception
    assert not any("private lab" in t.value for t in app.text)
    first = files[-1]
    assert json.loads(first())["schema_version"].endswith("-v1")
    next(b for b in app.button if b.label == "Select unfinished matches").click().run()
    cases, = [m for m in app.multiselect if m.label == "Cases to repeat on this build"]
    assert not cases.value and len(cases.options) == 2
    cases.set_value(["AC-01.1"]).run()
    assert not app.exception
    assert any("Count 11" in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        first()
    repeat = files[-1]
    row, = json.loads(repeat())["checks"]
    assert [g["focus"] for g in row["scenarios"]] == ["boundary"]
    assert not any(row["observation"].values())
    next(m for m in app.multiselect if m.label == "Checks for a fresh session").set_value(
        ["AC-02"],
    ).run()
    assert not any(m.label == "Cases to repeat on this build" for m in app.multiselect)
    with pytest.raises(DeferredExportUnavailable):
        repeat()
    assert saved.read_bytes() == before


def test_select_renumbered_check_for_a_blank_current_session(monkeypatch):
    from tests.verification.test_session_replan import guided_return, moved_build

    files = _capture_downloads(monkeypatch, "Download fresh verification session")
    store = JsonReviewStore(default_local_review_directory())
    current = moved_build()
    saved = store.save(current)
    before = saved.read_bytes()
    app = _reopen(new_app(), current.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    field, = [f for f in app.file_uploader if f.label == "Return a verification session"]
    field.set_value(("old.json", guided_return(), "application/json")).run()
    assert not app.exception and not files
    assert any("Same wording" in t.value and "AC-01 → AC-02" in t.value for t in app.text)
    assert not any("private lab" in t.value for t in app.text)
    button, = [b for b in app.button if b.label == "Add AC-02 as a blank check"]
    button.click().run()
    assert not app.exception
    download = files[-1]
    row, = json.loads(download())["checks"]
    assert row["criterion_id"] == "AC-02" and not row.get("scenarios")
    assert not any(row["observation"].values())
    field, = [f for f in app.file_uploader if f.label == "Return a verification session"]
    field.set_value(("old.json", guided_return() + b" ", "application/json")).run()
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert not next(m.value for m in app.multiselect if m.label == "Checks for a fresh session")
    assert saved.read_bytes() == before


def test_rewritten_requirement_needs_an_explicit_new_selection(monkeypatch):
    files = _capture_downloads(monkeypatch, "Download fresh verification session")
    store = JsonReviewStore(default_local_review_directory())
    current, previous = saved_requirements_states()
    store.save(current)
    app = _reopen(new_app(), current.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    field, = [f for f in app.file_uploader if f.label == "Return a verification session"]
    field.set_value(("old.json", old_worksheet(previous, "AC-01"), "application/json")).run()
    assert not app.exception and not files
    assert any("Wording changed" in t.value for t in app.text)
    choices, = [m for m in app.multiselect if m.label == "Checks for a fresh session"]
    assert choices.value == []
    choices.set_value(["AC-01"]).run()
    raw = files[-1]()
    check, = json.loads(raw)["checks"]
    assert check["requirement"] == current.bundle.criteria[0].text
    assert "local-run-15" not in raw


def test_repeat_selected_instructions_then_change_members(monkeypatch):
    from tests.verification.test_session_replan import paired_return, scenario_build

    files = _capture_downloads(monkeypatch, "Download fresh verification session")
    store = JsonReviewStore(default_local_review_directory())
    current = scenario_build("b" * 40)
    saved = store.save(current)
    before = saved.read_bytes()
    app = _reopen(new_app(), current.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    field, = [f for f in app.file_uploader if f.label == "Return a verification session"]
    field.set_value(("earlier.json", paired_return(), "application/json")).run()
    assert not app.exception
    plain = files[-1]
    assert json.loads(plain())["schema_version"].endswith("-v1")
    assert any("Optional question" in t.value for t in app.text)
    assert any("Check AC-02 then AC-01" in t.value for t in app.text)
    next(c for c in app.checkbox if c.label == "Repeat question for AC-02").check().run()
    next(c for c in app.checkbox if c.label == "Repeat interaction AC-02 then AC-01").check().run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        plain()
    paired = files[-1]
    sheet = json.loads(paired())
    assert sheet["schema_version"].endswith("-v3") and not sheet.get("planned_ci")
    a, b = sheet["checks"]
    assert a["extra"]["focus"] == "permission"
    assert a["interaction"] == b["interaction"] and not any(a["observation"].values())
    next(m for m in app.multiselect if m.label == "Checks for a fresh session").set_value(
        ["AC-01"],
    ).run()
    assert not app.exception
    assert not any(
        c.label.startswith(("Repeat interaction", "Repeat question")) for c in app.checkbox
    )
    with pytest.raises(DeferredExportUnavailable):
        paired()
    assert saved.read_bytes() == before
