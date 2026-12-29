"""Queue navigation and evidence inspection must not mutate the review."""

import pytest

from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_streamlit_app import analyzed_demo, new_app


@pytest.mark.parametrize("control", ["inspect_queue_AC-03", "inspect_matrix_AC-03"])
def test_pending_note_survives_navigation_even_with_a_queued_click(control):
    app = analyzed_demo(new_app())
    state = app.session_state["review_state"].model_dump_json()
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    app.text_area(key="resolution_note").set_value("Still checking this requirement")
    app.button(key=control).click().run()
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.text_area(key="resolution_note").value == "Still checking this requirement"
    assert app.button(key=control).disabled
    assert app.session_state["review_state"].model_dump_json() == state


def test_queue_click_from_another_reviewer_cannot_move_the_decision_target():
    app = analyzed_demo(new_app())
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    before = app.session_state["review_state"].model_dump_json()
    app.text_input(key="decision_reviewer").set_value("Another reviewer")
    app.button(key="inspect_queue_AC-03").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.text_input(key="decision_reviewer").value == "Another reviewer"
    app.button(key="inspect_queue_AC-03").click().run()
    assert app.selectbox(key="selected_criterion").value == "AC-03"
    assert app.session_state["review_state"].model_dump_json() == before


def test_queue_click_cannot_move_selection_after_external_edit():
    app = analyzed_demo(new_app())
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    state = app.session_state["review_state"]
    store = JsonReviewStore(default_local_review_directory())
    after, _ = store.mutate(state.review.review_id, lambda saved: append_resolution(
        saved, ResolutionEvent(criterion_id="AC-04", decision=HumanDecision.CHANGE_REQUIRED),
    ))
    app.button(key="inspect_queue_AC-03").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.session_state["review_state"] == after
    app.button(key="inspect_queue_AC-03").click().run()
    assert app.selectbox(key="selected_criterion").value == "AC-03"
    assert store.load(state.review.review_id) == after


def test_queue_keeps_a_recorded_blocker_once_and_focus_preserves_decision_links():
    from tests.apps.test_streamlit_app import _criterion_card

    app = analyzed_demo(new_app())
    app.selectbox(key="selected_criterion").set_value("AC-01").run()
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
    app.text_area(key="resolution_note").set_value("Recheck the CSV output").run()
    app.button(key="save_resolution").click().run()
    state = app.session_state["review_state"]
    before = state.model_dump_json()
    assert not app.exception
    assert "### Reviewer queue" in [m.value for m in app.markdown]

    def ids():
        return [b.key.split("_")[-1] for b in app.button
                if (b.key or "").startswith(("inspect_queue_", "recheck_queue_"))]

    assert ids() == ["AC-01", "AC-02", "AC-03", "AC-04"]
    assert "[Reviewer queue](#reviewer-queue) · 4 requirements" in [m.value for m in app.markdown]
    card = _criterion_card(app, "recheck_queue_AC-01")
    assert any("Change required" in c.value for c in card.caption)
    assert any("Blocking" in c.value for c in card.caption)
    assert not any("Awaiting decision" in c.value for c in card.caption)
    assert any("[Inspect AC-01](#recheck-ac-01)" in m.value for m in app.markdown)
    assert "#### Recheck AC-01" in [m.value for m in card.markdown]
    assert "Decision rechecks" in app.radio(key="review_queue_focus").options
    app.radio(key="review_queue_focus").set_value("Evidence gaps").run()
    assert ids() == ["AC-02", "AC-03", "AC-04", "AC-01"]
    assert "[Review AC-02](#review-ac-02)" in [m.value for m in app.markdown]
    app.radio(key="review_queue_focus").set_value("Decision rechecks").run()
    assert ids() == ["AC-01", "AC-02", "AC-03", "AC-04"]
    assert [m.value for m in app.markdown].count("[Recheck AC-01](#recheck-ac-01)") == 1
    assert app.session_state["review_state"].model_dump_json() == before
    app.selectbox(key="selected_criterion").set_value("AC-03").run()
    app.button(key="recheck_queue_AC-01").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.session_state["review_state"].model_dump_json() == before
    app.session_state["source_authority_guard"].block(state)
    app.run()
    assert not ids() and "### Reviewer queue" not in [m.value for m in app.markdown]
    assert not any("#reviewer-queue" in m.value for m in app.markdown)
    assert not any("[Review next unresolved criterion]" in m.value for m in app.markdown)
    assert app.session_state["review_state"].model_dump_json() == before


@pytest.mark.parametrize("accepted", [False, True])
def test_verification_queue_respects_recorded_acceptance(accepted):
    import json

    from tests.apps.test_ci_comparison import _upload
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import _criterion_card
    from tests.reviews.test_runtime_evidence_level import _previous_policy_record

    state = _previous_policy_record(accepted=accepted)
    record = JsonReviewStore(default_local_review_directory()).save(state)
    original = record.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    provenance = state.review.criteria_source_provenance
    for outcome in (None, "passed", "failed"):
        if outcome:
            app = _upload(app, json.dumps({
                "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
                "pr_number": state.review.pr_number,
                "criteria_sha256": provenance.normalized_criteria_sha256,
                "expected_tests": {"AC-01": ["export"]},
                "runs": [{"run_id": "current", "head_sha": state.review.head_sha,
                          "source_url": "https://ci.example.org/current",
                          "outcomes": {"export": outcome}}],
            }).encode())
        card = _criterion_card(app, "recheck_queue_AC-01")
        text = " ".join(item.value for item in card.text)
        assert "below" in text and text.count("E4 requires explicit human acceptance") == 1
        assert ("revoke final acceptance first" in text) == accepted
        assert ("link a current observation" in text) != accepted
        assert any("#final-review-acceptance" in m.value for m in card.markdown) == accepted
        assert app.session_state["review_state"] == state and record.read_bytes() == original


def test_lost_active_reference_flags_only_the_matching_decision_and_snapshot():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_reference_audit import withdraw
    from tests.saved_comparison_fixture import saved_comparison_states

    _, old = saved_comparison_states(selected_references=True, final_acceptance_context=True)
    current = withdraw(old)
    before = current.model_dump_json()
    pair = compare_reviews(old.bundle, current.bundle)
    assert not pair.criteria_requiring_decision_review
    row, = queue_entries(current.bundle, comparison=pair)
    assert row.criterion_id == "AC-01"
    assert row.changes == ("A selected reference changed or is no longer active",)
    assert "Recheck decision" in row.reasons and "Blocking" not in row.reasons
    assert not queue_entries(old.bundle, comparison=pair)
    unchanged = compare_reviews(current.bundle, current.bundle)
    assert not queue_entries(current.bundle, comparison=unchanged)
    edited = current.bundle.model_copy(deep=True)
    original = edited.reviewer_selected_references[0]
    edited.reviewer_selected_references[0] = original.model_copy(
        update={"rationale": "Another selection"},
    )
    assert not queue_entries(edited, comparison=pair)
    assert current.model_dump_json() == before and current.bundle.gate == old.bundle.gate


def test_runtime_link_change_is_scoped_to_the_compared_review_and_keeps_manual_credit():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_decision_context_comparison import redirected_runtime_pair

    previous, current = redirected_runtime_pair()
    pair = compare_reviews(previous, current)
    before = current.model_dump_json()
    assert not pair.criteria_requiring_decision_review
    row, = queue_entries(current, comparison=pair)
    assert row.criterion_id == "AC-01"
    assert "Runtime evidence changed" in row.reasons
    assert "Awaiting decision" not in row.reasons and "Blocking" not in row.reasons
    assert not queue_entries(current)
    assert not queue_entries(previous, comparison=pair)
    assert current.model_dump_json() == before


def test_ci_recheck_targets_only_the_exception_with_a_disputed_pass():
    from apps.web.ci_comparison import CIStatusView
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from tests.ci_comparison_fixture import ci_comparison_inputs

    state, source, _, previous, _ = ci_comparison_inputs()
    for cid in ("AC-01", "AC-03"):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed exception",
        ))
    before = state.model_dump_json()
    active = source.runs[-1]
    active.outcomes = dict.fromkeys(active.outcomes, "passed")
    pair = compare_ci_status(state.bundle, previous, source.model_dump_json().encode())
    view = CIStatusView(
        list(pair.current_snapshot.criteria), reviews=requirement_reviews(pair),
        disagreements=pair.conflicting_observations(),
    )
    rows = queue_entries(state.bundle, ci_view=view)
    assert [r.criterion_id for r in rows] == ["AC-02", "AC-01"]
    assert "Conflicting CI results" in rows[1].reasons
    assert "Recheck decision" in rows[1].reasons
    assert "Blocking" not in rows[1].reasons
    assert [r.criterion_id for r in queue_entries(state.bundle)] == ["AC-02"]
    assert state.model_dump_json() == before


def test_queue_context_tracks_zip_and_declaration_identity_even_with_identical_outcomes():
    from dataclasses import replace

    from apps.web.ci_comparison import CIStatusView
    from apps.web.ci_note import NoteInput, SelectedArchive
    from apps.web.ci_source import UploadedCase
    from apps.web.review_queue import queue_context

    entry = SelectedArchive("job", "b" * 64, 71)
    source = NoteInput("a" * 64, (), (), archives=(entry,))
    view = CIStatusView([], inputs=(source,))

    def identity(candidate):
        return queue_context("review", "R", None, candidate, ())

    assert identity(view) == identity(replace(view))
    for archives in ((), (replace(entry, reported_id=72),), (replace(entry, sha256="c" * 64),)):
        changed = replace(source, archives=archives)
        assert identity(view) != identity(replace(view, inputs=(changed,)))
    assert identity(view) != identity(replace(view, archive_warnings=("Check source",)))
    case = UploadedCase("test", ("EV-AC-01-01",), False)
    assert identity(replace(view, uploaded_cases=(case,))) != identity(
        replace(view, uploaded_cases=(replace(case, function_only=True),))
    )


def test_marker_recheck_is_bound_to_the_current_test_and_citing_requirement():
    from apps.web.ci_comparison import CIStatusView
    from apps.web.ci_source import mapped_source_cases
    from apps.web.review_queue import queue_entries
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.ci_status import CITestStatus, CriterionCIStatus
    from tests.reviews.test_junit_suggestions import declaration_review

    state = declaration_review(shared=True, script='test.skip("category filter", handler);')
    for cid in ("AC-01", "AC-02"):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed exception",
        ))
    before = state.model_dump_json()
    parsed = parse_ci_attempt(b'<testsuite><testcase name="category filter"/></testsuite>')
    test, = parsed.outcomes
    cases = mapped_source_cases(state.bundle, {"AC-01": [test]}, [parsed])

    def passed(cid, name):
        status = CITestStatus(test_id=name, status="passed", reason="Reported")
        return CriterionCIStatus(criterion_id=cid, status="passed", tests=(status,))

    rows = [passed("AC-01", test), passed("AC-02", "other")]
    view = CIStatusView(rows, uploaded_cases=cases)
    row, = queue_entries(state.bundle, ci_view=view)
    assert row.criterion_id == "AC-01" and row.ci == ("Check test markers",)
    assert "Recheck decision" in row.reasons and "Blocking" not in row.reasons
    assert not queue_entries(state.bundle, ci_view=CIStatusView(rows))
    removed = CIStatusView([passed("AC-01", "other")], uploaded_cases=cases)
    assert not queue_entries(state.bundle, ci_view=removed)
    assert state.model_dump_json() == before


def test_recheck_only_current_links_with_a_junit_wording_conflict():
    from dataclasses import replace

    from apps.web.ci_comparison import CIStatusView
    from apps.web.ci_source import UploadedCase
    from apps.web.review_queue import queue_context, queue_entries
    from scopeproof_core.reviews.ci_status import CITestStatus, CriterionCIStatus
    from tests.ci_comparison_fixture import ci_comparison_inputs

    state = ci_comparison_inputs()[0]
    rows = []
    for cid in ("AC-01", "AC-02", "AC-03"):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed exception",
        ))
        tests = ("shared", "second") if cid != "AC-03" else ("other",)
        rows.append(CriterionCIStatus(
            criterion_id=cid, status="passed",
            tests=tuple(CITestStatus(test_id=t, status="passed", reason="Reported") for t in tests),
        ))
    before = state.model_dump_json()
    plain = CIStatusView(rows)
    checked = replace(plain, uploaded_cases=(
        UploadedCase("shared", (), False, (("AC-01", "Check negation"), ("AC-03", "Old link"))),
        UploadedCase("second", (), False, (("AC-01", "Check limits"),)),
        UploadedCase("removed", (), False, (("AC-02", "Old title"),)),
    ))
    row, = queue_entries(state.bundle, ci_view=checked)
    assert row.criterion_id == "AC-01"
    assert row.ci == ("Check JUnit wording",)
    assert "Recheck decision" in row.reasons and "Blocking" not in row.reasons
    assert checked.wording_checks == {
        "AC-01": (("shared", "Check negation"), ("second", "Check limits")),
    }
    assert (
        queue_context("same", "R", None, checked, ())
        != queue_context("same", "R", None, plain, ())
    )
    assert not queue_entries(state.bundle, ci_view=plain)
    assert state.model_dump_json() == before


@pytest.mark.parametrize("source", ["duplicate", "shared_zip", "distinct", "unrelated"])
def test_recovery_requires_distinct_report_sources_in_the_affected_workflow(source, monkeypatch):
    from hashlib import sha256

    import streamlit as st

    from apps.web.ci_comparison import render_ci_result_summary
    from apps.web.ci_links import CheckedArchives
    from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
    from scopeproof_core.reporting.ci_snapshot import ZipSourceWarnings
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_preparation import append_ci_attempt, prepare_ci_inputs
    from tests.ci_comparison_fixture import ci_comparison_inputs
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    bundle = ci_comparison_inputs()[0].bundle
    before = bundle.model_dump_json()
    body = '<testcase name="x"/>'
    second = _junit_attempt(bundle, 2, body)
    first = _junit_attempt(bundle, 1, body if source == "duplicate" else body + " ")
    other = _junit_attempt(bundle, 1, '<testcase name="y"/>', run="88")
    repeat = _junit_attempt(bundle, 2, '<testcase name="y"/>', run="88")
    links = {"AC-01": _all_mappings(first)["AC-01"], "AC-02": _all_mappings(other)["AC-01"]}
    saved = prepare_ci_inputs(
        bundle, second, other, additional_reruns=(repeat,) if source == "unrelated" else (),
        expected_tests=links,
    )
    prepared = append_ci_attempt(
        bundle, saved.combined, first, expected_tests=links, fill_gap=True,
        baseline_reports=saved.report_fingerprints,
    )
    pair = compare_ci_status(bundle, prepared.initial, prepared.combined)
    reports = prepared.report_fingerprints
    zip_warning = ZipSourceWarnings(
        review_id=bundle.review.review_id, repository=bundle.review.repository,
        head_sha=bundle.review.head_sha, checked_at=None, notices=(),
        reports_sha256=sha256(reports.model_dump_json().encode()).hexdigest(),
        report_zips=(("77/attempts/1", "a" * 64), ("77/attempts/2", "a" * 64)),
    ) if source == "shared_zip" else None
    blocked = source in ("duplicate", "shared_zip")
    assert "Earlier gap filled" in export_ci_comparison_html(pair)
    for grouped in (False, True):
        page = export_ci_comparison_html(
            pair, group_by_requirement=grouped, report_fingerprints=reports,
            zip_warnings=zip_warning,
        )
        assert ("Earlier gap filled" in page) != blocked
        assert ("The earlier gaps remain unconfirmed" in page) == blocked
    notices = []
    monkeypatch.setattr(st, "info", notices.append)
    view = render_ci_result_summary(
        pair, pair.test_changes(), report_fingerprints=reports,
        archives=CheckedArchives(checks=zip_warning.affected_runs if zip_warning else frozenset()),
    )
    assert any("Earlier gap filled" in n for n in notices) != blocked
    assert view.history.recovery == ("unconfirmed" if blocked else "filled")
    assert [r.criterion_id for r in view.reviews if r.incomplete_history] == (
        ["AC-01"] if blocked else []
    )
    assert bundle.model_dump_json() == before


@pytest.mark.parametrize("same_file", [True, False])
def test_duplicate_reports_recheck_only_their_own_requirements(same_file):
    from hashlib import sha256

    from apps.web.ci_comparison import CIStatusView
    from apps.web.review_queue import queue_context, queue_entries
    from scopeproof_core.reporting.ci_comparison import (
        export_ci_comparison_html,
        requirement_reviews,
    )
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_preparation import prepare_ci_inputs
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses
    from tests.ci_comparison_fixture import ci_comparison_inputs
    from tests.reviews.test_ci_preparation import _all_mappings, _junit_attempt

    state = ci_comparison_inputs()[0]
    for cid in ("AC-01", "AC-02", "AC-03"):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed exception",
        ))
    before = state.model_dump_json()
    body = '<testcase name="x"><skipped/></testcase>'
    first = _junit_attempt(state.bundle, 1, body)
    second = _junit_attempt(state.bundle, 2, body if same_file else body + " ")
    other = _junit_attempt(state.bundle, 1, '<testcase name="x"/><testcase name="y"/>', run="88")
    x, y = _all_mappings(other)["AC-01"]
    prepared = prepare_ci_inputs(
        state.bundle, first, second, additional_reruns=(other,),
        expected_tests={"AC-01": [x], "AC-02": [y], "AC-03": [x]},
    )
    comparison = compare_ci_status(state.bundle, prepared.initial, prepared.combined)
    manifest = comparison.current_manifest
    statuses = criterion_ci_statuses(state.bundle, manifest)
    digest = sha256(prepared.combined).hexdigest()
    assert all(row.status == "passed" for row in statuses)
    args = {"report_fingerprints": prepared.report_fingerprints}
    view = CIStatusView.from_manifest(state.bundle, manifest, statuses, digest, **args)
    plain = CIStatusView.from_manifest(state.bundle, manifest, statuses, digest)
    assert not queue_entries(state.bundle, ci_view=plain)
    assert queue_context("same", "R", None, plain, ()) != queue_context("same", "R", None, view, ())
    expected = ["AC-01", "AC-03"] if same_file else []
    entries = queue_entries(state.bundle, ci_view=view)
    assert [row.criterion_id for row in entries] == expected
    assert all("Identical CI reports" in row.ci and "Recheck decision" in row.reasons
               for row in entries)
    for rows in (view.reviews, requirement_reviews(comparison, **args)):
        assert [r.criterion_id for r in rows if r.recheck] == expected
        assert not any(r.reused_source for r in rows)
        assert all(("identical bytes" in r.next_action) == (r.criterion_id in expected)
                   for r in rows)
    assert not any(row.recheck for row in requirement_reviews(comparison))
    html = export_ci_comparison_html(comparison, group_by_requirement=True, **args)
    assert f"{len(expected)} prior acceptances or verifications to recheck" in html
    assert ("All mapped current tests report a pass" in html) != same_file
    snapshot = export_ci_status_snapshot_html(comparison.current_snapshot, **args)
    assert ("All mapped CI tests reported a pass" in snapshot) != same_file
    assert state.model_dump_json() == before


def test_zip_check_traces_only_the_affected_requirement_even_when_its_skip_has_a_pass():
    from hashlib import sha256

    from apps.web.ci_comparison import CIStatusView
    from apps.web.ci_links import CheckedArchives
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses
    from tests.ci_comparison_fixture import ci_comparison_inputs

    state, manifest = ci_comparison_inputs()[:2]
    for cid in manifest.expected_tests:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed exception",
        ))
    before = state.model_dump_json()
    run = manifest.runs[-1]
    run.outcomes = dict.fromkeys(run.outcomes, "passed")
    skip = run.model_copy(update={
        "run_id": "zip-job", "source_url": "https://ci.example.org/skip",
        "outcomes": {"csv_header": "skipped"},
    })
    manifest.runs = [run, skip]
    statuses = criterion_ci_statuses(state.bundle, manifest)
    assert all(row.status == "passed" for row in statuses)
    digest = sha256(manifest.model_dump_json().encode()).hexdigest()
    args = state.bundle, manifest, statuses, digest
    checked = CheckedArchives(checks=frozenset({"zip-job"}))
    view = CIStatusView.from_manifest(*args, archives=checked)
    entry, = queue_entries(state.bundle, ci_view=view)
    assert entry.criterion_id == "AC-03"
    assert "Recheck decision" in entry.reasons and entry.ci == ("Check ZIP source",)
    affected, = [row for row in view.reviews if row.recheck]
    assert affected.criterion_id == "AC-03"
    assert "ZIP source for report row 2" in affected.next_action
    assert not affected.reused_report and not affected.reused_source
    assert not queue_entries(state.bundle, ci_view=CIStatusView.from_manifest(*args))
    assert state.model_dump_json() == before


def test_shared_assignment_changes_recheck_only_changed_links_and_keep_the_gate():
    from apps.web.ci_comparison import CIStatusView
    from apps.web.review_queue import queue_context, queue_entries
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_preparation import SuppliedAttempt, prepare_ci_inputs
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses, load_ci_status_manifest
    from tests.ci_comparison_fixture import ci_comparison_inputs

    state, source = ci_comparison_inputs()[:2]
    for cid in ("AC-01", "AC-02", "AC-03"):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Constructed exception",
        ))
    before = state.model_dump_json()
    source.runs = source.runs[-1:]
    source.runs[0].outcomes = dict.fromkeys(source.runs[0].outcomes, "passed")
    source.expected_tests["AC-03"].append("category_filter")
    chosen = {**source.expected_tests, "AC-03": ["csv_header"]}
    result = prepare_ci_inputs(
        state.bundle, SuppliedAttempt(payload=source.model_dump_json().encode()), None,
        expected_tests=chosen,
    )
    current = load_ci_status_manifest(result.combined)
    statuses = criterion_ci_statuses(state.bundle, current)
    view = CIStatusView.from_manifest(
        state.bundle, current, statuses, result.fingerprint, mapping_changes=result.mapping_changes,
    )
    assert all(status.status == "passed" for status in statuses)
    assert [r.criterion_id for r in view.reviews if r.recheck] == ["AC-03"]
    assert "Changed test links affect AC-03." in view.review_advisory
    plain = CIStatusView.from_manifest(state.bundle, current, statuses, result.fingerprint)
    assert queue_context("same", "R", None, plain, ()) != queue_context("same", "R", None, view, ())
    row, = queue_entries(state.bundle, ci_view=view)
    assert row.criterion_id == "AC-03"
    assert "Changed test links" in row.ci and "Recheck decision" in row.reasons
    retry = source.model_copy(deep=True)
    retry.runs[0].run_id = "targeted"
    retry.runs[0].source_url = "https://ci.example.org/targeted"
    pair = prepare_ci_inputs(
        state.bundle, SuppliedAttempt(payload=source.model_dump_json().encode()),
        SuppliedAttempt(payload=retry.model_dump_json().encode()), expected_tests=chosen,
    )
    comparison = compare_ci_status(state.bundle, pair.initial, pair.combined)
    reviews = requirement_reviews(comparison, mapping_changes=pair.mapping_changes)
    assert [r.criterion_id for r in reviews if r.recheck] == ["AC-03"]
    assert reviews[2].next_action.count("Unlinked test · category_filter") == 1
    assert not queue_entries(state.bundle)
    assert state.model_dump_json() == before


def test_citation_recheck_stays_with_compared_finding_links():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_comparison import citation_pair

    previous, current = citation_pair()
    pair = compare_reviews(previous, current)
    row, = queue_entries(current, comparison=pair)
    assert row.criterion_id == "AC-01"
    assert "Finding citations changed" in row.changes
    assert "Recheck decision" in row.reasons
    assert not queue_entries(previous, comparison=pair)
    edited = current.model_copy(deep=True)
    edited.evidence[0].excerpt = "another_export()"
    assert not queue_entries(edited, comparison=pair)


def test_prior_note_id_recheck_requires_the_same_current_candidates():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_comparison import note_citation_pair

    old, current = note_citation_pair()
    pair = compare_reviews(old, current)
    entry, = queue_entries(current, comparison=pair)
    assert "Prior note · EV-AC-01-01 now points to another candidate" in entry.changes
    assert "Recheck decision" in entry.reasons
    assert not queue_entries(old, comparison=pair)
    assert not queue_entries(current)


def test_reused_junit_position_belongs_only_to_the_current_comparison():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_junit_audit_comparison import _case_note_pair

    old, new = _case_note_pair("See suite-0001-case-0001.")
    pair = compare_reviews(old, new)
    label = "Prior note · suite-0001-case-0001 now appears in 2 saved JUnit reports"
    row, = [item for item in queue_entries(new, comparison=pair) if label in item.changes]
    assert row.criterion_id == "AC-01" and "Recheck decision" in row.reasons
    assert all(label not in item.changes for item in queue_entries(old, comparison=pair))


def test_decision_evidence_url_change_is_bound_to_the_current_decision():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_decision_context_comparison import decision_bundle

    old = decision_bundle()
    current = old.model_copy(deep=True)
    current.resolutions[0].evidence_url = None
    pair = compare_reviews(old, current)
    row, = queue_entries(current, comparison=pair)
    assert row.criterion_id == "AC-01" and "Recheck decision" in row.reasons
    assert row.changes == ("Decision evidence reference changed",)
    assert not queue_entries(old, comparison=pair)
    first = compare_reviews(decision_bundle(decision=False), current)
    assert not first.decision_recheck_reasons()
    # A first runtime link remains visible without a prior decision URL warning.
    assert queue_entries(current, comparison=first)[0].changes == ("Runtime evidence changed",)


def test_saved_contradictions_bring_a_verified_requirement_back_for_inspection():
    from apps.web.review_queue import queue_entries
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import _criterion_card
    from tests.saved_comparison_fixture import _constructed_state, _with_decision_context

    state = _with_decision_context(
        _constructed_state("conflicting-claims", "b" * 40, added_path=False), "local",
    )
    assert not queue_entries(state.bundle)
    text = "Export omits headers <img>"
    state.bundle.findings[0].contradictions = [text]
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    row, = queue_entries(state.bundle)
    assert "Recorded contradiction" in row.reasons and "Recheck decision" in row.reasons
    assert "Blocking" not in row.reasons
    app = _reopen(new_app(), state.review.review_id)
    card = _criterion_card(app, "recheck_queue_AC-01")
    assert any(text in item.value for item in card.text)
    matrix = _criterion_card(app, "inspect_matrix_AC-01")
    assert any(item.value == text for item in matrix.text)
    assert sum(text in item.value for item in app.text) >= 3
    assert not any(text in item.value for item in app.markdown)
    assert not app.exception
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_reopened_scope_recheck_displays_the_changed_file_as_plain_text():
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.apps.test_streamlit_app import select_saved_review
    from tests.reviews.test_scope_comparison import OLD, decide, scoped_bundle

    path = "extra/[export].py"
    state = new_review_state(decide(scoped_bundle(OLD, path), path, "within_confirmed_criteria"))
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED, comment="Constructed decision",
    ))
    previous = decide(state.bundle.model_copy(deep=True), path, "outside_confirmed_criteria")
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    app.session_state["comparison_base_bundle"] = previous
    app.run()
    assert not app.exception
    assert f"File scope links added · {path}" in [item.value for item in app.text]
    assert app.session_state["review_state"] == state and record.read_bytes() == before


def test_scope_link_recheck_expires_after_the_next_file_disposition():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_scope_comparison import accepted_scope, decide

    previous = accepted_scope()
    current = decide(previous.model_copy(deep=True), "extra.py", "within_confirmed_criteria")
    pair = compare_reviews(previous, current)
    row, = queue_entries(current, comparison=pair)
    assert "Recheck decision" in row.reasons
    assert "File scope links added · 1" in row.changes
    later = decide(current.model_copy(deep=True), "extra.py", "outside_confirmed_criteria")
    assert not any(r.changes for r in queue_entries(later, comparison=pair))


def test_finding_detail_recheck_expires_after_another_change_in_the_current_finding():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_decision_context_comparison import decision_bundle

    previous = decision_bundle()
    current = previous.model_copy(deep=True)
    previous.findings[0].contradictions = ["First conflict"]
    pair = compare_reviews(previous, current)
    row, = queue_entries(current, comparison=pair)
    assert "Recorded contradictions removed" in row.changes
    assert not queue_entries(current)
    current.findings[0].missing_evidence.append("Updated gap")
    assert not queue_entries(current, comparison=pair)


def test_same_report_with_different_saved_results_requires_inspection_even_on_a_pass():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reporting.exporters import export_comparison_markdown
    from scopeproof_core.reviews.comparison import compare_reviews
    from scopeproof_core.schemas.models import ReviewBundle
    from tests.apps.test_streamlit_app import select_saved_review
    from tests.junit_audit_fixture import junit_audit_state
    from tests.reviews.test_junit_audit_comparison import _withdraw

    current = junit_audit_state()
    for cid in ("AC-01", "AC-02"):
        current = append_resolution(current, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED, comment="Constructed",
        ))
    current = append_resolution(current, ResolutionEvent(final_acceptance=True))
    payload = current.bundle.model_dump(mode="json")
    report = payload["junit_evidence_imports"][0]
    report["test_cases"][0]["status"] = "error"
    report["totals"].update(passed=0, errors=1)
    previous = ReviewBundle.model_validate(payload)
    pair = compare_reviews(previous, current.bundle)
    assert not pair.junit_link_summaries()
    reason = "Conflicting saved results for the same JUnit artifact"
    cards = {row.criterion_id: row for row in queue_entries(current.bundle, comparison=pair)}
    assert reason in cards["AC-01"].changes and reason not in cards["AC-02"].changes
    assert "Saved JUnit error" not in cards["AC-01"].reasons
    historical = compare_reviews(previous, _withdraw(current).bundle)
    assert reason not in historical.decision_recheck_reasons()["AC-01"]

    path = JsonReviewStore(default_local_review_directory()).save(current)
    before = path.read_bytes()
    app = select_saved_review(new_app(), current.review.review_id)
    app.button(key="reopen_review").click().run()
    app.session_state["comparison_base_bundle"] = previous
    app.run()
    assert not app.exception
    view = "\n".join(item.value for item in [*app.text, *app.warning, *app.caption])
    for output in (view, export_comparison_markdown(pair)):
        assert "Check the original report" in output
        assert "Previous error → Current passed · suite-0001-case-0001" in output
        assert "does not establish a rerun" in output
    assert current.review.final_acceptance and current.bundle.gate == previous.gate
    assert app.session_state["review_state"] == current and path.read_bytes() == before


def test_moved_failures_are_traceable_in_both_decisions_without_claiming_a_retest():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reporting.exporters import export_comparison_markdown
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reporting.test_junit_correction import (
        CASE1,
        CASE2,
        correct,
        correction_state,
        mappings,
    )
    from tests.reviews.test_junit_audit_comparison import _withdraw

    previous = correction_state()
    for cid in ("AC-01", "AC-02", "AC-03"):
        previous = append_resolution(previous, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED, comment="Constructed decision",
        ))
    current = correct(previous, mappings(("AC-01", [CASE1]), ("AC-03", [CASE2])))
    before = current.model_dump_json()
    pair = compare_reviews(previous.bundle, current.bundle)
    rows = {row.criterion_id: row for row in queue_entries(current.bundle, comparison=pair)}
    old, new = "No longer linked · JUnit failure (1)", "Newly linked · JUnit failure (1)"
    assert old in rows["AC-02"].changes and new not in rows["AC-02"].changes
    assert new in rows["AC-03"].changes and old not in rows["AC-03"].changes
    assert "Saved JUnit failure" not in rows["AC-02"].reasons
    assert "Saved JUnit failure" in rows["AC-03"].reasons
    assert pair.junit_link_summaries() == {"AC-02": (old,), "AC-03": (new,)}
    section = export_comparison_markdown(pair).split("## Prior Decisions Requiring Review")[1]
    assert section.count(old) == section.count(new) == 1
    assert queue_entries(previous.bundle, comparison=pair) == queue_entries(previous.bundle)
    withdrawn = _withdraw(current)
    removed = compare_reviews(current.bundle, withdrawn.bundle)
    assert removed.junit_link_summaries()["AC-03"] == (old,)
    assert not compare_reviews(current.bundle, current.bundle).junit_link_summaries()
    assert current.bundle.gate == previous.bundle.gate
    assert current.bundle.resolutions == previous.bundle.resolutions
    assert current.model_dump_json() == before


@pytest.mark.parametrize("scenario", ["moved", "withdrawn", "restored", "added"])
def test_queue_requires_the_current_junit_history_for_same_commit_comparisons(scenario):
    from apps.web.reverification import matches_current_context
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reporting.exporters import export_comparison_json
    from scopeproof_core.reviews.comparison import ReviewComparison, compare_reviews
    from tests.junit_audit_fixture import junit_audit_state
    from tests.reviews.test_junit_audit_comparison import _withdraw
    from tests.reviews.test_junit_correction_comparison import _two_import_histories

    if scenario == "withdrawn":
        first = junit_audit_state()
        second = _withdraw(first)
    elif scenario == "added":
        second = junit_audit_state()
        first = second.model_copy(deep=True)
        first.bundle.junit_evidence_imports = []
    else:
        first, second = _two_import_histories(2 if scenario == "restored" else 1)
    original = first.model_dump_json(), second.model_dump_json()
    previous, current = first.bundle, second.bundle
    pair = compare_reviews(previous, current)
    pair = ReviewComparison.model_validate_json(export_comparison_json(pair))
    assert matches_current_context(pair, current)
    if scenario != "restored":
        assert any("JUnit mapping changed" in row.changes
                   for row in queue_entries(current, comparison=pair))
    assert not matches_current_context(pair, previous)
    assert not matches_current_context(compare_reviews(current, previous), current)
    assert queue_entries(previous, comparison=pair) == queue_entries(previous)
    assert (first.model_dump_json(), second.model_dump_json()) == original


def test_only_current_links_prompt_report_total_checks_without_inventing_a_failure():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.verification.plan import verification_plan
    from tests.reporting.test_junit_correction import CASE2, correct, correction_state, mappings
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correction_state(
        b'<testsuite tests="9" failures="4"><testcase name="private-case"/>'
        b'<testcase name="second"/></testsuite>'
    )
    state = correct(state, mappings(("AC-03", [CASE2])))
    before = state.model_dump_json()
    message = "Check JUnit report totals · constructed-junit-import"
    for item in state.bundle.criteria:
        plan = verification_plan(state.bundle, item.criterion_id)
        assert (message in plan.text()) == (item.criterion_id == "AC-03")
        assert "private-case" not in plan.text() and "failed" not in plan.text()
    assert state.model_dump_json() == before
    for item in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=item.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed acceptance.",
        ))
    state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    row, = queue_entries(state.bundle)
    assert row.criterion_id == "AC-03" and "Recheck decision" in row.reasons
    assert "Check JUnit report totals" in row.reasons and not row.ci
    assert "Saved JUnit failure" not in row.reasons and "Blocking" not in row.reasons
    assert not row.imports[0].first_issue and not row.imports[0].failures
    assert not queue_entries(_withdraw(state).bundle)
    assert state.review.final_acceptance


def test_zero_assertion_recheck_tracks_one_saved_assignment_without_changing_acceptance():
    from apps.web.review_queue import queue_entries
    from tests.reporting.test_junit_correction import (
        CASE1,
        CASE2,
        correct,
        correction_state,
        mappings,
    )
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correction_state(
        b'<testsuite><testcase name="one" assertions="0"/><testcase name="two"/></testsuite>'
    )
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed acceptance.",
        ))
    state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    before = state.model_dump_json()
    row, = queue_entries(state.bundle)
    assert row.criterion_id == "AC-01"
    assert "Saved JUnit pass with zero assertions" in row.reasons
    assert "Recheck decision" in row.reasons and "Blocking" not in row.reasons and not row.ci
    assert row.imports[0].zero_assertion_cases == (CASE1,)
    assert state.model_dump_json() == before
    switched = correct(state, mappings(("AC-02", [CASE1, CASE2])))
    other, = queue_entries(switched.bundle)
    assert other.criterion_id == "AC-02"
    unlinked = correct(state, mappings(("AC-02", [CASE2])))
    assert not queue_entries(unlinked.bundle)
    assert not queue_entries(_withdraw(state).bundle)
    assert switched.bundle.gate == state.bundle.gate and switched.review.final_acceptance


def test_queue_flags_only_active_mapped_junit_issues_without_treating_them_as_ci_attempts():
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.junit_correction import correct_junit_mappings
    from tests.apps.test_junit_audit import _active_result_state
    from tests.reporting.test_junit_correction import CASE1, CASE2, CASE3, mappings
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = _active_result_state()
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed acceptance.",
        ))
    state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    original = state.model_dump_json()
    failed, skipped = queue_entries(state.bundle)
    assert failed.criterion_id == "AC-01" and "Saved JUnit failure" in failed.reasons
    assert skipped.criterion_id == "AC-02" and "Saved JUnit skip" in skipped.reasons
    for item in (failed, skipped):
        assert "Saved JUnit error" not in item.reasons
        assert "Recheck decision" in item.reasons and "Blocking" not in item.reasons
        assert not item.ci and not item.changes
    assert state.model_dump_json() == original
    withdrawn = _withdraw(state)
    assert queue_entries(withdrawn.bundle) == (skipped,)
    corrected = correct_junit_mappings(
        withdrawn, import_id="second-report",
        criterion_mappings=mappings(("AC-01", [CASE1, CASE2]), ("AC-02", [CASE3])),
        reviewer="Constructed actor", reason="Assign the previously unassigned case",
        expected_state_fingerprint=JsonReviewStore.state_fingerprint(withdrawn),
        confirm_whole_import=True,
    )
    error, still_skipped = queue_entries(corrected.bundle)
    assert "Saved JUnit error" in error.reasons and "Saved JUnit failure" not in error.reasons
    assert still_skipped == skipped
    assert corrected.bundle.gate == state.bundle.gate and corrected.review.final_acceptance


@pytest.mark.parametrize("single", [False, True])
def test_mapped_pass_with_a_different_unassigned_outcome_gets_a_label_recheck(single):
    from apps.web.review_queue import queue_entries
    from scopeproof_core.reviews.junit_correction import correct_junit_mappings
    from tests.apps.test_streamlit_app import select_saved_review
    from tests.junit_audit_fixture import overlapping_junit_reports
    from tests.reporting.test_junit_correction import (
        CASE1,
        CASE2,
        IMPORT_ID,
        correct,
        correction_state,
        mappings,
    )
    from tests.reviews.test_junit_audit_comparison import _withdraw

    if single:
        state = correction_state(
            b'<testsuite name="same"><testcase name="check"/>'
            b'<testcase name="check"><skipped/></testcase></testsuite>'
        )
        state = correct(state, mappings(("AC-01", [CASE1])))
        report, case = IMPORT_ID, CASE1
    else:
        state = correct(overlapping_junit_reports(), mappings(("AC-02", [CASE1])))
        report, case = "additional-report", CASE2
        state = correct_junit_mappings(
            state, import_id=report, criterion_mappings=mappings(("AC-01", [CASE2])),
            reviewer="Constructed actor", reason="Map only the passing case",
            expected_state_fingerprint=JsonReviewStore.state_fingerprint(state),
            confirm_whole_import=True,
        )
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Constructed acceptance.",
        ))
    state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    before = state.model_dump_json()
    row, = queue_entries(state.bundle)
    assert row.criterion_id == "AC-01" and "Recheck decision" in row.reasons
    assert "Check repeated JUnit label" in row.reasons
    assert "Blocking" not in row.reasons and not row.imports and not row.ci
    assert len(row.repeated_passes) == 1
    assert row.repeated_passes[0].case_id == case
    assert queue_entries(_withdraw(state).bundle) == ()
    assert state.model_dump_json() == before

    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    saved = path.read_bytes()
    app = select_saved_review(new_app(), state.review.review_id)
    app.button(key="reopen_review").click().run()
    assert not app.exception
    assert any(f"Check reported pass · {report} · {case}" in t.value for t in app.text)
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Check AC-02.").run()
    assert "Saved JUnit checks not named in the draft · AC-01" in [t.value for t in app.text]
    assert any("[Inspect saved JUnit results](#final-review-acceptance)" in m.value
               for m in app.markdown)
    assert path.read_bytes() == saved and app.session_state["review_state"] == state


def test_saved_junit_queue_cites_the_case_and_opens_the_affected_requirement():
    from tests.apps.test_junit_audit import reopen

    app, state, _, path = reopen()
    before = path.read_bytes()
    assert any("Saved JUnit failure" in c.value for c in app.caption)
    assert any("[Inspect saved JUnit results](#final-review-acceptance)" in m.value
               for m in app.markdown)
    assert any("constructed-junit-import · suite-0001-case-0002 · failure" in t.value
               for t in app.text)
    assert not any("Inspect supplied CI" in m.value for m in app.markdown)
    app.button(key="inspect_queue_AC-02").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-02"
    panel, = [e for e in app.expander if e.label == "Plan this check · AC-02"]
    assert "Saved JUnit · constructed-junit-import · suite-0001-case-0002 · failure" in (
        panel.code[0].value
    )
    assert any("Inspect saved JUnit results" in m.value for m in panel.markdown)
    assert "Supplied CI" not in panel.code[0].value
    assert path.read_bytes() == before
    assert app.session_state["review_state"].model_dump_json() == state.model_dump_json()
