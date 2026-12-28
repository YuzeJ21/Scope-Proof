import json

import pytest

from apps.web import deferred_exports
from scopeproof_core.reporting.exporters import export_html, export_json, export_markdown
from scopeproof_core.reviews.lifecycle import append_resolution, can_record_final_acceptance
from scopeproof_core.schemas.models import (
    EvidenceLevel,
    GateVerdict,
    HumanDecision,
    ResolutionEvent,
)
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_deferred_exports import accepted_review_state
from tests.apps.test_streamlit_app import (
    analyzed_demo,
    new_app,
    resolve_all_criteria,
    runtime_key,
    select_saved_review,
)

NOTE = "Constructed rationale <keep as text>\nEvidence reviewed at the recorded head."


def open_acceptance_review(*, accepted: bool = True):
    store = JsonReviewStore(default_local_review_directory())
    state = accepted_review_state()
    if not accepted:
        state = append_resolution(state, ResolutionEvent(
            final_acceptance=False, reviewer="Constructed baseline reviewer",
        ))
    path = store.save(state)
    app = select_saved_review(new_app(), state.review.review_id)
    return app.button(key="reopen_review").click().run(), store, path, state


def open_note_editor(app):
    app = app.button(key="add_final_acceptance_note").click().run()
    assert all(button.disabled for button in app.download_button)
    return app


@pytest.mark.parametrize("accept", [True, False])
def test_optional_rationale_is_only_saved_with_the_explicit_acceptance_event(accept):
    app, store, path, before = open_acceptance_review(accepted=not accept)
    raw = path.read_bytes()
    app = open_note_editor(app)

    assert not app.exception
    assert path.read_bytes() == raw
    assert app.session_state["review_state"] == before
    assert app.button(key="save_review").disabled
    assert all(button.disabled for button in app.download_button)
    assert app.button(key="reopen_review").disabled
    assert not [box for box in app.checkbox if box.key == "replace_unsaved_review_confirmed"]
    action = "record_final_acceptance" if accept else "revoke_final_acceptance"
    assert not app.button(key=action).disabled

    app.text_area(key="final_acceptance_note").set_value(NOTE)
    app = app.button(key=action).click().run()
    assert not app.exception
    saved = store.load(before.review.review_id)
    assert saved.review.final_acceptance is accept
    assert saved.resolution_events[:-1] == before.resolution_events
    event = saved.resolution_events[-1]
    assert event.comment == NOTE
    assert event.reviewer == "Local reviewer"
    assert event.criteria_revision_number == before.criteria_revision.number
    assert app.button(key="add_final_acceptance_note").label == "Add final acceptance note"

    app = select_saved_review(new_app(), before.review.review_id)
    app = app.button(key="reopen_review").click().run()
    assert NOTE in [item.value for item in app.text]
    assert json.loads(export_json(saved))["resolution_events"][-1]["comment"] == NOTE
    assert "Constructed rationale &lt;keep as text&gt;" in export_html(saved)
    assert "Constructed rationale &lt;keep as text&gt;" in export_markdown(saved)


def test_pending_acceptance_note_blocks_reconfirmation_after_a_criterion_edit(monkeypatch):
    app, _, path, before = open_acceptance_review(accepted=False)
    raw = path.read_bytes()
    app = open_note_editor(app)

    def fail_save(*args, **kwargs):
        raise OSError("Constructed save interruption")

    # A rejected save must leave the note available for another explicit submission.
    with monkeypatch.context() as interrupted:
        interrupted.setattr(JsonReviewStore, "save", fail_save)
        app.text_area(key="final_acceptance_note").set_value(NOTE)
        app.button(key="record_final_acceptance").click().run()
    assert any("Your note is still pending" in error.value for error in app.error)
    app.text_input(key="criterion_text_AC-01").set_value("Changed criterion").run()
    assert not app.exception
    assert app.button(key="confirm_criteria").disabled
    assert app.button(key="record_final_acceptance").disabled
    app.button(key="discard_criteria_draft").click().run()
    assert not app.exception
    assert not app.button(key="record_final_acceptance").disabled
    assert app.text_area(key="final_acceptance_note").value == NOTE
    assert app.session_state["review_state"] == before
    assert path.read_bytes() == raw


@pytest.mark.parametrize("accept", [True, False])
def test_queued_final_decision_cannot_change_reviewer(accept):
    app, store, path, before = open_acceptance_review(accepted=not accept)
    raw = path.read_bytes()
    action = "record_final_acceptance" if accept else "revoke_final_acceptance"
    old_button = app.button(key=action)
    assert not old_button.disabled
    app.text_input(key="decision_reviewer").set_value("Constructed replacement")
    app = old_button.click().run()

    assert not app.exception
    assert path.read_bytes() == raw
    assert app.session_state["review_state"] == before
    assert any("No decision was saved" in w.value for w in app.warning)
    app = app.button(key=action).click().run()
    saved = store.load(before.review.review_id)
    assert saved.resolution_events[:-1] == before.resolution_events
    assert saved.resolution_events[-1].reviewer == "Constructed replacement"
    assert saved.review.final_acceptance is accept


def test_changing_reviewer_clears_acceptance_rationale_without_recording_an_event():
    app, store, _, before = open_acceptance_review()
    app = open_note_editor(app)
    app.text_area(key="final_acceptance_note").set_value(NOTE)
    app = app.text_input(key="decision_reviewer").set_value("Constructed next reviewer").run()

    assert not [area for area in app.text_area if area.key == "final_acceptance_note"]
    assert store.load(before.review.review_id) == before
    app = app.button(key="revoke_final_acceptance").click().run()
    event = store.load(before.review.review_id).resolution_events[-1]
    assert event.reviewer == "Constructed next reviewer"
    assert event.comment == "Reviewer revoked final acceptance"


def test_final_acceptance_locks_criterion_and_runtime_forms_until_revoked():
    app, store, _, before = open_acceptance_review()
    runtime_fields = (
        ("text_input", "runtime_artifact_reference", "constructed-run"),
        ("text_area", "runtime_scenario", "Export CSV"),
        ("text_input", "runtime_environment", "staging"),
        ("text_input", "runtime_result", "Export observed"),
        ("text_input", "runtime_reviewer", "QA reviewer"),
        ("text_area", "runtime_limitations", "Constructed observation."),
        ("selectbox", "runtime_evidence_level", EvidenceLevel.E3),
    )
    locked_caption = (
        "Revoke final acceptance before changing a criterion decision or recording "
        "external verification."
    )
    assert not app.exception
    assert not app.text_input(key="decision_reviewer").disabled
    assert not app.button(key="revoke_final_acceptance").disabled
    assert app.selectbox(key="resolution_decision").disabled
    assert app.text_area(key="resolution_note").disabled
    assert app.button(key="save_resolution").disabled
    for widget, key, _ in runtime_fields:
        assert getattr(app, widget)(key=runtime_key(app, key)).disabled
    assert app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
    assert locked_caption in [item.value for item in app.caption]
    assert store.load(before.review.review_id) == before

    app = app.button(key="revoke_final_acceptance").click().run()
    assert not app.exception
    revoked = store.load(before.review.review_id)
    assert not revoked.review.final_acceptance
    assert revoked.resolution_events[:-1] == before.resolution_events
    assert revoked.resolution_events[-1].final_acceptance is False
    assert locked_caption not in [item.value for item in app.caption]

    decision = app.selectbox(key="resolution_decision")
    note = app.text_area(key="resolution_note")
    assert not decision.disabled
    assert not note.disabled
    decision.set_value(HumanDecision.CHANGE_REQUIRED)
    note.set_value("Follow up on the observed behavior.")
    for widget, key, value in runtime_fields:
        field = getattr(app, widget)(key=runtime_key(app, key))
        assert not field.disabled
        field.set_value(value)
    app = app.run()
    assert not app.exception
    assert not app.button(key="save_resolution").disabled
    assert not app.button(key=runtime_key(app, "save_runtime_evidence")).disabled
    assert store.load(before.review.review_id) == revoked


def test_queued_final_acceptance_does_not_approve_a_refreshed_saved_review():
    app, store, path, before = open_acceptance_review(accepted=False)
    old_approval = app.button(key="record_final_acceptance")
    assert not old_approval.disabled
    changed, _ = store.mutate(before.review.review_id, lambda state: append_resolution(
        state,
        ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
            reviewer="Constructed other reviewer", comment="Reviewed the updated rationale.",
        ),
    ))
    raw = path.read_bytes()
    assert changed.bundle is not None
    assert changed.bundle.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert can_record_final_acceptance(changed)

    app = old_approval.click().run()

    assert not app.exception
    after_stale_click = store.load(before.review.review_id)
    assert not after_stale_click.review.final_acceptance
    assert app.session_state["review_state"] == changed
    assert after_stale_click == changed
    assert path.read_bytes() == raw
    current_approval = app.button(key="record_final_acceptance")
    assert not current_approval.disabled

    app = current_approval.click().run()

    assert not app.exception
    accepted = store.load(before.review.review_id)
    assert accepted.review.final_acceptance
    assert accepted.bundle is not None
    assert accepted.bundle.gate.verdict is GateVerdict.READY
    assert accepted.resolution_events[:-1] == changed.resolution_events
    assert accepted.resolution_events[-1].final_acceptance is True


def test_later_saved_state_cannot_be_replaced_by_an_older_acceptance_note():
    app, store, path, before = open_acceptance_review()
    app = open_note_editor(app)
    external, _ = store.mutate(before.review.review_id, lambda state: append_resolution(
        state, ResolutionEvent(final_acceptance=False, reviewer="Constructed other workbench"),
    ))
    raw = path.read_bytes()

    app = app.run()
    assert app.text_area(key="final_acceptance_note").value == ""
    assert app.button(key="revoke_final_acceptance").disabled
    assert all(button.disabled for button in app.download_button)
    assert path.read_bytes() == raw
    app = app.button(key="clear_final_acceptance_note").click().run()
    assert app.session_state["review_state"] == external
    assert not [area for area in app.text_area if area.key == "final_acceptance_note"]
    assert path.read_bytes() == raw


def test_save_race_keeps_note_pending_without_claiming_the_event_was_saved(monkeypatch):
    app, store, _, before = open_acceptance_review()
    app = open_note_editor(app)
    newer = append_resolution(before, ResolutionEvent(
        final_acceptance=False, reviewer="Constructed other workbench",
    ))
    real_save = JsonReviewStore.save
    injected = False

    def save_after_external_change(self, state, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            real_save(self, newer)
        return real_save(self, state, **kwargs)

    monkeypatch.setattr(JsonReviewStore, "save", save_after_external_change)
    app.text_area(key="final_acceptance_note").set_value(NOTE)
    app = app.button(key="revoke_final_acceptance").click().run()

    assert injected and store.load(before.review.review_id) == newer
    assert app.session_state["review_state"] == before
    assert app.text_area(key="final_acceptance_note").value == NOTE
    assert any("Your note is still pending" in notice.value for notice in app.error)
    assert not any("revocation appended" in notice.value for notice in app.success)


def test_opening_note_editor_revokes_already_rendered_current_downloads(monkeypatch):
    html_callbacks = []
    real_deferred = deferred_exports.deferred_review_export

    def capture_html(source, renderer, **kwargs):
        callback = real_deferred(source, renderer, **kwargs)
        if renderer is export_html:
            html_callbacks.append(callback)
        return callback

    monkeypatch.setattr(deferred_exports, "deferred_review_export", capture_html)
    app, _, _, _ = open_acceptance_review()
    old_download = html_callbacks[-1]
    assert "ScopeProof Acceptance Review" in old_download()

    app = open_note_editor(app)
    with pytest.raises(deferred_exports.DeferredExportUnavailable, match="acceptance note"):
        old_download()

    app = app.button(key="clear_final_acceptance_note").click().run()
    with pytest.raises(deferred_exports.DeferredExportUnavailable, match="acceptance note"):
        old_download()
    assert "ScopeProof Acceptance Review" in html_callbacks[-1]()


def test_unsaved_acceptance_revocation_expires_the_previous_review_download(monkeypatch):
    json_callbacks = []
    real_deferred = deferred_exports.deferred_review_export

    def capture_json(source, renderer, **kwargs):
        callback = real_deferred(source, renderer, **kwargs)
        if renderer is export_json:
            json_callbacks.append(callback)
        return callback

    def unavailable_save(*args, **kwargs):
        raise OSError("Constructed unavailable local save")

    monkeypatch.setattr(deferred_exports, "deferred_review_export", capture_json)
    monkeypatch.setattr(JsonReviewStore, "list_review_ids", lambda _store: [])
    monkeypatch.setattr(JsonReviewStore, "save", unavailable_save)
    app = resolve_all_criteria(analyzed_demo(new_app()))
    app = app.button(key="record_final_acceptance").click().run()

    assert not app.exception
    assert app.session_state["saved_review_fingerprint"] is None
    old_download = json_callbacks[-1]
    signed = json.loads(old_download())
    assert signed["review"]["final_acceptance"] is True
    assert signed["bundle"]["gate"]["verdict"] == "ready"

    app = app.button(key="revoke_final_acceptance").click().run()

    assert not app.exception
    assert app.session_state["saved_review_fingerprint"] is None
    assert app.session_state["review_state"].review.final_acceptance is False
    with pytest.raises(deferred_exports.DeferredExportUnavailable, match="expired"):
        old_download()
    revoked = json.loads(json_callbacks[-1]())
    assert revoked["review"]["review_id"] == signed["review"]["review_id"]
    assert revoked["review"]["final_acceptance"] is False
    assert revoked["bundle"]["gate"]["verdict"] == "needs_review"
