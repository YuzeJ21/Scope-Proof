"""A source-free mapping editor commits only explicit, current whole-import corrections."""

import pytest

from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_junit_audit import reopen
from tests.apps.test_streamlit_app import runtime_key


def select_import(app):
    return app.selectbox(key="junit_correction_target").set_value("constructed-junit-import").run()


def staged(app):
    app = select_import(app)
    app = app.selectbox(key="junit_correction_remove").set_value("AC-02").run()
    app = app.button(key="remove_junit_correction_group").click().run()
    app = app.selectbox(key="junit_correction_criterion").set_value("AC-01").run()
    app = app.multiselect(key="junit_correction_cases").set_value(["suite-0001-case-0002"]).run()
    app = app.button(key="stage_junit_correction_group").click().run()
    app = (
        app.text_input(key="junit_correction_reviewer").set_value("CONSTRUCTED UI correction").run()
    )
    return app.text_area(key="junit_correction_reason").set_value("CONSTRUCTED wrong mapping").run()


def confirmed(app):
    return staged(app).checkbox(key="junit_correction_confirm").check().run()


def test_source_free_editor_has_explicit_target_and_pristine_preview_is_not_pending():
    app, state, store, path = reopen()
    before = path.read_bytes()
    assert app.selectbox(key="junit_correction_target").value is None
    assert app.button(key="save_junit_correction").disabled
    app = select_import(app)
    assert not app.download_button(key="download_json").disabled
    assert app.button(key="save_junit_correction").disabled
    app = confirmed(app)
    assert not app.exception
    assert path.read_bytes() == before
    assert app.download_button(key="download_json").disabled
    assert app.button(key="withdraw_junit_import").disabled
    assert not app.button(key="save_junit_correction").disabled
    app = app.button(key="save_junit_correction").click().run()
    assert not app.exception
    updated = store.load(state.review.review_id)
    assert updated.bundle.junit_evidence_imports == state.bundle.junit_evidence_imports
    assert updated.bundle.gate == state.bundle.gate
    assert len(updated.bundle.junit_import_events) == 1
    assert updated.bundle.junit_import_events[0].action == "mapping_corrected"
    assert [(x.criterion_id, x.test_case_ids) for x in
            updated.bundle.effective_junit_mappings["constructed-junit-import"]] == [
        ("AC-01", ["suite-0001-case-0002"]),
    ]
    assert not app.download_button(key="download_json").disabled
    assert "JUnit mapping correction saved." in [x.value for x in app.success]


def test_changed_mapping_requires_confirmation_and_controls_invalidate_it():
    app, _state, _store, path = reopen()
    app = staged(app)
    before = path.read_bytes()
    assert app.button(key="save_junit_correction").disabled
    app = app.checkbox(key="junit_correction_confirm").check().run()
    assert not app.button(key="save_junit_correction").disabled
    app = app.selectbox(key="junit_correction_criterion").set_value("AC-02").run()
    assert not app.checkbox(key="junit_correction_confirm").value
    assert app.button(key="save_junit_correction").disabled
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", ["external", "deleted", "save-failure"])
def test_queued_correction_preserves_external_bytes_deletion_and_draft(monkeypatch, change):
    app, state, store, path = reopen()
    app = confirmed(app)
    before_memory = app.session_state["review_state"].model_dump_json()
    if change == "external":
        store.mutate(state.review.review_id, lambda current: append_resolution(
            current, ResolutionEvent(criterion_id="AC-02", decision=HumanDecision.CHANGE_REQUIRED),
        ))
    elif change == "deleted":
        path.unlink()  # External deletion of this disposable fixture, not product deletion.
    else:
        def fail(*_args, **_kwargs):
            raise OSError("CONSTRUCTED storage failure")
        monkeypatch.setattr(JsonReviewStore, "_save_unlocked", fail)
    before = path.read_bytes() if path.exists() else None
    app = app.button(key="save_junit_correction").click().run()
    assert not app.exception
    assert (path.read_bytes() if path.exists() else None) == before
    assert app.session_state["review_state"].model_dump_json() == before_memory
    assert app.text_area(key="junit_correction_reason").value == "CONSTRUCTED wrong mapping"
    assert not any("correction saved" in x.value for x in app.success)


def test_context_switch_clears_mapping_attribution_and_confirmation():
    app, _state, _store, path = reopen()
    app = confirmed(app)
    before = path.read_bytes()
    app = app.selectbox(key="selected_criterion").set_value("AC-02").run()
    assert not app.exception
    assert app.selectbox(key="junit_correction_target").value is None
    assert app.text_input(key="junit_correction_reviewer").value == ""
    assert not app.checkbox(key="junit_correction_confirm").value
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation", ["decision", "runtime"])
def test_pending_correction_blocks_other_detail_writes(operation):
    app, _state, _store, path = reopen()
    app = staged(app)
    before = path.read_bytes()
    if operation == "decision":
        app = (
            app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
        )
        key = "save_resolution"
    else:
        for field in ("runtime_artifact_reference", "runtime_scenario", "runtime_environment",
                      "runtime_result", "runtime_reviewer"):
            app.session_state[runtime_key(app, field)] = "CONSTRUCTED runtime draft"
        app = app.run()
        key = runtime_key(app, "save_runtime_evidence")
    assert not app.exception
    assert app.button(key=key).disabled
    assert path.read_bytes() == before


def test_other_draft_blocks_mapping_correction_save():
    app, _state, _store, path = reopen()
    app = confirmed(app)
    before = path.read_bytes()
    app = app.text_area(key="resolution_note").set_value("CONSTRUCTED unsaved decision").run()
    assert app.button(key="save_junit_correction").disabled
    assert path.read_bytes() == before


@pytest.mark.parametrize("unblock", ["confirm", "clear_other_draft"])
def test_save_requires_a_previously_enabled_whole_import_preview(unblock):
    app, state, store, path = reopen()
    before = path.read_bytes()
    app = staged(app)
    staged_before = app.session_state["junit_correction_draft"].model_dump_json()
    app.checkbox(key="junit_correction_confirm").check().run()
    save = app.button(key="save_junit_correction")
    assert not save.disabled
    if unblock == "confirm":
        app.text_area(key="junit_correction_reason").set_value("Revised rationale").run()
        app.checkbox(key="junit_correction_confirm").check()
    else:
        app.text_area(key="resolution_note").set_value("Pending decision").run()
        app.text_area(key="resolution_note").set_value("")
    button = app.button(key="save_junit_correction")
    assert button.disabled and button.id == save.id
    # Simulate delivery of a click queued when this same widget was enabled.
    button.proto.disabled = False
    button.click().run()
    assert not app.exception and path.read_bytes() == before
    assert app.session_state["junit_correction_draft"].model_dump_json() == staged_before
    assert any("Check the corrected mappings" in w.value for w in app.warning)
    assert not app.button(key="save_junit_correction").disabled
    app.button(key="save_junit_correction").click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    event, = saved.bundle.junit_import_events
    assert event.action == "mapping_corrected"
    assert saved.bundle.gate == state.bundle.gate
    assert saved.bundle.resolutions == state.bundle.resolutions


def _reopen_repeated():
    from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
    from scopeproof_core.reviews.lifecycle import append_junit_evidence_import
    from scopeproof_core.storage.json_store import default_local_review_directory
    from tests.apps.test_streamlit_app import new_app, select_saved_review
    from tests.junit_audit_fixture import junit_audit_state

    state = junit_audit_state()
    report = build_junit_evidence_import(
        state,
        b'<testsuite><testcase classname="Order" name="repeat"/>'
        b'<testcase classname="Order" name="repeat"><failure/></testcase>'
        b'<testcase name="separate"><error/></testcase></testsuite>',
        [
            JUnitMappingSelection(scope_id=f"suite-0001-case-{n:04d}", criterion_id=cid)
            for n, cid in enumerate(("AC-01", "AC-02", "AC-02"), 1)
        ],
        importer="Constructed reviewer", import_id="second-report",
        imported_at=state.review.created_at,
    )
    state = append_junit_evidence_import(state, report)
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    app.selectbox(key="junit_correction_target").set_value(report.import_id).run()
    assert not app.exception
    return app, state, store, path


def test_correction_compares_only_affected_labels_and_changes_only_its_own_import():
    from scopeproof_core.storage.json_store import default_local_review_directory
    from tests.apps.test_streamlit_app import new_app, select_saved_review
    from tests.junit_audit_fixture import overlapping_junit_reports

    state = overlapping_junit_reports()
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    initial = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    app = select_import(app)

    def groups():
        assert not app.exception
        return [t.value for t in app.dataframe if "Correction group" in t.value]

    assert not groups()
    app.selectbox(key="junit_correction_remove").set_value("AC-01").run()
    app.button(key="remove_junit_correction_group").click().run()
    assert not groups()
    app.selectbox(key="junit_correction_remove").set_value("AC-02").run()
    app.button(key="remove_junit_correction_group").click().run()
    table, = groups()
    assert table["Saved requirement"].tolist() == ["AC-02", "Unassigned"]
    assert table["After correction"].tolist() == ["Unassigned", "Unassigned"]
    case = "suite-0001-case-0002"
    app.selectbox(key="junit_correction_criterion").set_value("AC-01").run()
    app.multiselect(key="junit_correction_cases").set_value([case]).run()
    app.button(key="stage_junit_correction_group").click().run()
    table, = groups()
    assert table["Case ID"].tolist() == [case, case]
    assert table["Import ID"].tolist() == ["constructed-junit-import", "additional-report"]
    assert table["Reported result"].tolist() == ["failure", "passed"]
    assert table["After correction"].tolist() == ["AC-01", "Unassigned"]
    assert not app.checkbox(key="junit_correction_confirm").value
    assert app.button(key="save_junit_correction").disabled
    assert path.read_bytes() == initial and app.session_state["review_state"] == state


def test_correction_retains_assertion_checks_on_the_matching_import_and_case():
    from scopeproof_core.storage.json_store import default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.junit_audit_fixture import repeated_zero_assertion_report

    state = repeated_zero_assertion_report()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.selectbox(key="junit_correction_target").set_value("check-counts").run()
    app.selectbox(key="junit_correction_remove").set_value("AC-01").run()
    dropped, = [f.value for f in app.dataframe if "Case to unassign" in f.value]
    assert dropped["Assertion check"].item() == "Reported zero assertions"
    app.button(key="remove_junit_correction_group").click().run()
    app.selectbox(key="junit_correction_criterion").set_value("AC-02").run()
    case = "suite-0001-case-0002"
    app.multiselect(key="junit_correction_cases").set_value([case]).run()
    assert not app.exception
    for column in ("Changed JUnit case", "Selected JUnit case", "Repeated label group",
                   "Correction group", "Cross-import group"):
        frames = [df.value for df in app.dataframe if column in df.value]
        assert frames
        for frame in frames:
            flagged = frame[frame["Assertion check"] == "Reported zero assertions"]
            assert flagged["Reported result"].tolist() == ["passed"]
            assert flagged["Case ID" if "Case ID" in frame else column].item() == case
            if "Import ID" in flagged:
                assert flagged["Import ID"].item() == "check-counts"
    assert not app.checkbox(key="junit_correction_confirm").value
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_correction_previews_show_siblings_results_and_confirmed_wording():
    app, state, _, path = _reopen_repeated()
    before = path.read_bytes()
    app.selectbox(key="junit_correction_remove").set_value("AC-02").run()
    removed, = [df.value for df in app.dataframe if "Case to unassign" in df.value]
    assert removed["Reported result"].tolist() == ["failure", "error"]
    assert removed["Test"].tolist() == ["Order · repeat", "separate"]
    assert any(state.bundle.criteria[1].text in x.value and "AC-02" in x.value for x in app.text)
    app.button(key="remove_junit_correction_group").click().run()
    saved, = [d.value for d in app.dataframe if "Repeated label group" in d.value
              and "Requirement" in d.value]
    draft, = [d.value for d in app.dataframe if "Repeated label group" in d.value
              and "Draft requirement" in d.value]
    assert saved["Requirement"].tolist() == ["AC-01", "AC-02"]
    assert draft["Draft requirement"].tolist() == ["AC-01", "Unassigned"]
    assert draft["Reported result"].tolist() == ["passed", "failure"]
    app.selectbox(key="junit_correction_criterion").set_value("AC-01").run()
    app.multiselect(key="junit_correction_cases").set_value(["suite-0001-case-0002"]).run()
    selected, = [d.value for d in app.dataframe if "Selected JUnit case" in d.value]
    assert selected["Reported result"].tolist() == ["failure"]
    assert selected["Staged requirement"].tolist() == ["Unassigned"]
    assert any(state.bundle.criteria[0].text in x.value and "AC-01" in x.value for x in app.text)
    assert not app.exception and path.read_bytes() == before
    assert app.session_state["review_state"] == state


def test_reassigning_one_selected_case_keeps_its_siblings_and_destination_links():
    app, state, store, path = _reopen_repeated()
    before = path.read_bytes()
    first, second, third = [f"suite-0001-case-{i:04d}" for i in (1, 2, 3)]
    app.selectbox(key="junit_correction_criterion").set_value("AC-01").run()
    app.multiselect(key="junit_correction_cases").set_value([second]).run()
    key = "unassign_selected_junit_cases"
    assert app.button(key="stage_junit_correction_group").disabled
    assert "AC-02" in app.button(key=key).label
    original = app.session_state["junit_correction_draft"]
    app.multiselect(key="junit_correction_cases").set_value([second, third])
    app.button(key=key).click().run()
    assert not app.exception and app.session_state["junit_correction_draft"] == original
    assert any("selection changed" in e.value for e in app.error)
    app.multiselect(key="junit_correction_cases").set_value([first, second]).run()
    app.button(key=key).click().run()
    assert not app.exception
    assert app.multiselect(key="junit_correction_cases").value == [first, second]
    assert app.selectbox(key="junit_correction_criterion").value == "AC-01"
    assert app.button(key="save_junit_correction").disabled
    changes, = [f.value for f in app.dataframe if "Changed JUnit case" in f.value]
    assert changes["Changed JUnit case"].tolist() == [second]
    assert changes["Staged requirement"].tolist() == ["Unassigned"]
    assert not app.checkbox(key="junit_correction_confirm").value
    app.multiselect(key="junit_correction_cases").set_value([second]).run()
    app.button(key="add_junit_correction_cases").click().run()
    app.text_input(key="junit_correction_reviewer").set_value("Fixture actor").run()
    app.text_area(key="junit_correction_reason").set_value("Corrected failure link").run()
    app.checkbox(key="junit_correction_confirm").check().run()
    assert path.read_bytes() == before
    app.button(key="save_junit_correction").click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    groups = saved.bundle.effective_junit_mappings["second-report"]
    assert {r.criterion_id: r.test_case_ids for r in groups} == {
        "AC-01": [first, second], "AC-02": [third],
    }
    assert len(saved.bundle.junit_import_events) == 1
    assert saved.bundle.junit_evidence_imports == state.bundle.junit_evidence_imports
    assert saved.bundle.gate == state.bundle.gate


def _prepare_addition(app):
    app = select_import(app)
    app.selectbox(key="junit_correction_remove").set_value("AC-02").run()
    app.button(key="remove_junit_correction_group").click().run()
    app.selectbox(key="junit_correction_criterion").set_value("AC-01").run()
    app.multiselect(key="junit_correction_cases").set_value(["suite-0001-case-0002"]).run()
    return app


def test_adding_an_unassigned_case_preserves_links_until_the_whole_import_is_confirmed():
    app, state, store, path = reopen()
    before = path.read_bytes()
    app = _prepare_addition(app)
    assert any("would unassign 1 case" in w.value for w in app.warning)
    preview, = [f.value for f in app.dataframe if "Case removed by replacement" in f.value]
    assert preview["Case removed by replacement"].tolist() == ["suite-0001-case-0001"]
    assert preview["Reported result"].tolist() == ["passed"]
    app.button(key="add_junit_correction_cases").click().run()
    assert not app.exception
    changed, = [f.value for f in app.dataframe if "Changed JUnit case" in f.value]
    assert changed["Changed JUnit case"].tolist() == ["suite-0001-case-0002"]
    assert changed["Saved requirement"].tolist() == ["AC-02"]
    assert changed["Staged requirement"].tolist() == ["AC-01"]
    assert changed["Reported result"].tolist() == ["failure"]
    app.text_input(key="junit_correction_reviewer").set_value("Fixture actor").run()
    app.text_area(key="junit_correction_reason").set_value("Corrected assignment").run()
    assert app.button(key="save_junit_correction").disabled
    assert not app.checkbox(key="junit_correction_confirm").value
    assert app.download_button(key="download_json").disabled
    assert path.read_bytes() == before
    app.checkbox(key="junit_correction_confirm").check().run()
    app.button(key="save_junit_correction").click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    group, = saved.bundle.effective_junit_mappings["constructed-junit-import"]
    assert group.criterion_id == "AC-01"
    assert group.test_case_ids == ["suite-0001-case-0001", "suite-0001-case-0002"]
    assert saved.bundle.junit_evidence_imports == state.bundle.junit_evidence_imports
    assert len(saved.bundle.junit_import_events) == 1
    assert saved.bundle.gate == state.bundle.gate
    assert not any("Changed JUnit case" in f.value for f in app.dataframe)


def test_correction_move_shows_every_dropped_and_reassigned_case_before_save():
    app, _, _, path = reopen()
    before = path.read_bytes()
    app = staged(app)
    changed, = [f.value for f in app.dataframe if "Changed JUnit case" in f.value]
    assert changed["Saved requirement"].tolist() == ["AC-01", "AC-02"]
    assert changed["Staged requirement"].tolist() == ["Unassigned", "AC-01"]
    assert changed["Reported result"].tolist() == ["passed", "failure"]
    assert path.read_bytes() == before


def test_stale_addition_or_existing_assignment_cannot_move_a_case():
    app, _, _, path = reopen()
    before = path.read_bytes()
    app = select_import(app)
    app.selectbox(key="junit_correction_criterion").set_value("AC-01").run()
    app.multiselect(key="junit_correction_cases").set_value(["suite-0001-case-0002"]).run()
    assert not any(b.key == "add_junit_correction_cases" for b in app.button)
    assert any("AC-02" in w.value and "already assigned" in w.value for w in app.warning)
    app.selectbox(key="junit_correction_remove").set_value("AC-02").run()
    app.button(key="remove_junit_correction_group").click().run()
    app.selectbox(key="junit_correction_criterion").set_value("AC-01").run()
    app.multiselect(key="junit_correction_cases").set_value(["suite-0001-case-0002"]).run()
    draft = app.session_state["junit_correction_draft"].model_dump_json()
    app.selectbox(key="junit_correction_criterion").set_value("AC-02")
    app.button(key="add_junit_correction_cases").click().run()
    assert not app.exception
    assert app.session_state["junit_correction_draft"].model_dump_json() == draft
    assert app.button(key="save_junit_correction").disabled and path.read_bytes() == before


@pytest.mark.parametrize("actor", [False, True])
def test_a_confirmed_correction_cannot_be_saved_with_edited_attribution(actor):
    app, state, store, path = reopen()
    app = confirmed(app)
    original = path.read_bytes()
    staged_before = app.session_state["junit_correction_draft"].model_dump_json()
    if actor:
        app.text_input(key="junit_correction_reviewer").set_value("Replacement reviewer")
    else:
        app.text_area(key="junit_correction_reason").set_value("A different rationale")
    app.button(key="save_junit_correction").click().run()
    assert not app.exception and path.read_bytes() == original
    assert app.session_state["junit_correction_draft"].model_dump_json() == staged_before
    assert not app.checkbox(key="junit_correction_confirm").value
    assert app.button(key="save_junit_correction").disabled
    app.checkbox(key="junit_correction_confirm").check().run()
    app.button(key="save_junit_correction").click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    event, = saved.bundle.junit_import_events
    assert event.reviewer == ("Replacement reviewer" if actor else "CONSTRUCTED UI correction")
    assert event.reason == ("CONSTRUCTED wrong mapping" if actor else "A different rationale")
    assert saved.bundle.gate == state.bundle.gate
