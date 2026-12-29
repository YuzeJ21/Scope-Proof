"""Real workbench inputs and deferred CI comparison downloads stay bound together."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import CI_MANIFEST_DIR_ENV, WORKBENCH_STORAGE_ENV
from scopeproof_core.reporting.exporters import export_html, export_markdown
from scopeproof_core.reviews.ci_handoff import ci_manifest_filename
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_decision_overview import _final_acceptance_panel_text
from tests.apps.test_simulated_ci_manifest_workbench import _panel, _reopen
from tests.apps.test_streamlit_app import APP_PATH
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.saved_comparison_fixture import saved_comparison_states

_MODE = "Compare with a previous CI manifest"
_DOWNLOAD = "Download CI comparison"
_RESUME_FILE_DOWNLOAD = "Download CI comparison file"
_RESUME = "Resume from a saved CI comparison file"
_RESUME_FILE_UPLOAD = "Saved CI comparison file"
_REPLACE = "Replace draft fingerprints with refreshed inputs"


def _capture_downloads(monkeypatch, button_label):
    captured = []
    original = st.download_button

    def capture(label, data, *args, **kwargs):
        if label == button_label and not kwargs.get("disabled"):
            assert callable(data)
            captured.append(data)
        return original(label, data, *args, **kwargs)

    monkeypatch.setattr(st, "download_button", capture)
    return captured


@pytest.fixture
def downloads(monkeypatch):
    return _capture_downloads(monkeypatch, _DOWNLOAD)


@pytest.fixture
def live_uploads(monkeypatch):
    """Capture the real objects held by callbacks; AppTest.value deserializes a copy."""
    values = {}
    original = st.file_uploader

    def capture(label, *args, **kwargs):
        uploaded = original(label, *args, **kwargs)
        if uploaded is not None:
            values[label] = uploaded
        return uploaded

    monkeypatch.setattr(st, "file_uploader", capture)
    return values


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    state, _, _, previous, current = ci_comparison_inputs()
    storage = tmp_path / "reviews"
    JsonReviewStore(storage).save(state)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    return app, storage, state, previous, current


def _upload(app, payload, *, previous=False):
    label = "Previous CI status manifest" if previous else "CI status manifest"
    uploader, = (u for u in _panel(app).get("file_uploader") if u.label == label)
    app = uploader.set_value(("ci.json", payload, "application/json") if payload else None).run()
    assert not app.exception
    return app


def _enable(app):
    mode, = (c for c in _panel(app).get("checkbox") if c.label == _MODE)
    app = mode.check().run()
    assert not app.exception
    return app


def _ready(workbench):
    app, storage, state, previous, current = workbench
    app = _enable(_upload(app, current))
    return _upload(app, previous, previous=True), storage, state, previous, current


def _has_download(app, label=_DOWNLOAD):
    return any(b.label == label and not b.disabled for b in app.get("download_button"))


def _resume(app):
    mode, = (toggle for toggle in _panel(app).get("toggle") if toggle.label == _RESUME)
    app = mode.set_value(True).run()
    assert not app.exception
    return app


def _upload_resume_file(app, payload):
    uploader, = (u for u in _panel(app).get("file_uploader") if u.label == _RESUME_FILE_UPLOAD)
    app = uploader.set_value(("comparison.json", payload, "application/json")).run()
    assert not app.exception
    return app


def _expired(callback):
    with pytest.raises(DeferredExportUnavailable):
        callback()


def test_comparison_is_explicit_and_needs_both_inputs(workbench, downloads):
    app, _, _, previous, current = workbench
    assert not any(c.label == _MODE for c in _panel(app).get("checkbox"))
    app = _upload(app, current)
    assert len(_panel(app).get("file_uploader")) == 1
    assert not downloads
    app = _enable(app)
    assert len(_panel(app).get("file_uploader")) == 2
    assert not _has_download(app)
    app = _upload(app, previous, previous=True)
    assert _has_download(app)
    assert "ScopeProof CI Context Comparison" in downloads[-1]()


def test_stale_current_manifest_preserves_citations_and_requires_matching_upload(
    workbench, downloads, monkeypatch,
):
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    app, storage, state, previous, current = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    old_comparison, old_snapshot = downloads[-1], snapshots[-1]
    assert "ScopeProof CI Context Comparison" in old_comparison()
    assert state.review.head_sha in old_snapshot()

    stale = json.loads(current)
    stale["runs"] = [run for run in stale["runs"] if run["head_sha"] != state.review.head_sha]
    older_run, = stale["runs"]
    app = _upload(app, json.dumps(stale).encode())
    panel = _panel(app)
    assert panel.get("table")[0].value["CI status"].tolist() == ["Stale"] * 3
    detail, = panel.get("dataframe")
    assert detail.value["CI status"].tolist() == ["Stale"]
    assert detail.value["CI runs"].tolist() == [older_run["run_id"]]
    assert any(older_run["source_url"] in node.value for node in panel.get("markdown"))
    assert not any(c.label == _MODE for c in panel.get("checkbox"))
    assert [u.label for u in panel.get("file_uploader")] == ["CI status manifest"]
    assert not any(
        b.label in {_DOWNLOAD, "Download CI snapshot"} for b in panel.get("download_button")
    )
    assert any(
        "no run for the exact reviewed commit" in c.value for c in panel.get("caption")
    )
    _expired(old_comparison)
    _expired(old_snapshot)

    app = _upload(app, current)
    assert not _has_download(app)
    app = _upload(_enable(app), previous, previous=True)
    assert _has_download(app)
    assert sha256(current).hexdigest() in downloads[-1]()
    assert state.review.head_sha in snapshots[-1]()
    _expired(old_comparison)
    _expired(old_snapshot)
    assert record.read_bytes() == before


def _check_plan(app):
    panel, = [e for e in app.expander if e.label.startswith("Plan this check")]
    return panel


@pytest.mark.parametrize("assistant", [False, True])
def test_worksheet_can_include_only_the_active_ci_positions_without_touching_the_draft(
    workbench, assistant, capsys,
):
    from scopeproof_core.cli import main
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.apps.test_ci_preparation import _by_label

    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    now = json.loads(current)
    now["runs"][1]["outcomes"]["category_filter"] = "passed"
    now["runs"][2]["source_url"] = now["runs"][1]["source_url"]
    current = json.dumps(now).encode()
    pair = compare_ci_status(state.bundle, previous, current)
    data = export_ci_continuation(pair).encode()
    saved = storage.parent / "pair.json"
    saved.write_bytes(data)
    if assistant:
        app = _upload_resume_file(_resume(app), data)
    else:
        app = _upload(_enable(_upload(app, current)), previous, previous=True)
        app.text_area(key="resolution_note").set_value("Keep draft").run()
    label = "Include CI rechecks in worksheet"

    def sheets():
        assert not app.exception
        return [t.value for t in _check_plan(app).get("code") if "Unrun test worksheet" in t.value]

    if assistant:
        _by_label(app.toggle, "Explore test ideas").set_value(True).run()
        prompt, = [t.value for t in app.code if "untrusted" in t.value]
        request = json.loads(prompt.splitlines()[-1])
        _by_label(app.text_area, "Assistant reply (JSON)").set_value(json.dumps({
            "context": request["context"],
            "ideas": [{"quote": request["requirement"], "focus": "repeat"}],
        })).run()
        _by_label(app.selectbox, "Prepare a test worksheet").select(1).run()
    else:
        _by_label(app.selectbox, "Choose a worksheet focus").select("repeat").run()
    assert "CI rechecks" not in sheets()[0]
    _by_label(app.checkbox, label).check().run()
    sheet, = sheets()
    assert "Conflicting results on this commit · Unknown" in sheet
    assert "Report rows · #1 Other commit (Passed) · #2 Passed · #3 Explicitly skipped" in sheet
    assert "Keep draft" not in sheet
    assert "Repeated source" in sheet and "https://" not in sheet
    if assistant:
        assert prompt == next(t.value for t in app.code if "untrusted" in t.value)
        assert sha256(current).hexdigest() not in prompt
    capsys.readouterr()
    assert main([
        "plan-check", state.review.review_id, "--storage-dir", str(storage),
        "--criterion", "AC-01", "--focus", "repeat", "--include-ci-rechecks",
        "--saved-comparison", str(saved),
    ]) == 0
    assert sheet.split("CI rechecks · ")[1] == capsys.readouterr().out.strip().split(
        "CI rechecks · ",
    )[1]
    _by_label(app.checkbox, "Check saved run reports").check().run()
    assert not sheets()
    _by_label(app.selectbox, "Choose a worksheet focus").select("repeat").run()
    assert "CI rechecks" not in sheets()[0]
    assert not any(c.label == label for c in app.checkbox)
    if assistant:
        app.text_area(key="resolution_note").set_value("Keep draft").run()
        assert not sheets() and not any(f.label == _RESUME_FILE_UPLOAD for f in app.file_uploader)
    assert app.text_area(key="resolution_note").value == "Keep draft"
    assert app.session_state["review_state"] == state and record.read_bytes() == before
    assert saved.read_bytes() == data


def test_explain_disputed_requirement_beside_a_draft_matches_offline(workbench, capsys):
    from scopeproof_core.cli import main

    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    now = json.loads(current)
    now["runs"][1]["outcomes"]["category_filter"] = "passed"
    current = json.dumps(now).encode()
    _upload(_enable(_upload(app, current)), previous, previous=True)
    app.text_area(key="resolution_note").set_value("Private draft").run()

    def briefs():
        assert not app.exception
        return [t.value for t in app.code if t.value.startswith("Decision brief · ")]

    assert not briefs()
    toggle, = (t for t in app.toggle if t.label == "Explain this requirement")
    toggle.set_value(True).run()
    text, = briefs()
    assert text.startswith("Decision brief · AC-01")
    assert "Finding · partial · E1 · Required E3" in text and "export_query.py L1" in text
    assert "Evidence at required level E3" in text
    assert "Conflicting results on this commit · Unknown" in text
    assert "Report rows · #1 Other commit (Passed) · #2 Passed · #3 Explicitly skipped" in text
    assert sha256(previous).hexdigest() in text and sha256(current).hexdigest() in text
    assert all(word not in text for word in ("Private draft", "https://", "category_filter"))
    for name, data in (("old", previous), ("new", current)):
        (storage.parent / name).write_bytes(data)
    capsys.readouterr()
    assert main([
        "explain", state.review.review_id, "--criterion", "AC-01", "--storage-dir", str(storage),
        "--manifest", str(storage.parent / "new"),
        "--previous-manifest", str(storage.parent / "old"),
    ]) == 0
    assert capsys.readouterr().out.strip() == text
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not briefs()
    assert app.text_area(key="resolution_note").value == "Private draft"
    assert app.selectbox(key="resolution_decision").value is None
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_optional_explanation_questions_are_local_and_expire_with_the_ci(workbench):
    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    now = json.loads(current)
    now["runs"][1]["outcomes"]["category_filter"] = "passed"
    _upload(_enable(_upload(app, json.dumps(now).encode())), previous, previous=True)
    app.text_area(key="resolution_note").set_value("Private reasoning").run()

    def enable(label):
        next(t for t in app.toggle if t.label == label).set_value(True).run()
        assert not app.exception

    enable("Explain this requirement")
    enable("Ask a local assistant which assumptions to question")
    prompt, = (t.value for t in app.code if "assumptions" in t.value)
    assert all(word not in prompt for word in (
        "Private reasoning", "Local reviewer", state.review.head_sha, "category_filter",
        "AC-01", "export_query", "E3", "Passed", "Conflicting",
    ))
    request = json.loads(prompt.splitlines()[-1])
    raw = json.dumps({
        "context": request["context"],
        "questions": [{"sentence": 1, "assumption": "consistency"}],
    })
    field, = (t for t in app.text_area if t.label == "Decision questions (JSON)")
    field.set_value(raw).run()
    assert not app.exception
    text, = (t.value for t in app.code if "Optional question" in t.value)
    assert "Previous input · AC-01 #1" in text and "Current input · AC-01 #1" in text
    assert "conflicting results" in text
    assert "Private reasoning" not in text
    _upload(app, current)
    assert not any("Optional question" in t.value for t in app.code)
    assert app.text_area(key="resolution_note").value == "Private reasoning"
    assert app.selectbox(key="resolution_decision").value is None
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_unrelated_failure_and_missing_retest_remain_visible_beside_conflicts(workbench):
    app, storage, state, _, original = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    payload = json.loads(original)
    payload["runs"] = [payload["runs"][-1]]
    run = payload["runs"][0]
    run["outcomes"] = {"category_filter": "passed", "csv_header": "failed"}
    previous = json.dumps(payload).encode()
    run.update(run_id="retry", source_url="https://ci.example.org/retry", outcomes={
        "category_filter": "failed", "row_entitlement": "failed", "csv_header": "skipped",
    })
    _upload(_enable(_upload(app, json.dumps(payload).encode())), previous, previous=True)
    panel = " ".join(_final_acceptance_panel_text(app))
    assert "Disputed results affect AC-01." in panel
    assert "Reported failures affect AC-02." in panel
    assert "Reported failures affect AC-01" not in panel
    assert "Earlier failures for AC-03 have no current pass or failure." in panel
    assert "Explicit skips affect AC-03." in panel
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_note_advisory_keeps_separate_results_for_one_requirement(tmp_path, monkeypatch):
    app, _, state, record, original = _reference_review(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    payload = json.loads(original)
    payload["expected_tests"] = {"AC-01": ["conflict", "failure", "missing", "skip"]}
    run = payload["runs"][0]
    run["outcomes"] = {"conflict": "passed", "failure": "failed", "skip": "skipped"}
    payload["runs"].append(dict(
        run, run_id="retry", source_url="https://ci.example.org/retry",
        outcomes={"conflict": "failed"},
    ))
    _upload(app, json.dumps(payload).encode())
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    notice = app.session_state["ci_note_snapshot"].advisory
    assert "Disputed results affect AC-01." in notice
    assert "Reported failures affect AC-01." in notice
    assert "Explicit skips affect AC-01." in notice
    assert "Check test mappings and incomplete results for AC-01." in notice
    assert "private_job_id" not in notice
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_plan_shows_removed_failure_only_where_assignment_changed(workbench):
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest
    from tests.apps.test_ci_preparation import _by_label

    app, storage, state, _, current = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    app.selectbox(key="selected_criterion").set_value("AC-03").run()
    _by_label(app.checkbox, "Compare supplied test links").check().run()
    source = load_ci_status_manifest(current)
    source.runs = [source.runs[-1]]
    source.expected_tests["AC-03"].append("row_entitlement")
    payload = source.model_dump_json().encode()
    _by_label(app.file_uploader, "Single-run link reports").set_value([
        ("source.json", payload, "application/json"),
    ]).run()
    assert not app.exception
    panel = _check_plan(app)
    links, = [d.value for d in panel.dataframe if "Supplied links" in d.value]
    assert links.to_dict("records") == [{
        "Mapping source": "B-targeted", "Test": "row_entitlement", "Reported result": "Failed",
        "Supplied links": "AC-02, AC-03", "Selected links": "AC-02",
        "Link source SHA-256": sha256(payload).hexdigest(),
    }]
    active, = [d.value for d in panel.dataframe if "Mapped test" in d.value]
    assert set(active["Mapped test"]) == {"csv_header"}
    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    assert not any("Supplied links" in d.value for d in _check_plan(app).dataframe)
    app.selectbox(key="selected_criterion").set_value("AC-03").run()
    _by_label(app.checkbox, "Compare supplied test links").uncheck().run()
    assert not app.exception
    assert not any("Supplied links" in d.value for d in _check_plan(app).dataframe)
    assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_assistant_reply_expires_on_a_changed_ci_input_and_stays_out_of_downloads(
    workbench, downloads,
):
    app, storage, state, previous, current = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    html = downloads[-1]()

    def toggle():
        return next(t for t in _check_plan(app).toggle if t.label.startswith("Explore test ideas"))

    def reply():
        return next(t for t in app.text_area if t.label == "Assistant reply (JSON)")

    toggle().set_value(True).run()
    prompt, = [c.value for c in _check_plan(app).code if "untrusted" in c.value]
    for payload in (current, previous):
        assert sha256(payload).hexdigest() not in prompt
    request = json.loads(prompt.split("\n")[-1])
    assert request["requirement"] == state.bundle.criteria[1].text
    raw = json.dumps({"context": request["context"], "ideas": [
        {"quote": request["requirement"], "focus": "permission"},
    ]})
    reply().set_value(raw).run()
    assert any("allowed and a denied" in item.value for item in _check_plan(app).text)
    picker = next(s for s in app.selectbox if s.label == "Prepare a test worksheet")
    picker.select(1).run()
    assert any("Without permission" in c.value for c in _check_plan(app).code)
    next(s for s in app.selectbox if s.label == "Prepare a test worksheet").select(0).run()
    next(s for s in app.selectbox if s.label == "Choose a worksheet focus").select("repeat").run()
    assert any("Reviewer-selected focus" in c.value for c in _check_plan(app).code)
    assert reply().value == raw
    assert downloads[-1]() == html
    app = _upload(app, None, previous=True)
    assert not toggle().value
    toggle().set_value(True).run()
    assert reply().value == ""
    reply().set_value(raw).run()
    assert any("different check" in item.value for item in app.error)
    assert not any("allowed and a denied" in item.value for item in _check_plan(app).text)
    assert not any("Unrun test worksheet" in c.value for c in _check_plan(app).code)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_plan_scopes_attempts_and_discards_stale_inputs(workbench, downloads):
    from tests.apps.test_streamlit_app import _criterion_card

    app, storage, state, previous, current = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    html = downloads[-1]()
    # Both panels can be inspected together without conflating the two requirements.
    _criterion_card(app, "inspect_queue_AC-02").toggle[0].set_value(True).run()
    assert not app.exception
    panel = _check_plan(app)
    tests, runs = [f.value for f in panel.dataframe]
    assert tests["Mapped test"].tolist() == ["row_entitlement", "row_entitlement"]
    assert tests["Attempt outcomes"].iloc[1] == (
        "#1 Other commit (Passed) · #2 Explicitly skipped · #3 Failed"
    )
    assert runs["Attempt"].tolist() == ["A", "B", "A", "B", "B-targeted"]
    assert all("csv_header" not in table.to_string() for table in (tests, runs))
    assert any("Inspect the failed checks" in t.value for t in panel.text)
    assert downloads[-1]() == html
    app.selectbox(key="selected_criterion").set_value("AC-03").run()
    panel = _check_plan(app)
    tests = panel.dataframe[0].value
    assert tests["Mapped test"].tolist() == ["csv_header", "csv_header"]
    assert "Explicitly skipped" in tests["Attempt outcomes"].iloc[1]
    assert any("missing evidence" in t.value and "artifact reference for this commit" in t.value
               for t in panel.text)
    app = _upload(app, None, previous=True)
    assert _check_plan(app).dataframe[0].value["Input"].tolist() == ["Current"]
    app = _upload(app, None)
    assert not _check_plan(app).dataframe
    assert not any(sha256(payload).hexdigest() in t.value
                   for payload in (previous, current) for t in _check_plan(app).text)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_queue_prioritizes_one_ci_issue_without_hiding_other_decisions(tmp_path, monkeypatch):
    from tests.apps.test_ci_preparation import _by_label

    state, manifest = ci_comparison_inputs()[:2]
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-03", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Constructed exception",
    ))
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = _reopen(AppTest.from_file(str(APP_PATH)).run(timeout=30), state.review.review_id)
    run = manifest.runs[-1]
    run.outcomes = {"category_filter": "passed", "row_entitlement": "skipped"}
    manifest.runs = [run]
    payload = manifest.model_dump_json().encode()
    _upload(app, payload)
    active = app.session_state["selected_criterion"]
    issue = "Prioritize a CI issue"

    def cards():
        assert not app.exception
        return [b.key for b in app.button if (b.key or "").startswith(
            ("inspect_queue_", "recheck_queue_")
        )]

    assert not any(s.label == issue for s in app.selectbox)
    app.radio(key="review_queue_focus").set_value("Verification").run()
    assert any(s.label == issue for s in app.selectbox)
    menu = _by_label(app.selectbox, issue)
    assert menu.value is None and menu.options == ["Missing CI results", "Skipped CI tests"]
    initial = cards()
    assert initial == ["inspect_queue_AC-02", "recheck_queue_AC-03", "inspect_queue_AC-01"]
    menu.select("Missing CI results").run()
    assert cards() == [initial[1], initial[0], initial[2]]
    assert "[Recheck AC-03](#recheck-ac-03)" in [m.value for m in app.markdown]
    assert "[Review AC-01](#review-ac-01)" in [m.value for m in app.markdown]
    assert any("1 of 3 requirements" in c.value for c in app.caption)
    assert app.session_state["selected_criterion"] == active
    _upload(app, payload + b" ")
    assert _by_label(app.selectbox, issue).value is None and cards() == initial
    _by_label(app.selectbox, issue).select("Skipped CI tests").run()
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert _by_label(app.selectbox, issue).value is None
    run.outcomes["csv_header"] = "passed"
    _upload(app, manifest.model_dump_json().encode())
    assert not any(s.label == issue for s in app.selectbox)
    assert "recheck_queue_AC-03" not in cards()
    assert record.read_bytes() == original and app.session_state["review_state"] == state


def test_queue_can_inspect_attempts_for_one_requirement_without_switching_the_form(
    workbench, downloads,
):
    from tests.apps.test_streamlit_app import _criterion_card

    app, storage, state, previous, current = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    active = app.session_state["selected_criterion"]
    before = downloads[-1]()
    cid = "AC-02"
    key = f"inspect_queue_{cid}"
    card = _criterion_card(app, key)
    toggle, = card.toggle
    assert toggle.label == "Inspect AC-02 CI attempts" and not toggle.value
    assert not card.dataframe
    toggle.set_value(True).run()
    assert not app.exception
    card = _criterion_card(app, key)
    tests, runs = [f.value for f in card.dataframe]
    assert tests["Mapped test"].tolist() == ["row_entitlement", "row_entitlement"]
    assert tests["Input"].tolist() == ["Previous", "Current"]
    assert tests["Result"].tolist() == ["Explicitly skipped", "Failed"]
    assert tests["Attempt outcomes"].iloc[1] == (
        "#1 Other commit (Passed) · #2 Explicitly skipped · #3 Failed"
    )
    assert runs["Attempt"].tolist() == ["A", "B", "A", "B", "B-targeted"]
    assert runs["Reported commit"].iloc[-1] == state.review.head_sha
    assert runs["Source"].iloc[-1] == "https://ci.example.invalid/builds/B-targeted"
    assert "Reported outcomes" not in runs.columns
    for data in (previous, current):
        assert any(sha256(data).hexdigest() in t.value for t in card.text)
    assert app.session_state["selected_criterion"] == active
    assert downloads[-1]() == before
    app = _upload(app, None, previous=True)
    card = _criterion_card(app, key)
    assert not card.toggle[0].value and not card.dataframe
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == original


def test_queue_identifies_the_exact_jobs_and_disputed_test_without_exposing_sibling_outcomes(
    workbench, downloads,
):
    from tests.apps.test_streamlit_app import _criterion_card

    app, storage, state, previous, _ = workbench
    original = (storage / f"{state.review.review_id}.json").read_bytes()
    data = json.loads(previous)
    data["expected_tests"]["AC-03"].append("row_entitlement")
    active = data["runs"][-1]
    root = f"https://github.com/{state.review.repository}/actions/runs/91/attempts/1/job/"

    def payload(label, job, outcome):
        run = dict(active, run_id=label, source_url=root + job, outcomes={
            "csv_header": outcome, "row_entitlement": "passed", "category_filter": "failed",
        })
        return json.dumps(dict(data, runs=[run])).encode()

    app = _upload(_enable(_upload(app, payload("mac", "42", "passed"))),
                  payload("linux", "41", "failed"), previous=True)
    selection = app.session_state["selected_criterion"]
    before = downloads[-1]()
    key = "inspect_queue_AC-03"
    _criterion_card(app, key).toggle[0].set_value(True).run()
    assert not app.exception
    tests, runs = [f.value for f in _criterion_card(app, key).dataframe]
    assert runs["Report row"].tolist() == [1, 1]
    assert runs["GitHub Actions link"].tolist() == [
        "Run 91 · Attempt 1 · Job 41", "Run 91 · Attempt 1 · Job 42",
    ]
    assert "Reported outcomes" not in runs and "category_filter" not in tests.to_string()
    disputed = tests[tests["Mapped test"] == "csv_header"]
    assert disputed["Result"].tolist() == ["Failed", "Passed"]
    assert disputed["Supplying attempts"].tolist() == ["linux", "mac"]
    for row in tests.to_dict("records"):
        assert ("Conflicting results across inputs" in row["Review"]) == (
            row["Mapped test"] == "csv_header"
        )
    assert app.session_state["selected_criterion"] == selection
    assert downloads[-1]() == before and app.session_state["review_state"] == state
    assert (storage / f"{state.review.review_id}.json").read_bytes() == original
    app.selectbox(key="selected_criterion").set_value("AC-03").run()
    panel = _check_plan(app)
    assert panel.dataframe[0].value.equals(tests)
    assert panel.dataframe[1].value.equals(runs)
    assert any("Reconcile conflicting results" in row.value for row in panel.text)


def test_comparison_displays_effective_changes_with_original_run_citations(workbench, downloads):
    app, storage, state, previous, current = _ready(workbench)
    assert not _panel(app).get("warning")
    table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
    rows = table.value.to_dict(orient="records")
    assert [(r["Expected test"], r["Previous result"], r["Current result"],
             r["Previous runs"], r["Current runs"]) for r in rows] == [
        ("`category_filter`", "Failed", "Failed", "`B`", "`B`"),
        ("`csv_header`", "Passed", "Passed", "`B`", "`B`"),
        ("`row_entitlement`", "Explicitly skipped", "Failed", "`B`", "`B-targeted`"),
    ]
    assert rows[-1]["Previous criteria"] == rows[-1]["Current criteria"] == "AC-02"
    assert [row["Other skips on this commit"] for row in rows] == ["Current 1"] * 3
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    html = downloads[-1]()
    assert sha256(previous).hexdigest() in html
    assert sha256(current).hexdigest() in html
    assert "https://ci.example.invalid/builds/B-targeted" in html
    assert "not verified chronology" in html
    assert record.read_bytes() == before
    assert JsonReviewStore(storage).load(state.review.review_id) == state
    assert app.session_state["review_state"] == state


@pytest.mark.parametrize("both_partial", [True, False])
def test_passing_comparison_shows_unmapped_criteria_before_and_after_reopening(
    workbench, downloads, monkeypatch, both_partial,
):
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()

    def header_only(payload):
        manifest = json.loads(payload)
        manifest["expected_tests"] = {"AC-03": ["csv_header"]}
        for run in manifest["runs"]:
            run["outcomes"] = {"csv_header": run["outcomes"]["csv_header"]}
        return json.dumps(manifest).encode()

    if both_partial:
        previous = header_only(previous)
    app = _upload(_enable(_upload(app, header_only(current))), previous, previous=True)
    expected = (
        "Neither manifest maps a CI test to AC-01, AC-02." if both_partial else
        "The current manifest has no CI test mapping for AC-01, AC-02."
    )
    assert expected in [item.value for item in _panel(app).get("warning")]
    original_html = downloads[-1]()
    pair = files[-1]()
    reopened = _upload_resume_file(_resume(app), pair.encode())
    assert expected in [item.value for item in _panel(reopened).get("warning")]
    table, = _panel(reopened).get("table")
    header = table.value[table.value["Current criteria"] == "AC-03"]
    assert header["Current result"].tolist() == ["Passed"]
    assert "Current criteria without a supplied test mapping: AC-01, AC-02." in original_html
    assert original_html == downloads[-1]()
    assert files[-1]() == pair
    assert record.read_bytes() == before
    assert reopened.session_state["review_state"] == state


def test_comparison_distinguishes_off_commit_skips_on_either_side(workbench):
    app, _, state, previous, _ = workbench
    before, after = json.loads(previous), json.loads(previous)
    before["runs"][0]["outcomes"] = {"category_filter": "skipped", "csv_header": "skipped"}
    before["runs"][1]["outcomes"] = {"csv_header": "passed"}
    after["runs"][0].update(run_id="older", outcomes={"row_entitlement": "skipped"})
    after["runs"][1]["outcomes"] = {"csv_header": "skipped"}
    app = _upload(_enable(_upload(app, json.dumps(after).encode())),
                  json.dumps(before).encode(), previous=True)
    table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
    rows = table.value.set_index("Expected test")
    label = "Unknown · skipped only on another commit"
    assert rows.loc["`category_filter`", "Previous result"] == label + " · `A`"
    assert rows.loc["`category_filter`", "Current result"] == "Unknown · no result supplied"
    assert rows.loc["`row_entitlement`", "Previous result"] == "Unknown · no result supplied"
    assert rows.loc["`row_entitlement`", "Current result"] == label + " · `older`"
    assert rows.loc["`category_filter`", "Previous runs"] == ""
    assert rows.loc["`row_entitlement`", "Current runs"] == ""
    assert rows.loc["`csv_header`", "Previous result"] == "Passed"
    assert rows.loc["`csv_header`", "Current result"] == "Explicitly skipped"
    assert not app.exception and app.session_state["review_state"] == state


def test_previous_mapping_gap_is_distinct_from_a_current_missing_result(workbench):
    app, _, _, previous, current = workbench
    before = json.loads(previous)
    del before["expected_tests"]["AC-01"]
    after = json.loads(current)
    for run in before["runs"] + after["runs"]:
        run["outcomes"].pop("category_filter", None)
    app = _upload(_enable(_upload(app, json.dumps(after).encode())),
                  json.dumps(before).encode(), previous=True)
    panel = _panel(app)
    assert "The previous manifest has no CI test mapping for AC-01." in [
        item.value for item in panel.get("caption")
    ]
    assert not panel.get("warning")
    table, = (t for t in panel.get("table") if "Previous result" in t.value.columns)
    row, = [r for r in table.value.to_dict(orient="records") if r["Current criteria"] == "AC-01"]
    assert (row["Previous result"], row["Current result"]) == (
        "Not mapped", "Unknown · no result supplied",
    )


def test_comparison_distinguishes_conflicts_from_missing_results_after_reopening(
    workbench, downloads, monkeypatch,
):
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()

    def conflicting_runs(test_id):
        manifest = json.loads(previous)
        manifest["runs"] = [
            {
                "run_id": run_id, "head_sha": state.review.head_sha,
                "source_url": f"https://ci.example.invalid/runs/{run_id}",
                "outcomes": {test_id: outcome},
            }
            for run_id, outcome in (("B", "failed"), ("B-retry", "passed"))
        ]
        return json.dumps(manifest).encode()

    def check_results(app):
        panel, = (
            t.value for t in _panel(app).get("dataframe") if "Conflicting test" in t.value.columns
        )
        assert panel["Conflicting test"].tolist() == ["category_filter"] * 2 + ["csv_header"] * 2
        assert panel["Reported result"].tolist() == ["Failed", "Passed"] * 2
        assert panel["Input"].tolist() == ["Previous", "Previous", "Current", "Current"]
        assert panel["Source"].tolist() == [
            "https://ci.example.invalid/runs/B", "https://ci.example.invalid/runs/B-retry",
        ] * 2
        table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
        rows = table.value.set_index("Expected test")
        conflict = ("Unknown · conflicting results", "`B`, `B-retry`")
        missing = ("Unknown · no result supplied", "")
        for test, before, after in (
            ("`category_filter`", conflict, missing), ("`csv_header`", missing, conflict),
        ):
            row = rows.loc[test]
            assert (row["Previous result"], row["Previous runs"]) == before
            assert (row["Current result"], row["Current runs"]) == after

    app = _enable(_upload(app, conflicting_runs("csv_header")))
    app = _upload(app, conflicting_runs("category_filter"), previous=True)
    check_results(app)
    selections = {w.label: w for w in _panel(app).get("selectbox")}
    assert selections["Inspect disputed test"].value == "category_filter"
    assert selections["Affected requirement"].options == ["AC-01"]
    active = app.session_state["selected_criterion"]
    app = selections["Inspect disputed test"].select("csv_header").run()
    assert not app.exception
    assert app.session_state["selected_criterion"] == active
    affected, = [w for w in app.selectbox if w.label == "Affected requirement"]
    assert affected.options == ["AC-03"]
    assert any("Missing evidence · Evidence at required level E3" in t.value for t in app.text)
    assert any("Recorded decision · Awaiting decision" in t.value for t in app.text)
    link = "[Review AC-03 evidence and decision](#review-ac-03)"
    assert any(link in m.value for m in app.markdown)
    rows, = [d.value for d in _panel(app).get("dataframe") if "Candidate ID" in d.value]
    assert set(rows["Candidate ID"]) == set(state.bundle.findings[2].evidence_ids)
    assert set(rows["Commit"]) == {state.review.head_sha}
    html, pair = downloads[-1](), files[-1]()
    reopened = _upload_resume_file(_resume(app), pair.encode())
    check_results(reopened)
    assert downloads[-1]() == html
    assert files[-1]() == pair
    assert record.read_bytes() == original


def test_run_outcome_changes_are_visible_when_effective_test_result_is_retained(workbench):
    app, _, state, previous, _ = workbench
    before = json.loads(previous)
    extra = {
        "run_id": "extra-skip", "head_sha": state.review.head_sha,
        "source_url": "https://ci.example.invalid/runs/extra",
        "outcomes": {"csv_header": "skipped"},
    }
    before["runs"].extend([extra, {**extra, "run_id": "removed", "outcomes": {}}])
    after = json.loads(json.dumps(before))
    after["runs"][-2]["outcomes"] = {}
    after["runs"][-1] = {**extra, "run_id": "introduced"}
    app = _upload(_enable(_upload(app, json.dumps(after).encode())),
                  json.dumps(before).encode(), previous=True)

    result_table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
    header, = [row for row in result_table.value.to_dict(orient="records")
               if row["Expected test"] == "`csv_header`"]
    assert (header["Context change"], header["Previous result"], header["Current result"]) == (
        "Retained", "Passed", "Passed",
    )
    assert header["Other skips on this commit"] == "Previous 1 · Current 1"
    assert header["Skipped runs"] == "Previous `extra-skip` · Current `introduced`"
    assert header["Previous runs"] == header["Current runs"] == "`B`"
    run_view, = (block for block in _panel(app).get("flex_container")
                 if block.key == "ci_comparison_runs")
    run_table, = run_view.get("dataframe")
    rows = {row["Run assertion"]: row for row in run_table.value.to_dict(orient="records")}
    assert rows["extra-skip"]["Context change"] == "Changed"
    assert rows["extra-skip"]["Previous outcomes"] == '{"csv_header": "skipped"}'
    assert rows["extra-skip"]["Current outcomes"] == "{}"
    assert rows["removed"]["Previous outcomes"] == "{}"
    assert rows["removed"]["Current outcomes"] == "No current run"
    assert rows["introduced"]["Previous outcomes"] == "No previous run"
    assert rows["introduced"]["Current outcomes"] == '{"csv_header": "skipped"}'


@pytest.mark.parametrize("bad", ["malformed", "oversize", "criteria", "head", "repository"])
def test_invalid_previous_input_removes_output_and_expires_earlier_download(
    workbench, downloads, bad,
):
    app, _, _, previous, _ = _ready(workbench)
    old = downloads[-1]
    value = json.loads(previous)
    if bad == "malformed":
        payload = b"{"
    elif bad == "oversize":
        payload = b" " * (MAX_CI_STATUS_BYTES + 1)
    else:
        if bad == "head":
            for run in value["runs"]:
                run["head_sha"] = "f" * 40
        else:
            value["criteria_sha256" if bad == "criteria" else "repository"] = (
                "f" * 64 if bad == "criteria" else "other/repository"
            )
        payload = json.dumps(value).encode()
    app = _upload(app, payload, previous=True)
    assert app.error
    assert any("Previous CI input rejected" in w.value for w in app.warning)
    assert not _has_download(app)
    _expired(old)


@pytest.mark.parametrize("change", ["previous", "current", "remove", "mode", "rerun"])
def test_input_or_mode_changes_revoke_existing_callbacks(workbench, downloads, change):
    app, _, _, previous, current = _ready(workbench)
    old = downloads[-1]
    if change == "mode":
        mode, = (c for c in _panel(app).get("checkbox") if c.label == _MODE)
        app = mode.uncheck().run()
    elif change == "rerun":
        app = app.run()
    else:
        app = _upload(
            app, None if change == "remove" else
            (previous if change == "previous" else current) + b"\n",
            previous=change != "current",
        )
    _expired(old)
    assert _has_download(app) is (change not in {"remove", "mode"})


@pytest.mark.parametrize("which", ["previous", "current"])
@pytest.mark.parametrize("during", [False, True])
def test_upload_byte_drift_is_checked_before_and_after_rendering(
    workbench, downloads, live_uploads, monkeypatch, which, during,
):
    from apps.web import ci_comparison

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    _, _, state, previous, current = _ready(workbench)
    label = "Previous CI status manifest" if which == "previous" else "CI status manifest"
    uploaded = live_uploads[label]

    def drift():
        uploaded.seek(0, 2)
        uploaded.write(b"\n")

    if during:
        export = ci_comparison.export_ci_comparison_html

        def change_after_render(comparison):
            html = export(comparison)
            drift()
            return html

        monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", change_after_render)
    else:
        drift()
    _expired(downloads[-1])
    uploaded.truncate(len(previous if which == "previous" else current))
    _expired(files[-1])
    if which == "previous":
        assert state.review.head_sha in snapshots[-1]()
    else:
        _expired(snapshots[-1])


@pytest.mark.parametrize("when", ["before", "during", "closed"])
def test_manual_snapshot_invalidates_all_downloads_using_that_current_input(
    workbench, downloads, live_uploads, monkeypatch, when,
):
    from apps.web import ci_status

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, state, _, current = _ready(workbench)
    snapshot, comparison, saved_pair = snapshots[-1], downloads[-1], files[-1]
    uploaded = live_uploads["CI status manifest"]
    assert state.review.head_sha in snapshot()

    def change():
        uploaded.seek(0, 2)
        uploaded.write(b"\n")

    with monkeypatch.context() as patch:
        if when == "during":
            export = ci_status.export_ci_status_snapshot_html

            def change_after_render(value):
                html = export(value)
                change()
                return html

            patch.setattr(ci_status, "export_ci_status_snapshot_html", change_after_render)
        elif when == "closed":
            uploaded.close()
        else:
            change()
        _expired(snapshot)
    if not uploaded.closed:
        uploaded.truncate(len(current))
    _expired(snapshot)
    _expired(comparison)
    _expired(saved_pair)
    _upload(app, current)
    assert state.review.head_sha in snapshots[-1]()
    _expired(snapshot)


@pytest.mark.parametrize("during", [False, True])
def test_configured_current_input_is_rechecked_without_changing_saved_review(
    workbench, downloads, tmp_path, monkeypatch, during,
):
    from apps.web import ci_comparison

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, previous, current = workbench
    handoff = (tmp_path / "manifests").resolve()
    handoff.mkdir()
    manifest = json.loads(current)
    path = handoff / ci_manifest_filename(
        state.review.repository, state.review.pr_number, state.review.head_sha,
        manifest["criteria_sha256"],
    )
    path.write_bytes(current)
    monkeypatch.setenv(CI_MANIFEST_DIR_ENV, str(handoff))
    get_option = st.get_option
    monkeypatch.setattr(
        st, "get_option", lambda key: "127.0.0.1" if key == "server.address" else get_option(key),
    )
    app = _upload(_enable(app.run()), previous, previous=True)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    old = downloads[-1]
    assert "ScopeProof CI Context Comparison" in old()
    if during:
        export = ci_comparison.export_ci_comparison_html

        def change_after_render(comparison):
            html = export(comparison)
            path.write_bytes(current + b"\n")
            return html

        monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", change_after_render)
    else:
        path.write_bytes(current + b"\n")
    _expired(old)
    path.write_bytes(current)
    _expired(files[-1])
    _expired(snapshots[-1])
    assert record.read_bytes() == before


def test_saved_record_change_blocks_captured_comparison(workbench, downloads, monkeypatch):
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    _, storage, state, _, _ = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    JsonReviewStore(storage).mutate(
        state.review.review_id,
        lambda saved: append_resolution(saved, ResolutionEvent(
            event_id="comparison-record-change", criterion_id="AC-01",
            decision=HumanDecision.ACCEPTED, comment="Constructed later decision",
            reviewer="Constructed reviewer",
        )),
    )
    _expired(downloads[-1])
    record.write_bytes(before)
    _expired(files[-1])
    _expired(downloads[-1])


def test_saved_record_replaced_during_rendering_blocks_the_comparison(
    workbench, downloads, monkeypatch, tmp_path,
):
    from apps.web import ci_comparison

    _, storage, state, _, _ = _ready(workbench)
    changed = append_resolution(state, ResolutionEvent(
        event_id="external-replacement", criterion_id="AC-01",
        decision=HumanDecision.ACCEPTED, comment="Constructed later acceptance",
        reviewer="Constructed reviewer",
    ))
    replacement = JsonReviewStore(tmp_path / "other-writer").save(changed)
    record = storage / f"{state.review.review_id}.json"
    export = ci_comparison.export_ci_comparison_html

    def replace_after_render(comparison):
        html = export(comparison)
        replacement.replace(record)
        return html

    monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", replace_after_render)
    _expired(downloads[-1])
    assert JsonReviewStore(storage).load(state.review.review_id) == changed


def test_markdown_identifier_cells_are_supplied_as_literal_code(workbench, downloads):
    app, _, state, previous, _ = workbench
    value = json.loads(previous)
    value["expected_tests"] = {"AC-01": ["suite/_smoke_", "suite/smoke"]}
    value["runs"] = [{
        "run_id": "run/_one_", "head_sha": state.review.head_sha,
        "source_url": "https://ci.example.invalid/run/one",
        "outcomes": {"suite/_smoke_": "passed", "suite/smoke": "passed"},
    }]
    payload = json.dumps(value).encode()
    app = _upload(_enable(_upload(app, payload)), payload, previous=True)
    table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
    rows = table.value.to_dict(orient="records")
    assert [row["Expected test"] for row in rows] == ["`suite/_smoke_`", "`suite/smoke`"]
    assert [row["Previous runs"] for row in rows] == ["`run/_one_`", "`run/_one_`"]
    assert [row["Current runs"] for row in rows] == ["`run/_one_`", "`run/_one_`"]


def test_review_draft_pauses_output_and_discard_does_not_revive_old_download(workbench, downloads):
    app, storage, state, _, _ = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    old = downloads[-1]
    app = app.text_input(key="criterion_text_AC-01").set_value("Unsubmitted edit").run()
    assert not app.exception
    assert not _has_download(app)
    _expired(old)
    app = app.button(key="discard_criteria_draft").click().run()
    assert _has_download(app)
    _expired(old)
    assert "ScopeProof CI Context Comparison" in downloads[-1]()
    assert record.read_bytes() == before


def test_source_conflict_blocks_existing_download_before_rerun(workbench, downloads):
    app, _, state, _, _ = _ready(workbench)
    app.session_state["source_authority_guard"].block(state)
    _expired(downloads[-1])
    app = app.run()
    assert not app.exception
    assert not _has_download(app)


def test_switching_review_requires_new_explicit_comparison_inputs(workbench, downloads):
    app, storage, _, _, _ = _ready(workbench)
    old = downloads[-1]
    path = (
        Path(__file__).resolve().parents[2]
        / "docs/examples/ci-handoff/source/inputs/A-review.json"
    )
    other = JsonReviewStore.decode_record(path.read_text(), require_recorded_facts=True)
    JsonReviewStore(storage).save(other)
    app = _reopen(app.run(), other.review.review_id)
    assert not _has_download(app)
    assert not any(c.label == _MODE for c in _panel(app).get("checkbox"))
    _expired(old)


def test_invalid_current_input_retires_the_comparison(workbench, downloads):
    app, _, _, _, _ = _ready(workbench)
    old = downloads[-1]
    app = _upload(app, b"{")
    assert not _has_download(app)
    _expired(old)


def test_manual_current_selection_does_not_keep_following_configured_input(
    workbench, downloads, tmp_path, monkeypatch,
):
    app, _, state, previous, current = workbench
    handoff = (tmp_path / "manifests").resolve()
    handoff.mkdir()
    path = handoff / ci_manifest_filename(
        state.review.repository, state.review.pr_number, state.review.head_sha,
        json.loads(current)["criteria_sha256"],
    )
    path.write_bytes(current)
    monkeypatch.setenv(CI_MANIFEST_DIR_ENV, str(handoff))
    get_option = st.get_option
    monkeypatch.setattr(
        st, "get_option", lambda key: "127.0.0.1" if key == "server.address" else get_option(key),
    )
    app = _upload(_enable(app.run()), previous, previous=True)
    configured = downloads[-1]
    app = _upload(app, current + b"\n")
    _expired(configured)
    path.unlink()
    assert sha256(current + b"\n").hexdigest() in downloads[-1]()


@pytest.mark.parametrize("resume", [False, True])
def test_check_run_reports_binds_each_file_and_expires_outputs(
    workbench, downloads, live_uploads, monkeypatch, resume,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    pairs = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, _, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    skipped = '<testcase name="waiting"><skipped/></testcase>'
    first = _junit_attempt(state.bundle, 1, '<testcase name="closed"/>' + skipped)
    retry = _junit_attempt(
        state.bundle, 2, '<testcase name="closed"><skipped/></testcase>' + skipped,
    )
    prepared = prepare_ci_inputs(state.bundle, first, retry, expected_tests=_all_mappings(first))
    pair = compare_ci_status(state.bundle, prepared.initial, prepared.combined)
    data = export_ci_continuation(pair).encode()
    if resume:
        app = _upload_resume_file(_resume(app), data)
    else:
        app = _upload(_enable(_upload(app, prepared.combined)), prepared.initial, previous=True)
    old = downloads[-1]
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _expired(old)
    assert not _has_download(app)
    selected = "77/attempts/2"
    _by_label(app.multiselect, "Runs to check").set_value([selected]).run()
    label = f"Report for {selected}"

    def attach(raw):
        _by_label(app.file_uploader, label).set_value(("case.xml", raw, "application/xml")).run()
        assert not app.exception

    attach(first.payload)
    assert not _has_download(app) and any("1 changed" in w.value for w in app.warning)
    details, = [d.value for d in app.dataframe if "Saved mapping" in d.value]
    assert details.to_dict("records") == [{
        "Saved mapping": "AC-01 #1", "Saved run": "Explicitly skipped",
        "Attached report": "Passed", "XML case": "#1",
    }]
    assert not _has_download(app, _RESUME_FILE_DOWNLOAD)
    assert "ci_note_snapshot" not in app.session_state
    assert any("Source check incomplete" in row.value and "1 skipped" in row.value
               for row in app.markdown if "[Supplied CI tests]" in row.value)
    assert any("Current input SHA-256" in row.value and pair.current_sha256 in row.value
               for row in app.text)
    panel = _check_plan(app)
    assert any("Source check incomplete" in w.value for w in panel.warning)
    assert "Explicitly skipped" in panel.dataframe[0].value["Result"].tolist()
    plan = panel.dataframe[0].value
    assert plan["Mapping position"].tolist() == ["AC-01 #1", "AC-01 #2"] * 2
    assert "Mapping caution" not in plan
    assert any("Attached outcomes differ for AC-01." in w.value for w in app.warning)
    assert any("Recheck 77/attempts/2 for AC-01" in row.value for row in panel.text)
    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    assert not any("Recheck 77/attempts/2" in row.value for row in _check_plan(app).text)
    assert "ci_note_snapshot" not in app.session_state
    attach(retry.payload)
    assert not any("Attached outcomes differ" in w.value for w in app.warning)
    assert not any("Saved mapping" in d.value for d in app.dataframe)
    assert not any("Source check incomplete" in row.value for row in app.markdown)
    check = downloads[-1]
    digest = sha256(retry.payload).hexdigest()
    assert digest in check() and "Saved manifest only" in check()
    assert any("No prior report" in item.value for item in app.text)
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    _by_label(app.toggle, "Inspect AC-01 CI attempts").set_value(True).run()
    tables = [f.value for f in app.dataframe if "Attempt" in f.value and "Report row" in f.value]
    assert len(tables) == 2
    for runs in tables:
        assert runs["Input"].tolist() == ["Previous", "Current", "Current"]
        assert runs["Checked report"].tolist() == ["Manifest only", "Manifest only", "JUnit XML"]
        assert runs["Report SHA-256"].tolist() == ["", "", digest]
    assert all(digest not in block.value for block in _check_plan(app).code)
    finder = "Find requirements with failed or skipped attempts"
    _by_label(app.toggle, finder).set_value(True).run()
    _, runs = _attempt_matches(app)
    assert runs["Report SHA-256"].tolist() == ["", digest]
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    _, runs = _attempt_matches(app)
    assert "Report SHA-256" not in runs
    assert digest in downloads[-1]()
    _by_label(app.text_input, "Prior report SHA-256").set_value("1" * 64).run()
    _expired(check)
    assert not _by_label(app.toggle, finder).value
    assert not any("Checked report" in frame.value for frame in app.dataframe)
    assert any("77/attempts/2 · Report SHA-256 mismatch" in t.value for t in _check_plan(app).text)
    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    assert not any("SHA-256 mismatch" in t.value for t in _check_plan(app).text)
    assert not _has_download(app) and any("differs" in w.value for w in app.warning)
    assert not any("Attached outcomes differ" in w.value for w in app.warning)
    _by_label(app.text_input, "Prior report SHA-256").set_value(digest).run()
    assert _has_download(app) and pairs[-1]().encode() == data
    assert any("matches the supplied SHA-256" in item.value for item in app.text)
    if not resume:
        assert digest in snapshots[-1]()
    captured = downloads[-1]
    live_uploads[label].write(b"!")
    _expired(captured)
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/1"]).run()
    assert not _has_download(app)
    assert _by_label(app.text_input, "Prior report SHA-256").value == ""
    assert _by_label(app.file_uploader, "Report for 77/attempts/1").value is None
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not _by_label(app.checkbox, "Check saved run reports").value
    assert "Report fingerprints" not in downloads[-1]()
    assert record.read_bytes() == original and app.session_state["review_state"] == state


@pytest.mark.parametrize("resume", [False, True])
def test_run_report_checks_only_the_requested_job_against_both_inputs(
    workbench, downloads, resume, live_uploads, monkeypatch,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.apps.test_ci_preparation import _by_label
    from tests.ci_comparison_fixture import job_check_inputs

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    app = workbench[0]
    state, previous, current, _, other = job_check_inputs()
    if resume:
        pair = compare_ci_status(state.bundle, previous, current)
        app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    else:
        app = _upload(_enable(_upload(app, current)), previous, previous=True)
    old = downloads[-1]
    _by_label(app.checkbox, "Check saved run reports").check().run()

    choices, = [d.value for d in app.dataframe if "Saved report ID" in d.value]
    lookup = choices.set_index("Saved report ID")
    assert lookup.loc["header", "Requirements"] == "AC-03"
    assert "job 42" in lookup.loc["header", "Before attaching"]
    assert lookup.loc["filter", "Before attaching"] == "Choose a report"
    assert lookup.loc["filter", "Requirements"] == "AC-01"
    assert "Job 43" in lookup.loc["filter", "GitHub Actions link"]
    assert not _by_label(app.multiselect, "Runs to check").value
    _by_label(app.multiselect, "Runs to check").set_value(["header"]).run()
    _expired(old)
    assert any("job 42" in error.value for error in app.error)
    assert not any(f.label == "Report for header" for f in app.file_uploader)
    assert not _has_download(app) and not _has_download(app, "Download CI snapshot")
    _by_label(app.multiselect, "Runs to check").set_value(["filter"]).run()
    _by_label(app.file_uploader, "Report for filter").set_value(
        ("job.json", other, "application/json"),
    ).run()
    assert not app.exception
    assert _has_download(app) and sha256(other).hexdigest() in downloads[-1]()
    if not resume:
        assert sha256(other).hexdigest() in snapshots[-1]()
        prior = live_uploads["Previous CI status manifest"]
        prior.seek(0, 2)
        prior.write(b"\n")
        _expired(snapshots[-1])
        prior.truncate(len(previous))
        _expired(downloads[-1])
    assert app.session_state["review_state"] == state


@pytest.mark.parametrize("resume", [False, True])
def test_previous_report_inspection_never_attaches_to_same_named_current_run(
    workbench, downloads, live_uploads, monkeypatch, resume,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.apps.test_ci_preparation import _by_label
    from tests.ci_comparison_fixture import revised_job_inputs

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    app, storage, state, *_ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    _, previous, current = revised_job_inputs(old="failed", move=True)
    after = json.loads(current)
    after["runs"][0]["run_id"] = "original"
    after["runs"][0]["source_url"] = json.loads(previous)["runs"][0]["source_url"]
    current = json.dumps(after).encode()
    if resume:
        pair = compare_ci_status(state.bundle, previous, current)
        app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    else:
        app = _upload(_enable(_upload(app, current)), previous, previous=True)
    old = downloads[-1]
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _expired(old)
    _by_label(app.radio, "Report input").set_value("Previous input").run()
    choices, = [d.value for d in app.dataframe if "Saved report ID" in d.value]
    assert "AC-03" in choices.iloc[0]["Requirements"]
    _by_label(app.multiselect, "Runs to check").set_value(["original"]).run()
    label = "Report for original"
    _by_label(app.file_uploader, label).set_value(("now.json", current, "application/json")).run()
    assert not app.exception and not _has_download(app)
    details, = [d.value for d in app.dataframe if "Saved mapping" in d.value]
    assert details.iloc[0]["Saved mapping"] == "AC-03 #1"
    assert details.iloc[0]["Saved run"] == "Failed"
    prior_report = previous + b"\n"
    _by_label(app.file_uploader, label).set_value(
        ("before.json", prior_report, "application/json"),
    ).run()
    digest = sha256(prior_report).hexdigest()
    assert not app.exception and any(digest in t.value for t in app.text)
    assert any("Previous input only" in t.value for t in app.caption)
    assert _has_download(app) and digest not in downloads[-1]()
    if not resume:
        assert digest not in snapshots[-1]()
    matched = downloads[-1]
    live_uploads[label].write(b"!")
    _expired(matched)
    if not resume:
        app = _upload(app, previous + b"  ", previous=True)
        assert not _by_label(app.multiselect, "Runs to check").value
        assert not _has_download(app) and not any(digest in t.value for t in app.text)
    _by_label(app.radio, "Report input").set_value("Current input").run()
    assert not _by_label(app.multiselect, "Runs to check").value and not _has_download(app)
    _by_label(app.multiselect, "Runs to check").set_value(["original"]).run()
    assert _by_label(app.file_uploader, label).value is None
    assert not app.exception and app.session_state["review_state"] == state
    assert record.read_bytes() == original


def test_passing_junit_wording_warning_tracks_reattached_reports(workbench, monkeypatch):
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.apps.test_streamlit_app import _criterion_card
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    app, _, state, *_ = workbench
    downloads = _capture_downloads(monkeypatch, "Download CI snapshot")
    xml = _junit_attempt(
        state.bundle, 1, '<testcase name="without_category_filter &gt;10 &lt;=20"/>',
    )
    prepared = prepare_ci_inputs(state.bundle, xml, None, expected_tests=_all_mappings(xml))
    app = _upload(app, prepared.combined)
    reminder = "Check JUnit wording for AC-01"
    assert any("All mapped CI tests" in c.value for c in app.caption)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/1"]).run()
    _by_label(app.file_uploader, "Report for 77/attempts/1").set_value(
        ("job.xml", xml.payload, "application/xml"),
    ).run()
    assert not app.exception
    assert any(reminder in w.value for w in _panel(app).get("warning"))
    assert not any("All mapped CI tests" in c.value for c in app.caption)
    assert reminder in app.session_state["ci_note_snapshot"].advisory
    detail, = [df.value for df in app.dataframe if "Expected test" in df.value]
    assert detail["Mapping position"].item() == "AC-01 #1"
    assert "Check negation" in detail["Mapping caution"].item()
    assert "Title signs · > <=" in detail["Mapping caution"].item()
    assert any("Check JUnit wording" in c.value for c in app.caption)
    first, = [v.value for v in app.text if v.value.startswith("Check this link · ")]
    assert "without_category_filter" in first and "Check negation" in first
    _by_label(app.toggle, "Inspect AC-01 CI attempts").set_value(True).run()
    rows = _criterion_card(app, "inspect_queue_AC-01").dataframe[0].value
    assert "Check negation" in rows["Mapping caution"].item()
    assert rows["Mapping position"].item() == detail["Mapping position"].item()
    _by_label(app.selectbox, "Choose a worksheet focus").select("repeat").run()

    def sheet():
        assert not app.exception
        text, = [c.value for c in _check_plan(app).get("code") if "Unrun test worksheet" in c.value]
        return text

    assert "Check JUnit wording" not in sheet()
    _by_label(app.checkbox, "Include CI rechecks in worksheet").check().run()
    assert "Current · AC-01 #1 · Passed · Check JUnit wording" in sheet()
    for private in ("without_category_filter", "Check negation", "Title signs"):
        assert private not in sheet()
    snapshot = downloads[-1]
    assert reminder not in snapshot() and "Check negation" not in snapshot()
    assert "Title signs" not in snapshot()
    _by_label(app.checkbox, "Check saved run reports").uncheck().run()
    assert not app.exception and not any(reminder in w.value for w in app.warning)
    assert not any("Unrun test worksheet" in c.value for c in app.code)
    _by_label(app.selectbox, "Choose a worksheet focus").select("repeat").run()
    _by_label(app.checkbox, "Include CI rechecks in worksheet").check().run()
    assert "Current · AC-01 #1 · Passed" in sheet() and "Check JUnit wording" not in sheet()
    assert reminder not in app.session_state["ci_note_snapshot"].advisory
    assert not any("Check JUnit wording" in c.value for c in app.caption)
    detached, = [df.value for df in app.dataframe if "Expected test" in df.value]
    assert "Mapping caution" not in detached and detached["Mapping position"].item() == "AC-01 #1"
    assert first not in [v.value for v in app.text]
    assert not _by_label(app.toggle, "Inspect AC-01 CI attempts").value
    assert any("All mapped CI tests" in c.value for c in app.caption)
    _expired(snapshot)
    assert app.session_state["review_state"] == state


@pytest.mark.parametrize("decision,eligible", [
    (HumanDecision.ACCEPTED_EXCEPTION, True), (HumanDecision.CHANGE_REQUIRED, False),
    (HumanDecision.NOT_IN_SCOPE, False), (None, False),
])
def test_only_confirmed_decisions_with_current_test_links_receive_local_rechecks(
    decision, eligible,
):
    from apps.web.ci_comparison import CIStatusView
    from apps.web.ci_note import _capture
    from apps.web.ci_source import UploadedCase
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses, load_ci_status_manifest
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt
    from tests.reviews.test_junit_suggestions import declaration_review

    state = declaration_review(shared=True)
    for cid, choice in (("AC-01", decision), ("AC-02", HumanDecision.ACCEPTED_EXCEPTION)):
        if choice:
            state = append_resolution(state, ResolutionEvent(
                criterion_id=cid, decision=choice, comment="Constructed rationale.",
            ))
    before = state.model_dump_json()
    xml = _junit_attempt(state.bundle, 1, '<testcase name="category filter"/>')
    tests = _all_mappings(xml)["AC-01"]
    payload = prepare_ci_inputs(
        state.bundle, xml, None, expected_tests={"AC-01": tests, "AC-02": tests},
    ).combined
    manifest = load_ci_status_manifest(payload)
    rows = criterion_ci_statuses(state.bundle, manifest)
    view = CIStatusView.from_manifest(
        state.bundle, manifest, rows, sha256(payload).hexdigest(), uploaded_cases=(
            UploadedCase(tests[0], (), False, (("AC-01", "Private caution"),),
                         (("AC-01", "EV-AC-01-01"),)),
            UploadedCase("removed", (), False, (("AC-02", "Old link"),)),
        ),
    )
    original = view.reviews
    draft = _capture(view, ("state", "reviewer"), "manual", refreshed=False)
    assert [r.criterion_id for r in draft.reviews if r.recheck] == (["AC-01"] if eligible else [])
    assert draft.reviews[1] == original[1]
    if eligible:
        action = draft.reviews[0].next_action
        assert "Check JUnit wording" in action and "Check test markers" in action
        assert "Private caution" not in action and original[0].next_action in action
    assert not any(r.recheck for r in view.reviews)
    assert state.model_dump_json() == before


@pytest.mark.parametrize("python_skip", [False, True])
def test_checked_pass_with_a_marked_declaration_prompts_a_local_recheck(
    tmp_path, monkeypatch, python_skip,
):
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.apps.test_streamlit_app import _criterion_card
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.reviews.test_related_source import changed

    if python_skip:
        path = "tests/test_catalog.py"
        state = declaration_review(extra_file=changed(
            path, "def test_category_filter():", "    pytest.skip('private reason')",
        ))
        title, warning = "test_category_filter", "pytest.skip can indicate a skip"
    else:
        path = "ui/export.spec.ts"
        state = declaration_review(script='test.failing("category filter", handler);')
        title, warning = "category filter", "test.failing can mark an expected failure"
    citation, = [item for item in state.bundle.evidence if item.file_path == path]
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Constructed exception.",
    ))
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = _reopen(AppTest.from_file(str(APP_PATH)).run(timeout=30), state.review.review_id)
    downloads = _capture_downloads(monkeypatch, "Download CI snapshot")
    xml = _junit_attempt(state.bundle, 1, f'<testcase name="{title}"/>')
    links = _all_mappings(xml)
    prepared = prepare_ci_inputs(state.bundle, xml, None, expected_tests=links)
    _upload(app, prepared.combined)
    reminder = "Check test markers for AC-01"
    key = "recheck_queue_AC-01"
    assert not any(b.key == key for b in app.button)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/1"]).run()
    _by_label(app.file_uploader, "Report for 77/attempts/1").set_value(
        ("job.xml", xml.payload, "application/xml"),
    ).run()
    assert not app.exception
    assert any(reminder in w.value for w in _panel(app).get("warning"))
    assert not any("All mapped CI tests" in c.value for c in app.caption)
    card = _criterion_card(app, key)
    assert any("Check test markers" in c.value for c in card.caption)
    assert any("Recheck decision" in c.value for c in card.caption)
    text = " ".join(t.value for t in card.text)
    assert warning in text
    assert path in text and citation.evidence_id in text
    assert links["AC-01"][0] in text
    snapshot = app.session_state["ci_note_snapshot"]
    assert reminder in snapshot.advisory and snapshot.inputs[0].criteria[0].status == "passed"
    assert snapshot.reviews[0].recheck and "Check test markers" in snapshot.reviews[0].next_action
    download = downloads[-1]
    payload = download()
    assert reminder not in payload and path not in payload and "private reason" not in payload
    _by_label(app.checkbox, "Check saved run reports").uncheck().run()
    assert not app.exception and reminder not in app.session_state["ci_note_snapshot"].advisory
    assert not app.session_state["ci_note_snapshot"].reviews[0].recheck
    assert not any(b.key == key for b in app.button)
    _expired(download)

    shared = _capture_downloads(monkeypatch, _DOWNLOAD)
    _enable(app)
    _upload(app, prepared.combined, previous=True)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/1"]).run()
    _by_label(app.file_uploader, "Report for 77/attempts/1").set_value(
        ("job.xml", xml.payload, "application/xml"),
    ).run()
    live, = [d.value for d in app.dataframe if "Decision to recheck" in d.value]
    assert live["Requirement"].tolist() == ["AC-01"]
    assert "Check test markers" in live["Next action"].item()
    _by_label(app.checkbox, "Group test results by requirement").check().run()
    assert any("HTML preview excludes local JUnit" in c.value for c in app.caption)
    handoff = shared[-1]
    report = handoff()
    assert "Check test markers" not in report and path not in report
    assert "private reason" not in report
    assert "0 prior acceptances or verifications to recheck" in report
    app.button(key="add_final_acceptance_note").click().run()
    _expired(handoff)
    app.text_area(key="final_acceptance_note").set_value("Review the result.").run()
    assert not app.exception
    assert _historical_rechecks(app).equals(live)
    assert any("Rechecks not named in the draft · AC-01" in t.value for t in app.text)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def test_checked_xml_restores_exact_source_lookup_only_for_matching_report(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt
    from tests.reviews.test_junit_suggestions import declaration_review

    state = declaration_review()
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    downloads = _capture_downloads(monkeypatch, "Download CI snapshot")
    xml = _junit_attempt(
        state.bundle, 1,
        '<testcase name="test_category_filter[staff]" file="private-path"><failure/></testcase>'
        '<testcase name="test category filter"/><testcase name="Without. category filter"/>',
    )
    prepared = prepare_ci_inputs(state.bundle, xml, None, expected_tests=_all_mappings(xml))
    app = _upload(app, prepared.combined)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/1"]).run()
    file = _by_label(app.file_uploader, "Report for 77/attempts/1")
    file.set_value(("job.xml", xml.payload, "application/xml")).run()
    chooser = _by_label(app.selectbox, "Inspect saved test declarations")
    assert chooser.value is None and len(chooser.options) == 1
    assert "staff" in chooser.options[0]
    rows = _check_plan(app).dataframe[0].value.set_index("Mapped test")
    assert any(
        "Static source matches" in c.value and state.review.head_sha[:12] in c.value
        for c in _check_plan(app).caption
    )
    staff = rows.loc[chooser.options[0]]
    assert staff["Static source match"] == "Function only · 2 locations"
    assert staff["Cited for"] == "AC-01"
    assert "Check parameter" in staff["Source checks"]
    assert "Multiple locations" in staff["Source checks"]
    assert "No cited declaration" in rows["Static source match"].tolist()
    assert "negation" in rows.loc[rows.index.str.contains("Without"), "Mapping caution"].item()
    download = downloads[-1]()
    assert "Check negation" not in download
    chooser.select(chooser.options[0]).run()
    assert not app.exception and any("Python function name only" in c.value for c in app.caption)
    assert any("hidden_admin_marker" in c.value for c in _panel(app).get("code"))
    assert downloads[-1]() == download
    assert "private-path" not in download and "hidden_admin_marker" not in download
    _by_label(app.toggle, "Inspect AC-01 CI attempts").set_value(True).run()
    pickers = [s for s in app.selectbox if s.label == "Inspect saved test declarations"]
    assert len(pickers) == 2 and all(s.options == chooser.options for s in pickers)
    snapshot = app.session_state["ci_note_snapshot"]
    assert "Reported failures affect AC-01" in snapshot.advisory
    assert "Check JUnit wording for AC-01" in snapshot.advisory
    assert {entry.test_id for entry in snapshot.uploaded_cases if entry.evidence_ids} == {
        chooser.options[0],
    }
    _by_label(app.toggle, "Inspect AC-01 CI attempts").set_value(False).run()
    old = downloads[-1]
    _by_label(app.text_input, "Prior report SHA-256").set_value("1" * 64).run()
    assert not any(s.label == chooser.label for s in app.selectbox)
    assert "Static source match" not in _check_plan(app).dataframe[0].value
    assert "Mapping caution" not in _check_plan(app).dataframe[0].value
    assert not any("hidden_admin_marker" in c.value for c in _panel(app).get("code"))
    _expired(old)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def _attempt_matches(app):
    assert not app.exception
    results, = [d.value for d in app.dataframe if "Failed rows" in d.value]
    runs, = [d.value for d in app.dataframe if "Cited report row" in d.value]
    return results, runs


def _follow_up_ids(app):
    assert not app.exception
    panels = [e for e in app.expander if e.label.startswith("Test IDs for follow-up")]
    if not panels:
        return []
    panel, = panels
    code, = panel.code
    return code.value.splitlines()


def test_follow_up_ids_track_the_visible_test_and_requirement_filters(workbench, downloads):
    from tests.apps.test_ci_preparation import _by_label

    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    data = json.loads(current)
    data["expected_tests"]["AC-02"].append("csv_header")
    data["runs"][1]["outcomes"]["Csv_header"] = "failed"
    data["expected_tests"]["AC-03"].append("Csv_header")
    raw = json.dumps(data).encode()
    _upload(_enable(_upload(app, raw)), previous, previous=True)
    original = downloads[-1]()
    toggle = "Find requirements with failed or skipped attempts"
    _by_label(app.toggle, toggle).set_value(True).run()
    matches, _ = _attempt_matches(app)
    assert _follow_up_ids(app) == list(dict.fromkeys(matches["Test ID"]))
    assert len(_follow_up_ids(app)) == 4 and len(matches) == 5
    query = "Filter by requirement or test ID"
    _by_label(app.text_input, query).set_value("csv_header").run()
    assert _follow_up_ids(app) == ["csv_header"]
    assert _attempt_matches(app)[0]["Requirement"].tolist() == ["AC-02", "AC-03"]
    _by_label(app.text_input, query).set_value("AC-03").run()
    assert set(_follow_up_ids(app)) == {"csv_header", "Csv_header"}
    _by_label(app.selectbox, "Attempt outcome to inspect").select("Failures").run()
    assert _follow_up_ids(app) == ["Csv_header"]
    assert _attempt_matches(app)[1]["Cited report row"].tolist() == [2]
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    assert not _follow_up_ids(app)
    _by_label(app.text_input, query).set_value(".*").run()
    assert not _follow_up_ids(app) and not any("Failed rows" in d.value for d in app.dataframe)
    _by_label(app.text_input, query).set_value("filter").run()
    assert _follow_up_ids(app) == ["category_filter"]
    assert downloads[-1]() == original
    _upload(app, raw + b" ")
    assert not _by_label(app.toggle, toggle).value and not _follow_up_ids(app)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def test_find_failed_or_skipped_attempts_for_recorded_decisions(tmp_path, monkeypatch, downloads):
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    previous = payload.replace(b"passed", b"failed")
    current = json.loads(payload)
    run = current["runs"][0]
    current["runs"].append(dict(
        run, run_id="retry", source_url="https://ci.example.org/retry",
        outcomes={"private_test_name": "skipped"},
    ))
    app = _upload(_enable(_upload(app, json.dumps(current).encode())), previous, previous=True)
    selected = app.selectbox(key="selected_criterion").value
    report = downloads[-1]()
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    _by_label(app.selectbox, "Recorded decisions to inspect").select("Accepted or verified").run()
    rows, sources = _attempt_matches(app)
    assert rows["Requirement"].tolist() == ["AC-01"]
    assert rows["Recorded decision"].item() == "Accepted exception"
    assert rows["Confirmed wording"].item() == state.bundle.criteria[0].text
    assert rows["Test result in this input"].item() == "Passed"
    assert rows["Skipped rows"].item() == "#2" and rows["Passed rows"].item() == "#1"
    assert rows["Failed rows"].item() == "—"
    assert sources["Run ID"].tolist() == [run["run_id"], "retry"]
    assert sources["Source"].tolist()[-1] == "https://ci.example.org/retry"
    assert any("conflict across inputs" in c.value for c in app.caption)
    _by_label(app.selectbox, "Attempt outcome to inspect").select("Conflicting outcomes").run()
    assert _attempt_matches(app)[0]["Requirement"].tolist() == ["AC-01"]
    other, = [f.value for f in app.dataframe if "Other input" in f.value]
    assert other["Other input"].tolist() == ["Previous"]
    assert other["Reported result"].item() == "Failed" and other["Report row"].item() == 1
    assert other["Run ID"].item() == run["run_id"]
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    other, = [f.value for f in app.dataframe if "Other input" in f.value]
    assert other["Other input"].tolist() == ["Current"]
    assert other["Reported result"].tolist() == ["Passed"]
    rows, sources = _attempt_matches(app)
    assert rows["Failed rows"].item() == "#1" and rows["Skipped rows"].item() == "—"
    assert rows["Test result in this input"].item() == "Failed"
    assert sources["Run ID"].tolist() == [run["run_id"]]
    assert any(sha256(previous).hexdigest() in t.value for t in app.text)
    assert app.selectbox(key="selected_criterion").value == selected
    assert downloads[-1]() == report and record.read_bytes() == before
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value([run["run_id"]]).run()
    _by_label(app.file_uploader, "Report for private_job_id").set_value(
        ("source.json", payload, "application/json"),
    ).run()
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    _by_label(app.selectbox, "Attempt outcome to inspect").select("Conflicting outcomes").run()
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    other, = [f.value for f in app.dataframe if "Other input" in f.value]
    assert other["Report SHA-256"].item() == sha256(payload).hexdigest()
    assert "Report SHA-256" not in _attempt_matches(app)[1]
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_attempt_search_compares_links_independent_of_results_and_order(workbench, downloads):
    from tests.apps.test_ci_preparation import _by_label

    app, storage, state, _, payload = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    data = json.loads(payload)
    data["runs"] = [dict(data["runs"][1], outcomes={"moved": "passed", "retained": "passed"})]
    previous = json.dumps(dict(data, expected_tests={
        "AC-01": ["moved", "retained", "absent"], "AC-03": ["moved"],
    })).encode()
    current = json.dumps(dict(data, expected_tests={
        "AC-01": ["retained"], "AC-02": ["moved"], "AC-03": ["moved"],
    })).encode()
    _upload(app, current)
    toggle = "Find requirements with failed or skipped attempts"
    menu = "Attempt outcome to inspect"
    changed = "Mappings only in this input"
    _by_label(app.toggle, toggle).set_value(True).run()
    assert changed not in _by_label(app.selectbox, menu).options
    _upload(_enable(app), previous, previous=True)
    original = downloads[-1]()
    _by_label(app.toggle, toggle).set_value(True).run()
    assert changed in _by_label(app.selectbox, menu).options
    _by_label(app.selectbox, menu).select(changed).run()
    matches, runs = _attempt_matches(app)
    assert matches["Mapping position"].tolist() == ["AC-02 #1"]
    assert matches["Links in Previous"].item() == "AC-01 #1, AC-03 #1"
    assert matches["Passed rows"].item() == "#1" and runs["Cited report row"].tolist() == [1]
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    matches, _ = _attempt_matches(app)
    assert matches["Mapping position"].tolist() == ["AC-01 #1", "AC-01 #3"]
    assert matches["Links in Current"].tolist() == ["AC-02 #1, AC-03 #1", "Not mapped"]
    assert _follow_up_ids(app) == ["moved", "absent"]
    scope = "Recorded decisions to inspect"
    _by_label(app.selectbox, scope).select("Accepted or verified").run()
    assert not _follow_up_ids(app)
    assert any("No mappings unique" in c.value for c in app.caption)
    _by_label(app.selectbox, scope).select("All requirements")
    _by_label(app.text_input, "Filter by requirement or test ID").set_value("absent").run()
    assert _follow_up_ids(app) == ["absent"]
    assert not any("Cited report row" in d.value for d in app.dataframe)
    missing, = [d.value for d in app.dataframe if "Links in Current" in d.value]
    assert "no result" in missing["Why"].item()
    assert downloads[-1]() == original
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_removed_pass_can_be_traced_from_accepted_requirements_without_drafting(
    tmp_path, monkeypatch,
):
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, record, previous = _reference_review(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    current = previous.replace(b"private_test_name", b"replacement")
    _upload(_enable(_upload(app, current)), previous, previous=True)
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    _by_label(app.selectbox, "Recorded decisions to inspect").select("Accepted or verified")
    menu = _by_label(app.selectbox, "Attempt outcome to inspect")
    menu.select("Mappings only in this input").run()
    assert _follow_up_ids(app) == ["private_test_name"]
    _by_label(app.selectbox, "Test to trace in the next decision draft").select(
        "private_test_name"
    ).run()
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception and not app.text_area(key="final_acceptance_note").value
    rows, = [d.value for d in app.dataframe if "Traced attempt" in d.value]
    assert rows["Reported result"].tolist() == ["Passed", "Test not mapped"]
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def _reassigned_conflict(workbench):
    app, storage, state, _, payload = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    data = json.loads(payload)
    stale, run, retry = data["runs"]
    stale["outcomes"] = {"changed": "passed"}
    run["outcomes"] = {"changed": "skipped", "stable": "passed"}
    retry["outcomes"] = {"changed": "failed"}
    data["expected_tests"] = {"AC-01": ["stable", "changed"], "AC-03": ["changed"]}
    previous = json.dumps(data).encode()
    current = json.dumps(dict(
        data, expected_tests={"AC-02": ["changed"]},
        runs=[dict(run, outcomes={"changed": "passed"})],
    )).encode()
    _upload(_enable(_upload(app, current)), previous, previous=True)
    return app, state, record, before, run, retry


def test_open_check_shows_disputed_test_after_reassignment(workbench, downloads):
    from tests.apps.test_streamlit_app import _criterion_card

    app, state, record, before, run, retry = _reassigned_conflict(workbench)
    html = downloads[-1]()

    def compare(panel):
        rows, = [f.value for f in panel.get("dataframe") if "Reassigned test" in f.value]
        assert rows["Reassigned test"].tolist() == ["changed"]
        assert rows["Reported commit"].item() == state.review.head_sha
        return rows

    panel = _check_plan(app)
    later = compare(panel)
    assert later["Mapped elsewhere"].item() == "AC-02 #1"
    assert later["Reported result"].item() == "Passed"
    assert later["Input"].item() == "Current" and later["Run ID"].item() == run["run_id"]
    tests, = [f.value for f in panel.dataframe if "Mapped test" in f.value]
    assert set(tests["Input"]) == {"Previous"}
    assert "Reassigned test" not in panel.code[0].value
    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    earlier = compare(_check_plan(app))
    assert earlier["Mapped elsewhere"].item() == "AC-01 #2, AC-03 #1"
    assert earlier["Reported result"].item() == "Failed"
    assert earlier["Input"].item() == "Previous" and earlier["Report row"].item() == 3
    assert earlier["Source"].item() == retry["source_url"]
    assert downloads[-1]() == html
    assert app.session_state["review_state"] == state and record.read_bytes() == before
    card = _criterion_card(app, "inspect_queue_AC-02")
    card.toggle[0].set_value(True).run()
    assert not app.exception
    assert compare(_criterion_card(app, "inspect_queue_AC-02")).equals(earlier)
    assert downloads[-1]() == html and record.read_bytes() == before
    assert app.button(key="add_final_acceptance_note").disabled


def test_filtered_draft_keeps_disputed_test_at_its_other_mapping(tmp_path, monkeypatch):
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.saved_comparison_fixture import _with_recorded_acceptance

    state = append_resolution(declaration_review(shared=True), ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED, comment="Constructed decision",
    ))
    state = _with_recorded_acceptance(state, accepted=False)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    payload = {
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["moved"]},
        "runs": [{"run_id": "old", "head_sha": state.review.head_sha,
                  "outcomes": {"moved": "failed"}, "source_url": "https://ci.example.org/old"}],
    }
    previous = json.dumps(payload).encode()
    payload["expected_tests"] = {"AC-02": ["moved"]}
    payload["runs"][0].update(
        run_id="new", outcomes={"moved": "passed"}, source_url="https://ci.example.org/new",
    )
    _upload(_enable(_upload(app, json.dumps(payload).encode())), previous, previous=True)
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Follow up the test link.")
    _by_label(app.selectbox, "Inspect a requirement in this draft").select("AC-02").run()
    assert not app.exception
    draft = _by_label(app.expander, "Inspect CI evidence from when this note opened")
    other, = [f.value for f in draft.get("dataframe") if "Reassigned test" in f.value]
    assert other["Reported result"].tolist() == ["Failed"]
    assert other["Mapped elsewhere"].item() == "AC-01 #1" and other["Run ID"].item() == "old"
    tests, = [f.value for f in draft.get("dataframe") if "Cited test" in f.value]
    assert tests["Cited test"].tolist() == ["No test mapped", "moved"]
    assert app.text_area(key="final_acceptance_note").value == "Follow up the test link."
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_filtered_conflicts_show_other_input_positions_after_reassignment(workbench, downloads):
    from tests.apps.test_ci_preparation import _by_label

    app, state, record, before, _, retry = _reassigned_conflict(workbench)
    html = downloads[-1]()
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    menu = "Attempt outcome to inspect"
    _by_label(app.selectbox, menu).select("Conflicting outcomes").run()
    matches, runs = _attempt_matches(app)
    assert matches["Requirement"].tolist() == ["AC-02"]
    assert runs["Cited report row"].tolist() == [1]
    other, = [f.value for f in app.dataframe if "Other input" in f.value]
    assert other["Test ID"].tolist() == ["changed"]
    assert other["Requirements in other input"].item() == "AC-01, AC-03"
    assert other["Reported result"].item() == "Failed"
    assert other["Report row"].item() == 3
    assert other["Source"].item() == retry["source_url"]
    assert other["Reported commit"].item() == state.review.head_sha
    assert downloads[-1]() == html
    _by_label(app.selectbox, menu).select("Failures").run()
    assert not any("Other input" in f.value for f in app.dataframe)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_attempt_search_preserves_shared_links_ignores_other_commits_and_expires(workbench):
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, _, payload = workbench
    data = json.loads(payload)
    data["expected_tests"]["AC-02"].append("csv_header")
    data["runs"][0]["outcomes"]["csv_header"] = "failed"
    raw = json.dumps(data).encode()
    app = _upload(app, raw)
    toggle = "Find requirements with failed or skipped attempts"
    _by_label(app.toggle, toggle).set_value(True).run()
    _by_label(app.selectbox, "Attempt outcome to inspect").select("Skips with a pass").run()
    rows, sources = _attempt_matches(app)
    assert rows["Requirement"].tolist() == ["AC-02", "AC-03"]
    assert set(rows["Test ID"]) == {"csv_header"}
    assert set(rows["Failed rows"]) == {"—"}
    assert sources["Cited report row"].tolist() == [2, 3]
    assert set(sources["Reported commit"]) == {state.review.head_sha}
    _by_label(app.selectbox, "Recorded decisions to inspect").select("Accepted or verified").run()
    assert any("No matching observations" in c.value for c in app.caption)
    assert not any("Failed rows" in d.value for d in app.dataframe)
    _upload(app, raw + b" ")
    assert not _by_label(app.toggle, toggle).value and app.session_state["review_state"] == state


def test_link_reports_match_current_runs_and_expire_every_download(
    workbench, downloads, live_uploads, monkeypatch,
):
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, _, current = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    initial_pair = files[-1]()
    normal = downloads[-1]
    next(c for c in app.checkbox if c.label == "Compare supplied test links").check().run()
    _expired(normal)
    assert not _has_download(app) and not _has_download(app, "Download CI snapshot")
    assert any("Source check incomplete" in row.value for row in app.markdown)
    assert any("Previous input SHA-256" in row.value for row in app.text)
    assert "ci_note_snapshot" not in app.session_state
    source = load_ci_status_manifest(current)
    source.runs = [source.runs[-1]]
    source.expected_tests["AC-01"].append("csv_header")

    def attach(data):
        field = next(u for u in app.file_uploader if u.label == "Single-run link reports")
        field.set_value([("source.json", data, "application/json")]).run()
        assert not app.exception

    attach(source.model_dump_json().encode())
    table, = [d.value for d in _panel(app).dataframe if "Supplied links" in d.value]
    assert list(table["Supplied links"]) == ["AC-01, AC-03"]
    assert list(table["Selected links"]) == ["AC-03"]
    snapshot, comparison, pair = snapshots[-1], downloads[-1], files[-1]
    assert "Changed test links" in snapshot() and "Changed test links" in comparison()
    assert pair() == initial_pair
    upload, = live_uploads["Single-run link reports"]
    upload.seek(0, 2)
    upload.write(b" ")
    _expired(snapshot)
    upload.truncate(len(source.model_dump_json().encode()))
    _expired(comparison)
    _expired(pair)
    source.runs[0].source_url = "https://ci.example.org/private-marker"
    attach(source.model_dump_json().encode())
    assert any("Check the link" in e.value for e in app.error)
    assert not any("private-marker" in e.value for e in app.error)
    assert not _has_download(app) and not _has_download(app, "Download CI snapshot")
    next(c for c in app.checkbox if c.label == "Compare supplied test links").uncheck().run()
    assert "Changed test links" not in downloads[-1]()
    assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_saved_comparison_reopens_from_one_file_in_a_new_session(workbench, downloads, monkeypatch):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    _, storage, state, previous, current = _ready(workbench)
    original_comparison = downloads[-1]()
    continuation = continuation_downloads[-1]()
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    identity = json.loads(continuation)
    assert identity["review"]["review_id"] == state.review.review_id
    assert identity["previous"]["sha256"] == sha256(previous).hexdigest()
    assert identity["current"]["sha256"] == sha256(current).hexdigest()

    reopened = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    reopened = _reopen(reopened, state.review.review_id)
    assert not _has_download(reopened)
    resumed = _resume(reopened)
    assert [u.label for u in _panel(resumed).get("file_uploader")] == [_RESUME_FILE_UPLOAD]
    assert not _has_download(resumed)
    resumed = _upload_resume_file(resumed, continuation.encode())
    assert _has_download(resumed)
    assert _has_download(resumed, _RESUME_FILE_DOWNLOAD)
    assert downloads[-1]() == original_comparison
    assert continuation_downloads[-1]() == continuation
    assert record.read_bytes() == before
    assert resumed.session_state["review_state"] == state


def test_ci_comparison_file_requires_a_local_save(workbench, downloads, monkeypatch):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, _, _ = _ready(workbench)
    review_id = state.review.review_id
    store = JsonReviewStore(storage)
    original_html = downloads[-1]()
    original_download = continuation_downloads[-1]
    original_file = original_download()

    record = storage / f"{review_id}.json"
    original_record = record.read_bytes()
    retired_record = record.rename(storage.parent / "previous-review.json")
    _expired(original_download)
    app = app.run()

    assert not app.exception
    with pytest.raises(FileNotFoundError):
        store.load(review_id)
    assert retired_record.read_bytes() == original_record
    assert app.session_state["review_state"] == state
    assert _has_download(app)
    assert downloads[-1]() == original_html
    assert not _has_download(app, _RESUME_FILE_DOWNLOAD)
    assert any(
        caption.value.startswith("Save this review locally to download a CI comparison file")
        for caption in _panel(app).get("caption")
    )

    app = app.button(key="save_review").click().run()
    assert not app.exception
    assert store.load(review_id) == state
    assert _has_download(app, _RESUME_FILE_DOWNLOAD)
    saved_file = continuation_downloads[-1]()
    assert saved_file == original_file
    _expired(original_download)

    reopened = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    reopened = _reopen(reopened, review_id)
    resumed = _upload_resume_file(_resume(reopened), saved_file.encode())
    assert _has_download(resumed)
    assert downloads[-1]() == original_html
    assert store.load(review_id) == state


@pytest.mark.parametrize("invalid", ["malformed", "other-review"])
def test_resume_mode_refuses_invalid_replacement_and_expires_downloads(
    workbench, downloads, monkeypatch, invalid,
):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, _, _, _ = _ready(workbench)
    manual_html = downloads[-1]
    manual_file = continuation_downloads[-1]
    raw = manual_file().encode()
    app = _resume(app)
    _expired(manual_html)
    _expired(manual_file)
    app = _upload_resume_file(app, raw)
    resumed_html, resumed_file = downloads[-1], continuation_downloads[-1]
    if invalid == "other-review":
        value = json.loads(raw)
        value["review"]["review_id"] = "00000000-0000-4000-8000-000000000001"
        raw = json.dumps(value).encode()
    else:
        raw = b"{"
    app = _upload_resume_file(app, raw)
    assert any("saved CI comparison file is invalid" in error.value for error in app.error)
    assert not _has_download(app)
    assert not _has_download(app, _RESUME_FILE_DOWNLOAD)
    _expired(resumed_html)
    _expired(resumed_file)


def test_pending_review_draft_prevents_reattachment_and_retires_downloads(
    workbench, downloads, monkeypatch,
):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, _, _ = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    raw = continuation_downloads[-1]().encode()
    app = _upload_resume_file(_resume(app), raw)
    resumed_html, resumed_file = downloads[-1], continuation_downloads[-1]
    app = app.text_input(key="criterion_text_AC-01").set_value("Unsubmitted edit").run()
    assert not app.exception
    assert not _panel(app).get("file_uploader")
    assert not _has_download(app)
    assert not _has_download(app, _RESUME_FILE_DOWNLOAD)
    _expired(resumed_html)
    _expired(resumed_file)
    app = app.button(key="discard_criteria_draft").click().run()
    assert not _has_download(app)
    assert _has_download(_upload_resume_file(app, raw))
    _expired(resumed_html)
    _expired(resumed_file)
    assert record.read_bytes() == before


@pytest.mark.parametrize("during", [False, True])
def test_resumed_upload_byte_drift_is_checked_before_and_after_rendering(
    workbench, downloads, live_uploads, monkeypatch, during,
):
    from apps.web import ci_comparison

    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, _, _, _ = _ready(workbench)
    raw = continuation_downloads[-1]().encode()
    _upload_resume_file(_resume(app), raw)
    uploaded = live_uploads[_RESUME_FILE_UPLOAD]

    def drift():
        uploaded.seek(0, 2)
        uploaded.write(b"\n")

    if during:
        export = ci_comparison.export_ci_comparison_html

        def change_after_render(comparison):
            html = export(comparison)
            drift()
            return html

        monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", change_after_render)
    else:
        drift()
    _expired(downloads[-1])
    uploaded.truncate(len(raw))
    _expired(continuation_downloads[-1])


def test_link_only_comparison_keeps_outcomes_and_saved_decision_clear(workbench, downloads):
    app, _, _, previous, _ = workbench
    changed = json.loads(previous)
    changed["runs"][-1]["source_url"] += "?renamed"
    app = _upload(_enable(_upload(app, json.dumps(changed).encode())), previous, previous=True)
    panel = _panel(app)
    summary, = [item.value for item in panel.get("text") if "Outcome changes" in item.value]
    assert "Outcome changes 0" in summary and "Source changes 3" in summary
    assert summary in downloads[-1]()
    assert any(
        "Recorded review · Action required" in item.value and "acceptance · **No**" in item.value
        for item in panel.get("markdown")
    )
    table, = (item for item in panel.get("table") if "Previous result" in item.value.columns)
    assert table.value["Context change"].tolist() == ["Source"] * 3


@pytest.mark.parametrize("mode", ["manifest", "comparison", "conflict", "saved"])
def test_recover_inspected_job_into_the_original_ci_without_another_lookup(
    tmp_path, monkeypatch, mode,
):
    from unittest.mock import patch

    from scopeproof_core.github.discovery import inspect_jobs, inspect_recovery_attempt
    from tests.verification.test_recovery_checklist import (
        attempt_api,
        gap_sources,
        public_recovery_state,
    )

    state = public_recovery_state()
    store = JsonReviewStore(tmp_path / "reviews")
    record = store.save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(store.directory))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    current = json.loads(gap_sources()[2])
    current["runs"] = current["runs"][:2]
    for run in current["runs"]:
        run["source_url"] = run["source_url"].split("#")[0]
    current["runs"][0]["outcomes"]["category_filter"] = "passed"
    payload = json.dumps(current).encode()
    earlier = json.loads(payload)
    earlier["runs"].pop()
    if mode == "conflict":
        earlier["runs"][0]["outcomes"]["category_filter"] = "failed"
    if mode == "saved":
        from scopeproof_core.reviews.ci_comparison import compare_ci_status
        from scopeproof_core.reviews.ci_continuation import export_ci_continuation

        pair = compare_ci_status(state.bundle, json.dumps(earlier).encode(), payload)
        _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    else:
        _upload(app, payload)
        if mode in ("conflict", "comparison"):
            _upload(_enable(app), json.dumps(earlier).encode(), previous=True)
    calls = []
    transport = attempt_api(state, calls, 2, matrix=True)
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    comparison_files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app.checkbox(key="show_verification_session").check().run()
    next(m for m in app.multiselect if m.label == "Checks to take offline").set_value(
        ["AC-01"],
    ).run()
    next(t for t in app.toggle if t.label == "Plan CI recovery").set_value(True).run()

    def click(label):
        next(b for b in app.button if b.label == label).click().run()
        assert not app.exception

    with (
        patch("apps.web.ci_discovery.inspect_recovery_attempt",
              side_effect=lambda *a: inspect_recovery_attempt(*a, transport=transport)),
        patch("apps.web.ci_discovery.inspect_jobs",
              side_effect=lambda *a: inspect_jobs(*a, transport=transport)),
    ):
        click("Inspect recovery evidence · Run 77 · Attempt 2")
        click("Check cited jobs")
        click("Check next 20 jobs")
        assert len(calls) == 12
    launch = "Prepare the selected job report"
    if mode == "conflict":
        assert not any(b.label == launch for b in app.button)
        assert any("does not retain all previous runs" in t.value for t in app.caption)
        assert not downloads and record.read_bytes() == before
        return
    selector = next(s for s in app.selectbox if s.label == "Job that produced the missing report")
    assert selector.value is None and not any(s.startswith("41 ·") for s in selector.options)
    selector.select(selector.options[0]).run()
    click(launch)
    assert not any(b.label == "Refresh GitHub runs" for b in app.button)

    def upload_report(raw, name="test.json"):
        field = next(u for u in app.file_uploader if u.label == "Missing attempt results")
        field.set_value((name, raw, "application/octet-stream")).run()
        assert not app.exception

    def confirmations():
        return [c for c in app.checkbox if c.label.startswith("I confirm the tested commit")]

    source = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/2/job/1"
    report = dict(
        current["runs"][0], run_id="found", source_url=source,
        outcomes={"category_filter": "failed"},
    )
    if mode == "manifest":
        xml = b'<testsuite name="x"><testcase name="csv_header"/></testsuite>'
        upload_report(xml, "report.xml")
        fields = {t.label: t.value for t in app.text_input}
        assert fields["Missing attempt tested commit"] == ""
        assert fields["Missing attempt HTTPS attempt URL"] == source
        assert not confirmations()
        wrong = dict(report, source_url=source[:-1] + "2")
        upload_report(json.dumps(dict(current, runs=[wrong])).encode())
        assert not confirmations() and any("selected job" in e.value for e in app.error)
    upload_report(json.dumps(dict(current, runs=[report])).encode())
    assert not downloads and not confirmations()[0].value
    confirmations()[0].check().run()
    assert not app.exception
    download = downloads[-1]
    rows = json.loads(download())["runs"]
    assert rows == [current["runs"][0], report, current["runs"][1]]
    assert any("Conflicting" in str(d.value) for d in app.dataframe)
    from scopeproof_core.reviews.ci_continuation import load_ci_continuation

    comparison_file = comparison_files[-1]
    result = load_ci_continuation(state.bundle, comparison_file().encode())
    assert result.previous_payload == payload and result.current_payload == download().encode()
    assert app.button(key="add_final_acceptance_note").disabled
    if mode in ("manifest", "saved"):
        app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
        app.text_area(key="resolution_note").set_value("Investigate the conflicting job.").run()
        assert not app.exception
        assert confirmations() and confirmations()[0].value
        assert any("Conflicting" in str(d.value) for d in app.dataframe)
        assert not any(b.label in ("Download prepared manifest", _RESUME_FILE_DOWNLOAD)
                       for b in app.get("download_button"))
        _expired(download)
        _expired(comparison_file)
        assert record.read_bytes() == before
        click("Save resolution")
        updated = store.load(state.review.review_id)
        assert updated.resolution_events[-1].decision == HumanDecision.CHANGE_REQUIRED
        assert not updated.review.final_acceptance
        assert confirmations() and confirmations()[0].value
        assert any("Conflicting" in str(d.value) for d in app.dataframe)
        download, comparison_file = downloads[-1], comparison_files[-1]
        assert json.loads(download())["runs"] == rows
        assert load_ci_continuation(updated.bundle, comparison_file().encode()).current_payload == (
            result.current_payload
        )
        before = record.read_bytes()
    if mode == "saved":
        click("Return to original CI")
        assert comparison_files[-1]() == export_ci_continuation(pair)
    elif mode == "manifest":
        app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    else:
        _upload(app, payload + b" ")
    assert not any(u.label == "Missing attempt results" for u in app.file_uploader)
    _expired(download)
    _expired(comparison_file)
    assert record.read_bytes() == before and len(calls) == 12


def test_inspect_the_cited_job_from_a_recovery_checklist(tmp_path, monkeypatch):
    from unittest.mock import patch

    from scopeproof_core.github.discovery import (
        inspect_jobs,
        inspect_more_artifacts,
        inspect_recovery_attempt,
    )
    from tests.verification.test_recovery_checklist import (
        attempt_api,
        partial_jobs,
        public_recovery_state,
    )

    state = public_recovery_state()
    store = JsonReviewStore(tmp_path / "reviews")
    record = store.save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(store.directory))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    _, previous, current = partial_jobs()
    calls = []
    transport = attempt_api(state, calls, 1, matrix=True)
    downloads = _capture_downloads(monkeypatch, "Download CI recovery checklist")
    with (
        patch("apps.web.ci_discovery.inspect_recovery_attempt",
              side_effect=lambda *a: inspect_recovery_attempt(*a, transport=transport)),
        patch("apps.web.ci_discovery.inspect_jobs",
              side_effect=lambda *a: inspect_jobs(*a, transport=transport)),
        patch("apps.web.ci_discovery.inspect_more_artifacts",
              side_effect=lambda *a: inspect_more_artifacts(*a, transport=transport)),
    ):
        app = _upload(_enable(_upload(app, current)), previous, previous=True)
        app.checkbox(key="show_verification_session").check().run()
        next(m for m in app.multiselect if m.label == "Checks to take offline").set_value(
            ["AC-01"],
        ).run()
        next(t for t in app.toggle if t.label == "Plan CI recovery").set_value(True).run()
        assert not calls and not app.exception
        original = downloads[-1]()
        label = "Inspect recovery evidence · Run 77 · Attempt 1"
        next(b for b in app.button if b.label == label).click().run()
        assert not app.exception and len(calls) == 4
        assert any("Run 77 · attempt 1" in t.value for t in app.text)
        next(b for b in app.button if b.label == "Check cited jobs").click().run()
        assert not app.exception and len(calls) == 8
        assert any("Job 41" in w.value and "not yet listed" in w.value for w in app.warning)
        next(b for b in app.button if b.label == "Check next 20 jobs").click().run()
        assert not app.exception and len(calls) == 12
        next(b for b in app.button if b.label == "Check next 20 artifacts").click().run()
        assert not app.exception and len(calls) == 16
        frame, = [d.value for d in app.dataframe if "Artifact ID" in d.value]
        assert frame["Artifact ID"].tolist()[-1] == "#21"
        assert any("AC-01" in w.value and "Job 41" in w.value and "skipped" in w.value
                   for w in app.warning)
        assert downloads[-1]() == original
        app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
        assert not any("jobs" in b.label for b in app.button)
        assert len(calls) == 16
    assert record.read_bytes() == before


def test_recovery_shows_lost_job_despite_no_missing_attempt(
    workbench, tmp_path, monkeypatch, capsys,
):
    from tests.verification.test_recovery_checklist import partial_jobs, recovery_output

    app, storage, state, _, _ = workbench
    _, previous, current = partial_jobs()
    downloads = _capture_downloads(monkeypatch, "Download CI recovery checklist")
    app = _upload(_enable(_upload(app, current)), previous, previous=True)
    app.checkbox(key="show_verification_session").check().run()
    checks = next(m for m in app.multiselect if m.label == "Checks to take offline")
    checks.set_value(["AC-01"]).run()
    next(t for t in app.toggle if t.label == "Plan CI recovery").set_value(True).run()
    assert not app.exception
    assert any(
        "AC-01" in t.value and "No longer reported" in t.value
        and "Run 77" in t.value and "Job 41" in t.value for t in app.text
    )
    download = downloads[-1]
    expected = recovery_output(storage, state, previous, current, tmp_path, capsys)
    assert download().strip() == expected
    next(m for m in app.multiselect if m.label == "Checks to take offline").set_value(
        ["AC-03"],
    ).run()
    _expired(download)
    assert not json.loads(downloads[-1]()).get("lost_observations")
    assert JsonReviewStore(storage).load(state.review.review_id) == state


def test_recovery_checklist_matches_cli_and_expires_after_input_changes(
    workbench, tmp_path, monkeypatch, capsys,
):
    from tests.verification.test_recovery_checklist import gap_sources, recovery_output

    app, storage, state, _, replacement = workbench
    _, previous, current = gap_sources()
    downloads = _capture_downloads(monkeypatch, "Download CI recovery checklist")
    app = _upload(_enable(_upload(app, current)), previous, previous=True)
    app.checkbox(key="show_verification_session").check().run()
    next(m for m in app.multiselect if m.label == "Checks to take offline").set_value(
        ["AC-01"],
    ).run()
    assert not downloads
    next(t for t in app.toggle if t.label == "Plan CI recovery").set_value(True).run()
    assert not app.exception
    assert any("Run 77" in t.value and "2 through 3" in t.value for t in app.text)
    assert any("Previous report 2" in t.value and "attempt 2" in t.value for t in app.text)
    download = downloads[-1]
    expected = recovery_output(storage, state, previous, current, tmp_path, capsys)
    assert download().strip() == expected
    _upload(app, replacement)
    _expired(download)
    assert JsonReviewStore(storage).load(state.review.review_id) == state


@pytest.mark.parametrize("with_skips", [False, True])
def test_missing_attempt_is_visible_in_upload_and_reopened_history(
    workbench, monkeypatch, with_skips,
):
    downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, _, previous, current = workbench
    payload = json.loads(current)
    payload["runs"][-1]["run_id"] = "77/attempts/3"
    if not with_skips:
        payload["runs"][-1]["outcomes"] = {"row_entitlement": "failed"}
    notice = "Run 77 is missing attempts 1 through 2 for this commit."
    app = _upload(app, json.dumps(payload).encode())
    assert any(notice in w.value for w in _panel(app).get("warning"))
    app = _upload(_enable(app), previous, previous=True)
    saved = downloads[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    assert any(f"Current · {notice}" in w.value for w in _panel(app).get("warning"))
    group, = [box for box in app.checkbox if box.label.startswith("Group test results")]
    app = group.check().run()
    assert not app.exception
    rows, = [frame.value for frame in app.dataframe if "Next action" in frame.value.columns]
    affected = rows["Next action"].str.contains(notice, regex=False)
    # The incomplete workflow includes explicit skips even when another report
    # supplies an effective pass or failure for the same test on this commit.
    expected = ["AC-01", "AC-02", "AC-03"] if with_skips else ["AC-02"]
    assert rows.loc[affected, "Requirement"].tolist() == expected
    assert rows.set_index("Requirement")["Reported CI"].to_dict() == {
        "AC-01": "Failed", "AC-02": "Failed", "AC-03": "Passed",
    }
    assert downloads[-1]().encode() == saved


@pytest.mark.parametrize("accepted", [False, True])
def test_ci_follow_up_precedes_acceptance_and_download_prompts(tmp_path, monkeypatch, accepted):
    from tests.reviews.test_reference_audit import withdraw

    current, previous = saved_comparison_states(
        final_acceptance_context=True, selected_references=True,
    )
    state = current if accepted else withdraw(previous)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)

    def manifest(result):
        return json.dumps({
            "schema_version": "criterion-ci-status-v1",
            "repository": state.review.repository,
            "pr_number": state.review.pr_number,
            "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
            "expected_tests": {"AC-01": ["export"]},
            "runs": [{
                "run_id": result, "head_sha": state.review.head_sha,
                "source_url": f"https://ci.example.org/{result}",
                "outcomes": {"export": result},
            }],
        }).encode()

    def check(reason=None):
        assert not app.exception
        markdown = [m.value for m in app.markdown]
        next_step, = [m for m in markdown if m.startswith("**Next**")]
        link = "[Review supplied CI](#verification)"
        assert any(b.key == "recheck_queue_AC-01" for b in app.button) == bool(reason)
        if reason:
            assert link in next_step
            assert any(m.startswith(link) for m in markdown)
            assert any(reason in m and link in m for m in _final_acceptance_panel_text(app))
            assert not any("Record final acceptance only after" in t.value for t in app.text)
        else:
            assert link not in next_step
            assert not any(link in m for m in _final_acceptance_panel_text(app))
            assert ("Inspect or download" if accepted else "Check the acceptance") in next_step
        assert any("[Record final acceptance after" in m for m in markdown) == (
            not accepted and not reason
        )
        assert any("Save the validated review locally" in c.value for c in app.caption) == (
            accepted and not reason
        )
        assert app.button(key="record_final_acceptance").disabled == accepted
        assert not app.download_button(key="download_html").disabled
        assert app.session_state["review_state"].bundle == state.bundle
        assert record.read_bytes() == before

    check()
    app = _upload(app, manifest("failed"))
    check("Reported failures affect AC-01")
    app = _upload(app, manifest("passed"))
    check()
    app = _upload(_enable(app), manifest("passed"), previous=True)
    check()
    steps = [t.value for t in _panel(app).get("text")]
    assert any("before recording acceptance" in text for text in steps) != accepted
    assert any("recorded acceptance still applies" in text for text in steps) == accepted
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app = _upload(app, manifest("failed"), previous=True)
    check("Disputed results affect AC-01")
    saved = packages[-1]().encode()
    app = _upload(app, None, previous=True)
    check()
    app = _upload_resume_file(_resume(app), saved)
    check("Disputed results affect AC-01")
    callback = packages[-1]
    app = app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception and not _panel(app).get("file_uploader")
    assert not _has_download(app) and not _has_download(app, _RESUME_FILE_DOWNLOAD)
    _expired(callback)
    reminder = "CI shown when this note opened"
    assert any(
        reminder in item and "Disputed results affect AC-01" in item
        for item in _final_acceptance_panel_text(app)
    )
    assert not any("[Record final acceptance after" in m.value for m in app.markdown)
    assert not any("Record final acceptance only after" in t.value for t in app.text)
    def check_reassessment():
        _assert_note_evidence(app, state, [manifest("failed"), manifest("passed")])
        rechecks = _historical_rechecks(app)
        summary = _note_requirements(app).loc["AC-01"]
        assert summary["Confirmed requirement"] == state.bundle.criteria[0].text
        assert "Reconcile conflicting results" in summary["Reviewer check"]
        selected, = state.bundle.reviewer_selected_references
        if accepted:
            assert "notes.md:L1" in summary["Reviewer-selected context"]
            assert selected.reference_id in summary["Reviewer-selected context"]
            assert "constructed-historical-reference" not in summary.to_string()
        else:
            assert summary["Reviewer-selected context"] == "No active selection"
            assert selected.reference_id not in summary.to_string()
        assert "notes.md" not in summary["Candidate citations"]
        assert selected.reviewer not in summary.to_string()
        assert selected.rationale not in summary.to_string()
        assert state.resolution_events[-1].comment not in summary.to_string()
        assert len(rechecks) == 1
        row = rechecks.iloc[0]
        assert row["Requirement"] == "AC-01"
        assert row["Decision to recheck"] == "Accepted exception"
        assert row["Test changes"] == "export · Failed → Passed"
        assert row["Previous input"] == "Failed" and row["Current input"] == "Passed"
        assert "Reconcile conflicting results" in row["Next action"]
        assert state.resolution_events[-1].comment not in rechecks.to_string()

    check_reassessment()
    runs, = [frame.value for frame in app.dataframe if "Cited attempt" in frame.value]
    tests, = [frame.value for frame in app.dataframe if "Cited test" in frame.value]
    assert all("Conflicting results across inputs" in value for value in tests["Review"])
    assert tests["Attempt outcomes"].tolist() == ["#1 Failed", "#1 Passed"]
    assert runs["Cited attempt"].tolist() == ["failed", "passed"]
    assert runs["Input"].tolist() == ["Previous", "Current"]
    assert runs["Reported commit"].tolist() == [state.review.head_sha] * 2
    assert runs["Source"].tolist() == ["https://ci.example.org/failed", "https://ci.example.org/passed"]
    assert [json.loads(x) for x in runs["Reported outcomes"]] == [
        {"export": "failed"}, {"export": "passed"},
    ]
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == before
    action = "revoke_final_acceptance" if accepted else "record_final_acceptance"
    assert not app.button(key=action).disabled
    # A submitted note that could not be saved must remain readable alongside its evidence.
    with monkeypatch.context() as interrupted:
        def fail_save(*args, **kwargs):
            raise OSError("Simulated save interruption")

        interrupted.setattr(JsonReviewStore, "save", fail_save)
        app.text_area(key="final_acceptance_note").set_value("Check export dispute")
        app.button(key=action).click().run()
    assert not app.exception
    assert any("Your note is still pending" in message.value for message in app.error)
    app.run()
    assert app.text_area(key="final_acceptance_note").value == "Check export dispute"
    check_reassessment()
    assert record.read_bytes() == before
    _expired(callback)
    if accepted:
        app = app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    else:
        app = app.button(key="clear_final_acceptance_note").click().run()
    assert not any(reminder in item for item in _final_acceptance_panel_text(app))
    assert "ci_note_snapshot" not in app.session_state
    assert not any("Rechecks when this note opened" in t for t in _final_acceptance_panel_text(app))
    check()
    _expired(callback)


@pytest.mark.parametrize("below_required", [False, True])
def test_note_separates_linked_verification_from_ci_and_static_levels(
    tmp_path, monkeypatch, below_required,
):
    from tests.reviews.test_runtime_evidence_level import _previous_policy_record

    if below_required:
        state = _previous_policy_record(accepted=True)
    else:
        _, state = saved_comparison_states(decision_context=True)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    payload = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["export"]},
        "runs": [{"run_id": "current", "head_sha": state.review.head_sha,
                  "source_url": "https://ci.example.org/current",
                  "outcomes": {"export": "passed"}}],
    }).encode()
    app = _upload(app, payload)
    assert not app.button(key="add_final_acceptance_note").disabled
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    dashboard, = [node for node in app.get("flex_container")
                  if getattr(node, "key", None) == "review_dashboard"]
    warnings = [w.value for w in dashboard.get("warning")]
    assert any("below the required evidence level for AC-01" in w for w in warnings) == (
        below_required
    )
    row = _note_requirements(app).loc["AC-01"]
    assert row["Required evidence"] == ("E4" if below_required else "E2")
    assert row["Candidate evidence level"] == "E1"
    assert row["Recorded verification level"] == (
        "E3 (below required E4)" if below_required else "E3"
    )
    runtime, = state.bundle.runtime_evidence
    for field in (runtime.artifact_reference, runtime.reviewer, runtime.runtime_evidence_id):
        assert field not in row.to_string()
    assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_note_keeps_only_corrected_active_reference_locations():
    from apps.web.ci_note import selected_locations
    from scopeproof_core.reviews.selected_references import selectable_reference_lines
    from tests.reviews.test_reference_audit import correct, withdraw
    from tests.reviews.test_selected_references import append, source_state

    state, snapshot = source_state()
    first, second = selectable_reference_lines(state, snapshot)
    original = append(state, snapshot, selected=first)
    corrected = correct(original, snapshot, selected=second)
    old, new = corrected.bundle.reviewer_selected_references
    before = corrected.model_dump_json()
    locations = selected_locations(corrected.bundle)
    location, = locations[new.criterion_id]
    assert f"{new.file_path}:L{new.line_number}" in location
    assert new.reference_id in location
    assert old.reference_id not in location and first.excerpt not in location
    assert new.rationale not in location and new.reviewer not in location
    assert corrected.model_dump_json() == before
    assert not selected_locations(withdraw(corrected).bundle)


def _note_requirements(app):
    section, = [
        e for e in app.expander if e.label == "Inspect CI evidence from when this note opened"
    ]
    table, = [d.value for d in section.get("dataframe") if "Confirmed requirement" in d.value]
    assert table["Criterion"].is_unique
    assert any("do not establish execution" in c.value for c in section.get("caption"))
    return table.set_index("Criterion")


def _historical_rechecks(app):
    assert "Rechecks when this note opened" in _final_acceptance_panel_text(app)
    note, = [e for e in app.expander if e.label == "Inspect CI evidence from when this note opened"]
    table, = [d.value for d in note.get("dataframe") if "Decision to recheck" in d.value]
    return table


def _assert_note_evidence(app, state, payloads):
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert "Historical CI evidence" in panel
    assert state.review.head_sha in panel
    assert state.review.criteria_source_provenance.normalized_criteria_sha256 in panel
    for payload in payloads:
        assert sha256(payload).hexdigest() in panel
    assert "copy your draft" not in panel
    assert all(b.disabled for b in app.download_button if (b.key or "").startswith("download_"))


def _reference_review(tmp_path, monkeypatch, *, revoke, contradiction=None):
    accepted, pending = saved_comparison_states(final_acceptance_context=True)
    state = accepted if revoke else pending
    if contradiction:
        state.bundle.findings[0].contradictions = [contradiction]
    storage = tmp_path / "reviews"
    store = JsonReviewStore(storage)
    record = store.save(state)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    payload = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["private_test_name"]},
        "runs": [{"run_id": "private_job_id", "head_sha": state.review.head_sha,
                  "source_url": "https://ci.example.org/private-run",
                  "outcomes": {"private_test_name": "passed"}}],
    }).encode()
    return app, store, state, record, payload


@pytest.mark.parametrize("revoke", [False, True])
def test_filtered_attempt_can_open_in_the_next_draft_without_editing_a_decision(
    tmp_path, monkeypatch, revoke, downloads,
):
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    previous = payload.replace(b"passed", b"failed")
    current = payload.replace(b"private_test_name", b"replacement")
    _upload(_enable(_upload(app, current)), previous, previous=True)
    original = downloads[-1]
    rendered = original()
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    request = "Test to trace in the next decision draft"
    assert not any(s.label == request for s in app.selectbox)
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    choice = _by_label(app.selectbox, request)
    assert choice.value is None and choice.options == ["private_test_name"]
    choice.select("private_test_name").run()
    _expired(original)
    active = downloads[-1]
    assert not app.exception and active() == rendered
    assert "final_acceptance_note_context" not in app.session_state
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception and not app.text_area(key="final_acceptance_note").value
    _expired(active)
    picker = _by_label(app.selectbox, "Trace a test in this draft")
    assert picker.value == "private_test_name"
    rows, = [d.value for d in app.dataframe if "Traced attempt" in d.value]
    assert rows["Reported result"].tolist() == ["Failed", "Test not mapped"]
    app.text_area(key="final_acceptance_note").set_value("Keep this rationale.")
    picker.select("replacement")
    app.button(key="keep_acceptance_draft").click().run()
    rows, = [d.value for d in app.dataframe if "Traced attempt" in d.value]
    assert rows["Reported result"].tolist() == ["Test not mapped", "Passed"]
    assert app.text_area(key="final_acceptance_note").value == "Keep this rationale."
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_filtered_attempt_selection_expires_before_a_replacement_note_click(tmp_path, monkeypatch):
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    failed = payload.replace(b"passed", b"failed")
    _upload(app, failed)
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    label = "Test to trace in the next decision draft"
    _by_label(app.selectbox, label).select("private_test_name").run()
    _by_label(app.text_input, "Filter by requirement or test ID").set_value("no-match").run()
    assert not any(s.label == label for s in app.selectbox)
    _by_label(app.text_input, "Filter by requirement or test ID").set_value("").run()
    assert _by_label(app.selectbox, label).value is None
    _by_label(app.selectbox, label).select("private_test_name").run()
    app.button(key="add_final_acceptance_note").click()
    _upload(app, failed + b" ")
    assert not any("Traced attempt" in d.value for d in app.dataframe)
    assert "ci_note_snapshot" not in app.session_state
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_keep_updated_comparison_before_opening_a_note(tmp_path, monkeypatch, revoke):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    original = record.read_bytes()
    label = "Download updated comparison file"
    nearby = _capture_downloads(monkeypatch, label)
    normal = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    saved = export_ci_continuation(compare_ci_status(state.bundle, payload, payload)).encode()
    app = _upload_resume_file(_resume(app), saved)
    assert not nearby
    next(c for c in app.checkbox if c.label.startswith("Append a rerun")).check().run()
    retry = payload.replace(b"private_job_id", b"retry").replace(b"passed", b"failed")
    retry = retry.replace(b"private-run", b"second-run")
    rerun = next(u for u in app.file_uploader if u.label == "New rerun results")
    rerun.set_value(("retry.json", retry, "application/json")).run()
    assert not app.exception and not nearby
    warning = "Opening a note clears the unconfirmed rerun"
    assert any(warning in t for t in _final_acceptance_panel_text(app))
    next(c for c in app.checkbox if c.label.startswith("I confirm the tested")).check().run()
    assert not app.exception
    controls = [b.label for b in app.main if b.type in {"button", "download_button"}]
    assert controls.index(label) + 1 == controls.index("Add final acceptance note")
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert warning not in panel and "original comparison file stays unchanged" in panel
    download = nearby[-1]
    assert download is normal[-1]
    handoff = download().encode()
    updated = load_ci_continuation(state.bundle, handoff)
    assert updated.previous_payload == payload
    assert [r.run_id for r in updated.current_manifest.runs] == ["private_job_id", "retry"]
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    _assert_note_evidence(app, state, [payload, updated.current_payload])
    assert not any(b.label == label for b in app.download_button)
    assert not _panel(app).get("file_uploader")
    _expired(download)
    app.button(key="clear_final_acceptance_note").click().run()
    app = _upload_resume_file(app, handoff)
    assert normal[-1]().encode() == handoff
    assert not any(b.label == label for b in app.download_button)
    assert "Disputed results affect AC-01" in "\n".join(_final_acceptance_panel_text(app))
    _expired(download)
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize(
    "change", ["remove", "replace", "unconfirm", "rerun", "baseline", "mapping"],
)
def test_changed_saved_file_cannot_supply_a_note_opened_in_the_same_run(
    tmp_path, monkeypatch, change,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, _, state, record, payload = _reference_review(
        tmp_path, monkeypatch, revoke=change == "remove",
    )
    before = record.read_bytes()
    pair = compare_ci_status(state.bundle, payload, payload)
    app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    if change in {"remove", "replace"}:
        uploader, = (u for u in app.file_uploader if u.label == _RESUME_FILE_UPLOAD)
        failed = payload.replace(b"passed", b"failed")
        other = export_ci_continuation(compare_ci_status(state.bundle, payload, failed)).encode()
        replacement = ("other.json", other, "application/json")
        uploader.set_value(None if change == "remove" else replacement)
    else:
        append, = (b for b in app.checkbox if b.label.startswith("Append a rerun"))
        append.check().run()
        retry = payload.replace(b"private_job_id", b"third").replace(b"passed", b"failed")
        retry = retry.replace(b"private-run", b"third").replace(b"private_test_name", b"new_test")
        rerun, = (u for u in app.file_uploader if u.label == "New rerun results")
        rerun.set_value(("retry.json", retry, "application/json")).run()
        confirm, = (b for b in app.checkbox if b.label.startswith("I confirm the tested"))
        confirm.check().run()
        assert not app.exception
        if change == "unconfirm":
            app.checkbox(key=confirm.key).uncheck()
        elif change == "rerun":
            app.file_uploader(key=rerun.key).set_value(None)
        elif change == "mapping":
            tests = next(m for m in app.multiselect if m.label == "New tests for AC-01")
            assert tests.value == ["new_test"]
            tests.set_value([])
        else:
            app.checkbox(key=append.key).uncheck()
    assert "ci_note_snapshot" in app.session_state
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    assert "ci_note_snapshot" not in app.session_state
    assert not any("Historical CI evidence" in t for t in _final_acceptance_panel_text(app))
    assert not any(b.key == "insert_ci_note_reference" for b in app.button)
    assert app.text_area(key="final_acceptance_note").value == ""
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == before


@pytest.mark.parametrize("prepared", [False, True])
def test_incomplete_source_check_retains_failed_baseline_without_note_capture(
    tmp_path, monkeypatch, prepared,
):
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    failed = payload.replace(b"passed", b"failed")
    if prepared:
        prepare = next(t for t in app.toggle if t.label.startswith("Prepare CI results"))
        prepare.set_value(True).run()
        next(c for c in app.checkbox if c.label.startswith("Start from a prepared")).check().run()
        baseline = _by_label(app.file_uploader, "Prepared CI manifest")
        baseline.set_value(("saved.json", failed, "application/json")).run()
    else:
        _upload(app, failed)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert any("Source check incomplete" in row.value and "1 failed" in row.value
               for row in app.markdown if "[Supplied CI tests]" in row.value)
    assert not _has_download(app, "Download CI snapshot")
    assert not any(field.label == "New rerun results" for field in app.file_uploader)
    # This fixture has a recorded decision for every requirement.
    assert not any(e.label.startswith("Plan this check") for e in app.expander)
    assert app.session_state["review_state"] == state and record.read_bytes() == before
    _by_label(app.checkbox, "Check saved run reports").uncheck().run()
    assert "ci_note_snapshot" in app.session_state
    assert not any("Source check incomplete" in row.value for row in app.markdown)


def test_pending_rerun_uses_baseline_in_disputed_test_details_and_counts(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=True)
    original = record.read_bytes()
    saved = json.loads(payload)
    first, = saved["runs"]
    saved["runs"].append({
        **first, "run_id": "retry", "source_url": "https://ci.example.org/retry",
        "outcomes": {"private_test_name": "failed"},
    })
    baseline = json.dumps(saved).encode()
    comparison = compare_ci_status(state.bundle, payload, baseline)
    app = _upload_resume_file(_resume(app), export_ci_continuation(comparison).encode())

    def check(last):
        assert not app.exception and not app.error
        panel = _panel(app)
        reports, = [d.value for d in panel.get("dataframe") if "Conflicting test" in d.value]
        assert set(reports["Input"]) == {"Previous", last}
        detail, = [
            e for e in panel.get("expander") if e.label == "Review evidence for a disputed test"
        ]
        lines = [t.value for t in detail.get("text")]
        assert "Previous · private_job_id · Passed · AC-01" in lines
        assert f"{last} · retry · Failed · AC-01" in lines
        assert all("new-attempt" not in line for line in lines)
        assert any(f"{last} conflicts 1" in t.value for t in panel.get("text"))
        assert any(f"{last} input SHA-256 · {sha256(baseline).hexdigest()}" == t.value
                   for t in panel.get("text"))
        assert any(f"Previous/{last.lower()} reflect" in c.value for c in panel.get("caption"))
        assert app.session_state["review_state"] == state and record.read_bytes() == original

    check("Current")
    append = next(c for c in app.checkbox if c.label.startswith("Append a rerun"))
    append.check().run()
    new = payload.replace(b"private_job_id", b"new-attempt").replace(b"private-run", b"new")
    next(u for u in app.file_uploader if u.label == "New rerun results").set_value(
        ("new.json", new, "application/json"),
    ).run()
    assert not next(c for c in app.checkbox if c.label.startswith("I confirm the tested")).value
    check("Baseline")
    next(c for c in app.checkbox if c.label.startswith("Append a rerun")).uncheck().run()
    check("Current")


@pytest.mark.parametrize("pair", [False, True])
def test_pending_rerun_keeps_only_the_saved_zip_warning_in_the_note(tmp_path, monkeypatch, pair):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.apps.test_ci_preparation import _by_label, _upload, _zip_report
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=pair)
    before = record.read_bytes()
    inputs = [payload]
    if pair:
        inputs.insert(0, payload + b"\n")
        comparison = compare_ci_status(state.bundle, *inputs)
        _upload_resume_file(_resume(app), export_ci_continuation(comparison).encode())
    else:
        _by_label(app.toggle, "Prepare CI results").set_value(True).run()
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "baseline.json", payload)
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("baseline.json", payload)
    raw = stream.getvalue()
    digest = sha256(raw).hexdigest()
    merge = "d" * 40
    inspected = _inspect_artifacts({
        "digest": "sha256:" + digest, "size_in_bytes": len(raw), "name": f"private-{merge}",
    })
    run = inspected.attempt
    preview = inspected.model_copy(update={
        "test_merge_sha": merge, "attempt": run.model_copy(update={
            "head_sha": state.review.head_sha,
            "repository": run.repository.model_copy(update={"full_name": state.review.repository}),
        }),
    })
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["private_job_id"]).run()
    _reattach_zip_member(app, "private_job_id", raw, "baseline.json")
    if pair:
        _by_label(app.checkbox, "Append a rerun").check().run()
        retry = payload.replace(b"private_job_id", b"new-rerun").replace(b"passed", b"failed")
        retry = retry.replace(b"private-run", b"new-rerun")
        _zip_report(app, "New rerun", {"new.json": retry})
        _by_label(app.selectbox, "New rerun report in ZIP").select("new.json").run()
    assert not app.exception and any(merge in w.value for w in app.warning)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, inputs)
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert "Pending rerun excluded" in panel and merge in panel
    assert "new-rerun" not in panel and "New rerun ·" not in panel
    assert "ZIP source for report row 1" in _historical_rechecks(app)["Next action"].item()
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def test_mismatched_saved_artifact_claim_blocks_pending_note_capture(tmp_path, monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label, _upload
    from tests.github.test_actions_discovery import _inspect_artifacts
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    repo = state.review.repository
    url = f"https://github.com/{repo}/actions/runs/77/attempts/1"
    initial = _junit_attempt(state.bundle, 1, '<testcase name="check"/>')
    initial.reference.source_url = url
    prepared = prepare_ci_inputs(state.bundle, initial, None, expected_tests=_all_mappings(initial))
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("saved.xml", initial.payload)
    raw = stream.getvalue()
    digest = sha256(raw).hexdigest()
    summary = (
        f"PR head tested · {state.review.head_sha}\nAttempt · {url}\n"
        f"ZIP SHA-256 · {digest}\nArtifact ID · 1\n"
        f"JUnit XML SHA-256 · {sha256(initial.payload).hexdigest()}"
    )
    inspected = _inspect_artifacts({"digest": "sha256:" + digest, "size_in_bytes": len(raw) + 1})
    run = inspected.attempt
    preview = inspected.model_copy(update={"attempt": run.model_copy(update={
        "head_sha": state.review.head_sha,
        "repository": run.repository.model_copy(update={"full_name": repo}),
    })})
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    _upload(app, "Prepared CI manifest", "saved.json", prepared.initial)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    run_id = "77/attempts/1"
    _by_label(app.multiselect, "Runs to check").set_value([run_id]).run()
    _reattach_zip_member(app, run_id, raw, "saved.xml")
    assert "ci_note_snapshot" in app.session_state
    _by_label(app.checkbox, "Check GitHub job summary for " + run_id).check().run()
    _by_label(app.text_area, run_id + " job summary").set_value(summary).run()
    assert not app.exception and any("different ZIP digest or size" in e.value for e in app.error)
    assert "ci_note_snapshot" not in app.session_state and not _has_download(app)
    assert not any(field.label == "New rerun results" for field in app.file_uploader)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


@pytest.mark.parametrize("pair", [False, True])
def test_note_labels_saved_baseline_and_excludes_unconfirmed_rerun(tmp_path, monkeypatch, pair):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from scopeproof_core.reviews.ci_note import NoteReference

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=pair)
    before = record.read_bytes()
    inputs = [payload]
    if pair:
        inputs.insert(0, payload + b"\n")
        comparison = compare_ci_status(state.bundle, *inputs)
        app = _upload_resume_file(_resume(app), export_ci_continuation(comparison).encode())
        next(c for c in app.checkbox if c.label.startswith("Append a rerun")).check().run()
    else:
        prepare = next(t for t in app.toggle if t.label.startswith("Prepare CI results"))
        prepare.set_value(True).run()
        next(c for c in app.checkbox if c.label.startswith("Start from a prepared")).check().run()
        baseline = next(u for u in app.file_uploader if u.label == "Prepared CI manifest")
        baseline.set_value(("saved.json", payload, "application/json")).run()
    rerun = next(u for u in app.file_uploader if u.label == "New rerun results")
    retry = payload.replace(b"private_job_id", b"new-rerun").replace(b"passed", b"failed")
    retry = retry.replace(b"private-run", b"new-rerun")
    rerun.set_value(("retry.json", retry, "application/json")).run()
    assert not app.exception and not app.error
    assert not next(c for c in app.checkbox if c.label.startswith("I confirm the tested")).value
    saved = "Saved comparison" if pair else "Saved manifest"
    assert any(f"{saved} · Rerun pending confirmation" in m.value for m in app.markdown)
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Check the saved attempts")
    app.button(key="insert_ci_note_reference").click().run()
    _assert_note_evidence(app, state, inputs)
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert "Pending rerun excluded" in panel
    assert f"Baseline input SHA-256 · {sha256(payload).hexdigest()}" in panel
    assert "Current input SHA-256" not in panel
    labels = ["Previous", "Baseline"] if pair else ["Baseline"]
    for field in ("Cited test", "Cited attempt"):
        rows, = [d.value for d in app.dataframe if field in d.value]
        assert rows["Input"].tolist() == labels
        assert "new-rerun" not in rows.to_string() and "Failed" not in rows.to_string()
    draft = app.text_area(key="final_acceptance_note").value
    assert draft.startswith("Check the saved attempts\n\nSaved CI baseline only.")
    expected = tuple(sha256(data).hexdigest() for data in inputs)
    assert NoteReference.from_comment(draft) == NoteReference.for_inputs(state.bundle, expected)
    assert sha256(retry).hexdigest() not in draft
    app.button(key="insert_ci_note_reference").click().run()
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_queue_click_expires_when_previous_input_is_rejected_despite_identical_current_bytes(
    workbench,
):
    app, storage, state, _, current = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    _enable(_upload(app, current))
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    previous, = [u for u in _panel(app).get("file_uploader") if u.label.startswith("Previous CI")]
    previous.set_value(("invalid.json", b"{", "application/json"))
    app.button(key="inspect_queue_AC-03").click().run()
    assert not app.exception and app.error
    assert app.session_state["selected_criterion"] == "AC-01"
    app.button(key="inspect_queue_AC-03").click().run()
    assert app.session_state["selected_criterion"] == "AC-03"
    assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_rejected_previous_file_qualifies_a_passing_current_input_and_note(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_note import NoteReference

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    earlier = payload.replace(b"passed", b"failed")
    app = _upload(_enable(_upload(app, payload)), earlier, previous=True)
    assert _has_download(app)
    rejected = b'{"private":'
    app = _upload(app, rejected, previous=True)
    notice = "Previous CI input rejected. Only current results are shown."
    assert app.error and not _has_download(app)
    assert any(notice in message.value for message in app.warning)
    assert any(
        "Current input" in m.value and "[Supplied CI tests]" in m.value for m in app.markdown
    )
    assert any("[Review supplied CI]" in m.value and "**Next**" in m.value for m in app.markdown)
    assert not any(
        "All mapped CI tests reported a pass" in c.value for c in _panel(app).get("caption")
    )
    assert any(notice in text for text in _final_acceptance_panel_text(app))
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    assert any(notice in text for text in _final_acceptance_panel_text(app))
    app.text_area(key="final_acceptance_note").set_value("My draft")
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value
    assert draft.startswith("My draft\n\nCurrent CI input only. Rejected previous input excluded.")
    expected = NoteReference.for_inputs(state.bundle, (sha256(payload).hexdigest(),))
    assert NoteReference.from_comment(draft) == expected
    assert all(sha256(data).hexdigest() not in draft for data in (rejected, earlier))
    app = _upload(app, earlier, previous=True)
    assert "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == draft
    next(b for b in app.button if b.label == "Refresh CI evidence for this draft").click().run()
    assert not app.exception and not any(b.label == _REPLACE for b in app.button)
    assert app.text_area(key="final_acceptance_note").value == draft
    app.button(key="clear_final_acceptance_note").click().run()
    assert "ci_note_block_digest" not in app.session_state
    assert _has_download(app) and not any(notice in w.value for w in app.warning)
    assert any("Disputed results" in text for text in _final_acceptance_panel_text(app))
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def _open_reference_draft(tmp_path, monkeypatch, *, revoke):
    app, store, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    app = _upload(app, payload)
    inputs = [payload]
    if revoke:
        inputs.insert(0, payload.replace(b"passed", b"failed"))
        app = _upload(_enable(app), inputs[0], previous=True)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, inputs)
    app.text_area(key="final_acceptance_note").set_value("My draft\nSecond line")
    return app, store, state, record, inputs


@pytest.mark.parametrize("revoke", [False, True])
def test_draft_can_inspect_a_saved_pair_without_resuming_or_exporting_it(
    tmp_path, monkeypatch, revoke,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, _, state, record, current = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    earlier = current.replace(b"passed", b"failed")
    pair = export_ci_continuation(compare_ci_status(state.bundle, earlier, current)).encode()
    if revoke:
        _upload(app, earlier)
    app.button(key="add_final_acceptance_note").click().run()
    draft = "Check the conflicting result."
    app.text_area(key="final_acceptance_note").set_value(draft)
    app.button(key="keep_acceptance_draft").click().run()
    _resume(app)
    action = (
        "Refresh CI evidence for this draft" if revoke else "Inspect CI evidence with this draft"
    )
    _upload_resume_file(app, b"{")
    assert any("comparison file is invalid" in e.value for e in app.error)
    assert not any(b.label == action for b in app.button)
    _upload_resume_file(app, pair)
    assert "ci_note_snapshot" not in app.session_state
    assert not any(c.label.startswith(("Append a rerun", "Fill a missing")) for c in app.checkbox)
    assert not _has_download(app) and not _has_download(app, _RESUME_FILE_DOWNLOAD)
    next(b for b in app.button if b.label == action).click().run()
    assert not app.exception
    _assert_note_evidence(app, state, [earlier, current])
    assert app.text_area(key="final_acceptance_note").value == draft
    assert not _has_download(app) and not _has_download(app, _RESUME_FILE_DOWNLOAD)
    assert app.session_state["ci_note_snapshot"].cross_input_conflicts == {"private_test_name"}
    _upload_resume_file(app, b"{")
    assert "ci_note_snapshot" not in app.session_state
    assert not any("Historical CI evidence" in line for line in _final_acceptance_panel_text(app))
    assert app.text_area(key="final_acceptance_note").value == draft
    _upload_resume_file(app, pair)
    app.button(key="clear_final_acceptance_note").click().run()
    assert not app.exception and not _has_download(app)
    assert next(u for u in app.file_uploader if u.label == _RESUME_FILE_UPLOAD).value is None
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("prepared", [False, True])
def test_first_ci_input_can_be_inspected_without_clearing_or_deciding_a_plain_draft(
    tmp_path, monkeypatch, prepared,
):
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label
    from tests.apps.test_ci_preparation import _upload as upload_report

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=prepared)
    original = record.read_bytes()
    inspect = "Inspect CI evidence with this draft"
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Review evidence before deciding.")
    app.button(key="keep_acceptance_draft").click().run()
    assert not any(b.label == inspect for b in app.button)
    if prepared:
        _by_label(app.toggle, "Prepare CI results").set_value(True).run()
        upload_report(app, "Initial results", "result.json", payload)
        assert not any(b.label == inspect for b in app.button)
        _by_label(app.checkbox, _CONFIRM).check().run()
    else:
        _upload(app, payload.replace(state.review.head_sha.encode(), b"c" * 40))
        assert not any(b.label == inspect for b in app.button)
        _upload(app, payload)
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    panel = _final_acceptance_panel_text(app)
    assert not any("snapshot for this draft expired" in t for t in panel)
    text = "Review evidence before deciding.\nCheck this result."
    app.text_area(key="final_acceptance_note").set_value(text)
    _by_label(app.button, inspect).click().run()
    assert not app.exception and app.text_area(key="final_acceptance_note").value == text
    snapshot = app.session_state["ci_note_snapshot"]
    assert snapshot.refreshed and len(snapshot.inputs) == 1
    assert snapshot.inputs[0].criteria[0].status == "passed"
    assert any(snapshot.inputs[0].digest in t for t in _final_acceptance_panel_text(app))
    assert not any(b.label == inspect for b in app.button)
    assert not any("Download CI" in b.label for b in app.download_button)
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize("revoke", [False, True])
def test_draft_compares_reused_candidate_ids_before_acceptance_or_revocation(
    tmp_path, monkeypatch, revoke,
):
    accepted, pending = saved_comparison_states(final_acceptance_context=True, foreign_history=True)
    state = accepted if revoke else pending
    state.analysis_history[0].evidence[0].excerpt = "PRIVATE_PRIOR_SOURCE"
    storage = tmp_path / "reviews"
    path = JsonReviewStore(storage).save(state)
    before = path.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    app.button(key="add_final_acceptance_note").click().run()
    draft = "Recheck EV-AC-01-01 and EV-AC-01-01."
    app.text_area(key="final_acceptance_note").set_value(draft).run()
    assert not app.exception
    panel = _final_acceptance_panel_text(app)
    label = "Candidate changes since retained revision 1 · Current revision 2"
    assert label in panel
    assert panel.count("EV-AC-01-01 · Changed commit, excerpt") == 1
    assert all("PRIVATE_PRIOR_SOURCE" not in item for item in panel)
    assert app.text_area(key="final_acceptance_note").value == draft
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    assert not app.button(key=action).disabled
    app.text_area(key="final_acceptance_note").set_value("https://example.test/EV-AC-01-01").run()
    assert label not in _final_acceptance_panel_text(app)
    assert app.session_state["review_state"] == state and path.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_draft_candidate_ids_show_current_locations_without_requiring_ci(
    tmp_path, monkeypatch, revoke,
):
    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    app.button(key="add_final_acceptance_note").click().run()
    draft = "Compare EV-AC-01-01 with an older EV-AC-01-07."
    app.text_area(key="final_acceptance_note").set_value(draft).run()
    assert not app.exception
    panel = _final_acceptance_panel_text(app)
    assert "Candidate IDs absent from current findings · EV-AC-01-07" in panel
    assert any("IDs can be reused" in line for line in panel)
    rows, = [d.value for d in app.dataframe if "Candidate ID in draft" in d.value]
    assert rows["Candidate ID in draft"].tolist() == ["EV-AC-01-01"]
    assert rows["Current location"].item() == "src/export.py:L1"
    assert rows["Candidate type"].item() == "Implementation"
    assert rows["Current commit"].item() == state.review.head_sha
    assert app.text_area(key="final_acceptance_note").value == draft
    assert not app.button(key="revoke_final_acceptance" if revoke else
                          "record_final_acceptance").disabled
    app.text_area(key="final_acceptance_note").set_value("Check with QA.").run()
    assert not any("Candidate ID in draft" in d.value for d in app.dataframe)
    assert not any("absent from current findings" in x for x in _final_acceptance_panel_text(app))
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_draft_only_expires_ci_rechecks_when_the_snapshot_changes(
    tmp_path, monkeypatch, revoke,
):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    draft = (
        "Review AC-99 and ac-99 against the original PR. See EV-AC-01-07. "
        "https://ci.example.org/AC-01?source=EV-AC-01-01#suite-0001-case-0001"
    )
    app.text_area(key="final_acceptance_note").set_value(draft)
    app.button(key="keep_acceptance_draft").click().run()
    assert not app.exception
    panel = _final_acceptance_panel_text(app)
    assert "IDs outside this criteria revision · AC-99" in panel
    assert not any("Candidate ID in draft" in d.value for d in app.dataframe)
    assert not any("No saved case in this revision" in line for line in panel)
    assert app.text_area(key="final_acceptance_note").value == draft
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    assert not app.button(key=action).disabled
    if revoke:
        assert any(line.startswith("Rechecks not named in the draft · AC-01") for line in panel)
        rechecks = _historical_rechecks(app)
        assert "AC-01" in list(rechecks["Requirement"])
        draft = "Review ac-01 against the original PR."
        app.text_area(key="final_acceptance_note").set_value(draft)
        app.button(key="keep_acceptance_draft").click().run()
        assert not any("outside this criteria" in t or "draft · AC-01" in t
                       for t in _final_acceptance_panel_text(app))
        assert _historical_rechecks(app).equals(rechecks)
    app = _upload(app, inputs[-1].replace(b"passed", b"skipped"))
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    panel = _final_acceptance_panel_text(app)
    # A CI change removes the historical recheck list. The confirmed analysis
    # remains available for checking identifiers still present in the draft.
    assert not any("Rechecks not named" in line or "Rechecks when" in line for line in panel)
    assert ("IDs outside this criteria revision · AC-99" in panel) == ("AC-99" in draft)
    assert ("Candidate IDs absent from current findings · EV-AC-01-07" in panel) == (
        "EV-AC-01-07" in draft
    )
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_applied_note_edits_survive_inspection_without_a_keep_click(tmp_path, monkeypatch, revoke):
    app, _, state, record, reports = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    original = record.read_bytes()
    app.run()
    assert not app.exception
    draft = "My draft\nSecond line"
    assert app.text_area(key="final_acceptance_note").value == draft
    _assert_note_evidence(app, state, reports)
    updated = draft + "\nCheck the second build."
    app.text_area(key="final_acceptance_note").set_value(updated).run()
    _upload(app, reports[-1].replace(b"passed", b"skipped"))
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == updated
    assert all(button.disabled for button in app.download_button)
    assert app.session_state["review_state"] == state and record.read_bytes() == original
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert "final_acceptance_note_context" not in app.session_state
    app.button(key="add_final_acceptance_note").click().run()
    assert app.text_area(key="final_acceptance_note").value == ""
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize("revoke", [False, True])
def test_plain_draft_survives_ci_change_without_fingerprints_or_a_saved_decision(
    tmp_path, monkeypatch, revoke,
):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    draft = "My draft\nSecond line"
    app.button(key="keep_acceptance_draft").click().run()
    assert not app.exception
    assert any("Draft kept in this session" in line for line in _final_acceptance_panel_text(app))
    assert app.text_area(key="final_acceptance_note").value == draft
    _assert_note_evidence(app, state, inputs)
    app = _upload(app, inputs[-1].replace(b"passed", b"skipped"))
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == draft
    assert not any("Historical CI evidence" in line for line in _final_acceptance_panel_text(app))
    assert all(b.disabled for b in app.download_button if (b.key or "").startswith("download_"))
    assert app.session_state["review_state"] == state and record.read_bytes() == before
    app.text_input(key="decision_reviewer").set_value("Next reviewer").run()
    assert not app.exception and "final_acceptance_note_context" not in app.session_state
    assert not any(area.key == "final_acceptance_note" for area in app.text_area)
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.text_area(key="final_acceptance_note").value
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_reviewer_can_insert_historical_ci_references_before_deciding(
    tmp_path, monkeypatch, revoke,
):
    app, store, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    assert not app.exception
    note = app.text_area(key="final_acceptance_note").value
    assert note.startswith("My draft\nSecond line\n\nHistorical CI inputs")
    assert f"revision {state.criteria_revision.number}" in note
    assert state.review.head_sha in note
    assert state.review.criteria_source_provenance.normalized_criteria_sha256 in note
    digests = [sha256(payload).hexdigest() for payload in inputs]
    assert all(note.count(digest) == 1 for digest in digests)
    if revoke:
        assert note.index(digests[0]) < note.index(digests[1])
    assert not any(word in note for word in ("private", "ci.example", "failed", "passed"))
    app.button(key="insert_ci_note_reference").click().run()
    assert app.text_area(key="final_acceptance_note").value == note
    _assert_note_evidence(app, state, inputs)
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == before

    edited = note.replace("My draft", "Final rationale")
    app.text_area(key="final_acceptance_note").set_value(edited)
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    app.button(key=action).click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    assert saved.review.final_acceptance is not revoke
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == edited
    assert b"private_test_name" not in record.read_bytes()
    fresh = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    reopened = _reopen(fresh, state.review.review_id)
    assert edited in [item.value for item in reopened.text]
    assert "ci_note_snapshot" not in reopened.session_state
    for report in (export_html(saved), export_markdown(saved)):
        assert all(digest in report for digest in digests)

    persisted = record.read_bytes()
    label = f"CI fingerprints in final decision note {len(saved.resolution_events)}"

    def feedback():
        assert not reopened.exception
        assert reopened.session_state["review_state"] == saved
        assert record.read_bytes() == persisted
        return "\n".join(t for t in _final_acceptance_panel_text(reopened) if label in t)

    assert not feedback()
    _upload(reopened, inputs[-1])
    if revoke:
        assert "expected two inputs" in feedback()
        assert "Add the previous report" in feedback()
        _upload(reopened, inputs[0])
        assert "Use this file as the previous report" in feedback()
        _upload(_enable(reopened), inputs[-1], previous=True)
        assert "previous and current inputs switched places" in feedback()
        assert "match the attached inputs" not in feedback()
        _upload(reopened, inputs[-1])
        _upload(reopened, inputs[0], previous=True)
    assert "match the attached inputs" in feedback()
    assert "cannot verify execution or acceptance" in feedback()
    _upload(reopened if revoke else _enable(reopened), b'{"private":', previous=True)
    assert not feedback() and not _has_download(reopened)
    assert any(
        "Replace or remove the rejected previous file" in text
        for text in _final_acceptance_panel_text(reopened)
    )
    _upload(reopened, inputs[0] if revoke else None, previous=True)
    assert "match the attached inputs" in feedback()
    changed = inputs[-1].replace(b"passed", b"skipped")
    _upload(reopened, changed)
    assert ("current input" if revoke else "supplied input") in feedback()
    assert "match the attached inputs" not in feedback()
    assert "private_test_name" not in feedback()
    _upload(reopened, None)
    assert not feedback()
    if not revoke:
        prepare = next(t for t in reopened.toggle if t.label.startswith("Prepare CI results"))
        prepare.set_value(True).run()
        start = next(c for c in reopened.checkbox if c.label == "Start from a prepared manifest")
        start.check().run()
        baseline = next(u for u in reopened.file_uploader if u.label == "Prepared CI manifest")
        baseline.set_value(("baseline.json", inputs[-1], "application/json")).run()
        assert not reopened.exception and not reopened.error
        assert any("Only the supplied baseline" in c.value for c in reopened.caption)
        assert not feedback()


def test_draft_explains_inputs_without_a_pass_or_failure_on_the_reviewed_commit(
    tmp_path, monkeypatch,
):
    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    current = json.loads(payload)
    current["runs"][0]["outcomes"] = {}
    previous = payload.replace(b"passed", b"skipped")
    _upload(_enable(_upload(app, json.dumps(current).encode())), previous, previous=True)
    app.button(key="add_final_acceptance_note").click().run()
    note = "Waiting for results from the test job."
    app.text_area(key="final_acceptance_note").set_value(note)
    app.button(key="insert_ci_note_reference").click().run()
    assert not app.exception
    panel = " ".join(_final_acceptance_panel_text(app))
    assert "Previous input · Only skips reported for the reviewed commit." in panel
    assert "Current input · No test outcomes reported for the reviewed commit." in panel
    assert app.text_area(key="final_acceptance_note").value.startswith(note)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_matching_note_fingerprints_do_not_imply_the_report_covers_the_reviewed_commit(
    tmp_path, monkeypatch,
):
    from scopeproof_core.reviews.ci_note import NoteReference

    _, store, state, _, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    stale = payload.replace(state.review.head_sha.encode(), b"0" * 40)
    digest = sha256(stale).hexdigest()
    ref = NoteReference.for_inputs(state.bundle, (digest,))
    saved = append_resolution(state, ResolutionEvent(final_acceptance=True, comment=ref.text()))
    record = store.save(saved)
    original = record.read_bytes()
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _upload(_reopen(app, saved.review.review_id), stale)
    feedback, = [t for t in _final_acceptance_panel_text(app) if "CI fingerprints in" in t]
    assert "No supplied run covers the reviewed commit" in feedback
    assert "match the attached inputs" not in feedback
    assert app.session_state["review_state"] == saved
    assert record.read_bytes() == original


@pytest.mark.parametrize("revoke", [False, True])
def test_reopened_decision_explains_a_malformed_reference_without_sharing_it(
    tmp_path, monkeypatch, revoke,
):
    from scopeproof_core.reviews.ci_note import NoteReference

    downloads = _capture_downloads(monkeypatch, "Download CI snapshot")
    _, store, state, _, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    paragraph = NoteReference.for_inputs(state.bundle, (sha256(payload).hexdigest(),)).text()
    saved = append_resolution(state, ResolutionEvent(
        final_acceptance=not revoke, comment="Private rationale\n\n" + paragraph[:-1],
    ))
    path = store.save(saved)
    before = path.read_bytes()
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _upload(_reopen(app, saved.review.review_id), payload)
    assert not app.exception
    feedback = "\n".join(_final_acceptance_panel_text(app))
    kind = "revocation" if revoke else "acceptance"
    message = f"Check event {len(saved.resolution_events)} for a partial, edited or repeated"
    assert f"Latest {kind}" in feedback and message in feedback
    assert "match the attached inputs" not in feedback and "Private rationale" not in feedback
    assert not any(s.label == "Compare an earlier decision note" for s in app.selectbox)
    report = downloads[-1]()
    assert message not in report and "Private rationale" not in report
    assert path.read_bytes() == before and app.session_state["review_state"] == saved


def test_initial_and_repeated_false_flags_do_not_imply_revocation(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_note import NoteReference

    _, store, state, _, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    ref = NoteReference.for_inputs(state.bundle, (sha256(payload).hexdigest(),))
    for extra in (HumanDecision.ACCEPTED, None):
        state = append_resolution(state, ResolutionEvent(
            final_acceptance=False, decision=extra, comment=ref.text(),
        ))
    record = store.save(state)
    before = record.read_bytes()
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _upload(_reopen(app, state.review.review_id), payload)
    selector = next(s for s in app.selectbox if s.label == "Compare an earlier decision note")
    position = len(state.resolution_events) - 1
    assert selector.options == [f"Event {position} · Final acceptance flag set to false"]
    selector.select(position).run()
    assert not app.exception
    feedback = "\n".join(_final_acceptance_panel_text(app))
    assert "Latest final acceptance flag set to false" in feedback
    assert "Superseded final acceptance flag set to false" in feedback
    assert "match the attached inputs" in feedback
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == before


def test_note_input_changes_stay_in_local_history_and_out_of_shared_ci(
    tmp_path, monkeypatch, downloads,
):
    from scopeproof_core.reviews.ci_note import NoteReference

    _, store, state, _, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    original = payload.replace(b"passed", b"skipped")
    retry = payload.replace(b"passed", b"failed")
    for accepted, inputs in [(True, (original, payload)), (False, (payload, retry))]:
        ref = NoteReference.for_inputs(state.bundle, tuple(sha256(p).hexdigest() for p in inputs))
        state = append_resolution(state, ResolutionEvent(
            final_acceptance=accepted, comment="Private rationale\n\n" + ref.text(),
        ))
    record = store.save(state)
    before = record.read_bytes()
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    assert any("earlier current input is now the baseline" in t.value for t in app.text)
    app = _upload(_enable(_upload(app, retry)), payload, previous=True)
    def feedback():
        return "\n".join(_final_acceptance_panel_text(app))

    def earlier():
        return next(s for s in app.selectbox if s.label == "Compare an earlier decision note")

    assert "Latest revocation" in feedback() and "match the attached inputs" in feedback()
    assert earlier().value is None and "Superseded acceptance" not in feedback()
    earlier().select(len(state.resolution_events) - 1).run()
    assert not app.exception and "Latest revocation" in feedback()
    assert "Superseded acceptance" in feedback() and "earlier current input" in feedback()
    assert not app.session_state["review_state"].review.final_acceptance
    group = next(c for c in app.checkbox if c.label.startswith("Group test results by requirement"))
    group.check().run()
    assert not app.exception
    report = downloads[-1]()
    assert "Private rationale" not in report
    assert "CI fingerprints in notes" not in report
    assert sha256(original).hexdigest() not in report
    assert "Superseded acceptance" not in report
    app = _upload(app, b"{", previous=True)
    assert "Replace or remove the rejected previous file" in feedback()
    assert "CI fingerprints in final decision note" not in feedback()
    assert not any(s.label == "Compare an earlier decision note" for s in app.selectbox)
    app = _upload(app, original, previous=True)
    assert not app.exception and earlier().value is None
    assert "Superseded acceptance" not in feedback()
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == before


def test_fingerprint_insertion_does_not_duplicate_or_overwrite_a_draft(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_note import NoteReference

    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=True)
    original = record.read_bytes()
    reference = NoteReference.for_inputs(state.bundle, tuple(sha256(p).hexdigest() for p in inputs))
    different = NoteReference.for_inputs(state.bundle, ("a" * 64,))
    rationale = "Wait for a separate runtime check."

    def insert(draft):
        app.text_area(key="final_acceptance_note").set_value(draft)
        app.button(key="insert_ci_note_reference").click().run()
        assert not app.exception
        assert app.session_state["review_state"] == state and record.read_bytes() == original
        assert "ci_note_insert" not in app.session_state
        _assert_note_evidence(app, state, inputs)
        return app.text_area(key="final_acceptance_note").value

    for block in (
        different.text(), reference.text()[:-1], "Explanation " + reference.text(),
        different.text().partition("\n")[2],
        reference.text() + "\n\n" + different.text().splitlines()[-1],
    ):
        draft = rationale + "\n\n" + block
        assert insert(draft) == draft
        assert any("No fingerprints were added" in w.value for w in app.warning)
    corrected = insert(rationale)
    assert corrected == rationale + "\n\n" + reference.text()
    assert insert(corrected) == corrected
    assert not any("No fingerprints were added" in w.value for w in app.warning)


def test_draft_warns_when_previous_and_current_reports_trade_places(tmp_path, monkeypatch):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value
    warning = "previous and current inputs switched places. Check the order of both reports."
    for previous, current in (inputs[::-1], inputs):
        app = _upload(_upload(app, current), previous, previous=True)
        assert "ci_note_snapshot" not in app.session_state
        refresh, = (b for b in app.button if b.label == "Refresh CI evidence for this draft")
        refresh.click().run()
        assert not app.exception
        swapped = current == inputs[0]
        assert any(warning in w.value for w in app.warning) == swapped
        assert any(b.label == _REPLACE for b in app.button) == swapped
        assert app.text_area(key="final_acceptance_note").value == draft
        assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_reviewer_can_refresh_expired_ci_without_overwriting_draft_or_prior_fingerprints(
    tmp_path, monkeypatch,
):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    old = app.text_area(key="final_acceptance_note").value
    assert sha256(inputs[-1]).hexdigest() in old
    corrected = inputs[-1].replace(b"passed", b"skipped")
    app = _upload(app, corrected)
    assert "ci_note_snapshot" not in app.session_state
    draft = old + "\n\nInvestigate the retry."
    app.text_area(key="final_acceptance_note").set_value(draft)
    next(b for b in app.button if b.label == "Refresh CI evidence for this draft").click().run()
    assert not app.exception
    _assert_note_evidence(app, state, [inputs[0], corrected])
    assert any(e.label == "Inspect refreshed CI evidence for this draft" for e in app.expander)
    assert app.text_area(key="final_acceptance_note").value == draft
    assert not any("when this note opened" in t for t in _final_acceptance_panel_text(app))
    assert any("earlier inputs" in t for t in _final_acceptance_panel_text(app))
    rows, = [d.value for d in app.dataframe if "Cited test" in d.value]
    assert rows["Result"].tolist() == ["Failed", "Explicitly skipped"]
    app.button(key="insert_ci_note_reference").click().run()
    assert app.text_area(key="final_acceptance_note").value == draft
    assert any("No fingerprints were added" in w.value for w in app.warning)
    app.text_area(key="final_acceptance_note").set_value("Investigate the retry.")
    app.button(key="insert_ci_note_reference").click().run()
    revised = app.text_area(key="final_acceptance_note").value
    assert sha256(corrected).hexdigest() in revised
    assert sha256(inputs[-1]).hexdigest() not in revised
    assert not any("earlier inputs" in t for t in _final_acceptance_panel_text(app))
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_retry_can_replace_only_the_generated_fingerprints_after_a_failed_save(
    tmp_path, monkeypatch, revoke,
):
    from scopeproof_core.reviews.ci_note import NoteReference

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    app, store, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    old_download = snapshots[-1]
    app.button(key="insert_ci_note_reference").click().run()
    original = app.text_area(key="final_acceptance_note").value + "\n\nKeep this rationale."
    app.text_area(key="final_acceptance_note").set_value(original)
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"

    def fail_save(*args, **kwargs):
        raise OSError("private failure detail")

    with monkeypatch.context() as patch:
        patch.setattr(JsonReviewStore, "save", fail_save)
        app.button(key=action).click().run()
    assert not app.exception and any("note is still pending" in e.value for e in app.error)
    assert not any("private failure detail" in e.value for e in app.error)
    assert app.text_area(key="final_acceptance_note").value == original
    assert record.read_bytes() == before and app.session_state["review_state"] == state

    replacement = inputs[-1].replace(b"passed", b"skipped")
    _upload(app, replacement)
    next(b for b in app.button if b.label == "Refresh CI evidence for this draft").click().run()
    assert app.text_area(key="final_acceptance_note").value == original
    edited = original.replace("My draft", "Updated rationale\nWith an additional line")
    app.text_area(key="final_acceptance_note").set_value(edited)
    next(b for b in app.button if b.label == _REPLACE).click().run()
    assert not app.exception and not any(b.label == _REPLACE for b in app.button)
    wanted = edited.replace(sha256(inputs[-1]).hexdigest(), sha256(replacement).hexdigest())
    assert app.text_area(key="final_acceptance_note").value == wanted
    assert NoteReference.from_comment(wanted).inputs[-1] == sha256(replacement).hexdigest()
    assert record.read_bytes() == before and app.session_state["review_state"] == state
    _expired(old_download)

    app.button(key=action).click().run()
    saved = store.load(state.review.review_id)
    assert not app.exception and saved.review.final_acceptance is not revoke
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == wanted
    assert "private_test_name" not in wanted and "ci_note_insert" not in app.session_state
    assert "ci_note_block_digest" not in app.session_state
    _expired(old_download)


@pytest.mark.parametrize("change", ["digest", "duplicate", "upload"])
def test_replacement_requires_the_same_generated_block_and_displayed_reports(
    tmp_path, monkeypatch, change,
):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value
    _upload(app, inputs[0] + b" ")
    next(b for b in app.button if b.label == "Refresh CI evidence for this draft").click().run()
    replace = next(b for b in app.button if b.label == _REPLACE)
    if change == "upload":
        upload, = [u for u in app.file_uploader if u.label == "CI status manifest"]
        upload.set_value(("another.json", inputs[0] + b"\n", "application/json"))
    elif change == "digest":
        draft = draft.replace(sha256(inputs[0]).hexdigest(), "a" * 64)
    elif change == "duplicate":
        draft += "\n\n" + draft
    app.text_area(key="final_acceptance_note").set_value(draft)
    replace.click().run()
    assert not app.exception and not any(b.label == _REPLACE for b in app.button)
    assert app.text_area(key="final_acceptance_note").value == draft
    assert record.read_bytes() == before and app.session_state["review_state"] == state


@pytest.mark.parametrize(("revoke", "empty"), [(False, True), (True, False)])
def test_matching_pasted_hashes_without_a_current_run_need_review_before_saving(
    tmp_path, monkeypatch, revoke, empty,
):
    from scopeproof_core.reviews.ci_note import NoteReference

    app, store, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    data = json.loads(payload)
    data["runs"][0]["head_sha"] = "0" * 40
    if empty:
        data["runs"] = []
    stale = json.dumps(data).encode()
    app = _upload(app, stale)
    app.button(key="add_final_acceptance_note").click().run()
    note = "Historical context\n\n" + NoteReference.for_inputs(
        state.bundle, (sha256(stale).hexdigest(),),
    ).text()
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    app.text_area(key="final_acceptance_note").set_value(note)
    app.button(key=action).click().run()
    assert not app.exception and record.read_bytes() == before
    assert app.session_state["review_state"] == state
    assert app.text_area(key="final_acceptance_note").value == note
    assert any("No decision was saved" in item.value for item in app.warning)
    assert any("fingerprints identify the attached" in item.value for item in app.warning)
    assert not any("fingerprints differ" in item.value for item in app.warning)
    assert not any(b.key == "insert_ci_note_reference" for b in app.button)
    app.button(key=action).click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    assert saved.review.final_acceptance is not revoke
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == note


@pytest.mark.parametrize(("revoke", "empty"), [(False, False), (True, True)])
def test_draft_fingerprints_require_a_matching_current_run_and_recover_after_refresh(
    tmp_path, monkeypatch, revoke, empty,
):
    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    stale = json.loads(payload)
    stale["runs"][0].update(head_sha="0" * 40, run_id="older_build")
    mixed = json.loads(payload)
    mixed["runs"].extend(stale["runs"])
    if empty:
        stale["runs"] = []
    stale_payload = json.dumps(stale).encode()
    app = _upload(app, stale_payload)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [stale_payload])
    assert not any(b.key == "insert_ci_note_reference" for b in app.button)
    warning = "No supplied run covers the reviewed commit."
    assert any(warning in line for line in _final_acceptance_panel_text(app))
    draft = "Check which commit was exercised."
    app.text_area(key="final_acceptance_note").set_value(draft)
    app.button(key="keep_acceptance_draft").click().run()
    assert app.text_area(key="final_acceptance_note").value == draft
    assert not app.button(
        key="revoke_final_acceptance" if revoke else "record_final_acceptance",
    ).disabled
    current = json.dumps(mixed).encode()
    app = _upload(app, current)
    assert not any(b.key == "insert_ci_note_reference" for b in app.button)
    next(b for b in app.button if b.label == "Refresh CI evidence for this draft").click().run()
    _assert_note_evidence(app, state, [current])
    assert not any(warning in line for line in _final_acceptance_panel_text(app))
    app.button(key="insert_ci_note_reference").click().run()
    assert not app.exception
    note = app.text_area(key="final_acceptance_note").value
    assert note.startswith(draft) and sha256(current).hexdigest() in note
    assert sha256(stale_payload).hexdigest() not in note
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_note_refresh_requires_the_displayed_manifests_and_an_explicit_click(tmp_path, monkeypatch):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    original, = inputs
    label = "Refresh CI evidence for this draft"
    app = _upload(app, original.replace(b"passed", b"failed"))
    refresh, = [b for b in app.button if b.label == label]
    upload, = [u for u in app.file_uploader if u.label == "CI status manifest"]
    upload.set_value(("new.json", original + b"\n", "application/json"))
    app.text_area(key="final_acceptance_note").set_value("Preserve this text")
    refresh.click().run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == "Preserve this text"
    assert not any(b.key == "insert_ci_note_reference" for b in app.button)
    app = _upload(_enable(app), b"{", previous=True)
    assert app.error and not any(b.label == label for b in app.button)
    stale = original.replace(state.review.head_sha.encode(), b"c" * 40)
    app = _upload(app, stale)
    assert not any(b.label == label for b in app.button)
    app = _upload(app, None)
    assert not any(b.label == label for b in app.button)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke, change", [
    (False, "failure"), (True, "remove"), (False, "same results"), (True, "attach"),
    (False, "rejected"),
])
def test_direct_decision_waits_for_new_ci_inputs(tmp_path, monkeypatch, revoke, change):
    app, store, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    if change not in {"attach", "rejected"}:
        _upload(app, payload)
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    old_button = app.button(key=action)
    assert not old_button.disabled
    uploader, = (u for u in _panel(app).get("file_uploader") if u.label == "CI status manifest")
    changed = payload + b" " if change == "same results" else payload.replace(b"passed", b"failed")
    if change == "rejected":
        changed = b"{}"
    uploader.set_value(None if change == "remove" else ("ci.json", changed, "application/json"))
    old_button.click().run()

    assert not app.exception and record.read_bytes() == before
    assert app.session_state["review_state"] == state
    assert any("CI" in w.value and "No decision was saved" in w.value for w in app.warning)
    assert not app.button(key=action).disabled
    app.button(key=action).click().run()
    saved = store.load(state.review.review_id)
    assert saved.review.final_acceptance is not revoke
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == (
        "Reviewer revoked final acceptance" if revoke else "Reviewer recorded final acceptance"
    )


@pytest.mark.parametrize("revoke, local", [(False, False), (True, False), (False, True)])
def test_decision_waits_for_review_of_a_newly_expired_snapshot(
    tmp_path, monkeypatch, revoke, local,
):
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    if local:
        app, store, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
        handoff = (tmp_path / "manifests").resolve()
        handoff.mkdir()
        path = handoff / ci_manifest_filename(
            state.review.repository, state.review.pr_number, state.review.head_sha,
            json.loads(payload)["criteria_sha256"],
        )
        path.write_bytes(payload)
        monkeypatch.setenv(CI_MANIFEST_DIR_ENV, str(handoff))
        get_option = st.get_option
        monkeypatch.setattr(
            st, "get_option", lambda k: "127.0.0.1" if k == "server.address" else get_option(k),
        )
        app.run().button(key="add_final_acceptance_note").click().run()
        _assert_note_evidence(app, state, [payload])
    else:
        app, store, state, record, inputs = _open_reference_draft(
            tmp_path, monkeypatch, revoke=revoke,
        )
        payload = inputs[-1]
    old_download = snapshots[-1]
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value + "\nCheck this before saving."
    assert sha256(payload).hexdigest() in draft
    app.text_area(key="final_acceptance_note").set_value(draft)
    if local:
        path.unlink()
    else:
        uploader, = [u for u in app.file_uploader if u.label == "CI status manifest"]
        uploader.set_value(("ci.json", payload.replace(b"passed", b"failed"), "application/json"))
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    app.button(key=action).click().run()
    assert not app.exception
    assert record.read_bytes() == before and app.session_state["review_state"] == state
    assert "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == draft
    assert any("No decision was saved" in w.value for w in app.warning)
    assert not any("[Record final acceptance after" in m.value for m in app.markdown)
    assert not any("Record final acceptance only after" in t.value for t in app.text)
    _expired(old_download)

    # After seeing the expiry, the reviewer may explicitly retain historical citations.
    app.button(key=action).click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    assert saved.review.final_acceptance is not revoke
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == draft
    _expired(old_download)


@pytest.mark.parametrize("revoke", [False, True])
def test_clipped_second_revision_heading_pauses_decision_with_intact_draft(
    tmp_path, monkeypatch, revoke,
):
    app, store, state, record, _ = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    note = app.text_area(key="final_acceptance_note").value
    draft = note + "\n\nHistorical CI inputs · criteria revision"
    app.text_area(key="final_acceptance_note").set_value(draft)
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    app.button(key=action).click().run()
    assert not app.exception and record.read_bytes() == before
    assert any("could not be read" in w.value for w in app.warning)
    assert any("No decision was saved" in w.value for w in app.warning)
    assert app.text_area(key="final_acceptance_note").value == draft
    app.text_area(key="final_acceptance_note").set_value(note)
    app.button(key=action).click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == note


@pytest.mark.parametrize("revoke", [False, True])
def test_expired_draft_still_checks_newly_edited_references(tmp_path, monkeypatch, revoke):
    app, store, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    original = app.text_area(key="final_acceptance_note").value
    _upload(app, inputs[-1] + b" ")
    assert "ci_note_snapshot" not in app.session_state
    assert any("snapshot for this draft expired" in w.value for w in app.warning)
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    for draft, detail in (
        (original.replace(state.review.head_sha, "d" * 40), "reviewed commit"),
        (original.replace(sha256(inputs[-1]).hexdigest(), "truncated"), "could not be read"),
    ):
        assert draft != original
        app.text_area(key="final_acceptance_note").set_value(draft)
        app.button(key=action).click().run()
        assert not app.exception and record.read_bytes() == before
        assert any(detail in w.value for w in app.warning)
        assert any("No decision was saved" in w.value for w in app.warning)
        assert app.text_area(key="final_acceptance_note").value == draft
        assert app.session_state["review_state"] == state
    app.button(key=action).click().run()
    saved = store.load(state.review.review_id)
    assert saved.review.final_acceptance is not revoke
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == draft


def test_changed_ci_cannot_insert_an_old_reference(tmp_path, monkeypatch):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    uploader, = [u for u in _panel(app).get("file_uploader") if u.label == "CI status manifest"]
    uploader.set_value(("ci.json", inputs[0] + b" ", "application/json"))
    app.button(key="insert_ci_note_reference").click().run()
    assert not app.exception
    assert app.text_area(key="final_acceptance_note").value == "My draft\nSecond line"
    assert "ci_note_snapshot" not in app.session_state
    assert any("CI inputs changed" in w.value for w in app.warning)
    assert all(b.key != "insert_ci_note_reference" for b in app.button)
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == before


def test_note_snapshot_expires_on_manifest_change(tmp_path, monkeypatch):
    _, state = saved_comparison_states(final_acceptance_context=True)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    payload = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["download", "absent"]},
        "runs": [{"run_id": "72/attempts/2", "head_sha": state.review.head_sha,
                  "source_url": "https://ci.example.org/attempt/2",
                  "outcomes": {"download": "skipped"}}],
    }).encode()
    app = _upload(app, payload)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    rows, = [frame.value for frame in app.dataframe if "Cited test" in frame.value]
    assert rows.loc[rows["Cited test"] == "download", "Result"].item() == "Explicitly skipped"
    assert rows.loc[rows["Cited test"] == "absent", "Result"].item() == "Unknown"
    assert "Required evidence" in rows
    rechecks = _historical_rechecks(app)
    assert "Previous input" not in rechecks and "Test changes" not in rechecks
    assert rechecks["Current input"].tolist() == ["Unknown"]
    assert "Run 72 is missing attempt 1" in rechecks["Next action"].iloc[0]
    assert any("missing attempt" in t for t in _final_acceptance_panel_text(app))
    app.text_area(key="final_acceptance_note").set_value("Check the gap first.")
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value
    assert sha256(payload).hexdigest() in draft
    expired = "The CI snapshot for this draft expired"
    assert not any(expired in t for t in _final_acceptance_panel_text(app))
    for change in (payload + b" ", None, payload):
        app = _upload(app, change)
        assert any(expired in t and "fingerprints" in t for t in _final_acceptance_panel_text(app))
        assert app.text_area(key="final_acceptance_note").value == draft
        assert not any(button.key == "insert_ci_note_reference" for button in app.button)
        assert "ci_note_snapshot" not in app.session_state
        assert not any("Historical CI evidence" in t for t in _final_acceptance_panel_text(app))
        assert not any("Candidate citations" in d.value for d in app.dataframe)
        assert app.session_state["review_state"] == state
        assert record.read_bytes() == original

    app.button(key="clear_final_acceptance_note").click().run()
    assert not any(expired in t for t in _final_acceptance_panel_text(app))
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    assert not app.text_area(key="final_acceptance_note").value
    assert not any(expired in t for t in _final_acceptance_panel_text(app))


@pytest.mark.parametrize("change", ["run", "attempt", "refresh", "inspection"])
def test_change_in_github_attribution_cannot_enter_a_note_opened_in_the_same_run(
    tmp_path, monkeypatch, change,
):
    from apps.web import ci_discovery
    from scopeproof_core.github.discovery import RunPreview
    from tests.apps.test_ci_preparation import _by_label, _zip_report
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    monkeypatch.setattr(ci_discovery, "can_discover", lambda review: True)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _zip_report(app, "Initial", {"report.json": payload})
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = "sha256:" + sha256(raw).hexdigest()
    inspected = _inspect_artifacts({"digest": digest, "name": "junit-77-attempt-2"})
    other = inspected.attempt.model_copy(update={"id": 88})
    runs = RunPreview(
        retrieved_at=inspected.retrieved_at, runs=(inspected.attempt, other), incomplete=False,
    )
    monkeypatch.setattr(ci_discovery, "discover_runs", lambda review: runs)
    monkeypatch.setattr(ci_discovery, "inspect_attempt", lambda *args: inspected)
    _by_label(app.selectbox, "Initial report in ZIP").select("report.json").run()
    _by_label(app.button, "Refresh GitHub runs").click().run()
    _by_label(app.selectbox, "Workflow run").select(77).run()
    _by_label(app.button, "Inspect attempt").click().run()
    _by_label(app.checkbox, "I confirm the tested").check().run()
    assert "ci_archive_confirmation" in app.session_state
    assert "ci_note_snapshot" in app.session_state
    if change == "run":
        _by_label(app.selectbox, "Workflow run").select(88)
    elif change == "inspection":
        _by_label(app.button, "Inspect attempt").click().run()
        assert _by_label(app.checkbox, "I confirm the tested").value
        assert "ci_note_snapshot" in app.session_state
        inspected = _inspect_artifacts({"digest": digest, "name": "junit-77-attempt-1"})
        _by_label(app.button, "Inspect attempt").click()
    elif change == "refresh":
        _by_label(app.button, "Refresh GitHub runs").click()
    else:
        _by_label(app.number_input, "Attempt number").set_value(1)
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    assert not _by_label(app.checkbox, "I confirm the tested").value
    assert "ci_note_snapshot" not in app.session_state
    assert not any(b.key == "insert_ci_note_reference" for b in app.button)
    assert app.text_area(key="final_acceptance_note").value == ""
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_draft_refresh_rechecks_zip_against_only_the_previously_inspected_attempt(
    tmp_path, monkeypatch,
):
    from apps.web import ci_discovery
    from scopeproof_core.github.discovery import RunPreview
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _zip_report
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    monkeypatch.setattr(ci_discovery, "can_discover", lambda review: True)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _zip_report(app, "Initial", {
        "first.json": payload, "other.json": payload.replace(b"passed", b"failed"),
    })
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = "sha256:" + sha256(raw).hexdigest()
    preview = _inspect_artifacts({
        "digest": digest, "name": "junit-77-attempt-1", "size_in_bytes": len(raw) + 7,
    })
    run = preview.attempt
    preview = preview.model_copy(update={"attempt": run.model_copy(update={
        "repository": run.repository.model_copy(update={"full_name": state.review.repository}),
        "head_sha": state.review.head_sha,
    })})
    runs = RunPreview(retrieved_at=preview.retrieved_at, runs=(preview.attempt,), incomplete=False)
    monkeypatch.setattr(ci_discovery, "discover_runs", lambda review: runs)
    monkeypatch.setattr(ci_discovery, "inspect_attempt", lambda *args: preview)
    _by_label(app.selectbox, "Initial report in ZIP").select("first.json").run()
    _by_label(app.button, "Refresh GitHub runs").click().run()
    _by_label(app.selectbox, "Workflow run").select(77).run()
    _by_label(app.button, "Inspect attempt").click().run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Check the original job.")
    app.button(key="keep_acceptance_draft").click().run()
    _by_label(app.selectbox, "Initial report in ZIP").select("other.json").run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert "ci_note_snapshot" not in app.session_state
    _by_label(app.checkbox, _CONFIRM).check().run()
    refresh = "Refresh CI evidence for this draft"
    _by_label(app.button, refresh).click().run()
    assert not app.exception
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert "Historical GitHub metadata" in panel and preview.retrieved_at.isoformat() in panel
    assert "suggests run 77, attempt 1" in panel
    assert f"Uploaded {len(raw)} bytes. #1 reports {len(raw) + 7} bytes" in panel
    assert app.session_state["ci_note_snapshot"].inputs[0].criteria[0].status == "failed"
    assert not any(b.label in {"Inspect attempt", "Refresh GitHub runs"} for b in app.button)
    assert not any("Download CI" in b.label for b in app.download_button)
    _by_label(app.checkbox, _CONFIRM).uncheck().run()
    suffix, _ = app.session_state["github_attempt"]
    app.session_state["github_attempt"] = (suffix, preview.model_copy(update={"files": None}))
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception and not any(b.label == refresh for b in app.button)
    assert "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == "Check the original job."
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("conflict", ["digest", "size"])
def test_unmatched_zip_rechecks_the_cited_run_and_keeps_the_warning_in_the_note(
    tmp_path, monkeypatch, conflict,
):
    from tests.apps.test_ci_preparation import _by_label, _zip_report
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=False)
    original = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    preview = None
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    xml = b'<testsuite name="reports"><testcase name="csv"/></testsuite>'
    _zip_report(app, "Initial", {"report.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("report.xml").run()
    url = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/2"
    _by_label(app.text_input, "Initial run ID").set_value("77")
    _by_label(app.number_input, "Initial attempt number").set_value(2)
    _by_label(app.text_input, "Initial HTTPS").set_value(url)
    _by_label(app.text_input, "Initial tested commit").set_value(state.review.head_sha).run()
    mapping = _by_label(app.multiselect, "Tests for AC-01")
    choice = mapping.options[:1]
    mapping.set_value(choice).run()
    confirm = "I confirm the tested"
    _by_label(app.checkbox, confirm).check().run()
    old = prepared[-1]
    expected = old()

    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    reports = _capture_downloads(monkeypatch, "Download CI snapshot")

    def inspected(other, size):
        entry = {
            "digest": "sha256:" + (digest if conflict == "size" else other),
            "size_in_bytes": size if conflict == "size" else len(raw),
        }
        result = _inspect_artifacts(entry, {**entry, "expired": True, "size_in_bytes": 9})
        run = result.attempt
        repo = run.repository.model_copy(update={"full_name": state.review.repository})
        return result.model_copy(update={"attempt": run.model_copy(update={
            "repository": repo, "head_sha": state.review.head_sha,
        })})

    if conflict == "size":
        preview = inspected("", len(raw))
        app.run()
        assert any(b.label.startswith("Copy run 77") for b in app.button)
        assert any("ZIP bytes match #1" in m.value for m in app.success)
        _by_label(app.checkbox, confirm).check().run()
        assert prepared[-1]() == expected
        _expired(old)
        old = prepared[-1]
    preview = inspected("a" * 64, 0)
    app.run()
    warning = (
        "No live artifact digest matches this ZIP for GitHub run 77" if conflict == "digest"
        else f"ZIP size differs from GitHub metadata. Uploaded {len(raw)} bytes"
    )
    if conflict == "size":
        assert any("#1 reports 0 bytes" in w.value for w in app.warning)
        assert not any("ZIP bytes match" in m.value for m in app.success)
    assert any(warning in w.value for w in app.warning)
    assert not any(b.label.startswith("Copy run 77") for b in app.button)
    assert _by_label(app.multiselect, "Tests for AC-01").value == choice
    assert not _by_label(app.checkbox, confirm).value
    _expired(old)
    _by_label(app.checkbox, confirm).check().run()
    assert prepared[-1]() == expected and warning not in expected
    old_html = reports[-1]
    assert warning in old_html()
    preview = inspected("b" * 64, len(raw) + 1)
    app.run()
    assert not _by_label(app.checkbox, confirm).value
    _expired(old_html)
    _by_label(app.checkbox, confirm).check().run()
    if conflict == "size":
        html = reports[-1]()
        assert f"#1 reports {len(raw) + 1} bytes" in html
        assert "#2 reports" not in html and "report.xml" not in html
        assert "All mapped CI tests reported a pass" not in html
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    _assert_note_evidence(app, state, [expected.encode()])
    assert any(warning in t for t in _final_acceptance_panel_text(app))
    _expired(prepared[-1])
    assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_changed_report_retires_duplicate_warning_and_keeps_session_draft(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=False)
    original = record.read_bytes()
    attempts = [
        _junit_attempt(state.bundle, n, '<testcase name="export"/>') for n in (1, 2)
    ]
    prepared = prepare_ci_inputs(state.bundle, *attempts, expected_tests=_all_mappings(*attempts))
    _upload(app, prepared.combined)
    assert not any(b.key == "recheck_queue_AC-01" for b in app.button)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    runs = _by_label(app.multiselect, "Runs to check")
    runs.set_value(runs.options).run()

    def check(number, raw):
        label = f"Report for 77/attempts/{number}"
        _by_label(app.file_uploader, label).set_value(("case.xml", raw, "application/xml")).run()
        assert not app.exception

    for n, attempt in enumerate(attempts, 1):
        check(n, attempt.payload)
    assert app.button(key="recheck_queue_AC-01")
    assert not any("All mapped CI tests" in x.value for x in app.caption)
    app.button(key="add_final_acceptance_note").click().run()
    assert "identical bytes" in _historical_rechecks(app)["Next action"].item()
    app.text_area(key="final_acceptance_note").set_value("Compare both jobs")
    app.button(key="keep_acceptance_draft").click().run()
    assert app.text_area(key="final_acceptance_note").value == "Compare both jobs"
    check(2, attempts[-1].payload + b" ")
    assert "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == "Compare both jobs"
    assert not any("identical bytes" in w.value for w in app.warning)
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize("changed", ["id", "archive"])
def test_same_manifest_cannot_reuse_another_artifact_selection(monkeypatch, changed):
    from dataclasses import replace
    from types import SimpleNamespace

    from apps.web import ci_note
    from apps.web.ci_comparison import CIStatusView
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses

    state, manifest, _, previous, _ = ci_comparison_inputs()
    view = CIStatusView.from_manifest(
        state.bundle, manifest, criterion_ci_statuses(state.bundle, manifest),
        sha256(previous).hexdigest(),
    )
    original = ci_note.SelectedArchive(manifest.runs[-1].run_id, "a" * 64, 42)
    other = (
        replace(original, reported_id=43) if changed == "id"
        else replace(original, sha256="b" * 64)
    )

    def selected(item):
        return replace(view, inputs=(replace(view.inputs[0], archives=(item,)),))

    session = {"ci_note_origin": "saved"}
    monkeypatch.setattr(ci_note, "st", SimpleNamespace(session_state=session))
    context = ("saved", "demo")
    ci_note.evidence_for_note(selected(original), context=context, editing=False, available=True)
    assert session["ci_note_snapshot"].inputs[0].archives == (original,)
    assert ci_note.decision_input_fingerprint(selected(original)) != (
        ci_note.decision_input_fingerprint(selected(other))
    )
    assert ci_note.evidence_for_note(
        selected(other), context=context, editing=True, available=True,
    ) is None
    assert "ci_note_snapshot" not in session


@pytest.mark.parametrize("change", ["artifact", "xml"])
def test_reported_artifact_and_zip_stay_with_the_selected_xml_in_the_draft(
    tmp_path, monkeypatch, change,
):
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _zip_report

    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    manifests = _capture_downloads(monkeypatch, "Download prepared manifest")
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    xml = b'<testsuite name="ci"><testcase name="download"/></testsuite>'
    _zip_report(app, "Initial", {"private-report.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("private-report.xml").run()
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    _by_label(app.checkbox, "Use GitHub job summary for initial").check().run()
    url = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/1"
    summary = (
        f"PR head tested · {state.review.head_sha}\nAttempt · {url}\n"
        f"ZIP SHA-256 · {digest}\nArtifact ID · 4567321\n"
        f"JUnit XML SHA-256 · {sha256(xml).hexdigest()}"
    )
    _by_label(app.text_area, "Initial job summary").set_value(summary).run()
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(links.options).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    output = manifests[-1]()
    app.button(key="add_final_acceptance_note").click().run()
    picker = _by_label(app.selectbox, "Trace a test in this draft")
    picker.select(picker.options[0])
    app.text_area(key="final_acceptance_note").set_value("Check the original archive.")
    app.button(key="keep_acceptance_draft").click().run()
    assert not app.exception
    for column in ("Cited attempt", "Traced attempt"):
        rows, = [frame.value for frame in app.dataframe if column in frame.value]
        assert rows[column].item() == "77/attempts/1"
        assert rows["ZIP SHA-256"].item() == digest
        assert rows["Reported artifact ID"].item() == "#4567321"
        assert rows["Job summary XML"].item() == "Original XML matches"
        assert rows["Report SHA-256"].item() == sha256(xml).hexdigest()
        assert "private-report.xml" not in rows.to_string()
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value
    for value in (digest, "4567321", "private-report.xml"):
        assert value not in draft and value not in output
    revised = summary.replace("4567321", "4567322") if change == "artifact" else (
        summary.rsplit("\n", 1)[0]
    )
    _by_label(app.text_area, "Initial job summary").set_value(revised).run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_note_identifies_reused_report_bytes_without_claiming_a_second_execution(
    tmp_path, monkeypatch, revoke,
):
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _upload

    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    original = record.read_bytes()
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    xml = b'<testsuite name="ci"><testcase name="download"/></testsuite>'
    for label, job in (("Initial", "41"), ("Rerun", "42")):
        if label == "Rerun":
            _by_label(app.checkbox, "Include a targeted").check().run()
        _upload(app, label + " results", job + ".xml", xml)
        url = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/1/job/{job}"
        _by_label(app.text_input, label + " HTTPS").set_value(url)
        _by_label(app.text_input, label + " run ID").set_value("77")
        _by_label(app.number_input, label + " attempt number").set_value(1)
        _by_label(app.text_input, label + " tested commit").set_value(state.review.head_sha).run()
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(links.options).run()
    warning, = [w.value for w in app.warning if "identical bytes" in w.value]
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert app.button(key="recheck_queue_AC-01")
    app.button(key="add_final_acceptance_note").click().run()
    assert warning in _historical_rechecks(app)["Next action"].item()
    assert not app.exception
    panel = _final_acceptance_panel_text(app)
    assert warning in panel
    assert all(f"77/attempts/1/job/{job}" in warning for job in ("41", "42"))
    assert any("Check the identical reports" in line for line in panel)
    assert not any("Check the ZIP source" in line for line in panel)
    def report_rows(column):
        rows, = [f.value for f in app.dataframe if column in f.value]
        # The previous manifest repeats job 41. Current checks cannot attest to that file.
        assert rows["Input"].tolist() == ["Previous", "Current", "Current"]
        assert rows["Checked report"].tolist() == ["Manifest only", "JUnit XML", "JUnit XML"]
        assert rows["Report SHA-256"].tolist() == ["", *[sha256(xml).hexdigest()] * 2]

    report_rows("Cited attempt")
    picker = _by_label(app.selectbox, "Trace a test in this draft")
    picker.select(picker.options[0])
    app.text_area(key="final_acceptance_note").set_value("Inspect both jobs.")
    app.button(key="keep_acceptance_draft").click().run()
    report_rows("Traced attempt")
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value
    assert draft.startswith("Inspect both jobs.") and sha256(xml).hexdigest() not in draft
    assert warning in _final_acceptance_panel_text(app)
    _by_label(app.checkbox, _CONFIRM).uncheck().run()
    assert "ci_note_snapshot" not in app.session_state
    assert warning not in _final_acceptance_panel_text(app)
    assert not any("Checked report" in frame.value for frame in app.dataframe)
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize("pair", [False, True])
def test_corrected_prepared_inputs_refresh_only_on_request_without_unlocking_downloads(
    tmp_path, monkeypatch, pair,
):
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _upload

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=pair)
    before = record.read_bytes()
    files = _capture_downloads(monkeypatch, "Download prepared manifest")
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _upload(app, "Initial results", "first.json", payload)
    label = "Initial results"
    if pair:
        _by_label(app.checkbox, "Include a targeted").check().run()
        label = "Rerun results"
        payload = payload.replace(b"private_job_id", b"retry").replace(b"private-run", b"retry")
        _upload(app, label, "second.json", payload)
    _by_label(app.checkbox, _CONFIRM).check().run()
    previous = files[-1]
    old_digest = sha256(previous().encode()).hexdigest()
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Keep my reasoning.")
    app.button(key="insert_ci_note_reference").click().run()
    draft = app.text_area(key="final_acceptance_note").value
    assert old_digest in draft
    refresh = "Refresh CI evidence for this draft"
    _upload(app, label, "corrected.json", payload.replace(b"passed", b"failed"))
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert not any(b.label == refresh for b in app.button)
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert not any("Download CI" in b.label for b in app.download_button)
    _by_label(app.button, refresh).click().run()
    assert not app.exception
    current = app.session_state["ci_note_snapshot"]
    assert current.refreshed and len(current.inputs) == (2 if pair else 1)
    assert current.inputs[-1].digest != old_digest
    assert current.inputs[-1].criteria[0].status == ("unknown" if pair else "failed")
    rows, = [f.value for f in app.dataframe if "Cited attempt" in f.value]
    assert rows["Checked report"].iloc[-1] == "JSON"
    corrected = payload.replace(b"passed", b"failed")
    assert rows["Report SHA-256"].iloc[-1] == sha256(corrected).hexdigest()
    assert sha256(payload).hexdigest() not in rows["Report SHA-256"].tolist()
    assert app.text_area(key="final_acceptance_note").value == draft
    assert any("earlier inputs" in t for t in _final_acceptance_panel_text(app))
    assert not any("Download CI" in b.label for b in app.download_button)
    assert files == [previous]
    _expired(previous)
    _by_label(app.checkbox, _CONFIRM).uncheck().run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def _saved_zip_pair(first):
    from io import BytesIO
    from zipfile import ZipFile

    second = first.replace(b"private_job_id", b"retry").replace(b"private-run", b"retry")
    payload = json.loads(first)
    payload["runs"].extend(json.loads(second)["runs"])
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("private-a.json", first)
        archive.writestr("private-b.json", second)
    return json.dumps(payload).encode(), stream.getvalue(), second


def _reattach_zip_member(app, run, upload, member):
    from tests.apps.test_ci_preparation import _by_label

    _by_label(app.file_uploader, f"Report for {run}").set_value(
        ("jobs.zip", upload, "application/zip"),
    ).run()
    _by_label(app.selectbox, f"Report in ZIP for {run}").select(member).run()
    assert not app.exception and not app.error


@pytest.mark.parametrize("resume", [False, True])
def test_reused_zip_from_previous_input_never_labels_current_reports(
    tmp_path, monkeypatch, downloads, resume,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, record, current = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    previous, raw, second = _saved_zip_pair(current)
    if resume:
        pair = compare_ci_status(state.bundle, previous, current)
        _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    else:
        _upload(_enable(_upload(app, current)), previous, previous=True)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.radio, "Report input").set_value("Previous input").run()
    _by_label(app.multiselect, "Runs to check").set_value(["retry", "private_job_id"]).run()
    _reattach_zip_member(app, "retry", raw, "private-b.json")
    assert not _has_download(app)
    _reattach_zip_member(app, "private_job_id", raw, "private-a.json")
    shared = "Report rows 1, 2 share the same ZIP"
    notice, = [w.value for w in app.warning if shared in w.value]
    assert notice.startswith(shared + " in the previous input.")
    assert _has_download(app)
    for callback in [downloads[-1], *([] if resume else [snapshots[-1]])]:
        page = callback()
        assert shared not in page and "private-b.json" not in page
        assert all(sha256(payload).hexdigest() not in page for payload in (raw, second))
    old = downloads[-1]
    _by_label(app.radio, "Report input").set_value("Current input").run()
    assert not any(shared in w.value for w in app.warning)
    assert not _by_label(app.multiselect, "Runs to check").value
    _expired(old)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


@pytest.mark.parametrize("mode", ["manifest", "pair", "resume"])
def test_reattached_zip_members_preserve_local_provenance_and_recheck_decisions(
    tmp_path, monkeypatch, downloads, mode,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.apps.test_ci_preparation import _by_label

    app, _, state, record, first = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    current, raw, second = _saved_zip_pair(first)
    digest = sha256(raw).hexdigest()
    if mode == "resume":
        pair = compare_ci_status(state.bundle, first, current)
        _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    else:
        _upload(app, current)
        if mode == "pair":
            _upload(_enable(app), first, previous=True)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["retry", "private_job_id"]).run()
    if mode == "manifest":
        _by_label(app.file_uploader, "Report for retry").set_value(
            ("jobs.zip", raw, "application/zip"),
        ).run()
        _by_label(app.text_input, "Prior report SHA-256 for retry").set_value(
            sha256(second).hexdigest().upper(),
        ).run()
        picker = _by_label(app.selectbox, "Report in ZIP for retry")
        assert picker.value is None and any(t.value == "private-b.json" for t in app.text)
        assert "private-a.json" in picker.options and not _has_download(app)
        _by_label(app.text_input, "Prior ZIP SHA-256 for retry").set_value("0" * 64).run()
        assert not any(t.value == "private-b.json" for t in app.text)
        _by_label(app.text_input, "Prior ZIP SHA-256 for retry").set_value("").run()
        _by_label(app.selectbox, "Report in ZIP for retry").select("private-b.json").run()
    else:
        _reattach_zip_member(app, "retry", raw, "private-b.json")
    assert not _has_download(app)
    _reattach_zip_member(app, "private_job_id", raw, "private-a.json")
    warning = "Report rows 1, 2 share the same ZIP"
    assert any(warning in w.value for w in app.warning)
    assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
    assert app.button(key="recheck_queue_AC-01")
    if mode != "manifest":
        _by_label(app.checkbox, "Group test results by requirement").check().run()
        assert "ZIP source for report rows 1, 2" in downloads[-1]()
    callbacks = [group[-1] for group in (snapshots, downloads) if group]
    assert len(callbacks) == (2 if mode == "pair" else 1)
    for callback in callbacks:
        page = callback()
        assert warning in page
        assert digest not in page and "private-a.json" not in page and "jobs.zip" not in page
    if mode == "manifest":
        _by_label(app.file_uploader, "Report for retry").set_value(
            ("retry.json", second, "application/json"),
        ).run()
        assert not app.exception and warning not in snapshots[-1]()
        assert not any(warning in w.value for w in app.warning)
        assert not any(b.key == "recheck_queue_AC-01" for b in app.button)
    else:
        app.button(key="add_final_acceptance_note").click().run()
        assert not app.exception
        assert any(warning in line for line in _final_acceptance_panel_text(app))
        saved, checked = app.session_state["ci_note_snapshot"].inputs
        assert not saved.archives
        assert [a.sha256 for a in checked.archives] == [digest, digest]
    for callback in callbacks:
        _expired(callback)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def test_separate_reports_from_the_same_zip_stay_flagged_until_the_source_changes(
    tmp_path, monkeypatch,
):
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _upload, _zip_report

    app, _, state, record, first = _reference_review(tmp_path, monkeypatch, revoke=False)
    original = record.read_bytes()
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    files = _capture_downloads(monkeypatch, "Download prepared manifest")
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    second = first.replace(b"private_job_id", b"retry").replace(b"private-run", b"retry")
    _zip_report(app, "Initial", {"private-a.json": first, "private-b.json": second})
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    _by_label(app.selectbox, "Initial report in ZIP").select("private-a.json").run()
    _by_label(app.checkbox, "Include a targeted").check().run()
    _by_label(app.file_uploader, "Rerun results").set_value(
        ("renamed.zip", raw, "application/zip"),
    ).run()
    _by_label(app.selectbox, "Rerun report in ZIP").select("private-b.json").run()
    assert not app.exception and not app.error
    warning, = [w.value for w in app.warning if "Report rows 1, 2 share the same ZIP" in w.value]
    assert "private-" not in warning and "renamed.zip" not in warning
    assert not files and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
    assert any("ZIP source needs review" in w.value for w in app.warning)
    assert app.button(key="recheck_queue_AC-01")
    rechecks, = [d.value for d in app.dataframe if "Decision to recheck" in d.value]
    assert rechecks["Requirement"].tolist() == ["AC-01"]
    assert "ZIP source for report rows 1, 2" in rechecks["Next action"].item()
    _by_label(app.checkbox, "Group test results by requirement").check().run()
    output = files[-1]
    download = html[-1]
    handoff = download()
    assert warning in handoff and rechecks["Next action"].item() in handoff
    assert "1 prior acceptances or verifications to recheck" in handoff
    assert "GitHub metadata inspected" not in handoff
    assert "All mapped current tests report a pass" not in handoff
    for private in ("private-a.json", "private-b.json", "renamed.zip", sha256(raw).hexdigest()):
        assert private not in handoff
    assert sha256(raw).hexdigest() not in output() and "private-a.json" not in output()
    app.button(key="add_final_acceptance_note").click().run()
    assert warning in _final_acceptance_panel_text(app)
    assert _historical_rechecks(app).equals(rechecks)
    assert any("Check the ZIP source" in line for line in _final_acceptance_panel_text(app))
    draft = "Check the two jobs."
    app.text_area(key="final_acceptance_note").set_value(draft)
    _upload(app, "Rerun results", "second.json", second)
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert "ci_note_snapshot" not in app.session_state
    assert warning not in _final_acceptance_panel_text(app)
    assert not any("ZIP source needs review" in w.value for w in app.warning)
    _expired(output)
    _expired(download)
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_conflicting_listing_follows_only_a_zip_citing_the_inspected_run(tmp_path, monkeypatch):
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _zip_report
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    output = _capture_downloads(monkeypatch, "Download CI snapshot")
    manifests = _capture_downloads(monkeypatch, "Download prepared manifest")
    conflict = _inspect_artifacts({"name": "rejected-name", "workflow_run": {"id": 78}})
    assert conflict.artifact_conflict and conflict.files is None
    run = conflict.attempt
    conflict = conflict.model_copy(update={"attempt": run.model_copy(update={
        "head_sha": state.review.head_sha,
        "repository": run.repository.model_copy(update={"full_name": state.review.repository}),
    })})
    unavailable = conflict.model_copy(update={"artifact_conflict": False})
    preview = conflict
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    xml = b'<testsuite name="ci"><testcase name="download"/></testsuite>'
    _by_label(app.file_uploader, "Initial results").set_value(
        ("results.xml", xml, "application/xml"),
    ).run()

    def can_copy():
        assert not app.exception
        return any(b.label.startswith("Copy run 77 ") for b in app.button)

    assert can_copy()
    _zip_report(app, "Initial", {"report.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("report.xml").run()
    assert not can_copy()
    warning = "Conflicting artifact metadata for GitHub run 77"
    url = f"https://github.com/{state.review.repository}/actions/runs"
    _by_label(app.text_input, "Initial HTTPS attempt URL").set_value(f"{url}/79/attempts/2").run()
    assert not any(warning in w.value for w in app.warning)
    _by_label(app.text_input, "Initial HTTPS attempt URL").set_value(f"{url}/77/attempts/2").run()
    assert any(warning in w.value for w in app.warning)
    preview = unavailable
    app.run()
    assert can_copy() and not any(warning in w.value for w in app.warning)
    next(b for b in app.button if b.label.startswith("Copy run 77 ")).click().run()
    _by_label(app.text_input, "Initial tested commit").set_value(state.review.head_sha).run()
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(links.options).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    download = output[-1]
    assert warning not in download()
    plain = manifests[-1]()
    preview = conflict
    app.run()
    assert not can_copy() and not _by_label(app.checkbox, _CONFIRM).value
    _expired(download)
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert warning in output[-1]() and "rejected-name" not in output[-1]()
    assert manifests[-1]() == plain and warning not in plain
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [plain.encode()])
    assert warning in "\n".join(_final_acceptance_panel_text(app))
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize(("revoke", "digest_available"), [(False, True), (True, False)])
def test_merge_hint_stays_with_the_inspected_zip_across_decision_handoffs(
    tmp_path, monkeypatch, revoke, digest_available,
):
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _zip_report
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, _ = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    output = _capture_downloads(monkeypatch, "Download CI snapshot")
    manifests = _capture_downloads(monkeypatch, "Download prepared manifest")
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    xml = b'<testsuite name="ci"><testcase name="download"/></testsuite>'
    _zip_report(app, "Initial", {"private-report.xml": xml})
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    merge = "d" * 40
    assert state.review.head_sha != merge
    inspected = _inspect_artifacts({
        "digest": "sha256:" + digest if digest_available else None,
        "size_in_bytes": len(raw), "name": f"private-name-{merge}-2",
    })
    run = inspected.attempt
    preview = inspected.model_copy(update={
        "test_merge_sha": merge, "attempt": run.model_copy(update={
            "head_sha": state.review.head_sha,
            "repository": run.repository.model_copy(update={"full_name": state.review.repository}),
        }),
    })
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.selectbox, "Initial report in ZIP").select("private-report.xml").run()
    _by_label(app.checkbox, "Use GitHub job summary for initial").check().run()
    url = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/2"
    summary = (
        f"PR head tested · {state.review.head_sha}\nAttempt · {url}\n"
        f"ZIP SHA-256 · {digest}\nArtifact ID · 1\nJUnit XML SHA-256 · {sha256(xml).hexdigest()}"
    )
    _by_label(app.text_area, "Initial job summary").set_value(summary).run()
    links = _by_label(app.multiselect, "Tests for AC-01")
    links.set_value(links.options).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    html, plain = output[-1](), manifests[-1]()
    old_download = output[-1]
    original_preview = preview
    if not digest_available:
        assert "no digest for that ID" in html
        changed = preview.model_dump()
        changed["files"]["artifacts"][0]["workflow_run"] = {"repository_id": 123}
        preview = type(preview).model_validate(changed)
        app.run()
        assert not _by_label(app.checkbox, _CONFIRM).value
        _expired(old_download)
        _by_label(app.checkbox, _CONFIRM).check().run()
        old_download = output[-1]
    preview = preview.model_copy(update={"test_merge_sha": None})
    app.run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert not any(merge in w.value for w in app.warning)
    _expired(old_download)
    preview = original_preview
    app.run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert output[-1]() == html and manifests[-1]() == plain
    assert merge in html and "test merge SHA" in html and digest in html
    assert merge not in plain and digest not in plain and state.review.head_sha in plain
    assert ("ZIP bytes match #1" in html) == digest_available
    assert "private-name" not in html and "private-report.xml" not in html
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [plain.encode()])
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert merge in panel and "test merge SHA" in panel
    assert "ZIP source for report row 1" in _historical_rechecks(app)["Next action"].item()
    _expired(output[-1])
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_shared_zip_digest_needs_source_review_in_html_and_the_decision_draft(
    tmp_path, monkeypatch,
):
    from tests.apps.test_ci_preparation import _by_label, _zip_report
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    output = _capture_downloads(monkeypatch, "Download CI snapshot")
    plain = _capture_downloads(monkeypatch, "Download prepared manifest")
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _zip_report(app, "Initial", {"local/report.json": payload})
    raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
    digest = sha256(raw).hexdigest()
    artifact = {"digest": "sha256:" + digest, "size_in_bytes": len(raw)}
    preview = _inspect_artifacts(
        {**artifact, "name": "junit-77-attempt-2"}, {**artifact, "expired": True},
        {**artifact, "name": "other-private-name"},
    )
    run = preview.attempt
    preview = preview.model_copy(update={"attempt": run.model_copy(update={
        "head_sha": state.review.head_sha,
        "repository": run.repository.model_copy(update={"full_name": state.review.repository}),
    })})
    monkeypatch.setattr(
        "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
    )
    _by_label(app.selectbox, "Initial report in ZIP").select("local/report.json").run()
    warning = "ZIP bytes match #1, #3 from GitHub run 77. Multiple live artifacts"
    assert any(warning in w.value for w in app.warning)
    assert not any("ZIP bytes match" in w.value for w in app.success)
    _by_label(app.checkbox, "I confirm the tested commit").check().run()
    assert not app.exception
    html = output[-1]()
    assert warning in html and digest in html and "ZIP source needs review" in html
    assert "other-private-name" not in html and "local/report.json" not in html
    saved_manifest = plain[-1]().encode()
    assert digest.encode() not in saved_manifest and warning.encode() not in saved_manifest
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [saved_manifest])
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert warning in panel and "Check the ZIP source" in panel
    assert "ZIP source for report row 1" in _historical_rechecks(app)["Next action"].item()
    runs, = [d.value for d in app.dataframe if "Cited attempt" in d.value]
    assert runs["ZIP SHA-256"].item() == digest
    assert runs["Reported artifact ID"].item() == ""  # Neither matching ID was asserted.
    _expired(output[-1])
    assert record.read_bytes() == before


@pytest.mark.parametrize("matched_zip", [False, True])
def test_note_keeps_only_the_confirmed_prepared_attempt(tmp_path, monkeypatch, matched_zip):
    _, state = saved_comparison_states(final_acceptance_context=True)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    next(t for t in app.toggle if t.label.startswith("Prepare CI results")).set_value(True).run()
    manifest = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["download"]},
        "runs": [{"run_id": "42", "head_sha": state.review.head_sha,
                  "source_url": "https://ci.example.org/42",
                  "outcomes": {"download": "passed"}}],
    }).encode()
    if matched_zip:
        from tests.apps.test_ci_preparation import _by_label, _zip_report
        from tests.github.test_actions_discovery import _inspect_artifacts

        _zip_report(app, "Initial", {"initial.json": manifest})
        raw = _by_label(app.file_uploader, "Initial results").value.getvalue()
        preview = _inspect_artifacts({
            "digest": "sha256:" + sha256(raw).hexdigest(), "name": "junit-77-attempt-1",
            "size_in_bytes": len(raw),
        })
        monkeypatch.setattr(
            "apps.web.ci_preparation.render_ci_discovery", lambda *args, **kwargs: preview,
        )
        _by_label(app.selectbox, "Initial report in ZIP").select("initial.json").run()
        assert "ci_archive_confirmation" in app.session_state
    else:
        next(u for u in app.file_uploader if u.label == "Initial results").upload(
            "initial.json", manifest, "application/json",
        ).run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    confirm = "I confirm the tested commit"
    next(c for c in app.checkbox if c.label.startswith(confirm)).check().run()
    payload = prepared[-1]().encode()
    conflict = "suggests run 77, attempt 1"
    assert any(conflict in w.value for w in app.warning) == matched_zip
    assert conflict.encode() not in payload and b"junit-77" not in payload
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    panel = "\n".join(_final_acceptance_panel_text(app))
    assert (conflict in panel) == matched_zip
    if matched_zip:
        assert "Initial · ZIP bytes match #1 from GitHub run 77" in panel
        assert "You inspected run 77, attempt 2" in panel
        assert "junit-77-attempt-1" not in panel
        assert "Check the ZIP source" in panel
    _expired(prepared[-1])
    next(c for c in app.checkbox if c.label.startswith(confirm)).uncheck().run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert not any(conflict in t for t in _final_acceptance_panel_text(app))
    if matched_zip:
        _by_label(app.checkbox, confirm).check().run()
        assert not any(b.label.startswith("Refresh CI evidence") for b in app.button)
        assert "ci_note_snapshot" not in app.session_state
        _by_label(app.checkbox, confirm).uncheck().run()
    assert record.read_bytes() == before

    app.button(key="clear_final_acceptance_note").click().run()
    next(c for c in app.checkbox if c.label.startswith(confirm)).check().run()
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    guard = app.session_state["source_authority_guard"]
    guard.block(state)
    app.run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert app.button(key="record_final_acceptance").disabled
    guard.restore(state)
    app.run()
    assert "ci_note_snapshot" not in app.session_state
    assert not any("Historical CI evidence" in t for t in _final_acceptance_panel_text(app))
    assert record.read_bytes() == before


def test_dashboard_keeps_the_earlier_failure_visible_until_comparison_is_removed(
    workbench, monkeypatch,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    current = json.loads(previous)
    current["runs"] = [{
        "run_id": "B-replacement", "head_sha": state.review.head_sha,
        "source_url": "https://ci.example.org/retry",
        "outcomes": {"category_filter": "passed", "row_entitlement": "passed",
                     "csv_header": "passed"},
    }]
    payload = json.dumps(current).encode()
    app = _upload(app, payload)
    all_pass = "All mapped CI tests reported a pass for this commit."
    assert any(c.value == all_pass for c in app.caption)

    def dashboard_warnings():
        return [w.value for w in app.warning if "conflicting pass" in w.value]

    assert not dashboard_warnings()
    app = _upload(_enable(app), previous, previous=True)
    assert len(dashboard_warnings()) == 1
    assert dashboard_warnings()[0].startswith("1 test has")
    label = "[Supplied CI tests](#verification) · Current input"
    assert any(label in m.value for m in app.markdown)
    assert not any(c.value == all_pass for c in app.caption)
    assert any("Conflicting reports affect AC-01" in w.value for w in app.warning)
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    assert len(dashboard_warnings()) == 1
    assert dashboard_warnings()[0].startswith("1 test has")
    upload, = [item for item in app.file_uploader if item.label == _RESUME_FILE_UPLOAD]
    app = upload.set_value(None).run()
    assert not app.exception and not dashboard_warnings()
    assert record.read_bytes() == original


def test_missing_retest_inspection_tracks_the_selected_mapping_without_editing(
    workbench, downloads,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    current = json.loads(previous)
    del current["expected_tests"]["AC-01"]
    current["expected_tests"]["AC-02"].append("category_filter")
    current["runs"] = [current["runs"][-1]]
    run, = current["runs"]
    run.update(run_id="retry", source_url="https://ci.example.invalid/job/retry", outcomes={
        "category_filter": "skipped", "csv_header": "failed",
    })
    app = _upload(_enable(_upload(app, json.dumps(current).encode())), previous, previous=True)
    active = app.session_state["selected_criterion"]
    original_download = downloads[-1]
    digest = sha256(original_download().encode()).hexdigest()

    def choose(label):
        return next(s for s in app.selectbox if s.label == label)

    test = choose("Inspect earlier failing test")
    assert test.options == ["category_filter"] and test.value is None
    test.select("category_filter").run()
    assert not app.exception
    assert choose("Inspect disputed test").options == ["csv_header"]
    criterion = choose("Requirement to recheck")
    assert criterion.options == ["AC-01", "AC-02"]
    assert any(t.value == "Previous · AC-01 #1" for t in app.text)
    assert any(t.value == "Current · Not mapped to AC-01" for t in app.text)
    criterion.select("AC-02").run()
    assert not app.exception
    panel = _panel(app)
    texts = [t.value for t in panel.get("text")]
    assert "Previous · Not mapped to AC-02" in texts and "Current · AC-02 #2" in texts
    assert f"AC-02 · {state.bundle.criteria[1].text}" in texts
    table, = [d.value for d in panel.get("dataframe") if "Retest evidence" in d.value]
    assert table["Retest evidence"].tolist() == ["Failed", "Explicitly skipped"]
    assert table["Run"].tolist() == ["B", "retry"]
    assert table["Source"].tolist()[-1] == run["source_url"]
    assert table["Reported commit"].tolist() == [state.review.head_sha] * 2
    assert app.session_state["selected_criterion"] == active
    assert sha256(downloads[-1]().encode()).hexdigest() == digest
    run["outcomes"] = {"csv_header": "failed"}
    app = _upload(app, json.dumps(current).encode())
    _expired(original_download)
    assert not app.exception and choose("Inspect earlier failing test").value is None
    assert not any("Retest evidence" in d.value for d in app.dataframe)
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize("removed", [True, False])
def test_dashboard_and_reopened_comparison_locate_missing_retests(workbench, monkeypatch, removed):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    current = json.loads(previous)
    if removed:
        del current["expected_tests"]["AC-01"]
        current["runs"] = [current["runs"][-1]]
    else:
        current["runs"][0]["outcomes"] = {"category_filter": "skipped"}
    current["runs"][-1]["outcomes"] = {"csv_header": "passed", "row_entitlement": "passed"}
    app = _upload(_enable(_upload(app, json.dumps(current).encode())), previous, previous=True)

    def check():
        warning = "1 earlier failure has no current pass or failure"
        assert any(warning in w.value for w in app.warning)
        assert any(
            "Earlier failures for AC-01" in m for m in _final_acceptance_panel_text(app)
        )
        assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
        table, = [d.value for d in app.dataframe if "Earlier failing test" in d.value]
        assert table.iloc[0]["Earlier failing test"] == "category_filter"
        assert table.iloc[0]["Failing runs"] == "B"
        expected = "Mapping removed" if removed else "Skipped only on a different commit"
        assert table.iloc[0]["Current evidence"] == expected
        assert table.iloc[0]["Current runs"] == ("" if removed else "A")
        assert table.iloc[0]["Previous requirements"] == "AC-01"

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    picker, = [s for s in app.selectbox if s.label == "Inspect earlier failing test"]
    picker.select("category_filter").run()
    assert not app.exception
    follow_up, = [d.value for d in app.dataframe if "Retest evidence" in d.value]
    expected = ["Failed"] if removed else ["Failed", "Other commit (Explicitly skipped)"]
    assert follow_up["Retest evidence"].tolist() == expected
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == original


def test_removed_mapping_does_not_hide_reused_links_and_unreported_attempts_at_signoff(
    tmp_path, monkeypatch,
):
    app, _, state, record, original = _reference_review(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    data = json.loads(original)
    run, = data["runs"]
    run["run_id"] = "71/attempts/1"
    data["expected_tests"]["AC-01"].append("removed_case")
    previous = json.dumps(data).encode()
    data["expected_tests"]["AC-01"].pop()
    data["runs"].append(dict(run, run_id="71/attempts/3"))
    _upload(_enable(_upload(app, json.dumps(data).encode())), previous, previous=True)

    def check(notice):
        assert "Review removed test mappings for AC-01." in notice
        assert "Run 71 reuses a source link for attempts 1, 3." in notice
        assert notice.count("Check the missing attempt reports") == 1
        assert notice.count("Supply a distinct source link") == 1

    check(" ".join(_final_acceptance_panel_text(app)))
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    check(app.session_state["ci_note_snapshot"].advisory)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_partial_mapping_loss_survives_reopening_without_changing_saved_review(
    workbench, monkeypatch, downloads,
):
    app, storage, state, payload, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    manifest = json.loads(payload)
    active = manifest["runs"][-1]
    active["outcomes"] = dict.fromkeys(active["outcomes"], "passed")
    current = json.dumps(manifest).encode()
    manifest["expected_tests"]["AC-03"].append("category_filter")
    app = _upload(_enable(_upload(app, current)), json.dumps(manifest).encode(), previous=True)

    def check():
        assert any("Review removed test mappings for AC-03." in w.value for w in app.warning)
        assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
        assert any("Review removed test mappings for AC-03." in t.value for t in app.text)
        from tests.apps.test_streamlit_app import _criterion_card

        card = _criterion_card(app, "inspect_queue_AC-03")
        assert any("CI mapping removed" in item.value for item in card.caption)
        html = downloads[-1]()
        assert "All mapped current tests report a pass" not in html
        assert "Review removed test mappings for AC-03." in html

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert record.read_bytes() == original


def test_resume_keeps_removed_mapping_visible_and_refuses_lossy_append(
    workbench, monkeypatch, downloads,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    first, last = json.loads(previous), json.loads(current)
    first["runs"].pop(0)
    last["runs"].pop(0)
    first["expected_tests"]["AC-03"].append("category_filter")
    pair = compare_ci_status(state.bundle, json.dumps(first).encode(), json.dumps(last).encode())
    saved = export_ci_continuation(pair).encode()
    app = _upload_resume_file(_resume(app), saved)
    assert not any(item.label.startswith("Append a rerun") for item in app.checkbox)
    assert any("assignments changed" in c.value for c in app.caption)
    assert "Review removed test mappings for AC-03." in downloads[-1]()
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == before


def test_resuming_cannot_drop_a_conflicting_job_from_another_checkout(workbench, monkeypatch):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    data = json.loads(previous)
    stale, active = data["runs"]
    root = f"https://github.com/{data['repository']}/actions/runs/"
    stale["source_url"] = root + "76/job/42"
    active["outcomes"] = {"category_filter": "passed", "row_entitlement": "passed"}
    app = _resume(app)
    for job in ("42", "43"):
        added = dict(active, run_id="added", source_url=root + "77/attempts/1/job/" + job,
                     outcomes={"csv_header": "passed"})
        current = json.dumps(dict(data, runs=[active, added])).encode()
        pair = compare_ci_status(state.bundle, json.dumps(data).encode(), current)
        saved = export_ci_continuation(pair).encode()
        app = _upload_resume_file(app, saved)
        blocked = job == "42"
        assert any(c.label.startswith("Append a rerun") for c in app.checkbox) != blocked
        assert any("discard a conflicting GitHub job" in c.value for c in app.caption) == blocked
        assert packages[-1]().encode() == saved
        assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_selected_requirement_links_other_skips_without_changing_the_effective_result(workbench):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    selected = app.session_state["selected_criterion"]
    data = json.loads(previous)
    old, passing = data["runs"]
    passing["outcomes"] = dict.fromkeys(passing["outcomes"], "passed")
    old["outcomes"] = {"category_filter": "skipped"}
    root = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/1/job/"
    data["runs"].extend([
        dict(passing, run_id="linux", source_url=root + "42",
             outcomes={"category_filter": "skipped"}),
        dict(passing, run_id="mac", source_url=root + "43", outcomes={"csv_header": "skipped"}),
    ])
    _upload(app, json.dumps(data).encode())

    def inspect(cid, test, extra, job):
        selector, = _panel(app).get("selectbox")
        selector.set_value(cid).run()
        assert not app.exception
        panel = _panel(app)
        table, = panel.get("dataframe")
        row = table.value.set_index("Expected test").loc[test]
        assert row["CI status"] == "Passed" and row["CI runs"] == "B"
        if extra:
            assert row["Other skipped reports"] == extra
            assert any(f"Attempt 1 · Job {job}" in t.value for t in panel.get("text"))
            assert any(root + job in m.value for m in panel.get("markdown"))
        else:
            assert "Other skipped reports" not in table.value.columns
        hidden = {"linux", "mac", "A"} - {extra}
        assert not any(
            t.value.startswith(f"CI run {name} ·") for t in panel.get("text") for name in hidden
        )

    inspect("AC-01", "category_filter", "linux", "42")
    inspect("AC-03", "csv_header", "mac", "43")
    inspect("AC-02", "row_entitlement", None, None)
    assert app.session_state["selected_criterion"] == selected
    assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_queue_rechecks_only_accepted_requirement_citing_an_incomplete_workflow(
    tmp_path, monkeypatch,
):
    from tests.apps.test_streamlit_app import _criterion_card

    state, manifest, _, _, _ = ci_comparison_inputs()
    for cid in ("AC-01", "AC-02", "AC-03"):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed review",
        ))
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    retry = manifest.runs[-1].model_copy(update={
        "run_id": "71/attempts/2", "outcomes": {"category_filter": "passed"},
    })
    unrelated = retry.model_copy(update={
        "run_id": "other", "source_url": "https://ci.example.invalid/other",
        "outcomes": {"row_entitlement": "passed", "csv_header": "passed"},
    })

    def check(attempts, issue=None):
        data = manifest.model_copy(update={"runs": [*attempts, unrelated]})
        _upload(app, data.model_dump_json().encode())
        keys = [b.key for b in app.button if (b.key or "").startswith("recheck_queue_")]
        assert keys == (["recheck_queue_AC-01"] if issue else [])
        if issue:
            card = _criterion_card(app, keys[0])
            assert any(issue in item.value and "Recheck decision" in item.value
                       for item in card.caption)
            assert any("Run 71" in item.value for item in card.text)
        assert record.read_bytes() == original
        assert app.session_state["review_state"] == state

    check([retry], "Incomplete CI attempt history")
    first = retry.model_copy(update={"run_id": "71/attempts/1"})
    check([first, retry], "Repeated CI source")
    first.source_url = "https://ci.example.invalid/first"
    check([first, retry])

    # Only the independent run supports the pass. The skipped workflow still needs review.
    unrelated.outcomes["category_filter"] = "passed"
    retry.outcomes["category_filter"] = "skipped"
    first.outcomes["category_filter"] = "skipped"
    check([retry], "Incomplete CI attempt history")
    details, = [d.value for d in app.dataframe if "Reported tests" in d.value]
    assert details["Attempt"].tolist() == ["71/attempts/2"]
    assert details["Reported tests"].tolist() == ["category_filter · Explicitly skipped · AC-01"]
    assert any("CI run 71/attempts/2" in t.value for t in _panel(app).get("text"))
    first.source_url = retry.source_url
    check([first, retry], "Repeated CI source")
    details, = [d.value for d in app.dataframe if "Reported tests" in d.value]
    assert all("reuses a source" in warning for warning in details["Check"])
    first.source_url = "https://ci.example.invalid/first"
    check([first, retry])
    assert all("Reported tests" not in d.value for d in app.dataframe)
    tests, = [d.value for d in app.dataframe if "Expected test" in d.value]
    row = tests.set_index("Expected test").loc["category_filter"]
    assert row["CI status"] == "Passed" and row["CI runs"] == "other"
    assert "2 other reports explicitly skipped this test on this commit." in row["Why"]
    check([first])
    tests, = [d.value for d in app.dataframe if "Expected test" in d.value]
    assert "1 other report explicitly skipped this test" in tests["Why"].iloc[0]
    check([])
    tests, = [d.value for d in app.dataframe if "Expected test" in d.value]
    assert "explicitly skipped" not in tests["Why"].iloc[0]


def test_job_reassigned_to_a_different_run_is_visible_after_resuming(workbench, monkeypatch):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    data = json.loads(previous)
    run = data["runs"][-1]
    run["outcomes"] = dict.fromkeys(run["outcomes"], "passed")
    root = f"https://github.com/{data['repository']}/actions/runs/"

    def payload(number):
        job = dict(run, run_id="opaque", source_url=f"{root}{number}/attempts/1/job/42")
        return json.dumps(dict(data, runs=[job])).encode()

    notice = "GitHub Actions job 42 has different source details across inputs"
    app = _upload(_enable(_upload(app, payload(77))), payload(76), previous=True)

    def check():
        assert any(notice in w.value for w in app.warning)
        assert any(notice in m for m in _final_acceptance_panel_text(app))
        table, = [d.value for d in app.dataframe if "Disputed job" in d.value]
        assert table["Disputed job"].tolist() == ["42", "42"]
        assert table["Input"].tolist() == ["Previous", "Current"]
        assert table["Report ID"].tolist() == ["opaque", "opaque"]
        assert table["Requirements"].tolist() == ["AC-01, AC-02, AC-03"] * 2
        assert table["GitHub Actions link"].tolist() == [
            "Run 76 · Attempt 1 · Job 42", "Run 77 · Attempt 1 · Job 42",
        ]
        assert app.session_state["review_state"] == state and record.read_bytes() == original

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert packages[-1]().encode() == saved


@pytest.mark.parametrize("source", ["link", "job", "opaque", "opaque_link"])
def test_reused_source_is_visible_at_acceptance_and_after_resuming(workbench, monkeypatch, source):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    data = json.loads(previous)
    run = data["runs"][-1]
    run["outcomes"] = dict.fromkeys(run["outcomes"], "passed")
    run["run_id"] = "71/attempts/1"
    run["source_url"] = "https://ci.example.org/report"
    retry = dict(run, run_id="71/attempts/2", source_url="https://CI.example.org:443/report")
    reason = "Run 71 reuses a source link for attempts 1, 2."
    if source == "opaque_link":
        run["run_id"], retry["run_id"] = "linux", "retry"
        reason = "Reports linux, retry cite the same source link."
    elif source != "link":
        root = f"https://github.com/{data['repository']}/actions/runs/71/job/42"
        run["source_url"], retry["source_url"] = root, root + "#step:2"
        reason = "GitHub Actions job 42"
        if source == "opaque":
            run["run_id"], retry["run_id"] = "initial", "rerun"
    baseline = json.dumps(dict(data, runs=[run])).encode()
    data["runs"] = [run, retry]

    def check():
        assert any(reason in w.value for w in app.warning)
        assert any("share a source link" in w.value for w in app.warning)
        assert any(reason in m for m in _final_acceptance_panel_text(app))
        assert any("distinct source link" in m for m in _final_acceptance_panel_text(app))
        assert not any("All mapped CI tests" in c.value for c in app.caption)

    app = _upload(app, json.dumps(data).encode())
    check()
    app = _upload(_enable(app), baseline, previous=True)
    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == original


def test_previous_reused_source_is_historical_in_reopened_comparison_and_note(
    workbench, monkeypatch,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    data = json.loads(previous)
    first = data["runs"][-1]
    first.update(run_id="71/attempts/1", source_url="https://ci.example.org/71/1",
                 outcomes=dict.fromkeys(first["outcomes"], "passed"))
    retry = dict(first, run_id="71/attempts/2")
    data["runs"] = [first, retry]
    baseline = json.dumps(data).encode()
    retry["source_url"] = "https://ci.example.org/71/2"
    app = _upload(app, json.dumps(data).encode())
    app = _upload(_enable(app), baseline, previous=True)
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    notice = "Previous input · Run 71 reuses a source link for attempts 1, 2."
    assert any(notice in info.value for info in app.info)
    assert not any("share a source link" in w.value for w in app.warning)
    snapshot = app.session_state["ci_note_snapshot"]
    assert notice in snapshot.notices
    assert all(not r.reused_source and notice in r.next_action for r in snapshot.reviews)
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == original


def test_ambiguous_attempt_keeps_the_workbench_in_review_until_a_direct_link_arrives(workbench):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    data = json.loads(previous)
    run = data["runs"][-1]
    run["outcomes"] = dict.fromkeys(run["outcomes"], "passed")
    root = f"https://github.com/{data['repository']}/actions/runs/71/attempts/"
    run.update(run_id="linux", source_url=root + "1/job/41")
    retry = dict(run, run_id="retry", source_url=root + "2/%2e%2e/1/job/41")
    data["runs"] = [run, retry]
    notice = "Use a direct source link for retry"
    app = _upload(app, json.dumps(data).encode())
    assert any(notice in w.value for w in app.warning)
    assert not any("All mapped CI tests" in c.value for c in app.caption)
    assert not any("Run 71 · Attempt 2" in t.value for t in app.text)
    retry["source_url"] = root + "2/job/42"
    app = _upload(app, json.dumps(data).encode())
    assert not app.exception and not any(notice in w.value for w in app.warning)
    assert any("Run 71 · Attempt 2 · Job 42" in t.value for t in app.text)
    assert any("All mapped CI tests" in c.value for c in app.caption)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_dashboard_keeps_attempt_gap_through_reopening_and_clears_it_on_replacement(
    workbench, monkeypatch,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    data = json.loads(previous)
    run = data["runs"][-1]
    data["runs"] = [run]
    run["outcomes"] = dict.fromkeys(run["outcomes"], "passed")
    run["run_id"] = "71/attempts/1"
    complete = json.dumps(data).encode()
    empty = dict(run, run_id="71/attempts/2", outcomes={}, source_url="https://ci.example.invalid/2")
    app = _upload(app, json.dumps(dict(data, runs=[run, empty])).encode())
    assert any("no reported results for attempt 2" in w.value for w in app.warning)
    assert not any("All mapped CI tests" in c.value for c in app.caption)
    assert any("missing results" in m for m in _final_acceptance_panel_text(app))
    run["run_id"] = "71/attempts/3"
    warning = "CI attempt history is incomplete."

    def check():
        assert sum(w.value.startswith(warning) for w in app.warning) == 1
        assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
        assert any("Run 71 is missing attempts 1 through 2" in w.value for w in app.warning)

    app = _upload(app, json.dumps(data).encode())
    check()
    app = _upload(_enable(app), complete, previous=True)
    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    uploader, = [item for item in app.file_uploader if item.label == _RESUME_FILE_UPLOAD]
    app = uploader.set_value(None).run()
    assert not app.exception and not any(w.value.startswith(warning) for w in app.warning)
    assert record.read_bytes() == original


def test_replacing_history_does_not_clear_missing_attempt_guidance(workbench, downloads):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    source = json.loads(previous)
    run = source["runs"][-1]

    def attempts(*numbers):
        source["runs"] = [
            dict(run, run_id=f"job-{n}", outcomes=dict.fromkeys(run["outcomes"], "passed"),
                 source_url=f"https://github.com/constructed/export/actions/runs/9/attempts/{n}")
            for n in numbers
        ]
        return json.dumps(source).encode()

    app = _upload(_enable(_upload(app, attempts(1))), attempts(1, 3), previous=True)
    notice = "The earlier gaps remain unconfirmed"
    assert any(notice in line for line in _final_acceptance_panel_text(app))
    assert notice in downloads[-1]()
    assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)

    app = _upload(app, attempts(1, 2, 3))
    filled = "The current input fills the earlier gaps"
    assert any(filled in item.value for item in app.text)
    assert filled in downloads[-1]()
    assert not any(notice in line for line in _final_acceptance_panel_text(app))
    assert any("All mapped CI tests reported a pass" in c.value for c in app.caption)
    assert record.read_bytes() == before


@pytest.mark.parametrize("loss", ["absent", "partial", "skip", "unversioned-job"])
def test_lost_attempt_results_stay_visible_after_reopening(
    workbench, monkeypatch, downloads, loss,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    source = json.loads(previous)
    active = source["runs"][-1]
    root = "https://github.com/constructed/export/actions/runs/77/attempts/"
    one = dict(active, run_id="initial", source_url=root + "1",
               outcomes=dict.fromkeys(active["outcomes"], "passed"))
    two = dict(active, run_id="retry", source_url=root + "2", outcomes={"csv_header": "skipped"})
    current = [one]
    notice = "Run 77 attempt 2 (retry) is absent from the current input."
    if loss == "skip":
        two["outcomes"] = {"csv_header": "passed"}
        current.append(dict(two, outcomes={"csv_header": "skipped"}))
        notice = "Run 77 attempt 2 (retry) now reports only a skip for csv_header."
    elif loss == "unversioned-job":
        two["source_url"] = "https://github.com/constructed/export/actions/runs/78/job/41"
        two["outcomes"] = {"csv_header": "passed", "category_filter": "passed"}
        current.append(dict(two, run_id="trimmed", outcomes={"category_filter": "passed"}))
        notice = "Run 78 job 41 (retry) no longer reports csv_header."
    elif loss == "partial":
        two["outcomes"]["category_filter"] = "passed"
        current.append(dict(two, outcomes={"category_filter": "passed"}))
        notice = "Run 77 attempt 2 (retry) no longer reports csv_header."
    before = json.dumps(dict(source, runs=[one, two])).encode()
    after = json.dumps(dict(source, runs=current)).encode()
    app = _upload(_enable(_upload(app, after)), before, previous=True)

    def check():
        assert any(notice in item.value for item in app.warning)
        assert any("missing results" in line for line in _final_acceptance_panel_text(app))
        assert not any("All mapped CI tests" in item.value for item in app.caption)
        assert notice in downloads[-1]()

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == original


def test_inspect_disputed_junit_source_and_mapped_attempts_without_changing_review(
    tmp_path, monkeypatch, downloads,
):
    from tests.apps.test_streamlit_app import _criterion_card
    from tests.reviews.test_junit_suggestions import case, declaration_review

    state = declaration_review(shared=True)
    review = state.review
    match, other = case("test_category_filter"), case("test_z")
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = _reopen(AppTest.from_file(str(APP_PATH), default_timeout=30).run(), review.review_id)

    def report(run, status):
        return json.dumps({
            "schema_version": "criterion-ci-status-v1", "repository": review.repository,
            "pr_number": review.pr_number,
            "criteria_sha256": review.criteria_source_provenance.normalized_criteria_sha256,
            "expected_tests": {"AC-01": [match, other]},
            "runs": [{"run_id": run, "head_sha": review.head_sha,
                      "source_url": f"https://ci.example.invalid/{run}",
                      "outcomes": {match: status, other: status}}],
        }).encode()

    app = _enable(_upload(app, report("second", "failed")))
    app = _upload(app, report("first", "passed"), previous=True)
    active = app.session_state["selected_criterion"]
    before = downloads[-1]()
    panel = _panel(app)
    assert sum("hidden_admin_marker" in c.value for c in panel.get("code")) == 1
    assert any("Matching locations on the reviewed commit · 2" in c.value
               and "normalized" in c.value for c in panel.get("caption"))
    for cid in ("AC-01", "AC-02"):
        assert sum(f"Cited for {cid}" in t.value for t in panel.get("text")) == 2
    picker, = (s for s in app.selectbox if s.label == "Inspect disputed test")
    picker.select(other).run()
    assert not any("hidden_admin_marker" in c.value for c in _panel(app).get("code"))
    key = "inspect_queue_AC-01"
    _criterion_card(app, key).toggle[0].set_value(True).run()
    picker, = _criterion_card(app, key).selectbox
    assert picker.options == [match] and picker.value is None
    picker.select(match).run()
    assert not app.exception
    assert any("hidden_admin_marker" in c.value for c in _criterion_card(app, key).code)
    assert downloads[-1]() == before and record.read_bytes() == original
    assert app.session_state["selected_criterion"] == active
    assert app.session_state["review_state"] == state
    app = _upload(app, None, previous=True)
    assert not _criterion_card(app, key).code


def test_conflict_inspection_shows_only_matching_local_decisions_in_record_order(
    tmp_path, monkeypatch, downloads,
):
    state, _, _, previous, current = ci_comparison_inputs()
    for cid, decision, comment in (
        ("AC-03", HumanDecision.CHANGE_REQUIRED, "<b>Local earlier note</b>"),
        ("AC-02", HumanDecision.ACCEPTED, "Unrelated reviewer decision"),
        ("AC-03", HumanDecision.ACCEPTED_EXCEPTION, "Local exception rationale EV-AC-03-99"),
    ):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=decision, comment=comment, reviewer="Private reviewer",
        ))
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    manifest = json.loads(previous)
    assert manifest["runs"][1]["head_sha"] == state.review.head_sha
    manifest["runs"][1]["outcomes"]["csv_header"] = "failed"
    active = app.session_state["selected_criterion"]
    app = _enable(_upload(app, current))
    app = _upload(app, json.dumps(manifest).encode(), previous=True)
    assert not app.exception
    panel = _panel(app)
    text = "\n".join(t.value for t in panel.get("text"))
    assert "Event 1 · Superseded" in text and "Event 3 · Current" in text
    assert "Changes since event 1 · change_required → accepted_exception" in text
    assert text.index("<b>Local earlier note</b>") < text.index("Local exception rationale")
    assert "Unrelated reviewer decision" not in text
    assert "Candidate IDs absent from current findings · EV-AC-03-99" in text
    follow_up, = [t.value for t in panel.get("dataframe") if "Decision to recheck" in t.value]
    assert follow_up["Requirement"].tolist() == ["AC-02", "AC-03"]
    assert follow_up["Decision to recheck"].tolist() == ["Accepted", "Accepted exception"]
    assert follow_up["Previous input"].tolist() == ["Explicitly skipped", "Failed"]
    assert follow_up["Current input"].tolist() == ["Failed", "Passed"]
    assert follow_up["Test changes"].tolist() == [
        "row_entitlement · Explicitly skipped → Failed", "csv_header · Failed → Passed",
    ]
    links = " ".join(m.value for m in panel.get("markdown"))
    for cid in ["AC-02", "AC-03"]:
        assert f"[Recheck {cid}](#recheck-{cid.lower()})" in links
        assert f"#### Recheck {cid}" in [m.value for m in app.markdown]
    assert "reported failure" in follow_up["Next action"].iloc[0]
    assert "Reconcile conflicting results" in follow_up["Next action"].iloc[1]
    from tests.apps.test_streamlit_app import _criterion_card

    disputed = _criterion_card(app, "recheck_queue_AC-03")
    assert any("Conflicting CI results" in item.value for item in disputed.caption)
    assert any("Accepted exception" in item.value for item in disputed.caption)
    assert any("Previous input · Failed → Current input · Passed" in t.value for t in disputed.text)
    assert any("csv_header · Failed → Passed" in t.value for t in disputed.text)
    assert any("Reconcile conflicting results" in item.value for item in disputed.text)
    assert not any("Local exception rationale" in item.value for item in disputed.text)
    assert "Private reviewer" in text and state.resolution_events[0].timestamp.isoformat() in text
    assert all("Local earlier note" not in m.value for m in panel.get("markdown"))
    assert app.session_state["selected_criterion"] == active != "AC-03"
    assert app.session_state["review_state"].model_dump_json() == state.model_dump_json()
    report = downloads[-1]()
    assert "Private reviewer" not in report and "Local exception rationale" not in report
    assert "EV-AC-03-99" not in report

    # A late click from a comparison that just expired must not change the active form.
    uploader, = [u for u in _panel(app).get("file_uploader") if u.label.startswith("Previous CI")]
    uploader.set_value(None)
    app.button(key="recheck_queue_AC-03").click().run()
    assert not app.exception
    assert app.session_state["selected_criterion"] == active
    assert not any(b.key == "recheck_queue_AC-03" for b in app.button)
    assert not any("#recheck-ac-03" in m.value for m in app.markdown)
    assert not any("csv_header · Failed → Passed" in t.value for t in app.text)
    assert record.read_bytes() == original


@pytest.mark.parametrize("revoke", [False, True])
def test_draft_test_trace_keeps_text_and_expires_when_ci_changes(tmp_path, monkeypatch, revoke):
    from tests.reviews.test_junit_suggestions import case, declaration_review
    from tests.saved_comparison_fixture import _with_recorded_acceptance

    state = _with_recorded_acceptance(declaration_review(), accepted=revoke)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    target = case("test_category_filter")
    template = {
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
    }

    def run(name, outcomes, commit=state.review.head_sha):
        return {"run_id": name, "head_sha": commit, "outcomes": outcomes,
                "source_url": f"https://ci.example.org/{name}"}

    previous = json.dumps(dict(template, expected_tests={"AC-01": [target]}, runs=[
        run("old", {target: "passed"}, "a" * 40), run("linux", {target: "failed"}),
        run("mac", {target: "skipped"}), run("partial", {}),
    ])).encode()
    current_test = "other" if revoke else target
    current = json.dumps(dict(
        template, expected_tests={"AC-01": [current_test]},
        runs=[run("now", {current_test: "passed"})],
    )).encode()
    app = _upload(_enable(_upload(app, current)), previous, previous=True)
    app.button(key="add_final_acceptance_note").click().run()
    label = "Trace a test in this draft"
    picker, = [s for s in app.selectbox if s.label == label]
    assert picker.value is None and target in picker.options
    draft = "Hold AC-01 pending another test.\nCheck the suite."
    app.text_area(key="final_acceptance_note").set_value(draft)
    picker.select(target)
    app.button(key="keep_acceptance_draft").click().run()
    assert not app.exception
    assert app.text_area(key="final_acceptance_note").value == draft
    trace, = [f.value for f in app.dataframe if "Traced attempt" in f.value]
    assert any(t.value == f"Last submitted test · {target}" for t in app.text)
    assert trace["Traced attempt"].tolist() == ["old", "linux", "mac", "partial", "now"]
    assert trace["Reported result"].tolist() == [
        "Other commit (Passed)", "Failed", "Explicitly skipped", "No result",
        "Test not mapped" if revoke else "Passed",
    ]
    assert trace["Requirements"].tolist() == ["AC-01"] * 4 + ["None" if revoke else "AC-01"]
    links, = [f.value for f in app.dataframe if "Traced requirement" in f.value]
    assert "Mapping caution" not in links and "Static source match" not in links
    assert links["Previous mapping"].tolist() == ["AC-01 #1"]
    assert links["Current mapping"].tolist() == ["Not mapped" if revoke else "AC-01 #1"]
    assert any("hidden_admin_marker" in c.value for c in app.code)
    assert any("Conflicting results across inputs" in t.value for t in app.text) != revoke
    _assert_note_evidence(app, state, [previous, current])
    assert not app.button(key="revoke_final_acceptance" if revoke else
                          "record_final_acceptance").disabled
    app = _upload(app, current.replace(b"passed", b"skipped"))
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert not any(s.label == label for s in app.selectbox)
    assert not any("Traced requirement" in f.value for f in app.dataframe)
    assert not any("Traced attempt" in f.value for f in app.dataframe)
    refresh, = [b for b in app.button if b.label == "Refresh CI evidence for this draft"]
    refresh.click().run()
    assert not app.exception
    restored, = [s for s in app.selectbox if s.label == label]
    assert restored.value is None
    assert not any("Traced attempt" in f.value for f in app.dataframe)
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize("empty", [False, True])
def test_draft_trace_keeps_changed_requirement_links_even_without_runs(
    tmp_path, monkeypatch, empty,
):
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.saved_comparison_fixture import _with_recorded_acceptance

    state = append_resolution(declaration_review(shared=True), ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED, comment="Constructed decision",
    ))
    state = _with_recorded_acceptance(state, accepted=False)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)

    def manifest(links):
        return json.dumps({
            "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
            "pr_number": state.review.pr_number,
            "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
            "expected_tests": links, "runs": [] if empty else [{
                "run_id": "attempt", "head_sha": state.review.head_sha,
                "outcomes": {"other": "skipped"}, "source_url": "https://ci.example.org/job",
            }],
        }).encode()

    previous = manifest({"AC-01": ["other", "shared"], "AC-02": ["shared"]})
    current = previous if empty else manifest({"AC-02": ["other", "shared"]})
    app = _upload(app, current)
    if not empty:
        app = _upload(_enable(app), previous, previous=True)
    app.button(key="add_final_acceptance_note").click().run()
    picker, = [s for s in app.selectbox if s.label == "Trace a test in this draft"]
    app.text_area(key="final_acceptance_note").set_value("Waiting for the missing run.")
    picker.select("shared")
    app.button(key="keep_acceptance_draft").click().run()
    assert not app.exception
    frame, = [f.value for f in app.dataframe if "Traced requirement" in f.value]
    assert frame["Traced requirement"].tolist() == ["AC-01", "AC-02"]
    assert frame["Confirmed wording"].tolist() == [c.text for c in state.bundle.criteria]
    if empty:
        assert "Previous mapping" not in frame
        assert frame["Current mapping"].tolist() == ["AC-01 #2", "AC-02 #1"]
        assert not any("Traced attempt" in f.value for f in app.dataframe)
        assert any(c.value == "No run outcomes supplied." for c in app.caption)
    else:
        assert frame["Previous mapping"].tolist() == ["AC-01 #2", "AC-02 #1"]
        assert frame["Current mapping"].tolist() == ["Not mapped", "AC-02 #2"]
    assert len(set(frame["Recorded decision"])) == 2
    assert all(frame["Reviewer check"])
    assert app.text_area(key="final_acceptance_note").value == "Waiting for the missing run."
    _assert_note_evidence(app, state, [previous, current])
    assert app.session_state["review_state"] == state and record.read_bytes() == original


@pytest.mark.parametrize("revoke", [True, False])
def test_draft_requirement_focus_keeps_all_rechecks_and_the_decision_context(
    tmp_path, monkeypatch, revoke,
):
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.saved_comparison_fixture import _with_recorded_acceptance

    state = append_resolution(declaration_review(shared=True), ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.CHANGE_REQUIRED,
        reviewer="First reader", comment="<b>Check EV-AC-02-89</b>",
    ))
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED, comment="Constructed decision",
    ))
    state = _with_recorded_acceptance(state, accepted=revoke)
    store = tmp_path / "reviews"
    path = JsonReviewStore(store).save(state)
    before = path.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(store))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    payload = {
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["only_first"], "AC-02": ["only_second"]},
        "runs": [{"run_id": "job", "head_sha": state.review.head_sha,
                  "outcomes": {"only_first": "failed", "only_second": "skipped"},
                  "source_url": "https://ci.example.org/job"}],
    }
    previous = json.dumps(payload).encode()
    payload["expected_tests"] = {"AC-01": ["only_first"]}
    del payload["runs"][0]["outcomes"]["only_second"]
    current = json.dumps(payload).encode()
    _upload(_enable(_upload(app, current)), previous, previous=True)
    app.button(key="add_final_acceptance_note").click().run()

    def local_details():
        panel = _by_label(app.expander, "Inspect CI evidence from when this note opened")
        return " ".join(item.value for item in panel.get("text"))

    assert "Reviewer note ·" not in local_details()
    selected = app.session_state["selected_criterion"]
    checks = _historical_rechecks(app)
    draft = "Compare the previous and missing results."
    app.text_area(key="final_acceptance_note").set_value(draft)
    label = "Inspect a requirement in this draft"
    _by_label(app.selectbox, label).select("AC-02").run()
    assert not app.exception
    section = _by_label(app.expander, "Inspect CI evidence from when this note opened")
    assert list(_note_requirements(app).index) == ["AC-02"]
    tests, = [d.value for d in section.get("dataframe") if "Cited test" in d.value]
    assert tests["Cited test"].tolist() == ["only_second", "No test mapped"]
    assert tests["Input"].tolist() == ["Previous", "Current"]
    snippets = [item.value for item in section.get("code")]
    lines = " ".join(item.value for item in section.get("text"))
    assert "Event 1 · Superseded · AC-02" in lines and "Event 2 · Current · AC-02" in lines
    assert lines.index("<b>Check EV-AC-02-89</b>") < lines.index("Constructed decision")
    assert "Changes since event 1 · change_required → accepted" in lines
    assert "Candidate IDs absent from current findings · EV-AC-02-89" in lines
    assert "CONSTRUCTED exception" not in lines and "recorded flag" not in lines
    assert not any("EV-AC-02-89" in item.value for item in section.get("markdown"))
    assert "First reader" not in repr(app.session_state["ci_note_snapshot"])
    for item in state.bundle.evidence:
        if item.criterion_id == "AC-02":
            assert item.excerpt in snippets and item.evidence_id in lines
            assert all(limit in lines for limit in item.limitations)
        else:
            assert item.evidence_id not in lines
    assert _historical_rechecks(app).equals(checks)
    assert app.session_state["selected_criterion"] == selected
    _by_label(app.selectbox, label).select(None).run()
    assert list(_note_requirements(app).index) == ["AC-01", "AC-02"]
    assert "Reviewer note ·" not in local_details()
    _by_label(app.selectbox, label).select("AC-01").run()
    assert list(_note_requirements(app).index) == ["AC-01"]
    assert "CONSTRUCTED exception" in local_details()
    assert "Constructed decision" not in local_details()
    assert "recorded flag" not in local_details()
    _assert_note_evidence(app, state, [previous, current])
    _upload(app, current.replace(b"failed", b"passed"))
    assert not any(s.label == label for s in app.selectbox)
    _by_label(app.button, "Refresh CI evidence for this draft").click().run()
    assert _by_label(app.selectbox, label).value is None
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_a_reported_pass_cannot_supply_a_missing_candidate_in_the_note(tmp_path, monkeypatch):
    from tests.saved_comparison_fixture import _constructed_state, _with_recorded_acceptance

    state = _with_recorded_acceptance(_constructed_state(
        "no-source-hit", "b" * 40, added_path=False, requirement_text="Enable offline_retry",
    ), accepted=False)
    assert not state.bundle.evidence
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    payload = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["retry"]},
        "runs": [{"run_id": "first", "head_sha": state.review.head_sha,
                  "source_url": "https://ci.example.org/first", "outcomes": {"retry": "passed"}}],
    }).encode()
    app = _upload(app, payload)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    item = _note_requirements(app).loc["AC-01"]
    assert item["Candidate citations"] == "No candidate cited"
    focus, = [s for s in app.selectbox if s.label == "Inspect a requirement in this draft"]
    focus.select("AC-01").run()
    assert any("No candidate source cited for AC-01" in c.value for c in app.caption)
    assert item["Outstanding evidence"] == " · ".join(state.bundle.findings[0].missing_evidence)
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == original


def test_note_keeps_explicit_github_job_coordinates_separate_from_report_rows(
    tmp_path, monkeypatch,
):
    app, _, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()
    data = json.loads(payload)
    template, = data["runs"]
    root = f"https://github.com/{state.review.repository}/actions/runs/91/"
    data["runs"] = [
        dict(template, run_id="linux", source_url=root + "attempts/1/job/41"),
        dict(template, run_id="mac", source_url=root + "attempts/1/job/42"),
    ]
    payload = json.dumps(data).encode()
    app = _upload(app, payload)
    assert any("Run 91 · Attempt 1 · Job 42" in t.value for t in app.text)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [payload])
    runs, = [frame.value for frame in app.dataframe if "Cited attempt" in frame.value]
    assert runs["Report row"].tolist() == [1, 2]
    assert runs["GitHub Actions link"].tolist() == [
        "Run 91 · Attempt 1 · Job 41", "Run 91 · Attempt 1 · Job 42",
    ]
    assert runs["Cited attempt"].tolist() == ["linux", "mac"]
    assert runs["Checked report"].tolist() == ["Manifest only", "Manifest only"]
    assert not any(runs["Report SHA-256"])
    assert record.read_bytes() == before


def test_pending_note_separates_effective_result_from_every_supplied_attempt(tmp_path, monkeypatch):
    _, state = saved_comparison_states(final_acceptance_context=True)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    attempts = [
        ("first", state.review.head_sha, {"export": "passed"}),
        ("retry", state.review.head_sha, {"export": "skipped"}),
        ("partial", state.review.head_sha, {"other": "passed"}),
        ("old", "c" * 40, {"export": "failed", "old_skip": "skipped"}),
    ]
    manifest = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["export", "other", "old_skip"]},
        "runs": [
            {"run_id": run, "head_sha": head, "source_url": f"https://ci.example.org/{run}",
             "outcomes": results} for run, head, results in attempts
        ],
    }).encode()
    app = _upload(app, manifest)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [manifest])
    rows, = [frame.value for frame in app.dataframe if "Cited test" in frame.value]
    assert dict(zip(rows["Cited test"], rows["Mapping position"], strict=True)) == {
        "export": "AC-01 #1", "other": "AC-01 #2", "old_skip": "AC-01 #3",
    }
    export = rows.set_index("Cited test").loc["export"]
    old_skip = rows.set_index("Cited test").loc["old_skip"]
    assert old_skip["Result"] == "Unknown" and old_skip["Attempts"] == ""
    assert "skipped only on a different build" in old_skip["Review"]
    assert "#4 Other commit (Explicitly skipped)" in old_skip["Attempt outcomes"]
    summary = _note_requirements(app)
    assert summary.index.tolist() == ["AC-01"]
    requirement = summary.loc["AC-01"]
    assert requirement["Confirmed requirement"] == "Export CSV"
    assert requirement["Recorded decision"] == "Accepted exception"
    assert requirement["Candidate citations"] == "Implementation · src/export.py:L1 · EV-AC-01-01"
    assert requirement["Outstanding evidence"] == "Evidence at required level E2"
    assert requirement["Required evidence"] == "E2"
    assert requirement["Candidate evidence level"] == "E1"
    assert requirement["Recorded verification level"] == "No linked verification"
    assert "Review the exception" in requirement["Reviewer check"]
    assert export["Result"] == "Passed" and export["Attempts"] == "first"
    assert export["Recorded decision"] == "Accepted exception"
    assert export["Attempt outcomes"] == (
        "#1 Passed · #2 Explicitly skipped · #3 No result · #4 Other commit (Failed)"
    )
    runs, = [frame.value for frame in app.dataframe if "Cited attempt" in frame.value]
    assert runs["Report row"].tolist() == [1, 2, 3, 4]
    assert runs["Cited attempt"].tolist() == ["first", "retry", "partial", "old"]
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == original


def test_one_sided_conflict_keeps_missing_result_in_other_input(tmp_path, monkeypatch):
    _, state = saved_comparison_states(final_acceptance_context=True)
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)

    def manifest(*runs):
        return json.dumps({
            "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
            "pr_number": state.review.pr_number,
            "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
            "expected_tests": {"AC-01": ["export", "other"]},
            "runs": [
                {"run_id": run, "head_sha": state.review.head_sha,
                 "source_url": f"https://ci.example.org/{run}", "outcomes": outcomes}
                for run, outcomes in runs
            ],
        }).encode()

    previous = manifest(("first", {"export": "failed"}), ("second", {"export": "passed"}))
    current = manifest(("partial", {"other": "passed"}))
    app = _upload(_enable(_upload(app, current)), previous, previous=True)
    app.button(key="add_final_acceptance_note").click().run()
    _assert_note_evidence(app, state, [previous, current])
    rows, = [frame.value for frame in app.dataframe if "Cited test" in frame.value]
    export = rows.loc[rows["Cited test"] == "export"].set_index("Input")
    assert export.loc["Previous", "Review"] == "Exact-build results conflict."
    assert export.loc["Current", "Review"] == "The manifest supplies no result or explicit skip."
    assert export.loc["Current", "Attempts"] == ""
    assert export.loc["Current", "Result"] == "Unknown"
    assert record.read_bytes() == original


def test_saved_job_summary_recheck_binds_attempt_archive_and_original_xml(workbench, downloads):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    app, storage, state, _, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    base = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/"
    first = _junit_attempt(state.bundle, 1, '<testcase name="check"/>')
    second = _junit_attempt(state.bundle, 2, '<testcase name="check"><failure/></testcase>')
    first.reference.source_url, second.reference.source_url = base + "1", base + "2"
    prepared = prepare_ci_inputs(
        state.bundle, first, second, expected_tests=_all_mappings(first, second),
    )
    _upload(_enable(_upload(app, prepared.combined)), prepared.initial, previous=True)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    run = "77/attempts/2"
    _by_label(app.multiselect, "Runs to check").set_value([run]).run()

    def archive_and_summary(number, xml):
        stream = BytesIO()
        with ZipFile(stream, "w") as z:
            z.writestr("private.xml", xml)
            z.writestr("other.xml", xml + b"\n")
        archive = stream.getvalue()
        summary = (
            f"PR head tested · {state.review.head_sha}\nAttempt · {base}{number}\n"
            f"ZIP SHA-256 · {sha256(archive).hexdigest()}\nArtifact ID · 4567321\n"
            f"JUnit XML SHA-256 · {sha256(xml).hexdigest()}"
        )
        return archive, summary

    payload, text = archive_and_summary(2, second.payload)
    _by_label(app.file_uploader, f"Report for {run}").set_value(
        ("run.zip", payload, "application/zip"),
    ).run()
    summary_check = "Check GitHub job summary for " + run
    _by_label(app.checkbox, summary_check).check().run()
    wrong = text.replace(base + "2", base + "1")
    _by_label(app.text_area, run + " job summary").set_value(wrong).run()
    assert not any(t.value == "private.xml" for t in app.text)
    assert any("exact saved run" in e.value for e in app.error)
    _by_label(app.text_area, run + " job summary").set_value(text).run()
    assert not _has_download(app) and any(t.value == "private.xml" for t in app.text)
    assert _by_label(app.selectbox, "Report in ZIP for").value is None
    _by_label(app.checkbox, summary_check).uncheck().run()
    assert not any(t.value == "private.xml" for t in app.text)
    _by_label(app.selectbox, "Report in ZIP for").select("other.xml").run()
    original = downloads[-1]
    _by_label(app.checkbox, "Check GitHub job summary for " + run).check().run()
    assert not _has_download(app)
    _expired(original)
    _by_label(app.text_area, run + " job summary").set_value(text).run()
    assert not _has_download(app)
    assert any(t.value == "private.xml" for t in app.text)
    _by_label(app.selectbox, "Report in ZIP for").select("private.xml").run()
    assert any("Reported artifact #4567321" in t.value for t in app.text)
    assert _has_download(app) and not app.exception
    checked = downloads[-1]
    assert "4567321" not in checked() and sha256(payload).hexdigest() not in checked()
    _by_label(app.text_area, run + " job summary").set_value(wrong).run()
    assert not _has_download(app) and any("exact saved run" in e.value for e in app.error)
    _expired(checked)
    _by_label(app.text_area, run + " job summary").set_value(text).run()
    earlier = "77/attempts/1"
    _by_label(app.multiselect, "Runs to check").set_value([run, earlier]).run()
    initial, other = archive_and_summary(1, first.payload)
    _reattach_zip_member(app, earlier, initial, "private.xml")
    _by_label(app.checkbox, "Check GitHub job summary for " + earlier).check().run()
    _by_label(app.text_area, earlier + " job summary").set_value(other).run()
    assert not _has_download(app) and any("different ZIPs" in e.value for e in app.error)
    corrected = other.replace("4567321", "7")
    _by_label(app.text_area, earlier + " job summary").set_value(corrected).run()
    assert not app.error and _has_download(app) and record.read_bytes() == before


def test_replay_receipt_checks_all_hashes_and_keeps_github_claims_separate(workbench, downloads):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.importers.ci_artifact import prepare_junit_with_fingerprints
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    app, storage, state, _, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    first = _junit_attempt(state.bundle, 1, '<testcase name="other"/>')
    second = _junit_attempt(
        state.bundle, 2, '<testcase name="private/path"><error>private</error></testcase>',
    )
    url = f"https://github.com/{state.review.repository}/actions/runs/77/attempts/2"
    second.reference.source_url = url
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("one.xml", second.payload)
        archive.writestr("two.xml", second.payload.replace(b">private<", b">other<"))
        archive.writestr("copy.xml", second.payload)
    raw = stream.getvalue()
    report, receipt = prepare_junit_with_fingerprints(raw, member="one.xml", opaque_ids=True)
    second = second.model_copy(update={"payload": report.encode()})
    prepared = prepare_ci_inputs(
        state.bundle, first, second, expected_tests=_all_mappings(first, second),
    )
    _upload(_enable(_upload(app, prepared.combined)), prepared.initial, previous=True)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    run = "77/attempts/2"
    _by_label(app.multiselect, "Runs to check").set_value([run]).run()
    _by_label(app.checkbox, "Use JUnit preparation receipt").check().run()
    _by_label(app.file_uploader, f"Report for {run}").set_value(
        ("run.zip", raw, "application/zip"),
    ).run()
    label = "Preparation receipt for"

    def candidates():
        return [t.value.splitlines() for t in app.text if "one.xml" in t.value]

    assert not _has_download(app) and not candidates()
    _by_label(app.text_area, label).set_value(receipt.model_dump_json()).run()
    assert candidates() == [["one.xml", "copy.xml"]]
    picker = _by_label(app.selectbox, "Report in ZIP for")
    assert picker.value is None and "two.xml" in picker.options and not _has_download(app)
    wrong = receipt.model_copy(update={"archive_sha256": "0" * 64})
    _by_label(app.text_area, label).set_value(wrong.model_dump_json()).run()
    assert not candidates() and not _has_download(app)
    assert any("ZIP" in error.value for error in app.error)
    _by_label(app.text_input, "Prior report SHA-256").set_value("1" * 64)
    _by_label(app.text_area, label).set_value(receipt.model_dump_json()).run()
    assert not candidates() and any("conflict" in error.value for error in app.error)
    _by_label(app.text_input, "Prior report SHA-256").set_value(receipt.report_sha256).run()
    assert candidates() == [["one.xml", "copy.xml"]] and not _has_download(app)
    _by_label(app.selectbox, "Report in ZIP for").select("two.xml").run()
    assert not _has_download(app) and candidates() == [["one.xml", "copy.xml"]]
    _by_label(app.selectbox, "Report in ZIP for").select("one.xml").run()
    assert _has_download(app) and not any("Rebuild opaque" in c.label for c in app.checkbox)
    old = downloads[-1]
    _by_label(app.checkbox, "Check GitHub job summary").check().run()
    _expired(old)
    text = (
        f"PR head tested · {state.review.head_sha}\nAttempt · {url}\n"
        f"ZIP SHA-256 · {receipt.archive_sha256}\nArtifact ID · 88\n"
        f"JUnit XML SHA-256 · {receipt.original_xml_sha256}"
    )
    _by_label(app.text_area, run + " job summary").set_value(text).run()
    checked = downloads[-1]
    html = checked()
    assert _has_download(app) and receipt.report_sha256 in html
    for hidden in ("private/path", receipt.original_xml_sha256, receipt.archive_sha256, "one.xml"):
        assert hidden not in html
    changed = text.replace(receipt.original_xml_sha256, "0" * 64)
    _by_label(app.text_area, run + " job summary").set_value(changed).run()
    _expired(checked)
    assert not _has_download(app) and any("conflict" in e.value for e in app.error)
    _by_label(app.text_area, label).set_value('{"private": true}').run()
    assert not _has_download(app) and any("complete JSON receipt" in e.value for e in app.error)
    assert not any("private" in e.value for e in app.error)
    assert not app.exception and record.read_bytes() == before


def test_rebuild_named_xml_checks_original_even_when_only_diagnostics_change(workbench, downloads):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.importers.ci_attempt import prepare_junit_report
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    app, storage, state, _, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    first = _junit_attempt(state.bundle, 1, '<testcase name="check"/>')
    second = _junit_attempt(
        state.bundle, 2, '<testcase name="check"><failure>private detail</failure></testcase>',
    )
    prepared = prepare_ci_inputs(
        state.bundle, first, second, expected_tests=_all_mappings(first, second),
    )
    _upload(_enable(_upload(app, prepared.combined)), prepared.initial, previous=True)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    run = "77/attempts/2"
    _by_label(app.multiselect, "Runs to check").set_value([run]).run()
    report = sha256(prepare_junit_report(second.payload).encode()).hexdigest()
    original = sha256(second.payload).hexdigest()
    _by_label(app.text_input, "Prior report SHA-256").set_value(report).run()
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("correct.xml", second.payload)
        archive.writestr("other.xml", second.payload.replace(b"detail", b"other"))
    _reattach_zip_member(app, run, stream.getvalue(), "correct.xml")
    assert not _has_download(app)
    _by_label(app.checkbox, "Rebuild XML with original names").check().run()
    _by_label(app.text_input, "Prior original XML").set_value(original).run()
    assert not app.exception and _has_download(app)
    checked = downloads[-1]
    html = checked()
    assert report in html and original not in html and "private detail" not in html
    _by_label(app.selectbox, "Report in ZIP for").select("other.xml").run()
    _expired(checked)
    assert not _has_download(app)
    assert _by_label(app.text_input, "Prior original XML").value == original
    _by_label(app.checkbox, "Rebuild XML with original names").check().run()
    assert not _has_download(app) and any(t.value == "correct.xml" for t in app.text)
    assert any("original XML differs" in w.value for w in app.warning)
    assert record.read_bytes() == before


@pytest.mark.parametrize("opaque", [False, True])
def test_original_archive_recheck_requires_selection_and_expires_identical_members(
    workbench, downloads, live_uploads, opaque,
):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.importers.ci_attempt import prepare_junit_report
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _by_label
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    app, storage, state, _, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    title = "private/path" if opaque else "check"
    raw = _junit_attempt(state.bundle, 2, f'<testcase name="{title}"><failure/></testcase>')
    report = prepare_junit_report(raw.payload, opaque_ids=True).encode() if opaque else raw.payload
    second = raw.model_copy(update={"payload": report})
    first = _junit_attempt(state.bundle, 1, '<testcase name="earlier"/>')
    prepared = prepare_ci_inputs(
        state.bundle, first, second, expected_tests=_all_mappings(first, second),
    )
    _upload(_enable(_upload(app, prepared.combined)), prepared.initial, previous=True)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    run = "77/attempts/2"
    _by_label(app.multiselect, "Runs to check").set_value([run]).run()
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("first/check.xml", raw.payload)
        z.writestr("retry/check.xml", raw.payload)
        if opaque:
            changed = raw.payload.replace(b"<failure/>", b"<failure>Different message</failure>")
            assert changed != raw.payload
            assert prepare_junit_report(changed, opaque_ids=True).encode() == report
            z.writestr("changed.xml", changed)
        z.writestr("other.xml", first.payload)
    payload = stream.getvalue()
    report_hash, archive_hash = sha256(report).hexdigest(), sha256(payload).hexdigest()
    label = f"Report for {run}"
    _by_label(app.file_uploader, label).set_value(("run.zip", payload, "application/zip")).run()
    assert not app.exception and not _has_download(app)
    picker = "Report in ZIP for"
    assert _by_label(app.selectbox, picker).value is None
    _by_label(app.text_input, "Prior report SHA-256").set_value(report_hash).run()
    possible = ["first/check.xml", "retry/check.xml"]
    assert any(t.value.splitlines() == possible for t in app.text) == (not opaque)
    assert not _has_download(app)
    if opaque:
        assert any("rebuild" in c.value and "report SHA-256" in c.value for c in app.caption)
        _by_label(app.text_input, "Prior original XML SHA-256").set_value(
            sha256(raw.payload).hexdigest(),
        ).run()
        assert any(t.value.splitlines() == possible for t in app.text)
        assert _by_label(app.selectbox, picker).value is None and not _has_download(app)
        _by_label(app.text_input, "Prior original XML SHA-256").set_value("")
    _by_label(app.selectbox, picker).select("first/check.xml").run()
    if opaque:
        assert not _has_download(app) and not any("private" in e.value for e in app.error)
        _by_label(app.checkbox, "Rebuild opaque XML").check().run()
        xml_hash = sha256(raw.payload).hexdigest()
        assert f"Original XML SHA-256 · {xml_hash}" in [t.value for t in app.text]
        assert xml_hash not in downloads[-1]()
        previous_download = downloads[-1]
        _by_label(app.text_input, "Prior original XML").set_value(report_hash).run()
        assert not _has_download(app)
        assert any("original XML differs" in w.value for w in app.warning)
        assert any(f"{run} · Original XML SHA-256 mismatch" in t.value for t in app.text)
        _expired(previous_download)
        _by_label(app.text_input, "Prior original XML").set_value(xml_hash).run()
        assert any("original XML matches" in t.value for t in app.text)
        _expired(previous_download)
    else:
        assert not any(t.label.startswith("Prior original XML") for t in app.text_input)
    assert _has_download(app) and report_hash in downloads[-1]()
    assert archive_hash not in downloads[-1]() and "first/check.xml" not in downloads[-1]()
    first_download = downloads[-1]
    if opaque:
        _by_label(app.selectbox, picker).select("changed.xml").run()
        _expired(first_download)
        assert not _by_label(app.checkbox, "Rebuild opaque XML").value
        _by_label(app.checkbox, "Rebuild opaque XML").check().run()
        assert not _has_download(app)
        assert _by_label(app.text_input, "Prior original XML").value == xml_hash
        assert any(f"{run} · Original XML SHA-256 mismatch" in t.value for t in app.text)
    else:
        _by_label(app.selectbox, picker).select("other.xml").run()
        assert not _has_download(app)
    assert any(t.value.splitlines() == possible for t in app.text)
    _by_label(app.selectbox, picker).select("retry/check.xml").run()
    _expired(first_download)
    if opaque:
        assert not _by_label(app.checkbox, "Rebuild opaque XML").value
        _by_label(app.checkbox, "Rebuild opaque XML").check().run()
    assert _has_download(app)
    retry_download = downloads[-1]
    _by_label(app.text_input, "Prior ZIP SHA-256").set_value(report_hash).run()
    _expired(retry_download)
    assert not _has_download(app) and any("ZIP differs" in w.value for w in app.warning)
    assert any(f"{run} · ZIP SHA-256 mismatch" in t.value for t in app.text)
    assert not any("Original XML SHA-256 mismatch" in t.value for t in app.text)
    _by_label(app.text_input, "Prior ZIP SHA-256").set_value("sha256:" + archive_hash).run()
    assert any("ZIP matches" in t.value for t in app.text)
    assert _has_download(app)
    current = downloads[-1]
    live_uploads[label].write(b"!")
    _expired(current)
    _by_label(app.file_uploader, label).set_value(None).run()
    _by_label(app.file_uploader, label).set_value(("plain.xml", report, "application/xml")).run()
    assert not app.exception and not _has_download(app)
    assert _by_label(app.text_input, "Prior ZIP SHA-256").value == "sha256:" + archive_hash
    _by_label(app.text_input, "Prior ZIP SHA-256").set_value("").run()
    if opaque:
        assert not _has_download(app)
        assert _by_label(app.text_input, "Prior original XML").value == xml_hash
        _by_label(app.text_input, "Prior original XML").set_value("").run()
    assert not app.exception and _has_download(app)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


@pytest.mark.parametrize("baseline", [False, True])
def test_attached_failure_reopens_only_the_affected_queue_row_without_overriding_acceptance(
    tmp_path, monkeypatch, baseline,
):
    from tests.apps.test_ci_preparation import _by_label
    from tests.apps.test_streamlit_app import _criterion_card

    app, _, state, record, raw = _reference_review(tmp_path, monkeypatch, revoke=True)
    before = record.read_bytes()
    inputs = json.loads(raw)
    current = raw
    if baseline:
        _by_label(app.toggle, "Prepare CI results").set_value(True).run()
        _by_label(app.checkbox, "Start from a prepared").check().run()
        _by_label(app.file_uploader, "Prepared CI manifest").set_value(
            ("saved.json", current, "application/json"),
        ).run()
    else:
        _upload(app, current)
    assert not any(b.key == "recheck_queue_AC-01" for b in app.button)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["private_job_id"]).run()
    inputs["runs"][0]["outcomes"]["private_test_name"] = "failed"
    label = "Report for private_job_id"
    _by_label(app.file_uploader, label).set_value(
        ("different.json", json.dumps(inputs).encode(), "application/json"),
    ).run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    assert not any("All mapped CI tests" in x.value for x in app.caption)
    card = _criterion_card(app, "recheck_queue_AC-01")
    assert any("Attached report differs" in row.value for row in card.caption)
    assert any("private_job_id" in row.value for row in card.text)
    field = "Prior report SHA-256"
    _by_label(app.text_input, field).set_value(sha256(current).hexdigest()).run()
    card = _criterion_card(app, "recheck_queue_AC-01")
    assert any("Report SHA-256 mismatch" in row.value for row in card.text)
    assert any("Compare private_job_id" in row.value for row in card.text)
    assert app.session_state["review_state"] == state and record.read_bytes() == before
    _by_label(app.file_uploader, label).set_value(("same.json", current, "application/json")).run()
    assert not app.exception and not any(b.key == "recheck_queue_AC-01" for b in app.button)
    # The outcomes match. A different prior hash still requires a source recheck.
    _by_label(app.text_input, field).set_value("0" * 64).run()
    assert not app.exception and "ci_note_snapshot" not in app.session_state
    card = _criterion_card(app, "recheck_queue_AC-01")
    assert any("File hash mismatch" in row.value for row in card.caption)
    assert any("private_job_id · Report SHA-256 mismatch" in row.value for row in card.text)
    assert any("File hashes differ for AC-01." in w.value for w in app.warning)
    assert not any("Attached outcomes differ" in w.value for w in app.warning)
    assert not any("attached results differ" in t.value for t in app.text)
    assert not any("Saved mapping" in frame.value for frame in app.dataframe)
    _by_label(app.text_input, field).set_value(sha256(current).hexdigest()).run()
    assert not app.exception and not any(b.key == "recheck_queue_AC-01" for b in app.button)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_missing_results_cite_only_matching_other_commit_rows_in_the_selected_input(
    workbench, downloads,
):
    from tests.apps.test_ci_preparation import _by_label

    app, storage, state, previous, payload = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    data = json.loads(payload)
    old, current, older = data["runs"]
    data["expected_tests"] = {
        "AC-01": ["old", "never"], "AC-02": ["old", "skip"], "AC-03": ["active"],
    }
    old.update(outcomes={"old": "passed", "active": "failed"})
    current.update(outcomes={"active": "skipped"})
    older.update(
        head_sha="d" * 40, outcomes={"old": "failed", "skip": "skipped"},
        source_url=f"https://github.com/{state.review.repository}/actions/runs/91/attempts/2/job/43",
    )
    _upload(_enable(_upload(app, json.dumps(data).encode())), previous, previous=True)
    original = downloads[-1]()
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    menu = "Attempt outcome to inspect"
    _by_label(app.selectbox, menu).select("No result on this commit").run()

    def excluded():
        assert not app.exception
        frame, = [d.value for d in app.dataframe if "Excluded report row" in d.value]
        return frame

    rows = excluded()
    assert rows["Excluded report row"].tolist() == [1, 3]
    assert rows["Reported commit"].tolist() == [old["head_sha"], older["head_sha"]]
    assert rows["Source"].tolist() == [old["source_url"], older["source_url"]]
    assert rows["GitHub Actions link"].iloc[1] == "Run 91 · Attempt 2 · Job 43"
    gaps, = [d.value for d in app.dataframe if "Missing on this commit" in d.value]
    assert gaps["Other commits only"].tolist() == [
        "#1 Passed · #3 Failed", "—", "#1 Passed · #3 Failed", "#3 Explicitly skipped",
    ]
    assert "active" not in _follow_up_ids(app)
    assert not any("Cited report row" in d.value for d in app.dataframe)
    query = "Filter by requirement or test ID"
    _by_label(app.text_input, query).set_value("skip").run()
    assert excluded()["Excluded report row"].tolist() == [3]
    _by_label(app.text_input, query).set_value("never").run()
    assert not any("Excluded report row" in d.value for d in app.dataframe)
    _by_label(app.text_input, query).set_value("").run()
    _by_label(app.selectbox, "Input to inspect").select("Previous").run()
    assert not any("Excluded report row" in d.value for d in app.dataframe)
    _by_label(app.selectbox, "Input to inspect").select("Current").run()
    _by_label(app.selectbox, menu).select("Skips").run()
    matches, active = _attempt_matches(app)
    assert matches["Test ID"].tolist() == ["active"]
    assert active["Cited report row"].tolist() == [2]
    assert not any("Excluded report row" in d.value for d in app.dataframe)
    assert downloads[-1]() == original and record.read_bytes() == before


def test_attempt_search_separates_missing_stale_and_unmapped_from_explicit_skips(workbench):
    from tests.apps.test_ci_preparation import _by_label

    app, storage, state, _, payload = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    data = json.loads(payload)
    data["expected_tests"] = {"AC-01": ["old", "never"], "AC-02": ["skip", "both"]}
    data["runs"][0]["outcomes"] = {"old": "passed", "skip": "failed"}
    data["runs"][1]["outcomes"] = {"both": "failed", "skip": "skipped"}
    data["runs"][2]["outcomes"] = {"both": "passed"}
    app = _upload(app, json.dumps(data).encode())
    _by_label(app.toggle, "Find requirements with failed or skipped attempts").set_value(True).run()
    menu = "Attempt outcome to inspect"
    _by_label(app.selectbox, menu).select("No result on this commit").run()
    assert not app.exception
    gaps, = [d.value for d in app.dataframe if "Missing on this commit" in d.value]
    rows = gaps.set_index("Missing on this commit")
    assert set(rows.index) == {"old", "never", "No test mapped"}
    assert rows.loc["old", "Requirement"] == rows.loc["never", "Requirement"] == "AC-01"
    assert "different build" in rows.loc["old", "Why"]
    assert "no result" in rows.loc["never", "Why"]
    assert rows.loc["No test mapped", "Requirement"] == "AC-03"
    assert set(_follow_up_ids(app)) == {"old", "never"}
    query = "Filter by requirement or test ID"
    _by_label(app.text_input, query).set_value("AC-03").run()
    gaps, = [d.value for d in app.dataframe if "Missing on this commit" in d.value]
    assert gaps["Missing on this commit"].tolist() == ["No test mapped"]
    assert not _follow_up_ids(app)
    _by_label(app.text_input, query).set_value("").run()
    assert not any("Cited report row" in d.value for d in app.dataframe)
    _by_label(app.selectbox, "Recorded decisions to inspect").select("Accepted or verified").run()
    assert not any("Missing on this commit" in d.value for d in app.dataframe)
    assert any("No missing results in this selection" in c.value for c in app.caption)
    _by_label(app.selectbox, "Recorded decisions to inspect").select("All requirements")
    _by_label(app.selectbox, menu).select("Conflicting outcomes").run()
    matches, runs = _attempt_matches(app)
    assert matches["Test ID"].tolist() == ["both"]
    assert matches["Failed rows"].item() == "#2" and matches["Passed rows"].item() == "#3"
    assert runs["Cited report row"].tolist() == [2, 3]
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("fill", [True, False])
def test_rerun_compares_reattached_archives_in_final_report_order(
    tmp_path, monkeypatch, downloads, fill,
):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _source_preview, _upload

    app, _, state, record, original = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()

    def attempt(number):
        return original.replace(b"private_job_id", f"77/attempts/{number}".encode()).replace(
            b"private-run", f"run/77/attempts/{number}".encode(),
        )

    stream = BytesIO()
    new = 1 if fill else 3
    with ZipFile(stream, "w") as archive:
        archive.writestr("saved.json", attempt(2))
        archive.writestr("new.json", attempt(new))
    raw = stream.getvalue()
    digest = sha256(raw).hexdigest()
    if fill:
        _by_label(app.toggle, "Prepare CI results").set_value(True).run()
        _by_label(app.checkbox, "Start from a prepared manifest").check().run()
        _upload(app, "Prepared CI manifest", "baseline.json", attempt(2))
    else:
        current = json.loads(attempt(1))
        current["runs"].extend(json.loads(attempt(2))["runs"])
        pair = compare_ci_status(state.bundle, attempt(1), json.dumps(current).encode())
        _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/2"]).run()
    _reattach_zip_member(app, "77/attempts/2", raw, "saved.json")
    _by_label(app.checkbox, "Fill a missing attempt" if fill else "Append a rerun").check().run()
    label = "Missing attempt" if fill else "New rerun"
    _by_label(app.file_uploader, label + " results").set_value(
        ("again.zip", raw, "application/zip"),
    ).run()
    _by_label(app.selectbox, label + " report in ZIP").select("new.json").run()
    assert not app.exception and not app.error
    rows = "1, 2" if fill else "2, 3"
    notice = f"Report rows {rows} share the same ZIP"
    assert any(notice in w.value for w in app.warning)
    preview = _source_preview(app)
    assert preview["ZIP SHA-256"].tolist() == ([""] if not fill else []) + [digest, digest]
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception and not any("Earlier gap filled" in i.value for i in app.info)
    assert app.button(key="recheck_queue_AC-01")
    page = downloads[-1]
    html = page()
    assert notice in html and digest not in html
    assert ("The earlier gaps remain unconfirmed" in html) == fill
    _by_label(app.file_uploader, "Report for 77/attempts/2").set_value(
        ("plain.json", attempt(2), "application/json"),
    ).run()
    assert not app.exception and not _by_label(app.checkbox, _CONFIRM).value
    assert not any(notice in w.value for w in app.warning)
    _expired(page)
    assert record.read_bytes() == before and app.session_state["review_state"] == state


@pytest.mark.parametrize("fill", [True, False])
def test_inspected_saved_zip_warning_survives_a_plain_rerun(tmp_path, monkeypatch, downloads, fill):
    from io import BytesIO
    from zipfile import ZipFile

    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _upload
    from tests.github.test_actions_discovery import _inspect_artifacts

    app, _, state, record, original = _reference_review(tmp_path, monkeypatch, revoke=False)
    before = record.read_bytes()

    def attempt(number):
        payload = json.loads(original)
        run = f"77/attempts/{number}"
        payload["runs"][0].update(
            run_id=run, source_url=f"https://github.com/{state.review.repository}/actions/runs/{run}",
        )
        return json.dumps(payload).encode()

    saved = json.loads(attempt(2))
    if not fill:
        saved["runs"].insert(0, json.loads(attempt(1))["runs"][0])
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("private-saved.json", attempt(2))
    raw = stream.getvalue()
    digest = sha256(raw).hexdigest()
    merge = "d" * 40
    inspected = _inspect_artifacts({
        "digest": "sha256:" + digest, "size_in_bytes": len(raw), "name": f"private-name-{merge}",
    })
    run = inspected.attempt
    preview = inspected.model_copy(update={"attempt": run.model_copy(update={
        "head_sha": state.review.head_sha,
        "repository": run.repository.model_copy(update={"full_name": state.review.repository}),
    })})

    def discover(bundle, *, widget_suffix):
        app.session_state["github_attempt"] = (widget_suffix, preview)
        return preview

    monkeypatch.setattr("apps.web.ci_preparation.render_ci_discovery", discover)
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    _by_label(app.checkbox, "Start from a prepared manifest").check().run()
    _upload(app, "Prepared CI manifest", "baseline.json", json.dumps(saved).encode())
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/2"]).run()
    _reattach_zip_member(app, "77/attempts/2", raw, "private-saved.json")
    if fill:
        _by_label(app.checkbox, "Fill a missing attempt").check().run()
    label = "Missing attempt" if fill else "New rerun"
    _upload(app, label + " results", "next.json", attempt(1 if fill else 3))
    assert not app.error
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    assert merge not in old()
    preview = preview.model_copy(update={"test_merge_sha": merge})
    app.run()
    assert not app.exception and not _by_label(app.checkbox, _CONFIRM).value
    _expired(old)
    _by_label(app.checkbox, _CONFIRM).check().run()
    html = downloads[-1]()
    assert merge in html and digest in html and "test merge SHA" in html
    assert "private-name" not in html and "private-saved.json" not in html
    assert app.button(key="recheck_queue_AC-01")
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    assert merge in "\n".join(_final_acceptance_panel_text(app))
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_reattached_cases_stay_bound_to_saved_inputs_across_a_new_rerun(tmp_path, monkeypatch):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _supply_junit
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt
    from tests.reviews.test_junit_suggestions import declaration_review

    state = declaration_review()
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = _reopen(AppTest.from_file(str(APP_PATH)).run(timeout=30), state.review.review_id)
    first = _junit_attempt(state.bundle, 1, '<testcase name="test_category_filter[guest]"/>')
    second = _junit_attempt(
        state.bundle, 2,
        '<testcase name="test_category_filter[guest]"><failure/></testcase>'
        '<testcase name="test category filter"/>',
    )
    prepared = prepare_ci_inputs(
        state.bundle, first, second, expected_tests=_all_mappings(first, second),
    )
    comparison = compare_ci_status(state.bundle, prepared.initial, prepared.combined)
    payload = export_ci_continuation(comparison).encode()
    app = _upload_resume_file(_resume(app), payload)
    _by_label(app.checkbox, "Check saved run reports").check().run()
    _by_label(app.multiselect, "Runs to check").set_value(["77/attempts/2"]).run()
    _by_label(app.file_uploader, "Report for 77/attempts/2").set_value(
        ("jobs.xml", second.payload, "application/xml"),
    ).run()
    assert not app.exception
    assert any("Python function name only" in c.value for c in app.caption)
    _by_label(app.checkbox, "Append a rerun").check().run()
    _supply_junit(app, "New rerun", 3, '<testcase name="test_category_filter[staff]"/>')
    _by_label(app.text_input, "New rerun tested commit").set_value(state.review.head_sha).run()
    tests = _by_label(app.multiselect, "New tests for AC-01")
    tests.set_value(tests.options).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    entries = app.session_state["ci_note_snapshot"].uploaded_cases
    assert len(entries) == 3
    assert all(
        entry.function_only == bool(entry.evidence_ids) == ("_filter_" in entry.test_id)
        for entry in entries
    )
    assert record.read_bytes() == original and app.session_state["review_state"] == state


def test_same_job_skip_to_pass_warning_survives_resume(workbench, monkeypatch, downloads):
    from tests.ci_comparison_fixture import revised_job_inputs

    app, storage, state, *_ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    _, previous, current = revised_job_inputs()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app = _upload(_enable(_upload(app, current)), previous, previous=True)
    message = "GitHub Actions job 42 reports different results across inputs"

    def check():
        assert not app.exception
        assert message in downloads[-1]()
        assert any(message in line for line in _final_acceptance_panel_text(app))
        assert any(message in warning.value for warning in app.warning)
        assert app.session_state["review_state"] == state and record.read_bytes() == before

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert packages[-1]().encode() == saved


def test_reassigned_job_cannot_close_a_gap_in_a_resumed_draft(workbench, monkeypatch, downloads):
    from tests.ci_comparison_fixture import disputed_retry_inputs

    app, storage, state, *_ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    _, previous, current, _ = disputed_retry_inputs()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app = _upload(_enable(_upload(app, current)), previous, previous=True)

    def check():
        message = "The earlier gaps remain unconfirmed"
        assert message in downloads[-1]()
        assert any(message in line for line in _final_acceptance_panel_text(app))
        assert not any("fills the earlier gaps" in t.value for t in app.text)
        assert record.read_bytes() == before

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert packages[-1]().encode() == saved


@pytest.mark.parametrize("revoke", [False, True])
def test_local_note_preserves_contradiction_despite_passing_ci(tmp_path, monkeypatch, revoke):
    detail = "Constructed contradiction <img>"
    app, _, state, record, payload = _reference_review(
        tmp_path, monkeypatch, revoke=revoke, contradiction=detail,
    )
    before = record.read_bytes()
    app = _upload(app, payload)
    app.button(key="add_final_acceptance_note").click().run()
    row = _note_requirements(app).loc["AC-01"]
    assert row["Recorded contradictions"] == detail
    assert "Review the recorded contradiction" in row["Reviewer check"]
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_edited_references_are_checked_before_the_first_refresh(tmp_path, monkeypatch, revoke):
    app, _, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    original = app.text_area(key="final_acceptance_note").value
    edits = [
        (original.replace(sha256(inputs[-1]).hexdigest(), "c" * 64),
         "current input" if revoke else "supplied input"),
        (original.replace(state.review.head_sha, "d" * 40), "reviewed commit"),
        (original.replace(f"revision {state.criteria_revision.number}", "revision 9"),
         "criteria revision"),
        (original.replace(state.review.criteria_source_provenance.normalized_criteria_sha256,
                          "e" * 64), "criteria fingerprint"),
        (original + "\nChanged links SHA-256 · " + "d" * 64, "test link fingerprint"),
        (original[:-1], "could not be read"),
        (original + "\n\n" + original, "could not be read"),
        (original + "\n\nReviewed commit · " + "e" * 40, "could not be read"),
    ]
    if revoke:
        edits.append((original.replace(sha256(inputs[0]).hexdigest(), "e" * 64), "previous input"))
    for draft, detail in edits:
        app.text_area(key="final_acceptance_note").set_value(draft)
        app.button(key="keep_acceptance_draft").click().run()
        assert not app.exception
        assert any("Draft CI fingerprints" in w.value and detail in w.value for w in app.warning)
        assert app.text_area(key="final_acceptance_note").value == draft
        assert not any(b.label == _REPLACE for b in app.button)
    app.text_area(key="final_acceptance_note").set_value(original).run()
    assert not any("Draft CI fingerprints" in w.value for w in app.warning)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


@pytest.mark.parametrize("revoke", [False, True])
def test_new_reference_disagreement_on_submit_is_shown_before_any_decision(
    tmp_path, monkeypatch, revoke,
):
    app, store, state, record, inputs = _open_reference_draft(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    app.button(key="insert_ci_note_reference").click().run()
    note = app.text_area(key="final_acceptance_note").value
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    for digest in ("a" * 64, "b" * 64):
        draft = note.replace(sha256(inputs[-1]).hexdigest(), digest)
        app.text_area(key="final_acceptance_note").set_value(draft)
        app.button(key=action).click().run()
        assert not app.exception and record.read_bytes() == before
        assert any("No decision was saved" in w.value for w in app.warning)
        assert app.text_area(key="final_acceptance_note").value == draft
        assert app.session_state["review_state"] == state
    # The reviewer can choose to retain this historical reference after seeing the warning.
    app.button(key=action).click().run()
    saved = store.load(state.review.review_id)
    assert saved.review.final_acceptance is not revoke
    assert saved.resolution_events[:-1] == state.resolution_events
    assert saved.resolution_events[-1].comment == draft


@pytest.mark.parametrize("revoke", [False, True])
def test_unattached_draft_distinguishes_review_fields_from_unchecked_ci(
    tmp_path, monkeypatch, revoke,
):
    from scopeproof_core.reviews.ci_note import NoteReference

    app, store, state, record, payload = _reference_review(tmp_path, monkeypatch, revoke=revoke)
    before = record.read_bytes()
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    app.button(key="add_final_acceptance_note").click().run()
    comment = "Investigate AC-99 and ac-99 in the earlier revision."
    app.text_area(key="final_acceptance_note").set_value(comment)
    app.button(key="keep_acceptance_draft").click().run()
    panel = _final_acceptance_panel_text(app)
    assert "IDs outside this criteria revision · AC-99" in panel
    assert not any("Rechecks not named" in t for t in panel)
    assert not any("CI fingerprints" in w.value for w in app.warning)
    current = NoteReference.for_inputs(state.bundle, (sha256(payload).hexdigest(),))
    stale = current.model_copy(update={
        "head": "d" * 40, "criteria": "f" * 64, "revision": current.revision + 1,
    })
    for reference, detail in (
        (stale.text(), "reviewed commit, criteria revision, criteria fingerprint"),
        (current.text()[:-1], "could not be read"),
        (stale.text().splitlines()[-1], "could not be read"),
        (current.text(), "input hashes are unchecked"),
    ):
        draft = "AC-01 was assessed on the earlier build.\n\n" + reference
        app.text_area(key="final_acceptance_note").set_value(draft)
        app.button(key=action).click().run()
        assert not app.exception
        assert any(detail in w.value for w in app.warning)
        assert any("No decision was saved" in w.value for w in app.warning)
        assert "ci_note_snapshot" not in app.session_state
        assert not any(b.key == "insert_ci_note_reference" for b in app.button)
        assert app.text_area(key="final_acceptance_note").value == draft
        assert app.session_state["review_state"] == state and record.read_bytes() == before
    app.button(key=action).click().run()
    saved = store.load(state.review.review_id)
    assert saved.review.final_acceptance is not revoke
    assert saved.resolution_events[-1].comment == draft
