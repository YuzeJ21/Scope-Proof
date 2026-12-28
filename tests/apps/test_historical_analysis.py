"""Historical UI remains read-only and separate from active review authority."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.schemas.models import GateVerdict, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.historical_analysis_fixture import historical_analysis_state
from tests.reviews.test_historical_analysis import history_only_state


def _panel(directory, review_id):
    from pathlib import Path

    import streamlit as st

    from apps.web.historical_analysis import (
        clear_historical_analysis_selection,
        render_historical_analysis_selector,
    )
    from scopeproof_core.storage.json_store import JsonReviewStore

    store = JsonReviewStore(Path(directory))
    if "opened" not in st.session_state:
        st.session_state["opened"] = store.load(review_id)
    st.text_input("Current unconfirmed draft", key="current_draft")
    st.button("Reopen same record", on_click=clear_historical_analysis_selection)
    render_historical_analysis_selector(
        st.session_state["opened"], store=store,
        current_is_saved=st.session_state.get("current_is_saved", True),
    )


def seeded(tmp_path, state=None):
    store = JsonReviewStore(Path(tmp_path).resolve() / "records")
    state = state or historical_analysis_state()
    path = store.save(state)
    return store, state, path


def inspect(app, index=0):
    app.selectbox(key="historical_analysis_index").set_value(index).run()
    return app.button(key="inspect_historical_analysis").click().run()


def values(elements):
    return "\n".join(item.value for item in elements)


def test_history_only_has_no_default_or_current_authority_and_inspects_read_only(tmp_path):
    store, state, path = seeded(tmp_path)
    before = state.model_dump_json(), path.read_bytes()
    app = AppTest.from_function(_panel, args=(str(store.directory), state.review.review_id)).run()
    assert not app.exception
    assert app.selectbox(key="historical_analysis_index").value is None
    assert app.button(key="inspect_historical_analysis").disabled
    assert not app.get("download_button")
    app = inspect(app)
    assert not app.exception
    markdown = values(app.markdown)
    assert "Historical recorded analysis" in markdown
    assert "Historical review status (installed policy)" in markdown
    assert "Recorded recommendation" in markdown
    assert "What To Do Next" not in markdown
    assert "Criteria revision: 1" in markdown
    assert "CONSTRUCTED export CSV" in markdown
    assert "CONSTRUCTED historical automatic decision actor" in markdown
    assert "not current-head verification" in values(app.warning)
    assert len(app.get("download_button")) == 2
    assert app.session_state["opened"].bundle is None
    assert not app.session_state["opened"].criteria_revision.confirmed
    assert before == (app.session_state["opened"].model_dump_json(), path.read_bytes())


def _attach(app, label, payload):
    field, = [widget for widget in app.file_uploader if widget.label == label]
    field.set_value(("input.json", payload, "application/json")).run()
    assert not app.exception


@pytest.mark.parametrize("mode", ["single", "pair", "saved"])
def test_historical_ci_rechecks_only_the_selected_event_and_releases_the_inputs(tmp_path, mode):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation
    from tests.cli.test_ci_snapshot_comparison import _decision_inputs, _retain_decision

    def prepare(previous, current):
        if mode == "single":
            import json

            data = json.loads(current.read_bytes())
            data["runs"][0]["run_id"] = "77/attempts/2"
            current.write_text(json.dumps(data))

    _, record, previous, current = _decision_inputs(
        tmp_path, pair=mode != "single", revoke=True, prepare=prepare,
    )
    state = _retain_decision(record, active=mode != "single")
    before = record.read_bytes()
    app = inspect(AppTest.from_function(_panel, args=(str(record.parent), record.stem)).run())
    app.text_input(key="current_draft").set_value("Keep this draft").run()
    field = "Check historical CI fingerprints"
    selected, = [s for s in app.selectbox if s.label == field]
    assert selected.value is None and not app.file_uploader
    selected.set_value(2).run()
    needed = "One original manifest." if mode == "single" else "Previous and current manifests"
    assert needed in values(app.caption)
    if mode == "saved":
        data = export_ci_continuation(compare_ci_status(
            state.analysis_history[0], previous.read_bytes(), current.read_bytes(),
        )).encode()
        label = "Historical saved CI comparison"
    else:
        if mode == "pair":
            mode_box, = [c for c in app.radio if c.label == "Historical CI files"]
            mode_box.set_value("Original manifests").run()
            _attach(app, "Historical current manifest", current.read_bytes())
            assert "matches the current report" in values(app.text)
            assert "match the attached inputs" not in values(app.text)
            _attach(app, "Historical previous manifest", previous.read_bytes())
        data = current.read_bytes()
        label = "Historical current manifest" if mode == "pair" else "Historical manifest"
    _attach(app, label, data)
    message = values(app.text)
    assert "Historical only" in message and "Superseded acceptance" in message
    assert "match the attached inputs" in message and "decision-time checkout is unknown" in message
    assert ("Conflicting pass and failure" in values(app.warning)) == (mode != "single")
    assert "private_test" not in message and "ci.example" not in message
    assert "ci_note_snapshot" not in app.session_state
    target, = [s for s in app.selectbox if s.label == "Inspect historical CI positions"]
    assert target.value is None
    target.set_value("AC-01").run()
    trace, = [c.value for c in app.code if "CI positions · AC-01" in c.value]
    assert "Historical only" in trace and "AC-01 #1 · Passed" in trace
    assert ("Conflicting results on this commit" in trace) == (mode != "single")
    assert ("Check attempt history · Report row #1" in trace) == (mode == "single")
    assert "77/attempts" not in trace
    assert "private_test" not in trace and "ci.example" not in trace
    _attach(app, label, b'{"private_bad":"payload"}')
    assert "CI positions · AC-01" not in values(app.code)
    assert "match the attached inputs" not in values(app.text)
    assert "historical CI" in values(app.error) and "private_bad" not in values(app.error)
    _attach(app, label, data)
    assert "match the attached inputs" in values(app.text)
    app.session_state["decision_reviewer"] = "Another reviewer"
    app.run()
    selected, = [s for s in app.selectbox if s.label == field]
    assert selected.value is None and not app.file_uploader
    assert "match the attached inputs" not in values(app.text)
    selected.set_value(3).run()
    assert not app.file_uploader and "no usable CI" in values(app.info)
    assert app.text_input(key="current_draft").value == "Keep this draft"
    assert app.session_state["opened"] == state and record.read_bytes() == before


def test_one_historical_file_locates_its_role_without_verifying_the_pair(tmp_path, capsys):
    import json
    from hashlib import sha256

    from scopeproof_core.cli import main
    from tests.cli.test_ci_snapshot_comparison import _decision_inputs, _retain_decision

    args, record, previous, current = _decision_inputs(tmp_path)
    state = _retain_decision(record)
    before = record.read_bytes()
    app = inspect(AppTest.from_function(_panel, args=(str(record.parent), record.stem)).run())
    app.text_input(key="current_draft").set_value("Unconfirmed draft").run()
    event, = [s for s in app.selectbox if s.label == "Check historical CI fingerprints"]
    event.set_value(2).run()
    mode, = [s for s in app.radio if s.label == "Historical CI files"]
    mode.set_value("Original manifests").run()
    label = "Historical previous manifest"
    for file, role in ((current, "the current report"), (previous, "the previous report")):
        _attach(app, label, file.read_bytes())
        assert f"the single file matches {role}" in values(app.text)
        assert "match the attached inputs" not in values(app.text)
        assert not any(s.label == "Inspect historical CI positions" for s in app.selectbox)
        capsys.readouterr()
        assert main([
            *args[:2], str(file), *args[2:], "--history-position", "1", "--decision-event", "2",
            "--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state),
        ]) == 1
        hint = capsys.readouterr().out.strip()
        assert hint in values(app.text)
        digest = sha256(file.read_bytes()).hexdigest()
        assert all(s not in hint for s in ("private_test", "https://", digest))

    _attach(app, label, current.read_bytes() + b" ")
    assert "matches neither report" in values(app.text)
    stale = json.loads(current.read_bytes())
    stale["runs"][0]["head_sha"] = "0" * 40
    _attach(app, label, json.dumps(stale).encode())
    assert "historical CI" in values(app.error) and "the single file" not in values(app.text)
    _attach(app, label, b'{"private_bad":"payload"}')
    assert "historical CI" in values(app.error) and "private_bad" not in values(app.error)
    _attach(app, label, previous.read_bytes())
    _attach(app, "Historical current manifest", previous.read_bytes())
    assert "Replace the current file" in values(app.text)
    assert "match the attached inputs" not in values(app.text)
    _attach(app, "Historical current manifest", current.read_bytes())
    assert "match the attached inputs" in values(app.text)
    assert "the single file" not in values(app.text)
    assert app.text_input(key="current_draft").value == "Unconfirmed draft"
    assert record.read_bytes() == before and app.session_state["opened"] == state


def test_reopened_history_files_cannot_enter_the_active_review_or_replace_its_draft(
    tmp_path, monkeypatch,
):
    from apps.web.launcher import CI_MANIFEST_DIR_ENV, WORKBENCH_STORAGE_ENV
    from tests.apps.test_source_attachment import reopen
    from tests.cli.test_ci_snapshot_comparison import _decision_inputs, _retain_decision

    _, record, _, current = _decision_inputs(tmp_path, pair=False)
    state = _retain_decision(record, active=True)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(record.parent))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = reopen(record.stem)
    app.text_area(key="resolution_note").set_value("Draft on new wording").run()
    app = inspect(app)
    selector, = [s for s in app.selectbox if s.label == "Check historical CI fingerprints"]
    selector.set_value(2).run()
    _attach(app, "Historical manifest", current.read_bytes())
    assert "match the attached inputs" in values(app.text)
    assert "ci_note_snapshot" not in app.session_state or not app.session_state["ci_note_snapshot"]
    assert app.text_area(key="resolution_note").value == "Draft on new wording"
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    assert not app.exception and "match the attached inputs" not in values(app.text)
    assert not any(f.label == "Historical manifest" for f in app.file_uploader)
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_historical_ci_requires_the_original_link_sources_and_expires_on_saved_change(tmp_path):
    from hashlib import sha256

    from scopeproof_core.reviews.ci_note import NoteReference
    from scopeproof_core.reviews.ci_preparation import compare_supplied_links
    from scopeproof_core.reviews.ci_status import changed_links_sha256
    from scopeproof_core.reviews.lifecycle import append_resolution, revise_criteria
    from tests.ci_comparison_fixture import ci_comparison_inputs

    state, manifest, _, template, _ = ci_comparison_inputs()
    manifest.expected_tests["AC-01"].extend(manifest.expected_tests.pop("AC-03"))
    current = manifest.model_dump_json().encode()
    audit = compare_supplied_links(state.bundle, current, (), mapping_source=template)
    note = NoteReference.for_inputs(
        state.bundle, (sha256(current).hexdigest(),),
        links_sha256=changed_links_sha256(audit.changes),
    )
    state = append_resolution(state, ResolutionEvent(final_acceptance=False, comment=note.text()))
    state = revise_criteria(state, state.bundle.criteria, state.bundle.source_text)
    store, state, record = seeded(tmp_path, state)
    before = record.read_bytes()
    app = inspect(AppTest.from_function(_panel, args=(str(record.parent), record.stem)).run(),
                  index=len(state.analysis_history) - 1)
    selector, = [s for s in app.selectbox if s.label == "Check historical CI fingerprints"]
    selector.set_value(len(state.resolution_events)).run()
    assert "changed test links" in values(app.caption)
    assert not any(w.label == "Historical mapping template" for w in app.file_uploader)
    _attach(app, "Historical manifest", current)
    assert "match the attached inputs" not in values(app.text)
    _attach(app, "Historical mapping template", template)
    assert "match the attached inputs" in values(app.text)
    assert "Current input has no tests mapped to AC-03." in values(app.warning)
    target, = [s for s in app.selectbox if s.label == "Inspect historical CI positions"]
    target.set_value("AC-03").run()
    assert "No tests mapped to AC-03." in values(app.code)
    assert record.read_bytes() == before
    state.resolution_events[-1].comment = "Updated note"
    store.save(state)
    app.run()
    assert not app.exception and not app.file_uploader
    assert "match the attached inputs" not in values(app.text)
    assert "reopen" in values(app.warning).lower()


def test_current_unconfirmed_draft_is_not_historical_output_or_an_export_blocker(tmp_path):
    store, state, _ = seeded(tmp_path)
    app = AppTest.from_function(_panel, args=(str(store.directory), state.review.review_id)).run()
    app.text_input(key="current_draft").set_value("DRAFT-MUST-NOT-BECOME-HISTORY").run()
    app = inspect(app)
    assert not app.exception
    assert "DRAFT-MUST-NOT-BECOME-HISTORY" not in values(app.markdown)
    assert len(app.get("download_button")) == 2
    assert app.session_state["opened"].criteria_revision.number == 3


def test_same_record_reopen_clears_applied_choice_and_old_download_lease(tmp_path):
    store, state, _ = seeded(tmp_path)
    app = inspect(AppTest.from_function(
        _panel, args=(str(store.directory), state.review.review_id),
    ).run())
    lease = app.session_state["historical_analysis_export_lease"]
    generation = lease.generation
    app.button[0].click().run()
    assert not app.exception
    assert app.selectbox(key="historical_analysis_index").value is None
    assert not app.get("download_button")
    assert lease.generation > generation and lease.selection is None


def test_saved_runtime_change_blocks_applied_view_and_requires_reselection(tmp_path):
    store, state, path = seeded(tmp_path)
    app = inspect(AppTest.from_function(
        _panel, args=(str(store.directory), state.review.review_id),
    ).run())
    changed = store.load(state.review.review_id)
    changed.analysis_history[0].runtime_evidence[0].limitations.append(
        "Constructed later limitation"
    )
    store.save(changed)
    after = path.read_bytes()
    app.run()
    assert not app.exception
    assert not app.get("download_button")
    assert "reopen" in values(app.warning).lower()
    assert path.read_bytes() == after


def test_unsaved_model_and_missing_history_disable_inspection(tmp_path):
    store, state, _ = seeded(tmp_path)
    app = inspect(AppTest.from_function(
        _panel, args=(str(store.directory), state.review.review_id),
    ).run())
    app.session_state["current_is_saved"] = False
    app.run()
    assert not app.exception and not app.get("download_button")
    assert app.button(key="inspect_historical_analysis").disabled
    fresh = history_only_state()
    fresh.analysis_history = []
    store2, state2, _ = seeded(tmp_path / "empty", fresh)
    empty = AppTest.from_function(
        _panel, args=(str(store2.directory), state2.review.review_id),
    ).run()
    assert not empty.exception
    assert empty.button(key="inspect_historical_analysis").disabled


def test_legacy_missing_provenance_shows_identity_and_blocks_downloads(tmp_path):
    legacy = history_only_state()
    legacy.analysis_history[1].review.criteria_source_provenance = None
    store, state, _ = seeded(tmp_path, legacy)
    app = inspect(AppTest.from_function(
        _panel, args=(str(store.directory), state.review.review_id),
    ).run(), index=1)
    assert not app.exception
    assert "Historical recorded analysis" in values(app.markdown)
    assert "provenance" in values(app.warning).lower()
    assert not app.get("download_button")


def test_historical_ready_does_not_create_current_acceptance_or_edit_controls(tmp_path):
    state = historical_analysis_state()
    past = state.analysis_history[0]
    past.review.final_acceptance = True
    past.gate = evaluate_gate(
        past.review, past.criteria, past.findings, past.resolutions, past.evidence,
        past.file_scope_decisions,
    )
    assert past.gate.verdict is GateVerdict.READY
    state.resolution_events.append(ResolutionEvent(
        event_id="constructed-historical-final", final_acceptance=True,
        reviewer="CONSTRUCTED automatic final-acceptance actor",
        comment="Constructed fixture only; not a genuine review.", criteria_revision_number=1,
    ))
    store, state, _ = seeded(tmp_path, state)
    app = inspect(AppTest.from_function(
        _panel, args=(str(store.directory), state.review.review_id),
    ).run())
    assert not app.exception
    assert "**Historical review status (installed policy):** Review complete" in (
        values(app.markdown)
    )
    assert "- Recorded final acceptance: Yes" in values(app.markdown)
    assert "not current-head verification" in values(app.warning)
    assert app.session_state["opened"].bundle is None
    assert not app.session_state["opened"].review.final_acceptance
    assert not any("Accept" in button.label or "Save" in button.label for button in app.button)


def test_historical_preview_does_not_show_literal_html_code_tags(tmp_path):
    store, state, _ = seeded(tmp_path)
    app = inspect(AppTest.from_function(
        _panel, args=(str(store.directory), state.review.review_id),
    ).run())
    assert not app.exception
    assert "<code>" not in values(app.markdown)


def test_preview_code_is_readable_without_activating_backticks_or_html():
    from apps.web.historical_analysis import _readable_markdown

    assert _readable_markdown(
        '<code>note `](javascript:bad) &lt;img src=x&gt;</code>'
    ) == '`` note `](javascript:bad) <img src=x> ``'
    assert _readable_markdown('<code>a|b</code>') == '` a|b `'
    assert _readable_markdown('| Field | <code>a|b</code> |') == '| Field | ` a\\|b ` |'
