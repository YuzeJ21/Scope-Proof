from pathlib import Path
from unittest.mock import patch

import pytest
import streamlit as st
from streamlit.proto.WidgetStates_pb2 import WidgetStates
from streamlit.runtime.state.session_state_proxy import SessionStateProxy
from streamlit.testing.v1 import AppTest

from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.resolution_events import current_resolutions
from scopeproof_core.reviews.lifecycle import append_resolution, can_record_final_acceptance
from scopeproof_core.schemas.models import (
    EvidenceLevel,
    GateVerdict,
    HumanDecision,
    IngestionState,
    ResolutionEvent,
    RuntimeEvidence,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_cli_evidence_level_reopen import _save_cli_review
from tests.apps.test_source_attachment import reopen
from tests.apps.test_streamlit_app import _criterion_card, _criterion_detail_evidence, runtime_key
from tests.reviews.test_runtime_evidence_level import _previous_policy_record, _review_requiring


def _e4_actions(app: AppTest) -> list[str]:
    evidence = list(_criterion_detail_evidence(app))
    heading = next(
        index for index, item in enumerate(evidence)
        if item.type == "markdown" and item.value == "**Recommended next action**"
    )
    actions = [
        evidence[heading + 1].value,
        _criterion_card(app, "inspect_matrix_AC-01").code[0].value,
    ]
    if any(button.key == "inspect_queue_AC-01" for button in app.button):
        actions.append(_criterion_card(app, "inspect_queue_AC-01").text[-1].value)
    return actions


def _fill_external_verification(app: AppTest) -> AppTest:
    app.text_input(key=runtime_key(app, "runtime_artifact_reference")).set_value("fixture-run")
    app.text_area(key=runtime_key(app, "runtime_scenario")).set_value("Export CSV")
    app.text_input(key=runtime_key(app, "runtime_environment")).set_value(
        "Controlled fixture environment"
    )
    app.text_input(key=runtime_key(app, "runtime_result")).set_value(
        "Exported data matched expectations"
    )
    app.text_input(key=runtime_key(app, "runtime_reviewer")).set_value("Fixture reviewer")
    return app.run()


@pytest.mark.parametrize("assistant", [False, True])
def test_record_change_request_from_a_check_plan_keeps_observation_and_blocks_acceptance(
    tmp_path, monkeypatch, assistant,
):
    import json

    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    store = JsonReviewStore(storage)
    state = _review_requiring(EvidenceLevel.E4)
    record = store.save(state)
    before = record.read_bytes()
    app = reopen(state.review.review_id)

    def pick(label):
        return next(item for item in app.selectbox if item.label == label)

    if assistant:
        toggle = next(t for t in app.toggle if t.label.startswith("Explore test ideas"))
        toggle.set_value(True).run()
        prompt, = [c.value for c in app.code if "untrusted" in c.value]
        request = json.loads(prompt.splitlines()[-1])
        answer = next(t for t in app.text_area if t.label == "Assistant reply (JSON)")
        answer.set_value(json.dumps({
            "context": request["context"],
            "ideas": [{"quote": request["requirement"], "focus": "repeat"}],
        })).run()
        pick("Prepare a test worksheet").select(1).run()
    else:
        pick("Choose a worksheet focus").select("repeat").run()
    assert any("Unrun test worksheet" in c.value for c in app.code)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert app.button(key=runtime_key(app, "request_runtime_changes")).disabled
    app = _fill_external_verification(app)
    app.text_input(key=runtime_key(app, "runtime_result")).set_value("Duplicate rows on retry")
    app.text_area(key=runtime_key(app, "runtime_limitations")).set_value("Only staging").run()
    assert record.read_bytes() == before
    assert app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
    form = app.session_state["runtime_verification_form_id"]
    submit = app.button(key=runtime_key(app, "request_runtime_changes"))
    assert not submit.disabled and submit.label == "Save observation and request changes"
    submit.click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    assert saved == app.session_state["review_state"]
    observation, = saved.bundle.runtime_evidence
    event, = saved.resolution_events
    assert event.change_observation_id == observation.runtime_evidence_id == form
    assert event.decision is HumanDecision.CHANGE_REQUIRED
    assert event.reviewer == observation.reviewer == "Fixture reviewer"
    assert observation.result == "Duplicate rows on retry" and observation.limitations == [
        "Only staging",
    ]
    assert saved.bundle.gate.verdict is GateVerdict.BLOCKED
    assert not can_record_final_acceptance(saved)
    assert saved.bundle.findings == state.bundle.findings and not saved.review.final_acceptance
    assert app.button(key="record_final_acceptance").disabled
    assert app.session_state["runtime_verification_form_id"] != form
    assert app.button(key=runtime_key(app, "request_runtime_changes")).disabled
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert not any("Unrun test worksheet" in c.value for c in app.code)
    assert "Unrun test worksheet" not in record.read_text()
    reopened = reopen(state.review.review_id)
    assert any("Linked to current change request" in c.value for c in reopened.caption)
    assert all("change request" in action for action in _e4_actions(reopened))


@pytest.mark.parametrize("change", ["result", "reviewer", "level", "both"])
def test_change_request_requires_the_reviewed_observation_and_one_explicit_action(
    tmp_path, monkeypatch, change,
):
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    state = _review_requiring(EvidenceLevel.E3)
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    app = _fill_external_verification(reopen(state.review.review_id))
    if change == "level":
        app.selectbox(key=runtime_key(app, "runtime_evidence_level")).set_value(EvidenceLevel.E4)
    elif change == "both":
        app.button(key=runtime_key(app, "save_runtime_evidence")).click()
    else:
        app.text_input(key=runtime_key(app, "runtime_" + change)).set_value("Changed value")
    app.button(key=runtime_key(app, "request_runtime_changes")).click().run()
    assert not app.exception and record.read_bytes() == before
    assert app.session_state["review_state"] == state
    if change == "level":
        assert app.button(key=runtime_key(app, "request_runtime_changes")).disabled
    assert app.text_area(key=runtime_key(app, "runtime_scenario")).value == "Export CSV"


def test_accepted_review_locks_the_change_request_action(tmp_path, monkeypatch):
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    state = _previous_policy_record(accepted=True)
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    app = reopen(state.review.review_id)
    assert app.button(key=runtime_key(app, "request_runtime_changes")).disabled
    assert not app.exception and record.read_bytes() == before


@pytest.mark.parametrize("stale", [False, True])
def test_repeat_failure_on_another_build(tmp_path, monkeypatch, stale):
    from tests.reviews.test_repeat_build import repeat_builds

    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(tmp_path / "reviews"))
    store = JsonReviewStore(tmp_path / "reviews")
    baseline, target = repeat_builds(store)
    app = reopen(target.review.review_id)
    app.selectbox(key="saved_comparison_baseline").set_value(
        f"saved:{baseline.review.review_id}"
    ).run()
    app.button(key="compare_saved_analysis").click().run()
    assert not app.exception
    assert not app.text_area(key=runtime_key(app, "runtime_scenario")).value
    next(t for t in app.toggle if t.label == "Inspect failed setup from baseline").set_value(
        True
    ).run()
    assert any("Export twice" in t.value for t in app.text)
    next(b for b in app.button if b.label == "Use setup from baseline").click().run()
    assert not app.exception
    assert app.text_area(key=runtime_key(app, "runtime_scenario")).value == "Export twice"
    assert app.text_input(key=runtime_key(app, "runtime_environment")).value == "QA lab"
    for key in ("runtime_result", "runtime_artifact_reference", "runtime_reviewer"):
        assert not app.text_input(key=runtime_key(app, key)).value
    assert not app.text_area(key=runtime_key(app, "runtime_limitations")).value
    assert store.load(target.review.review_id) == target
    app.text_input(key=runtime_key(app, "runtime_result")).set_value("No duplicate rows")
    app.text_input(key=runtime_key(app, "runtime_reviewer")).set_value("Fresh QA")
    app.text_input(key=runtime_key(app, "runtime_artifact_reference")).set_value("new-run").run()
    save = app.button(key=runtime_key(app, "save_runtime_evidence"))
    assert not save.disabled
    if stale:
        baseline.review.tool_version = baseline.bundle.review.tool_version = "changed"
        store.save(baseline)
    save.click().run()
    assert not app.exception and store.load(baseline.review.review_id) == baseline
    result = store.load(target.review.review_id)
    if stale:
        assert result == target and app.session_state["review_state"] == target
        assert app.button(key=runtime_key(app, "request_runtime_changes")).disabled
        assert app.text_input(key=runtime_key(app, "runtime_result")).value == "No duplicate rows"
        next(b for b in app.button if b.label == "Discard baseline draft").click().run()
        assert not app.text_area(key=runtime_key(app, "runtime_scenario")).value
    else:
        check, = result.bundle.runtime_evidence
        assert check.head_sha == target.review.head_sha
        assert check.scenario == "Export twice" and check.reviewer == "Fresh QA"
        assert not result.review.final_acceptance and "private_" not in result.model_dump_json()


def _open_failed_check(tmp_path, monkeypatch):
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request
    from tests.reviews.test_lifecycle import scoped_runtime_evidence

    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    store = JsonReviewStore(storage)
    state = _review_requiring(EvidenceLevel.E4)
    observation = scoped_runtime_evidence(
        head_sha=state.review.head_sha, result="Unexpected duplicate rows",
        scenario="Export twice", environment="Test tenant", limitations=["One browser"],
    )
    state = append_runtime_change_request(state, observation, comment="Fix duplicate rows.")
    record = store.save(state)
    return reopen(state.review.review_id), state, store, record


def _recheck_button(app):
    return next(b for b in app.button if b.label == "Reuse scenario and environment")


def test_recheck_reuses_only_setup_and_keeps_failed_observation_until_a_new_decision(
    tmp_path, monkeypatch,
):
    app, state, store, record = _open_failed_check(tmp_path, monkeypatch)
    before = record.read_bytes()
    previous = state.bundle.runtime_evidence[0]
    form = app.session_state["runtime_verification_form_id"]
    assert not _recheck_button(app).disabled
    _recheck_button(app).click().run()
    assert not app.exception
    new_form = app.session_state["runtime_verification_form_id"]
    assert new_form not in (form, previous.runtime_evidence_id)
    assert app.text_area(key=runtime_key(app, "runtime_scenario")).value == previous.scenario
    assert app.text_input(key=runtime_key(app, "runtime_environment")).value == previous.environment
    for field in ("runtime_artifact_reference", "runtime_result", "runtime_reviewer"):
        assert not app.text_input(key=runtime_key(app, field)).value
    assert not app.text_area(key=runtime_key(app, "runtime_limitations")).value
    assert app.selectbox(key=runtime_key(app, "runtime_evidence_level")).value == EvidenceLevel.E3
    assert _recheck_button(app).disabled
    assert app.button(key=runtime_key(app, "request_runtime_changes")).disabled
    panel = next(e for e in app.expander if e.label.startswith("Record optional external"))
    assert previous.result in [t.value for t in panel.text]
    assert any("Previous observation" in c.value for c in panel.caption)
    app.text_input(key=runtime_key(app, "runtime_result")).set_value("No duplicates")
    app.text_input(key=runtime_key(app, "runtime_artifact_reference")).set_value("run-002")
    app.text_input(key=runtime_key(app, "runtime_reviewer")).set_value("Second reviewer").run()
    assert app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
    app.selectbox(key=runtime_key(app, "runtime_evidence_level")).set_value(EvidenceLevel.E4).run()
    assert app.session_state["review_state"] == state and record.read_bytes() == before
    app.button(key=runtime_key(app, "save_runtime_evidence")).click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    first, second = saved.bundle.runtime_evidence
    assert first == previous and saved.resolution_events[0] == state.resolution_events[0]
    assert saved.resolution_events[1].runtime_evidence_id == second.runtime_evidence_id == new_form
    assert second.scenario == first.scenario and second.environment == first.environment
    assert second.result == "No duplicates" and second.artifact_reference == "run-002"
    assert second.reviewer == "Second reviewer" and not second.limitations
    assert not saved.review.final_acceptance
    assert any("Historical observation" in c.value for c in app.caption)
    assert not any(b.label == "Reuse scenario and environment" for b in app.button)


def test_recheck_warns_before_saving_and_clears_when_the_reviewer_corrects_fields(
    tmp_path, monkeypatch,
):
    app, state, _, record = _open_failed_check(tmp_path, monkeypatch)
    before = record.read_bytes()
    previous = state.bundle.runtime_evidence[0]
    _recheck_button(app).click().run()
    ref = app.text_input(key=runtime_key(app, "runtime_artifact_reference"))
    ref.set_value(" " + previous.artifact_reference + " ")
    app.text_area(key=runtime_key(app, "runtime_scenario")).set_value("Different action")
    app.text_input(key=runtime_key(app, "runtime_environment")).set_value("Second tenant").run()
    notices = ("Same artifact reference", "Scenario changed", "Environment changed")
    for notice in notices:
        assert any(notice in w.value for w in app.warning)
    app.text_input(key=runtime_key(app, "runtime_artifact_reference")).set_value("second-artifact")
    app.text_area(key=runtime_key(app, "runtime_scenario")).set_value(previous.scenario)
    app.text_input(key=runtime_key(app, "runtime_environment")).set_value(previous.environment)
    app.run()
    assert not any(n in w.value for w in app.warning for n in notices)
    assert not app.exception and record.read_bytes() == before
    assert app.session_state["review_state"] == state


@pytest.mark.parametrize("change", ["draft", "reviewer", "new_failure"])
def test_delayed_recheck_cannot_replace_a_draft_or_follow_a_different_context(
    tmp_path, monkeypatch, change,
):
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request

    app, state, store, record = _open_failed_check(tmp_path, monkeypatch)
    click = _recheck_button(app)
    if change == "draft":
        app.text_area(key=runtime_key(app, "runtime_scenario")).set_value("Keep my draft")
    elif change == "reviewer":
        app.text_input(key="decision_reviewer").set_value("Another reviewer")
    else:
        later = state.bundle.runtime_evidence[0].model_copy(update={
            "runtime_evidence_id": "run-later", "scenario": "Different test",
        })
        state = append_runtime_change_request(state, later, comment="Another failure.")
        store.save(state)
    before = record.read_bytes()
    click.click().run()
    assert not app.exception and app.session_state["review_state"] == state
    assert record.read_bytes() == before
    expected = "Keep my draft" if change == "draft" else ""
    assert app.text_area(key=runtime_key(app, "runtime_scenario")).value == expected
    assert not app.text_input(key=runtime_key(app, "runtime_environment")).value
    assert _recheck_button(app).disabled == (change == "draft")


def _verification_payload(app: AppTest) -> WidgetStates:
    save = app.button(key=runtime_key(app, "save_runtime_evidence")).click()
    runtime_ids = {
        widget.id for widget in [*app.text_input, *app.text_area, *app.selectbox]
        if widget.key and widget.key.startswith("runtime_")
    }
    runtime_ids.add(save.id)
    payload = WidgetStates()
    payload.widgets.extend(
        widget for widget in app._tree.get_widget_states().widgets if widget.id in runtime_ids
    )
    return payload


def _empty_verification_fields(app: AppTest) -> None:
    form_id = app.session_state["runtime_verification_form_id"]
    for widget in [*app.text_input, *app.text_area]:
        if widget.key and widget.key.endswith(form_id):
            widget.set_value("")
    app.selectbox(key=runtime_key(app, "runtime_evidence_level")).set_value(EvidenceLevel.E3)


@pytest.mark.parametrize("transition", ["switch", "clear", "save", "partial"])
def test_retired_resolution_submit_cannot_append_a_decision(tmp_path, monkeypatch, transition):
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    review_id, record = _save_cli_review(tmp_path / "delayed", storage, EvidenceLevel.E3)
    app = reopen(review_id).selectbox(key="selected_criterion").set_value("AC-01").run()
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED)
    app.text_area(key="resolution_note").set_value("This applies to the first requirement").run()
    save = app.button(key="save_resolution").click()
    ids = {
        save.id,
        app.selectbox(key="resolution_decision").id,
        app.text_area(key="resolution_note").id,
    }
    payload = WidgetStates()
    payload.widgets.extend(w for w in app._tree.get_widget_states().widgets if w.id in ids)
    if transition == "save":
        save.run()
    else:
        save.set_value(False)
        if transition == "switch":
            app.selectbox(key="selected_criterion").set_value("AC-02").run()
        else:
            app.button(key="clear_criterion_detail_drafts").click().run()
    current_note = "Keep this incomplete draft" if transition == "partial" else ""
    if current_note:
        app.text_area(key="resolution_note").set_value(current_note).run()
    current = "AC-02" if transition == "switch" else "AC-01"
    state = JsonReviewStore(storage).load(review_id)
    assert len(state.resolution_events) == int(transition == "save")
    original = record.read_bytes()
    for _ in range(2):
        app = app._run(payload)
        assert not app.exception
        assert app.selectbox(key="selected_criterion").value == current
        assert app.session_state["review_state"] == state and record.read_bytes() == original
        assert app.selectbox(key="resolution_decision").value is None
        assert app.text_area(key="resolution_note").value == current_note
        assert app.button(key="save_resolution").disabled


@pytest.mark.parametrize("change", ["reviewer", "choice", "note"])
def test_resolution_submit_requires_the_displayed_reviewer_and_choice(
    tmp_path, monkeypatch, change,
):
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    review_id, record = _save_cli_review(tmp_path / "change", storage, EvidenceLevel.E3)
    original = record.read_bytes()
    app = reopen(review_id).selectbox(key="selected_criterion").set_value("AC-01").run()
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED)
    app.text_area(key="resolution_note").set_value("Keep the human rationale").run()
    note = "Check the new rationale" if change == "note" else "Keep the human rationale"
    if change == "reviewer":
        app.text_input(key="decision_reviewer").set_value("Another reviewer")
    elif change == "note":
        app.text_area(key="resolution_note").set_value(note)
    else:
        app.selectbox(key="resolution_decision").set_value(HumanDecision.ACCEPTED_EXCEPTION)
    app.button(key="save_resolution").click().run()
    assert not app.exception and not app.session_state["review_state"].resolution_events
    assert record.read_bytes() == original
    assert app.text_area(key="resolution_note").value == note
    assert any("No resolution was saved" in w.value for w in app.warning)
    app.button(key="save_resolution").click().run()
    event, = JsonReviewStore(storage).load(review_id).resolution_events
    assert event.criterion_id == "AC-01" and event.comment == note
    assert event.reviewer == ("Another reviewer" if change == "reviewer" else "Local reviewer")
    assert event.decision == (
        HumanDecision.ACCEPTED_EXCEPTION if change == "choice" else HumanDecision.CHANGE_REQUIRED
    )


@pytest.mark.parametrize(("field", "value"), [
    ("runtime_evidence_level", EvidenceLevel.E4),
    ("runtime_reviewer", "New reviewer"),
    ("runtime_result", "Changed observation"),
    ("runtime_limitations", "One environment only"),
])
def test_verification_submit_cannot_change_the_displayed_observation_or_level(
    tmp_path, monkeypatch, field, value,
):
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    review_id, record = _save_cli_review(tmp_path / "verified", storage, EvidenceLevel.E3)
    original = record.read_bytes()
    app = reopen(review_id).selectbox(key="selected_criterion").set_value("AC-01").run()
    app = _fill_external_verification(app)
    form = app.session_state["runtime_verification_form_id"]
    widget = {
        "runtime_evidence_level": app.selectbox, "runtime_limitations": app.text_area,
    }.get(field, app.text_input)
    widget(key=runtime_key(app, field)).set_value(value)
    app.button(key=runtime_key(app, "save_runtime_evidence")).click().run()
    assert not app.exception and record.read_bytes() == original
    assert not app.session_state["review_state"].bundle.runtime_evidence
    assert not app.session_state["review_state"].resolution_events
    assert app.session_state["runtime_verification_form_id"] == form
    assert app.session_state[runtime_key(app, field)] == value
    assert any("No external verification was saved" in w.value for w in app.warning)
    app.button(key=runtime_key(app, "save_runtime_evidence")).click().run()
    state = JsonReviewStore(storage).load(review_id)
    verification, = state.bundle.runtime_evidence
    event, = state.resolution_events
    assert event.runtime_evidence_id == verification.runtime_evidence_id == form
    level = EvidenceLevel.E4 if field == "runtime_evidence_level" else EvidenceLevel.E3
    assert verification.evidence_level == event.claimed_evidence_level == level
    assert verification.reviewer == event.reviewer
    assert verification.criterion_id == event.criterion_id == "AC-01"
    assert not state.review.final_acceptance


def test_delayed_verification_cannot_save_against_another_criterion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    review_id, record = _save_cli_review(tmp_path / "delayed", storage, EvidenceLevel.E4)
    store = JsonReviewStore(storage)
    state = store.load(review_id)
    original = record.read_bytes()
    app = reopen(review_id).selectbox(key="selected_criterion").set_value("AC-01").run()
    app = _fill_external_verification(app)
    app = app.selectbox(key=runtime_key(app, "runtime_evidence_level")).set_value(
        EvidenceLevel.E4
    ).run()
    payload = _verification_payload(app)
    app.button(key=runtime_key(app, "save_runtime_evidence")).set_value(False)
    _empty_verification_fields(app)
    app = app.selectbox(key="selected_criterion").set_value("AC-02").run()
    app = app._run(payload)

    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-02"
    assert app.session_state["review_state"] == state
    assert store.load(review_id) == state
    assert record.read_bytes() == original
    assert app.text_input(key=runtime_key(app, "runtime_artifact_reference")).value == ""
    assert app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
    app = app.selectbox(key="selected_criterion").set_value("AC-01").run()
    app = app._run(payload)
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.session_state["review_state"] == state
    assert record.read_bytes() == original


@pytest.mark.parametrize("transition", ["clear", "reopen", "save", "interrupted_save"])
def test_retired_verification_submission_cannot_write_on_same_criterion(
    transition: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    review_id, record = _save_cli_review(tmp_path / "replay", storage, EvidenceLevel.E3)
    store = JsonReviewStore(storage)
    original = store.load(review_id)
    app = reopen(review_id).selectbox(key="selected_criterion").set_value("AC-01").run()
    app = _fill_external_verification(app)
    payload = _verification_payload(app)
    save = app.button(key=runtime_key(app, "save_runtime_evidence"))
    if transition in {"clear", "reopen"}:
        save.set_value(False)
        if transition == "clear":
            app = app.button(key="clear_criterion_detail_drafts").click().run()
        else:
            # Return to a clean form first so the ordinary reopen action is available.
            _empty_verification_fields(app)
            app = app.run().button(key="reopen_review").click().run()
            app = app.selectbox(key="selected_criterion").set_value("AC-01").run()
    elif transition == "interrupted_save":
        set_state = SessionStateProxy.__setitem__
        interrupted = False

        def interrupt_after_append(proxy, key, value):
            nonlocal interrupted
            set_state(proxy, key, value)
            if key == "review_state" and value.bundle.runtime_evidence and not interrupted:
                interrupted = True
                st.rerun()

        with patch.object(SessionStateProxy, "__setitem__", interrupt_after_append):
            app = save.run()
        assert interrupted
    else:
        app = save.run()

    expected = store.load(review_id)
    if transition in {"clear", "reopen"}:
        assert expected == original
    else:
        evidence, = expected.bundle.runtime_evidence
        event, = expected.resolution_events
        assert evidence.criterion_id == event.criterion_id == "AC-01"
        assert event.runtime_evidence_id == evidence.runtime_evidence_id
    saved_bytes = record.read_bytes()
    app = app._run(payload)
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.session_state["review_state"] == expected
    assert record.read_bytes() == saved_bytes
    assert app.text_input(key=runtime_key(app, "runtime_artifact_reference")).value == ""
    assert app.button(key=runtime_key(app, "save_runtime_evidence")).disabled


def test_check_plan_tracks_selected_requirement_without_touching_observations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.web import deferred_exports
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from tests.ci_comparison_fixture import ci_comparison_inputs

    downloads = {}
    prepare = deferred_exports.deferred_review_export

    def capture(source, renderer, **kwargs):
        downloads[renderer] = prepare(source, renderer, **kwargs)
        return downloads[renderer]

    monkeypatch.setattr(deferred_exports, "deferred_review_export", capture)
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    state = ci_comparison_inputs()[0]
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    app = reopen(state.review.review_id)
    for criterion in state.bundle.criteria[:2]:
        app.selectbox(key="selected_criterion").set_value(criterion.criterion_id).run()
        assert not app.exception
        panel, = [e for e in app.expander if e.label.startswith("Plan this check")]
        plan = panel.code[0].value
        assert criterion.text in plan and state.review.head_sha in plan
        assert "No cited test source" in plan and "E3" in plan
        assert all(c.text not in plan for c in state.bundle.criteria if c != criterion)
        assert app.text_area(key=runtime_key(app, "runtime_scenario")).value == ""
        assert app.text_input(key=runtime_key(app, "runtime_result")).value == ""
        assert app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
        assert app.session_state["review_state"] == state and record.read_bytes() == before
    previous = [downloads[renderer] for renderer in (export_html, export_markdown)]
    for callback, renderer in zip(previous, (export_html, export_markdown), strict=True):
        report = callback()
        assert "Proposed check · AC-02" in report and report == renderer(state)
    app.session_state["source_authority_guard"].block(state)
    app.run()
    assert not any(e.label.startswith("Plan this check") for e in app.expander)
    for callback in previous:
        with pytest.raises(deferred_exports.DeferredExportUnavailable):
            callback()
    assert record.read_bytes() == before


def test_plan_inspects_only_current_static_lines_without_changing_a_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state
    from scopeproof_core.reviews.selected_references import selectable_reference_lines
    from tests.reviews.test_reference_audit import correct
    from tests.reviews.test_related_source import changed
    from tests.reviews.test_selected_references import append

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "c" * 40
    snapshot.files = [
        changed("src/export.py", "category_filter()", "build_header()"),
        changed("tests/test_export.py", "assert retired()", "assert current()"),
    ]
    state = new_review_state(build_review(snapshot, {
        "source_text": "Record category_filter\nUse build_header",
        "criteria": [
            {"criterion_id": "AC-01", "text": "Record category_filter"},
            {"criterion_id": "AC-02", "text": "Use build_header"},
        ],
    }))
    first, second = [row for row in selectable_reference_lines(state, snapshot)
                     if row.file_path.startswith("tests/")]
    state = correct(append(state, snapshot, first), snapshot, selected=second)
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    app = reopen(state.review.review_id)

    def inspected():
        assert not app.exception
        panel, = [e for e in app.expander if e.label.startswith("Plan this check")]
        popover, = panel.get("popover")
        assert not popover.get("button") and not popover.get("selectbox")
        assert "assert current()" not in panel.code[0].value
        return [element.value for element in popover.get("code")]

    app.selectbox(key="selected_criterion").set_value("AC-02").run()
    assert inspected() == ["build_header()"]
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    assert inspected() == ["category_filter()", "assert current()"]
    app.text_area(key="resolution_note").set_value("Keep this reviewer draft").run()
    assert inspected() == ["category_filter()", "assert current()"]
    assert app.text_area(key="resolution_note").value == "Keep this reviewer draft"
    app.selectbox(key="selected_reference_action").set_value("Withdraw").run()
    app.text_area(key="selected_reference_reason").set_value("Review this selection").run()
    assert inspected() == ["category_filter()", "assert current()"]
    assert app.text_area(key="selected_reference_reason").value == "Review this selection"
    assert app.text_area(key="resolution_note").value == "Keep this reviewer draft"
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_e4_guidance_preserves_partial_ingestion_recovery() -> None:
    from apps.web.view_models import criterion_next_actions

    state = _review_requiring(EvidenceLevel.E4)
    assert state.bundle is not None
    bundle = state.bundle
    bundle.review.ingestion_state = IngestionState.PARTIAL
    bundle.review.skipped_files = ["constructed/skipped.py"]
    bundle.findings[0].recommended_action = "Review skipped content before deciding."
    assert criterion_next_actions(bundle, suggest_external_verification=True) == {
        "AC-01": "Review skipped content before deciding.",
    }


def test_e4_guidance_prioritizes_source_recovery_over_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    state = _previous_policy_record(accepted=True)
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    app = reopen(state.review.review_id)
    app.session_state["source_authority_guard"].block(state)
    app = app.run()

    assert not app.exception
    actions = _e4_actions(app)
    assert len(actions) == 2
    assert all("workbench recovery guidance" in action for action in actions)
    assert all("Revoke final acceptance" not in action for action in actions)
    assert all("Record optional external verification" not in action for action in actions)
    assert "**Decision status: Refresh required**" in [item.value for item in app.markdown]
    assert record.read_bytes() == before


def test_reopened_e4_criterion_rejects_e3_but_accepts_explicit_e4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    review_id, record = _save_cli_review(tmp_path / "e4", storage, EvidenceLevel.E4)
    store = JsonReviewStore(storage)
    app = reopen(review_id).selectbox(key="selected_criterion").set_value("AC-02").run()
    app.selectbox(key="resolution_decision").set_value(HumanDecision.ACCEPTED)
    app.text_area(key="resolution_note").set_value("Reviewed the CSV header evidence")
    app = app.run().button(key="save_resolution").click().run()
    app = app.selectbox(key="selected_criterion").set_value("AC-01").run()
    before = store.load(review_id)
    before_bytes = record.read_bytes()
    assert before.bundle is not None
    assert before.bundle.criteria[0].required_evidence_level is EvidenceLevel.E4
    assert [resolution.criterion_id for resolution in before.bundle.resolutions] == ["AC-02"]
    assert not can_record_final_acceptance(before)
    actions = _e4_actions(app)
    assert len(actions) == 3
    assert all("explicit human acceptance for the reviewed PR head" in action for action in actions)
    assert all("Record optional external verification (E3/E4)" in action for action in actions)

    app = _fill_external_verification(app)
    assert app.selectbox(key=runtime_key(app, "runtime_evidence_level")).value is EvidenceLevel.E3
    button = app.button(key=runtime_key(app, "save_runtime_evidence"))
    # Send a click that was queued before the disabled state reached the client.
    button.proto.disabled = False
    app = button.click().run()

    assert not app.exception
    assert app.session_state["review_state"] == before
    assert store.load(review_id) == before
    assert record.read_bytes() == before_bytes
    assert app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
    assert app.button(key="record_final_acceptance").disabled
    assert any(
        "This criterion requires E4. Select E4 only when you have explicit human acceptance "
        "for the reviewed commit." in item.value
        for item in [*app.caption, *app.warning, *app.info]
    )

    app = app.selectbox(key=runtime_key(app, "runtime_evidence_level")).set_value(
        EvidenceLevel.E4
    ).run()
    assert not app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
    app = app.button(key=runtime_key(app, "save_runtime_evidence")).click().run()

    assert not app.exception
    after = store.load(review_id)
    assert after == app.session_state["review_state"]
    assert after.bundle is not None
    runtime_item, = after.bundle.runtime_evidence
    assert runtime_item.criterion_id == "AC-01"
    assert runtime_item.evidence_level is EvidenceLevel.E4
    event = after.resolution_events[-1]
    assert event.decision is HumanDecision.MANUALLY_VERIFIED
    assert event.claimed_evidence_level is EvidenceLevel.E4
    assert event.runtime_evidence_id == runtime_item.runtime_evidence_id
    assert can_record_final_acceptance(after)
    assert not app.button(key="record_final_acceptance").disabled
    assert after.review.final_acceptance is False
    assert all("Review the recorded E4 verification" in action for action in _e4_actions(app))


@pytest.mark.parametrize("recorded_acceptance", [False, True], ids=["pending", "recorded"])
def test_reopened_linked_e3_record_is_retained_and_requires_e4_for_acceptance(
    recorded_acceptance: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    review_id, record = _save_cli_review(tmp_path / "legacy", storage, EvidenceLevel.E4)
    store = JsonReviewStore(storage)
    legacy = append_resolution(
        store.load(review_id),
        ResolutionEvent(
            criterion_id="AC-02",
            decision=HumanDecision.ACCEPTED,
            reviewer="Fixture reviewer",
            comment="Reviewed the CSV header evidence",
        ),
    )
    assert legacy.bundle is not None
    # Represent a linked observation and decision admitted by the prior write policy.
    item = RuntimeEvidence(
        runtime_evidence_id="legacy-runtime-record",
        repository=legacy.review.repository,
        pr_number=legacy.review.pr_number,
        head_sha=legacy.review.head_sha,
        criterion_id="AC-01",
        artifact_reference="legacy-fixture-run",
        scenario="Export CSV",
        environment="Controlled fixture environment",
        result="Observed CSV export",
        reviewer="Legacy fixture reviewer",
        evidence_level=EvidenceLevel.E3,
    )
    event = ResolutionEvent(
        criterion_id="AC-01",
        decision=HumanDecision.MANUALLY_VERIFIED,
        comment="Observed CSV export in the earlier review",
        claimed_evidence_level=EvidenceLevel.E3,
        runtime_evidence_id=item.runtime_evidence_id,
        reviewer=item.reviewer,
        criteria_revision_number=legacy.criteria_revision.number,
    )
    legacy.bundle.runtime_evidence.append(item)
    legacy.resolution_events.append(event)
    legacy.bundle.resolutions = current_resolutions(
        legacy.resolution_events, legacy.criteria_revision.number,
    )
    if recorded_acceptance:
        legacy.resolution_events.append(ResolutionEvent(
            final_acceptance=True,
            reviewer="Legacy fixture reviewer",
            comment="Final acceptance recorded under the earlier policy",
            criteria_revision_number=legacy.criteria_revision.number,
        ))
        legacy.review.final_acceptance = True
        legacy.bundle.review.final_acceptance = True
    legacy.bundle.gate = evaluate_gate(
        legacy.bundle.review, legacy.bundle.criteria, legacy.bundle.findings,
        legacy.bundle.resolutions, legacy.bundle.evidence, legacy.bundle.file_scope_decisions,
    )
    store.save(legacy)
    original_bytes = record.read_bytes()

    app = reopen(review_id).selectbox(key="selected_criterion").set_value("AC-01").run()

    assert not app.exception
    assert app.session_state["review_state"] == legacy
    assert record.read_bytes() == original_bytes
    actions = _e4_actions(app)
    assert all(
        "Recorded E3 verification is below the E4 requirement" in action for action in actions
    ), actions
    if recorded_acceptance:
        assert all("Revoke final acceptance" in action for action in actions)
        assert legacy.bundle.gate.verdict is GateVerdict.READY
        assert "**Recorded verdict: Review complete**" in [item.value for item in app.markdown]
        assert "**Recorded review status: Review complete**" in [
            item.value for item in app.markdown
        ]
        assert not app.button(key="revoke_final_acceptance").disabled
    else:
        assert all("Record optional external verification (E3/E4)" in action for action in actions)
        assert app.button(key="record_final_acceptance").disabled
        assert not can_record_final_acceptance(legacy)
        assert not any(
            "Record final acceptance after reviewing every criterion" in item.value
            for item in app.markdown
        )
    assert any(
        "record E4 verification for AC-01" in item.value
        and "explicit reviewer decision" in item.value
        for item in app.caption
    )
    assert any(
        item.value.startswith(
            "Previously recorded manual verification is below the required evidence level "
            "for AC-01."
        )
        for item in app.warning
    )

    if recorded_acceptance:
        app = app.button(key="revoke_final_acceptance").click().run()
        assert not app.exception
        assert not store.load(review_id).review.final_acceptance
        assert app.button(key="record_final_acceptance").disabled
        assert all(
            "Record optional external verification (E3/E4)" in action
            for action in _e4_actions(app)
        )

    app = _fill_external_verification(app)
    app = app.selectbox(key=runtime_key(app, "runtime_evidence_level")).set_value(
        EvidenceLevel.E4
    ).run()
    app = app.button(key=runtime_key(app, "save_runtime_evidence")).click().run()

    assert not app.exception
    after = store.load(review_id)
    assert after.bundle is not None
    assert after.bundle.runtime_evidence[0] == item
    assert after.resolution_events[:len(legacy.resolution_events)] == legacy.resolution_events
    if recorded_acceptance:
        assert after.resolution_events[-2].final_acceptance is False
    assert can_record_final_acceptance(after)
    assert not app.button(key="record_final_acceptance").disabled


@pytest.mark.parametrize("final", [False, True])
def test_recheck_context_follows_current_verification_through_final_notes(
    tmp_path, monkeypatch, final,
):
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.lifecycle import append_external_verification
    from tests.reviews.test_lifecycle import linked_manual_event

    _, state, store, path = _open_failed_check(tmp_path, monkeypatch)
    observed = state.bundle.runtime_evidence[0].model_copy(update={
        "runtime_evidence_id": "private_followup", "environment": "private_new_environment",
        "result": "private_no_duplicates", "evidence_level": EvidenceLevel.E4,
    })
    state = append_external_verification(state, observed, linked_manual_event(
        runtime_evidence_id=observed.runtime_evidence_id, claimed_evidence_level=EvidenceLevel.E4,
    ))
    if final:
        state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    store.save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    label = "AC-01 · Change request at event 1 and verification at event 2"

    def inspect():
        assert not app.exception
        tip, = [w.value for w in app.warning if label in w.value]
        assert "Same artifact reference" in tip and "Environment changed" in tip
        assert "private_" not in tip and "Scenario changed" not in tip
        assert app.session_state["review_state"] == state and path.read_bytes() == before

    inspect()
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Keep my note intact").run()
    inspect()
    assert app.text_area(key="final_acceptance_note").value == "Keep my note intact"
    for report in (export_html(state), export_markdown(state).replace(chr(92), "")):
        summary = report.split("Review ID", 1)[0]
        assert label in summary and "Same artifact reference" in summary
        assert "private_" not in summary and "Keep my note intact" not in report
    assert path.read_bytes() == before


@pytest.mark.parametrize("final", [False, True])
def test_test_markers_stay_visible_without_ci_during_acceptance_and_revocation(
    tmp_path, monkeypatch, final,
):
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from tests.reviews.test_junit_suggestions import declaration_review
    from tests.saved_comparison_fixture import _with_recorded_acceptance

    state = _with_recorded_acceptance(
        declaration_review(script="test.skip('category filter', handler)"), accepted=final,
    )
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    path = JsonReviewStore(storage).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    assert not app.exception
    assert not any(e.label.startswith("Plan this check") for e in app.expander)
    heading = "Test markers on current sources"
    marker = "test.skip can mark a disabled"
    eid = state.bundle.findings[0].evidence_ids[0]

    def inspect():
        panel, = [e for e in app.expander if e.label.startswith(heading)]
        content = " ".join(t.value for t in panel.text)
        assert marker in content and "AC-01" in content and eid in content
        assert "ui/export.spec.ts" in content and "handler" not in content
        assert app.session_state["review_state"] == state and path.read_bytes() == before

    inspect()
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Keep this rationale").run()
    inspect()
    assert app.text_area(key="final_acceptance_note").value == "Keep this rationale"
    for report in (export_html(state), export_markdown(state).replace("\\", "")):
        assert heading in report and marker in report
        assert "Proposed check · AC-01" not in report and "Keep this rationale" not in report


def test_manual_boundary_selector_preserves_notes_and_resets_with_reviewer(tmp_path, monkeypatch):
    from scopeproof_core.reviews.lifecycle import new_review_state
    from scopeproof_core.verification.check_ideas import manual_worksheet
    from scopeproof_core.verification.plan import verification_plan
    from tests.verification.test_plan import _fixture

    text = "Export at most 5 rows. Import between 2 and 10 files."
    state = new_review_state(_fixture(text=text))
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    path = JsonReviewStore(storage).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Keep this draft").run()

    def choose(label):
        assert not app.exception
        return next(item for item in app.selectbox if item.label == label)

    choose("Choose a worksheet focus").select("boundary").run()
    label = "Choose a limit to check"
    assert choose(label).value is None
    plan = verification_plan(state.bundle, "AC-01")
    for position in (2, 1):
        choose(label).select(position).run()
        sheet, = [item.value for item in app.code if "Unrun test worksheet" in item.value]
        assert sheet == manual_worksheet(plan, "boundary", limit_number=position)
        assert app.text_area(key="resolution_note").value == "Keep this draft"
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert choose("Choose a worksheet focus").value is None
    assert not any(item.label == label for item in app.selectbox)
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_rate_planning_respects_the_selected_sentence_and_preserves_a_draft(tmp_path, monkeypatch):
    from scopeproof_core.reviews.lifecycle import new_review_state
    from scopeproof_core.verification.check_ideas import manual_worksheet
    from scopeproof_core.verification.plan import verification_plan
    from tests.verification.test_plan import _fixture

    text = "Allow 1 request per second. Allow at most 10 requests per hour."
    state = new_review_state(_fixture(text=text))
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(tmp_path))
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Keep my draft").run()
    next(s for s in app.selectbox if s.label == "Choose a worksheet focus").select("rate").run()
    label = "Choose a rate to check"
    plan = verification_plan(state.bundle, "AC-01")
    assert next(s for s in app.selectbox if s.label == label).value is None
    for number in (2, 1):
        next(s for s in app.selectbox if s.label == label).select(number).run()
        sheet, = [c.value for c in app.code if "Unrun test worksheet" in c.value]
        assert sheet == manual_worksheet(plan, "rate", sentence_number=number)
        assert ("Count 0 ·" in sheet) == (number == 1)
        assert app.text_area(key="resolution_note").value == "Keep my draft"
        assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not app.exception and not any(s.label == label for s in app.selectbox)
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_manual_worksheet_needs_no_ai_and_leaves_the_draft_untouched(tmp_path, monkeypatch):
    from tests.verification.test_plan import mixed_test_plan_state

    state = mixed_test_plan_state()
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    path = JsonReviewStore(storage).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Keep this reviewer draft").run()

    def choice():
        assert not app.exception
        return next(item for item in app.selectbox if item.label == "Choose a worksheet focus")

    def sheets():
        return [item.value for item in app.code if "Unrun test worksheet" in item.value]

    assert choice().value is None and not sheets()
    choice().select("repeat").run()
    sheet, = sheets()
    assert "Respect category_filter" in sheet and "Repeat the same action" in sheet
    assert "Test markers · 2 cited lines" in sheet and "export.spec.ts" not in sheet
    assert "Keep this reviewer draft" not in sheet and "private_" not in sheet
    assert not any(item.label == "Assistant reply (JSON)" for item in app.text_area)
    choice().select("event").run()
    event_sheet, = sheets()
    assert event_sheet.count("Observed event count  ____") == 3
    assert "Repeat the same action" not in event_sheet
    assert app.text_area(key="resolution_note").value == "Keep this reviewer draft"
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert choice().value is None and not sheets()
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_oversize_requirement_keeps_the_manual_plan_without_a_partial_prompt(tmp_path, monkeypatch):
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.verification.test_plan import _fixture

    wording = "Preserve " + "all rows " * 460 + "including the final row."
    state = new_review_state(_fixture(text=wording))
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(tmp_path))
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    assert not app.exception
    assert any("too long for a single request" in m.value for m in app.info)
    assert not any(t.label.startswith("Explore test ideas") for t in app.toggle)
    assert not any("untrusted" in c.value for c in app.code)
    next(t for t in app.selectbox if t.label == "Choose a worksheet focus").select("repeat").run()
    sheet, = [c.value for c in app.code if c.value.startswith("Unrun test worksheet")]
    assert wording in sheet and "No test ran" in sheet
    assert not app.exception and path.read_bytes() == before


def test_open_reply_keeps_manual_limit_checks_separate_until_the_reply_changes(
    tmp_path, monkeypatch,
):
    import json

    from scopeproof_core.reviews.lifecycle import new_review_state
    from scopeproof_core.verification.check_ideas import manual_worksheet
    from scopeproof_core.verification.plan import verification_plan
    from tests.verification.test_plan import _fixture

    text = "Retry upload. Export at most 5 rows. Import between 2 and 10 files."
    state = new_review_state(_fixture(text=text))
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(tmp_path))
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Keep my draft").run()
    next(t for t in app.toggle if t.label.startswith("Explore test ideas")).set_value(True).run()
    prompt, = [c.value for c in app.code if "untrusted" in c.value]
    request = json.loads(prompt.splitlines()[-1])

    def reply():
        return next(t for t in app.text_area if t.label == "Assistant reply (JSON)")

    def choose(label):
        assert not app.exception
        return next(t for t in app.selectbox if t.label == label)

    def worksheets():
        return [c.value for c in app.code if c.value.startswith("Unrun test worksheet")]

    payload = {
        "context": request["context"], "ideas": [{"quote": "Retry upload", "focus": "repeat"}],
    }
    raw = json.dumps(payload)
    reply().set_value(raw).run()
    picker = "Prepare a test worksheet"
    focus = "Choose a worksheet focus"
    assert "Choose my own focus" in choose(picker).options
    assert "Manual · Sentence 3 · Boundary" in choose(picker).options
    choose(picker).select(-3).run()
    assert "Selected limit 2 · Import between 2 and 10 files." in worksheets()[0]
    assert not any(t.label == focus for t in app.selectbox)
    choose(picker).select(0).run()
    assert choose(focus).value is None and not worksheets()
    choose(focus).select("boundary").run()
    choose("Choose a limit to check").select(2).run()
    plan = verification_plan(state.bundle, "AC-01")
    assert worksheets() == [manual_worksheet(plan, "boundary", limit_number=2)]
    assert reply().value == raw
    choose(picker).select(1).run()
    assert len(worksheets()) == 1 and "Repeat the same action" in worksheets()[0]
    choose(picker).select(0).run()
    choose(focus).select("permission").run()
    reply().set_value(raw.replace("repeat", "ordering")).run()
    assert choose(picker).value is None and not worksheets()
    choose(picker).select(0).run()
    assert choose(focus).value is None
    reply().set_value(json.dumps({**payload, "ideas": []})).run()
    assert choose(focus).value is None
    choose(focus).select("repeat").run()
    assert worksheets() == [manual_worksheet(plan, "repeat")]
    rejected = json.dumps({**payload, "extra": "private_invalid"})
    reply().set_value(rejected).run()
    assert not worksheets() and not any(t.label == focus for t in app.selectbox)

    def recover():
        return next(c for c in app.checkbox if c.label == "Plan manually without using this reply")

    assert not recover().value and not any(t.label == picker for t in app.selectbox)
    recover().check().run()
    assert choose(focus).value is None and not worksheets()
    choose(focus).select("boundary").run()
    choose("Choose a limit to check").select(1).run()
    assert worksheets() == [manual_worksheet(plan, "boundary", limit_number=1)]
    assert reply().value == rejected and app.error
    assert not any("private_invalid" in t.value for t in [*app.text, *app.code, *app.error])
    reply().set_value("invalid").run()
    assert not recover().value and not worksheets()
    recover().check().run()
    choose(focus).select("repeat").run()
    reply().set_value(raw).run()
    assert choose(picker).value is None and not worksheets() and not app.error
    assert not any(t.label == focus for t in app.selectbox)
    assert app.text_area(key="resolution_note").value == "Keep my draft"
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert path.read_bytes() == before and app.session_state["review_state"] == state


def test_omitted_permission_restriction_keeps_the_decision_draft(tmp_path, monkeypatch):
    import json

    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.verification.test_plan import _fixture

    rule = "No guest is allowed to export invoices."
    state = new_review_state(_fixture(text="Preview invoices. " + rule))
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(tmp_path))
    path = JsonReviewStore(tmp_path).save(state)
    original = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Keep the draft").run()
    next(t for t in app.toggle if t.label.startswith("Explore test ideas")).set_value(True).run()
    prompt, = [c.value for c in app.code if "untrusted" in c.value]
    context = json.loads(prompt.splitlines()[-1])["context"]

    def reply(quote):
        field = next(t for t in app.text_area if t.label == "Assistant reply (JSON)")
        field.set_value(json.dumps({"context": context, "ideas": [
            {"quote": quote, "focus": "permission"},
        ]})).run()
        assert not app.exception

    reply("Preview invoices")
    picker = next(s for s in app.selectbox if s.label == "Prepare a test worksheet")
    option = "Manual · Sentence 2 · Prohibition"
    picker.select_index(picker.options.index(option)).run()
    assert any(f"Selected prohibition · Sentence 2 · {rule}" in c.value for c in app.code)
    reply("allowed to export invoices")
    assert any("complete phrase" in e.value for e in app.error)
    assert not any("Selected prohibition" in c.value for c in app.code)
    assert app.text_area(key="resolution_note").value == "Keep the draft"
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert path.read_bytes() == original and app.session_state["review_state"] == state


@pytest.mark.parametrize("condition", ["unless approved", "when the account is locked"])
def test_unquoted_condition_and_prohibition_offer_independent_worksheets(
    tmp_path, monkeypatch, condition,
):
    import json

    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.verification.test_plan import _fixture

    wording = f"Never retry. Guests cannot delete {condition}. Never resend."
    state = new_review_state(_fixture(text=wording))
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(tmp_path))
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Preserve this note").run()
    next(t for t in app.toggle if t.label.startswith("Explore test ideas")).set_value(True).run()
    prompt, = [c.value for c in app.code if "untrusted" in c.value]
    request = json.loads(prompt.splitlines()[-1])
    reply = {"context": request["context"], "ideas": [{"quote": "Never retry", "focus": "repeat"}]}
    next(t for t in app.text_area if t.label == "Assistant reply (JSON)").set_value(
        json.dumps(reply),
    ).run()
    for label, n, focus in (
        ("Manual", 2, "Condition"), ("Manual", 2, "Prohibition"),
        ("Manual", 3, "Prohibition"), ("Also check", 1, "Prohibition"),
    ):
        picker = next(s for s in app.selectbox if s.label == "Prepare a test worksheet")
        option = f"{label} · Sentence {n} · {focus}"
        assert picker.options.count(option) == 1
        picker.select_index(picker.options.index(option)).run()
        assert not app.exception
        assert any(f"Selected {focus.lower()} · Sentence {n} ·" in c.value for c in app.code)
        assert not app.text_input(key=runtime_key(app, "runtime_result")).value
        assert app.text_area(key="resolution_note").value == "Preserve this note"
    assert path.read_bytes() == before


def test_assistant_highlights_unquoted_conditions_without_touching_the_draft(tmp_path, monkeypatch):
    import json

    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.verification.test_plan import _fixture

    wording = "Retry upload. Send only to managers. Do not silently retry. Save unless locked."
    state = new_review_state(_fixture(text=wording))
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(tmp_path))
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Keep my draft").run()
    next(t for t in app.toggle if t.label.startswith("Explore test ideas")).set_value(True).run()
    prompt, = [c.value for c in app.code if "untrusted" in c.value]
    request = json.loads(prompt.splitlines()[-1])
    ideas = [{"quote": "Retry upload", "focus": "repeat"}]

    def send_reply():
        reply = next(t for t in app.text_area if t.label == "Assistant reply (JSON)")
        reply.set_value(json.dumps({"context": request["context"], "ideas": ideas})).run()
        assert not app.exception

    send_reply()
    assert any("sentence 2 (condition)" in w.value for w in app.info)
    assert any("sentence 3 (negation)" in w.value for w in app.info)
    picker = next(s for s in app.selectbox if s.label == "Prepare a test worksheet")
    assert "Manual · Sentence 2 · Condition" in picker.options
    assert "Manual · Sentence 3 · Prohibition" in picker.options
    picker.select(-3).run()
    assert any("Selected prohibition · Sentence 3 · Do not silently retry." in c.value
               for c in app.code)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    next(s for s in app.selectbox if s.label == picker.label).select(-2).run()
    assert any("Selected condition · Sentence 2 · Send only to managers." in c.value
               for c in app.code)
    assert not any(s.label == "Choose a worksheet focus" for s in app.selectbox)
    next(s for s in app.selectbox if s.label == "Prepare a test worksheet").select(0).run()
    focus = next(s for s in app.selectbox if s.label == "Choose a worksheet focus")
    focus.select("condition").run()
    selector = next(s for s in app.selectbox if s.label == "Choose a condition to check")
    assert selector.value is None
    selector.select(2).run()
    assert any("Selected condition · Sentence 2 · Send only to managers." in c.value
               for c in app.code)
    assert not any("Selected condition · Sentence 4" in c.value for c in app.code)
    ideas.append({"quote": "Send only to managers", "focus": "permission"})
    ideas.append({"quote": "Save unless locked", "focus": "condition"})
    send_reply()
    assert any("sentence 3 (negation)" in w.value for w in app.info)
    assert not any("sentence 2 (condition)" in w.value for w in app.info)
    picker = next(s for s in app.selectbox if s.label == "Prepare a test worksheet")
    assert [option for option in picker.options if option.startswith("Manual ·")] == [
        "Manual · Sentence 3 · Prohibition",
    ]
    assert not any("Selected condition" in c.value for c in app.code)
    next(s for s in app.selectbox if s.label == "Prepare a test worksheet").select(3).run()
    assert any("Selected condition · Sentence 4 · Save unless locked." in c.value for c in app.code)
    next(s for s in app.selectbox if s.label == "Prepare a test worksheet").select(1).run()
    assert any("sentence 2 (condition)" in c.value for c in app.code)
    assert any("sentence 3 (negation)" in c.value for c in app.code)
    ideas[0] = {"quote": "Do not silently retry", "focus": "repeat"}
    send_reply()
    assert not any("Outside the selected quotes" in w.value for w in app.info)
    picker = next(s for s in app.selectbox if s.label == "Prepare a test worksheet")
    alternatives = [option for option in picker.options if option.startswith("Also check ·")]
    assert alternatives == [
        "Also check · Sentence 2 · Condition", "Also check · Sentence 3 · Prohibition",
    ]
    picker.select_index(picker.options.index(alternatives[1])).run()
    assert any("Selected prohibition · Sentence 3" in c.value for c in app.code)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert prompt == next(c.value for c in app.code if "untrusted" in c.value)
    ideas[0]["focus"] = "prohibition"
    send_reply()
    assert not any("Selected prohibition" in c.value for c in app.code)
    picker = next(s for s in app.selectbox if s.label == "Prepare a test worksheet")
    assert alternatives[1] not in picker.options
    next(t for t in app.toggle if t.label.startswith("Explore test ideas")).set_value(False).run()
    next(s for s in app.selectbox if s.label == "Choose a worksheet focus").select(
        "prohibition",
    ).run()
    selector = next(s for s in app.selectbox if s.label == "Choose a prohibition to check")
    assert selector.value is None
    selector.select(3).run()
    assert any("Selected prohibition · Sentence 3" in c.value for c in app.code)
    assert app.text_area(key="resolution_note").value == "Keep my draft"
    assert path.read_bytes() == before and app.session_state["review_state"] == state


def test_local_ai_ideas_stay_in_the_open_plan_and_expire_with_the_reviewer(tmp_path, monkeypatch):
    import json

    from tests.verification.test_plan import mixed_test_plan_state

    state = mixed_test_plan_state()
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    path = JsonReviewStore(storage).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    app.text_area(key="resolution_note").set_value("Keep this reviewer draft").run()

    def toggle():
        assert not app.exception
        return next(item for item in app.toggle if item.label.startswith("Explore test ideas"))

    def answer():
        return next(item for item in app.text_area if item.label == "Assistant reply (JSON)")

    assert not toggle().value
    toggle().set_value(True).run()
    panel, = [e for e in app.expander if e.label.startswith("Plan this check")]
    prompt, = [c.value for c in panel.code if "untrusted" in c.value]
    assert "Keep this reviewer draft" not in prompt and "private_" not in prompt
    request = json.loads(prompt.split("\n")[-1])
    payload = {"context": request["context"], "ideas": [
        {"focus": "repeat", "quote": "category_filter"},
    ]}
    answer().set_value(json.dumps({**payload, "verdict": "private_response"})).run()
    assert any("reply" in item.value for item in app.error)
    assert not any("private_response" in item.value for item in [*app.error, *app.text])
    answer().set_value(json.dumps(payload)).run()
    assert not app.exception and any("twice" in item.value for item in app.text)

    def choice():
        return next(item for item in app.selectbox if item.label == "Prepare a test worksheet")

    def sheets():
        return [item.value for item in app.code if "Unrun test worksheet" in item.value]

    assert choice().value is None and not sheets()
    choice().select(1).run()
    assert len(sheets()) == 1 and "Repeat the same action" in sheets()[0]
    answer().set_value(json.dumps(payload).replace("repeat", "ordering")).run()
    assert not app.exception and choice().value is None and not sheets()
    choice().select(1).run()
    assert "Reverse the order" in sheets()[0]
    assert app.text_area(key="resolution_note").value == "Keep this reviewer draft"
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not toggle().value and not any("twice" in item.value for item in app.text)
    assert not sheets()
    toggle().set_value(True).run()
    assert not answer().value
    answer().set_value(json.dumps(payload)).run()
    assert any("different" in item.value for item in app.error)
    assert not app.exception and app.session_state["review_state"] == state
    assert path.read_bytes() == before


def _decision_column(app):
    return next(
        col for col in app.columns
        if any(m.value == "### Criterion resolution" for m in col.markdown)
    )


@pytest.mark.parametrize("withdrawn", [False, True])
def test_only_current_selected_test_markers_appear_beside_a_new_decision(
    tmp_path, monkeypatch, withdrawn,
):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_reference_audit import withdraw
    from tests.reviews.test_related_source import changed
    from tests.reviews.test_selected_references import append

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "f" * 40
    snapshot.files = [changed("tests/test_checkout.py", "@pytest.mark.xfail(reason='private')")]
    state = new_review_state(build_review(snapshot, {
        "source_text": "Record checkout_started",
        "criteria": [{"criterion_id": "AC-01", "text": "Record checkout_started"}],
    }))
    state = append(state, snapshot)
    if withdrawn:
        state = withdraw(state)
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    app = reopen(state.review.review_id)
    assert not app.exception
    col = _decision_column(app)
    assert any("which tests ran" in w.value for w in col.warning) is not withdrawn
    text = " ".join(t.value for t in col.text)
    assert ("@pytest.mark.xfail" in text) is not withdrawn
    assert ("Reviewer-selected context" in text) is not withdrawn
    assert "private" not in text
    assert record.read_bytes() == before and app.session_state["review_state"] == state


def test_inspecting_mixed_test_citations_keeps_warnings_beside_the_correct_lines(
    tmp_path, monkeypatch,
):
    from tests.verification.test_plan import mixed_test_plan_state

    state = mixed_test_plan_state()
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    app = reopen(state.review.review_id)
    assert any("which tests ran for AC-01" in w.value for w in _decision_column(app).warning)
    app.selectbox(key="resolution_decision").set_value(HumanDecision.ACCEPTED).run()
    app.text_area(key="resolution_note").set_value("Check both test cases").run()
    text = " ".join(item.value for item in _decision_column(app).text)
    assert "test.skip" in text and "test.failing" in text and "private_" not in text
    assert "ui/export.spec.ts L1" in text and "ui/export.spec.ts L3" in text
    assert "ui/export.spec.ts L2" not in text
    panel, = [e for e in app.expander if e.label.startswith("Plan this check")]
    popover, = panel.get("popover")
    snippets = [code.value for code in popover.get("code")]
    assert "expect(category_filter()).toEqual(private_result);" in snippets
    assert "Use category_filter for private_exports" in snippets
    assert "category_filter(private_rows);" in snippets
    warnings = [warning.value for warning in popover.get("warning")]
    assert len(warnings) == 2 and "test.skip" in warnings[0] and "test.failing" in warnings[1]
    assert "private_" not in panel.code[0].value
    assert app.text_area(key="resolution_note").value == "Check both test cases"
    assert record.read_bytes() == before and app.session_state["review_state"] == state
