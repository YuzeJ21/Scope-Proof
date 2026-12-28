"""Source-free, persisted JUnit withdrawal with guarded drafts and failed-save recovery."""

import pytest

from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_streamlit_app import new_app, runtime_key, select_saved_review
from tests.junit_audit_fixture import junit_audit_state, revised_junit_state


def reopen():
    state = junit_audit_state()
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    app = select_saved_review(new_app(), state.review.review_id)
    app = app.button(key="reopen_review").click().run()
    assert not app.exception
    assert app.session_state["snapshot"] is None
    return app, state, store, path


def stage(app):
    app = app.selectbox(key="junit_withdrawal_target").set_value("constructed-junit-import").run()
    app = app.text_input(key="junit_withdrawal_reviewer").set_value("Constructed UI actor").run()
    return app.text_area(key="junit_withdrawal_reason").set_value("Constructed wrong mapping").run()


def test_reopened_import_requires_explicit_target_attribution_and_whole_import_scope():
    app, state, store, path = reopen()
    before = path.read_bytes()
    assert app.selectbox(key="junit_withdrawal_target").value is None
    assert app.button(key="withdraw_junit_import").disabled
    assert not app.download_button(key="download_json").disabled
    app = stage(app)
    assert app.download_button(key="download_json").disabled
    assert not app.button(key="withdraw_junit_import").disabled
    assert "AC-01, AC-02" in [item.value for item in app.text]
    assert path.read_bytes() == before
    app = app.button(key="withdraw_junit_import").click().run()
    assert not app.exception
    updated = store.load(state.review.review_id)
    assert updated.bundle.junit_evidence_imports == state.bundle.junit_evidence_imports
    assert updated.bundle.gate == state.bundle.gate
    assert updated.bundle.active_junit_import_ids == []
    assert updated.bundle.junit_import_events[0].reviewer == "Constructed UI actor"
    assert updated.bundle.junit_import_events[0].reason == "Constructed wrong mapping"
    assert "Withdrawn" in [item.value for item in app.text]
    assert "Constructed wrong mapping" in [item.value for item in app.text]
    assert not app.download_button(key="download_json").disabled
    assert app.button(key="withdraw_junit_import").disabled


@pytest.mark.parametrize("change", ["external", "deleted", "save-failure"])
def test_queued_withdrawal_does_not_overwrite_delete_recreate_or_mutate_on_save_failure(
    monkeypatch,
    change,
):
    app, state, store, path = reopen()
    app = stage(app)
    before_memory = app.session_state["review_state"].model_dump_json()
    if change == "external":
        store.mutate(
            state.review.review_id,
            lambda current: append_resolution(
                current,
                ResolutionEvent(
                    criterion_id="AC-02",
                    decision=HumanDecision.CHANGE_REQUIRED,
                    reviewer="Constructed external updater",
                ),
            ),
        )
    elif change == "deleted":
        # Simulate external deletion of our disposable record. Product deletion
        # deliberately requires capabilities unavailable on some platforms.
        path.unlink()
    else:

        def fail_write(*_args, **_kwargs):
            raise OSError("Constructed storage failure before publication")

        monkeypatch.setattr(JsonReviewStore, "_save_unlocked", fail_write)
    before_bytes = path.read_bytes() if path.exists() else None
    app = app.button(key="withdraw_junit_import").click().run()
    assert not app.exception
    assert (path.read_bytes() if path.exists() else None) == before_bytes
    assert app.session_state["review_state"].model_dump_json() == before_memory
    assert not app.session_state["review_state"].bundle.junit_import_events
    assert not any("withdrawal saved" in item.value for item in app.success)


def test_criterion_switch_clears_withdrawal_draft_and_cannot_retarget_it():
    app, _state, _store, path = reopen()
    app = stage(app)
    before = path.read_bytes()
    app = app.selectbox(key="selected_criterion").set_value("AC-02").run()
    assert not app.exception
    assert app.selectbox(key="junit_withdrawal_target").value is None
    assert app.text_input(key="junit_withdrawal_reviewer").value == ""
    assert app.text_area(key="junit_withdrawal_reason").value == ""
    assert app.button(key="withdraw_junit_import").disabled
    assert path.read_bytes() == before


def test_other_pending_detail_input_blocks_withdrawal():
    app, _state, _store, path = reopen()
    app = stage(app)
    before = path.read_bytes()
    app = app.text_area(key="resolution_note").set_value("Constructed unsaved decision").run()
    assert app.button(key="withdraw_junit_import").disabled
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation", ["decision", "runtime"])
def test_pending_withdrawal_blocks_other_detail_writes(operation):
    app, _state, _store, path = reopen()
    app = stage(app)
    before = path.read_bytes()
    if operation == "decision":
        app = (
            app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
        )
        control = "save_resolution"
    else:
        for key in (
            "runtime_artifact_reference",
            "runtime_scenario",
            "runtime_environment",
            "runtime_result",
            "runtime_reviewer",
        ):
            app.session_state[runtime_key(app, key)] = "Constructed runtime draft"
        app = app.run()
        control = runtime_key(app, "save_runtime_evidence")
    assert not app.exception
    assert app.button(key=control).disabled
    assert path.read_bytes() == before


def _active_result_state():
    from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
    from scopeproof_core.reviews.lifecycle import append_junit_evidence_import
    from tests.reporting.test_junit_correction import CASE1, CASE2, correct, mappings

    state = correct(junit_audit_state(), mappings(("AC-01", [CASE1, CASE2])))
    saved = build_junit_evidence_import(
        state,
        b'<testsuite><testcase name="other"/><testcase name="unassigned">'
        b'<error>Discarded diagnostic body</error></testcase>'
        b'<testcase name="pending"><skipped/></testcase></testsuite>',
        [
            JUnitMappingSelection(scope_id=CASE1, criterion_id="AC-01"),
            JUnitMappingSelection(scope_id="suite-0001-case-0003", criterion_id="AC-02"),
        ],
        importer="Constructed reviewer", import_id="second-report",
        imported_at=state.review.created_at,
    )
    return append_junit_evidence_import(state, saved)


@pytest.mark.parametrize("revoke", [False, True])
def test_case_position_from_prior_revision_is_checked_in_acceptance_and_revocation(revoke):
    from tests.reporting.test_junit_correction import CASE1

    state = revised_junit_state()
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed reviewer rationale.",
        ))
    if revoke:
        state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    app.button(key="add_final_acceptance_note").click().run()
    draft = f"Check {CASE1}, again {CASE1}."
    app.text_area(key="final_acceptance_note").set_value(draft).run()
    message = f"{CASE1} · Different set of JUnit artifacts since retained revision 1"
    assert not app.exception and [t.value for t in app.text].count(message) == 1
    assert app.text_area(key="final_acceptance_note").value == draft
    action = "revoke_final_acceptance" if revoke else "record_final_acceptance"
    assert not app.button(key=action).disabled
    table, = [f.value for f in app.dataframe if "JUnit case ID in draft" in f.value]
    assert table["Import ID"].tolist() == ["current-report"]
    app.text_area(key="final_acceptance_note").set_value("https://example.test/" + CASE1).run()
    assert message not in [t.value for t in app.text]
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_draft_case_comparison_compares_only_known_matching_artifacts():
    from scopeproof_core.reviews.junit_audit import locate_junit_cases
    from scopeproof_core.reviews.resolution_history import draft_case_changes
    from tests.reporting.test_junit_correction import CASE1, CASE2

    for changed in (False, True):
        state = revised_junit_state(same_report=True, changed_link=changed)
        found = locate_junit_cases(state.bundle, (CASE1, CASE2, "suite-0001-case-0099"))
        expected = (f"{CASE1} · JUnit assignment changed since retained revision 1",)
        assert draft_case_changes(state, found) == (expected if changed else ())
        state.analysis_history[-1].criteria_revision_number = "unknown"
        assert not draft_case_changes(state, found)


def test_reused_case_with_different_saved_warning_does_not_imply_a_retest():
    from scopeproof_core.reviews.junit_audit import locate_junit_cases
    from scopeproof_core.reviews.resolution_history import draft_case_changes
    from tests.reporting.test_junit_correction import CASE1

    state = revised_junit_state(same_report=True)
    found = locate_junit_cases(state.bundle, (CASE1,))
    found[CASE1][0] = found[CASE1][0].model_copy(update={"assertion_warning": "report"})
    assert draft_case_changes(state, found) == (
        f"{CASE1} · Saved result or warning differs for the same JUnit artifact "
        "since retained revision 1",
    )
    assert not draft_case_changes(state, {CASE1: []})


def test_draft_distinguishes_a_pass_reporting_zero_assertions_from_other_passes():
    from tests.reporting.test_junit_correction import CASE1, CASE2, correction_state

    state = correction_state(
        b'<testsuite tests="9"><testcase name="privateCase" assertions="0"/>'
        b'<testcase name="other" assertions="2"/></testsuite>'
    )
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed reviewer rationale.",
        ))
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    app.button(key="add_final_acceptance_note").click().run()
    draft = f"Inspect {CASE1} and {CASE2}."
    app.text_area(key="final_acceptance_note").set_value(draft).run()
    assert not app.exception
    cited, = [f.value for f in app.dataframe if "JUnit case ID in draft" in f.value]
    assert cited["Reported result"].tolist() == ["passed", "passed"]
    assert cited["Report check"].tolist() == [
        "Declared totals differ · Reported zero assertions", "Declared totals differ",
    ]
    assert "privateCase" not in cited.to_string()
    assert app.text_area(key="final_acceptance_note").value == draft
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_active_result_groups_keep_corrected_links_and_never_combine_imports():
    from scopeproof_core.reviews.junit_audit import active_junit_results
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = _active_result_state()
    original = state.model_dump_json()
    groups = active_junit_results(state.bundle)
    assert [(r.import_id, r.criterion_id, r.passed, r.failures, r.errors, r.skipped)
            for r in groups] == [
        ("constructed-junit-import", "AC-01", 1, 1, 0, 0),
        ("second-report", "AC-01", 1, 0, 0, 0),
        ("second-report", "AC-02", 0, 0, 0, 1),
        ("second-report", None, 0, 0, 1, 0),
    ]
    assert groups[0].first_issue == "suite-0001-case-0002 · failure"
    assert groups[1].first_issue == ""
    assert groups[-1].first_issue == "suite-0001-case-0002 · error"
    assert active_junit_results(_withdraw(state).bundle) == groups[1:]
    assert state.model_dump_json() == original


@pytest.mark.parametrize("revoke", [False, True])
def test_acceptance_draft_keeps_saved_results_distinct_without_a_live_upload(revoke):
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = _active_result_state()
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed reviewer rationale.",
        ))
    if revoke:
        state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()

    def rows():
        table, = [f.value for f in app.dataframe if "Saved JUnit import" in f.value]
        return table

    assert rows()["Failures"].sum() == 1
    app.button(key="add_final_acceptance_note").click().run()
    reminder = "Saved JUnit checks not named in the draft · "
    assert not any(t.value.startswith(reminder) for t in app.text)
    app.text_area(key="final_acceptance_note").set_value("Check EV-AC-01-01.").run()
    assert reminder + "AC-01, AC-02" in [t.value for t in app.text]
    note = "For AC-01, compare suite-0001-case-0002 with suite-0001-case-0999."
    app.text_area(key="final_acceptance_note").set_value(note).run()
    assert reminder + "AC-02" in [t.value for t in app.text]
    assert not any("Rechecks not named in the draft" in t.value for t in app.text)
    cited, = [f.value for f in app.dataframe if "JUnit case ID in draft" in f.value]
    assert cited["Import ID"].tolist() == ["constructed-junit-import", "second-report"]
    assert cited["Current link"].tolist() == ["AC-01", "Unassigned"]
    assert cited["Reported result"].tolist() == ["failure", "error"]
    assert cited["Artifact SHA-256"].nunique() == 2
    assert "CONSTRUCTED failure" not in cited.to_string()
    assert any("Multiple imports contain" in t.value for t in app.text)
    assert any("No saved case" in t.value and "0999" in t.value for t in app.text)
    assert not app.exception
    table = rows()
    assert table["Requirement"].tolist() == ["AC-01", "AC-01", "AC-02", "Unassigned"]
    assert table["Errors"].tolist() == [0, 0, 0, 1]
    assert table["Skipped"].tolist() == [0, 0, 1, 0]
    assert set(table["Artifact SHA-256"]) == {
        source.artifact_sha256 for source in state.bundle.junit_evidence_imports
    }
    assert "CONSTRUCTED failure" not in table.to_string()

    def inspect(position):
        chooser = next(c for c in app.selectbox if c.label == "Inspect saved JUnit cases")
        chooser.select(position).run()
        assert not app.exception
        cases, = [t.value for t in app.dataframe if "Saved case ID" in t.value]
        assert "Discarded diagnostic body" not in cases.to_string()
        assert app.text_area(key="final_acceptance_note").value == note
        assert app.session_state["review_state"] == state
        assert path.read_bytes() == before
        return cases

    assert table["Group"].tolist() == [1, 2, 3, 4]
    assert not any("Saved case ID" in f.value for f in app.dataframe)
    first = inspect(1)
    assert first["Reported result"].tolist() == ["failure"]
    assert first["Test name"].tolist() == ["CONSTRUCTED failure"]
    assert first["Saved case ID"].tolist() == ["suite-0001-case-0002"]
    next(c for c in app.checkbox if c.label == "Only failures, errors and skips").uncheck().run()
    detail, = [t.value for t in app.dataframe if "Saved case ID" in t.value]
    assert detail["Reported result"].tolist() == ["passed", "failure"]
    assert inspect(2)["Reported result"].tolist() == ["passed"]
    assert inspect(3)["Reported result"].tolist() == ["skipped"]
    unassigned = inspect(4)
    assert unassigned["Test name"].tolist() == ["unassigned"]
    assert unassigned["Reported result"].tolist() == ["error"]
    assert unassigned["Saved case ID"].tolist() == first["Saved case ID"].tolist()
    assert not any(b.key == "insert_ci_note_reference" for b in app.button)
    assert app.download_button(key="download_json").disabled
    assert app.session_state["review_state"].review.final_acceptance == revoke
    assert app.session_state["review_state"].bundle.gate == state.bundle.gate
    assert path.read_bytes() == before
    store.mutate(state.review.review_id, _withdraw)
    changed = path.read_bytes()
    app.run()
    assert not app.exception and path.read_bytes() == changed
    assert app.text_area(key="final_acceptance_note").value == note
    assert not any(t.value.startswith(reminder) for t in app.text)
    assert not any("JUnit case ID in draft" in f.value for f in app.dataframe)
    assert not any("Saved JUnit import" in f.value for f in app.dataframe)
    assert not any("Saved case ID" in f.value for f in app.dataframe)
    assert not any(c.label == "Inspect saved JUnit cases" for c in app.selectbox)


@pytest.mark.parametrize("changed", ["target", "reviewer", "reason"])
def test_queued_withdrawal_cannot_use_an_input_changed_during_the_same_submission(changed):
    from tests.reporting.test_junit_audit import _two_imports

    state = _two_imports()
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    app = select_saved_review(new_app(), state.review.review_id)
    app = stage(app.button(key="reopen_review").click().run())
    before = path.read_bytes()
    assert not app.button(key="withdraw_junit_import").disabled
    if changed == "target":
        app.selectbox(key="junit_withdrawal_target").set_value("constructed-active-import")
    elif changed == "reviewer":
        app.text_input(key="junit_withdrawal_reviewer").set_value("Replacement actor")
    else:
        app.text_area(key="junit_withdrawal_reason").set_value("Revised reason")
    app.button(key="withdraw_junit_import").click().run()
    assert not app.exception and path.read_bytes() == before
    assert not app.session_state["review_state"].bundle.junit_import_events
    assert any("Check the withdrawal" in w.value for w in app.warning)
    target = app.selectbox(key="junit_withdrawal_target").value
    assert target == ("constructed-active-import" if changed == "target"
                      else "constructed-junit-import")
    reviewer = app.text_input(key="junit_withdrawal_reviewer").value
    reason = app.text_area(key="junit_withdrawal_reason").value
    app.button(key="withdraw_junit_import").click().run()
    assert not app.exception
    updated = store.load(state.review.review_id)
    event, = updated.bundle.junit_import_events
    assert (event.import_id, event.reviewer, event.reason) == (target, reviewer, reason)
    assert updated.bundle.gate == state.bundle.gate
    assert updated.bundle.junit_evidence_imports == state.bundle.junit_evidence_imports


def test_different_outcomes_across_active_reports_keep_local_ids_and_effective_links():
    from tests.junit_audit_fixture import overlapping_junit_reports
    from tests.reporting.test_junit_correction import CASE1, CASE2, correct, mappings
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correct(overlapping_junit_reports(), mappings(("AC-01", [CASE1, CASE2])))
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    assert not app.exception
    table, = [f.value for f in app.dataframe if "Cross-import group" in f.value]
    assert table["Import ID"].tolist() == ["constructed-junit-import", "additional-report"]
    assert table["Case ID"].tolist() == [CASE2, CASE2]
    assert table["Reported result"].tolist() == ["failure", "passed"]
    assert table["Requirement"].tolist() == ["AC-01", "Unassigned"]
    assert "CONSTRUCTED failure" not in table.to_string()
    assert not any("Repeated label group" in f.value for f in app.dataframe)
    assert any("separate configurations" in item.value for item in app.warning)
    assert path.read_bytes() == before and app.session_state["review_state"] == state
    store.save(_withdraw(state))
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    assert not app.exception
    assert not any("Cross-import group" in f.value for f in app.dataframe)


@pytest.mark.parametrize("accepted", [False, True])
def test_unassigned_junit_failure_precedes_acceptance_or_download_without_inventing_a_link(
    accepted,
):
    from tests.reporting.test_junit_correction import CASE1, correct, mappings
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correct(junit_audit_state(), mappings(("AC-01", [CASE1])))
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed acceptance.",
        ))
    if accepted:
        state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()

    def next_step():
        assert not app.exception
        value, = [m.value for m in app.markdown if m.value.startswith("**Next**")]
        return value

    link = "[Check unassigned JUnit results](#final-review-acceptance)"
    assert link in next_step()
    assert any(m.value.startswith(link) and "Failures 1" in m.value for m in app.markdown)
    assert not any("Record final acceptance after" in m.value for m in app.markdown)
    assert not any("Save the validated review locally" in c.value for c in app.caption)
    assert not any("Record final acceptance only after" in t.value for t in app.text)
    assert not any(b.key and b.key.startswith("recheck_queue_") for b in app.button)
    assert app.button(key="record_final_acceptance").disabled == accepted
    assert not app.download_button(key="download_html").disabled
    assert path.read_bytes() == before and app.session_state["review_state"] == state

    store.save(_withdraw(state))
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    assert ("Inspect or download" if accepted else "Check the acceptance") in next_step()
    assert not any(link in m.value for m in app.markdown)


def test_all_passing_rows_keep_conflicting_junit_counts_visible_until_withdrawal():
    from tests.reporting.test_junit_correction import correction_state
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correction_state(
        b'<testsuite tests="9" failures="4"><testcase name="one"/><testcase name="two"/>'
        b'</testsuite>'
    )
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed acceptance.",
        ))
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    link = "[Check JUnit report counts](#final-review-acceptance)"
    warning = "Check JUnit report totals · constructed-junit-import"
    assert sum(warning in t.value for t in app.text) == 2
    assert not any("Saved JUnit failure" in c.value for c in app.caption)
    step, = [m.value for m in app.markdown if m.value.startswith("**Next**")]
    assert link in step and "#reviewer-queue" in step
    assert any(m.value.startswith(link) and "inconsistent totals" in m.value for m in app.markdown)
    assert not any("Record final acceptance after" in m.value for m in app.markdown)
    assert not app.button(key="record_final_acceptance").disabled
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    panel = next(e for e in app.expander if e.label.startswith("Saved JUnit results"))
    assert any("declared totals" in w.value for w in panel.warning)
    table, = [f.value for f in panel.dataframe if "Saved JUnit import" in f.value]
    assert table["Passed"].sum() == 3 and table["Failures"].sum() == 0
    assert set(table["Report check"]) == {"Counts differ"}
    app.text_area(key="final_acceptance_note").set_value("Check AC-01.").run()
    assert "Saved JUnit checks not named in the draft · AC-02" in [t.value for t in app.text]
    assert app.session_state["review_state"] == state and path.read_bytes() == before
    store.save(_withdraw(state))
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    assert not app.exception and not any(link in m.value for m in app.markdown)
    assert not any(warning in t.value for t in app.text)
    assert any("[Record final acceptance after" in m.value for m in app.markdown)


@pytest.mark.parametrize("unassigned", [False, True])
def test_mixed_or_unassigned_zero_assertions_stay_inspectable_after_reopen(unassigned):
    from tests.reporting.test_junit_correction import (
        CASE1,
        CASE2,
        CASE3,
        correct,
        correction_state,
        mappings,
    )

    state = correction_state(
        b'<testsuite><testcase name="one" assertions="0"/>'
        b'<testcase name="two"><failure/></testcase></testsuite>'
    )
    ids = [CASE2, CASE3] if unassigned else [CASE1, CASE2, CASE3]
    state = correct(state, mappings(("AC-01", ids)))
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed acceptance.",
        ))
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    table, = [f.value for f in app.dataframe if "Saved JUnit import" in f.value]
    group, = table[table["Assertion check"].fillna("").str.contains(CASE1)]["Group"]
    assert group == (2 if unassigned else 1)
    if unassigned:
        notice = "Unassigned passes reporting zero assertions · 1"
        assert any(notice in m.value for m in app.markdown)
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Check original.").run()
    next(c for c in app.selectbox if c.label == "Inspect saved JUnit cases").select(group).run()

    def shown():
        assert not app.exception
        frame, = [f.value for f in app.dataframe if "Saved case ID" in f.value]
        assert frame.iloc[0]["Assertion check"] == "Reported zero assertions"
        return frame["Saved case ID"].tolist()

    assert shown() == ([CASE1] if unassigned else [CASE1, CASE2])
    if not unassigned:
        next(c for c in app.checkbox if c.label == "Only cases to inspect").uncheck().run()
        assert shown() == [CASE1, CASE2, CASE3]
    assert app.text_area(key="final_acceptance_note").value == "Check original."
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_report_only_assertion_warning_keeps_all_passes_open_for_inspection():
    from scopeproof_core.schemas.models import ReviewState
    from tests.reporting.test_junit_correction import (
        CASE1,
        CASE2,
        correct,
        correction_state,
        mappings,
    )

    state = correction_state(
        b'<testsuite><testcase name="one" assertions="0"/>'
        b'<testcase name="two"><failure/></testcase></testsuite>'
    )
    payload = correct(state, mappings(("AC-01", [CASE1, CASE2]))).model_dump()
    payload["bundle"]["junit_evidence_imports"][0]["test_cases"][0].pop("zero_assertions_reported")
    legacy = ReviewState.model_validate(payload)
    path = JsonReviewStore(default_local_review_directory()).save(legacy)
    before = path.read_bytes()
    app = select_saved_review(new_app(), legacy.review.review_id)
    app.button(key="reopen_review").click().run()
    next(c for c in app.selectbox if c.label == "Inspect saved JUnit cases").select(1).run()
    assert not app.exception
    table, = [f.value for f in app.dataframe if "Saved JUnit import" in f.value]
    assert all("Case unknown" in item for item in table["Assertion check"])
    cases, = [f.value for f in app.dataframe if "Saved case ID" in f.value]
    assert cases["Saved case ID"].tolist() == [CASE1, CASE2] and "Assertion check" not in cases
    assert path.read_bytes() == before


def test_saved_case_inspection_expires_on_reviewer_change():
    app, state, _, path = reopen()
    before = path.read_bytes()
    label = "Inspect saved JUnit cases"
    next(c for c in app.selectbox if c.label == label).select(1).run()
    assert any("Saved case ID" in f.value for f in app.dataframe)
    app.text_input(key="decision_reviewer").set_value("Constructed second reviewer").run()
    assert not app.exception
    assert next(c for c in app.selectbox if c.label == label).value is None
    assert not any("Saved case ID" in f.value for f in app.dataframe)
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_saved_ambiguous_outcomes_keep_unassigned_case_visible_until_withdrawn():
    from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
    from scopeproof_core.reviews.junit_audit import withdraw_junit_evidence_import
    from scopeproof_core.reviews.lifecycle import append_junit_evidence_import

    state = junit_audit_state()
    report = build_junit_evidence_import(
        state,
        b'<testsuite><testcase name="repeat"/><testcase name="repeat"><error/></testcase>'
        b'<testcase name="unrelated"><failure/></testcase></testsuite>',
        [JUnitMappingSelection(scope_id="suite-0001-case-0001", criterion_id="AC-01")],
        importer="Constructed reviewer", import_id="second-report",
        imported_at=state.review.created_at,
    )
    state = append_junit_evidence_import(state, report)
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    before = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    assert not app.exception
    frame, = [f.value for f in app.dataframe if "Repeated label group" in f.value]
    assert frame["Requirement"].tolist() == ["AC-01", "Unassigned"]
    assert frame["Reported result"].tolist() == ["passed", "error"]
    assert frame["Import ID"].tolist() == ["second-report", "second-report"]
    assert "repeat" not in frame.to_string()
    assert before == path.read_bytes()
    assert app.session_state["review_state"].bundle.gate == state.bundle.gate
    retired = withdraw_junit_evidence_import(
        state, import_id=report.import_id, reviewer="Fixture reviewer", reason="Check sources",
        expected_state_fingerprint=JsonReviewStore.state_fingerprint(state),
        occurred_at=state.review.created_at,
    )
    store.save(retired)
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    assert not app.exception
    assert not any("Repeated label group" in f.value for f in app.dataframe)
