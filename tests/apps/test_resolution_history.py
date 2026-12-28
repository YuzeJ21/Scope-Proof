"""Mixed legacy audit fields must not change the workbench's applicable outcome."""

from datetime import datetime, timedelta, timezone

import pytest

from scopeproof_core.reporting.exporters import export_csv, export_json
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import (
    EvidenceLevel,
    HumanDecision,
    ResolutionEvent,
    ReviewState,
)
from tests.apps.test_streamlit_app import analyzed_demo, new_app
from tests.resolution_audit_fixture import changed_requirement_history, resolution_audit_state


@pytest.mark.parametrize(("shape", "outcome", "additional_label", "additional"), [
    ("review-accepted", "final_acceptance=false",
     "Additional decision field (not applied to this target)", "accepted"),
    ("review-manual-none", "final_acceptance=false",
     "Additional decision field (not applied to this target)", "manually_verified"),
    ("review-manual-id", "final_acceptance=false",
     "Additional decision field (not applied to this target)", "manually_verified"),
    ("criterion-false", "change_required",
     "Additional final-acceptance field (not applied to this target)", "false"),
    ("criterion-true", "accepted",
     "Additional final-acceptance field (not applied to this target)", "true"),
])
def test_workbench_mixed_legacy_target_controls_outcome(
    shape, outcome, additional_label, additional,
):
    app = analyzed_demo(new_app())
    state = app.session_state["review_state"].model_copy(deep=True)
    if shape.startswith("review-manual"):
        state.resolution_events = [ResolutionEvent(
            event_id="constructed-mixed-manual", final_acceptance=False,
            decision=HumanDecision.MANUALLY_VERIFIED, claimed_evidence_level=EvidenceLevel.E4,
            runtime_evidence_id="unmatched-recorded-id" if shape.endswith("id") else None,
            reviewer="Constructed legacy claimant", comment="Constructed unapplied manual claim",
            criteria_revision_number=1,
        )]
        state = ReviewState.model_validate(state.model_dump(mode="python"))
    else:
        criterion = shape.startswith("criterion")
        state = append_resolution(state, ResolutionEvent(
            event_id="constructed-mixed-outcome", criterion_id="AC-01" if criterion else None,
            decision=(HumanDecision.CHANGE_REQUIRED if shape.endswith("false")
                      else HumanDecision.ACCEPTED),
            final_acceptance=None if criterion else False, reviewer="Constructed legacy recorder",
        ))
        if criterion:
            # A supported saved legacy shape, not a new final-acceptance transition.
            state.resolution_events[-1].final_acceptance = shape == "criterion-true"
            state = ReviewState.model_validate(state.model_dump(mode="python"))
    before = state.model_dump_json()
    machine_before = export_json(state), export_csv(state)
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app = app.run()
    assert not app.exception
    captions = [item.value for item in app.caption]
    text = [item.value for item in app.text]
    assert "Recorded outcome" in captions
    assert outcome in text
    assert additional_label in captions and additional in text
    if shape.startswith("review-manual"):
        assert "Claimed evidence level (not applied to this target)" in captions
        assert "Runtime evidence link (not applied to this target)" in captions
        assert "Legacy unlinked; re-record at the active head" not in [
            item.value for item in app.warning
        ]
    after = app.session_state["review_state"]
    assert after.model_dump_json() == before
    assert (export_json(after), export_csv(after)) == machine_before


@pytest.mark.parametrize(("recorded_at", "expected"), [
    (datetime(2026, 10, 31, 12, tzinfo=timezone(timedelta(hours=5, minutes=45))),
     "2026-10-31T12:00:00+05:45"),
    (datetime(2026, 10, 31, 12), "2026-10-31T12:00:00 (timezone not recorded)"),
])
def test_workbench_preserves_recorded_time_and_labels_timezone_uncertainty(recorded_at, expected):
    app = analyzed_demo(new_app())
    state = append_resolution(app.session_state["review_state"], ResolutionEvent(
        event_id="constructed-recorded-time", final_acceptance=False,
        reviewer="Constructed clock assertion", timestamp=recorded_at,
    ))
    before = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app = app.run()
    assert not app.exception
    assert expected in [item.value for item in app.text]
    assert "Recorded at (as recorded)" in [item.value for item in app.caption]
    assert app.session_state["review_state"].model_dump_json() == before


@pytest.mark.parametrize(("url", "expected"), [
    (None, "Not recorded"), ("", "Empty value recorded"),
])
def test_workbench_discloses_missing_and_explicit_empty_audit_values(url, expected):
    app = analyzed_demo(new_app())
    state = append_resolution(app.session_state["review_state"], ResolutionEvent(
        event_id="constructed-empty-values", final_acceptance=False,
        reviewer="Constructed empty recorder", comment="", evidence_url=url,
    ))
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app = app.run()
    assert not app.exception
    assert "constructed-empty-values" in [item.value for item in app.code]
    captions = [item.value for item in app.caption]
    text = [item.value for item in app.text]
    for label in ("Reviewer note", "Evidence URL (as recorded)", "Claimed evidence level",
                  "Runtime evidence link", "Criteria revision", "Asserted reviewer"):
        assert label in captions
    assert expected in text and "Empty value recorded" in text


def test_workbench_history_keeps_hostile_metadata_inert():
    app = analyzed_demo(new_app())
    hostile = '<img src="https://example.invalid/audit" onerror="bad()"> **Ready**'
    state = append_resolution(app.session_state["review_state"], ResolutionEvent(
        event_id="constructed-hostile-event", final_acceptance=False,
        reviewer=hostile, comment=hostile, evidence_url="javascript:bad()",
    ))
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app = app.run()
    assert not app.exception
    assert [item.value for item in app.text].count(hostile) == 2
    assert "javascript:bad()" in [item.value for item in app.text]
    markdown = "\n".join(item.value for item in app.markdown)
    assert hostile not in markdown and "javascript:bad()" not in markdown


def test_workbench_empty_history_is_explicit():
    app = analyzed_demo(new_app())
    assert not app.exception
    assert "No resolution events were recorded for this saved review." in [
        item.value for item in app.caption
    ]


def test_workbench_retains_append_order_and_revision_status_without_timestamp_authority():
    app = analyzed_demo(new_app())
    state = resolution_audit_state()
    before = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app = app.run()
    assert not app.exception
    ids = ["r1-old-accept", "r2-old-change", "r2-current-accept", "r2-ac02-accept",
           "r2-ac03-accept", "r2-ac04-accept", "r2-final-true", "r2-final-false"]
    assert [item.value for item in app.code if item.value in ids] == ids
    statuses = [item.value for item in app.text if item.value.startswith(
        ("Current · revision ", "Superseded · revision ", "Prior revision · revision ")
    )]
    assert statuses == [
        "Prior revision · revision 1", "Superseded · revision 2", "Current · revision 2",
        "Current · revision 2", "Current · revision 2", "Current · revision 2",
        "Superseded · revision 2", "Current · revision 2",
    ]
    assert app.session_state["review_state"].model_dump_json() == before


def test_history_shows_reused_requirement_changes_beside_prior_events_only():
    app = analyzed_demo(new_app())
    state = changed_requirement_history()
    original = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    assert not app.exception
    lines = [t.value for t in app.text]
    assert len([line for line in lines if "Reassess AC-01" in line]) == 3
    assert any("Wording changed" in line and "Required evidence E1 → E3" in line for line in lines)
    assert any("AC-02 is absent" in line for line in lines)
    scope = "New IDs · AC-05 | Changed definitions · AC-01, AC-04 | Absent IDs · AC-02"
    assert lines.count(scope) == 2
    headings = [t.value for t in app.markdown if t.value.startswith("#### Event ")]
    assert headings == [f"#### Event {i}" for i in range(1, 10)]
    assert lines.count("Last recorded decision for this target") == 6
    assert "Replaced by event 3 for this target" in lines
    assert "Replaced by event 8 for this target" in lines
    assert "Replaced by event 9 for this target" not in lines
    assert app.session_state["review_state"].model_dump_json() == original


def _history_filter(app):
    return next(box for box in app.selectbox if box.label == "Show resolution events")


def _event_headings(app):
    assert not app.exception
    return [t.value for t in app.markdown if t.value.startswith("#### Event ")]


def test_legacy_acceptance_order_stays_visible_when_history_is_filtered():
    from tests.resolution_audit_fixture import legacy_decision_after_acceptance

    state = legacy_decision_after_acceptance()
    original = state.model_dump_json()
    app = analyzed_demo(new_app())
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    message = "Final acceptance at event 2 predates AC-01 at event 3"
    assert not app.exception and any(message in w.value for w in app.warning)
    _history_filter(app).select("Final decisions").run()
    assert _event_headings(app) == ["#### Event 2"]
    assert any(message in t.value for t in app.text)
    _history_filter(app).select("Criterion AC-01").run()
    assert _event_headings(app) == ["#### Event 1", "#### Event 3"]
    assert any("after final acceptance at event 2" in t.value for t in app.text)
    assert any(message in w.value for w in app.warning)
    assert app.session_state["review_state"].model_dump_json() == original


def test_filter_history_keeps_original_positions_and_revision_context():
    app = analyzed_demo(new_app())
    state = changed_requirement_history()
    original = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    target = app.session_state["selected_criterion"]
    _history_filter(app).select("Criterion AC-02").run()
    assert _event_headings(app) == ["#### Event 4"]
    assert any("AC-02 is absent" in t.value for t in app.text)
    _history_filter(app).select("Criterion AC-01").run()
    assert _event_headings(app) == [f"#### Event {i}" for i in (1, 2, 3, 9)]
    assert "Replaced by event 3 for this target" in [t.value for t in app.text]
    _history_filter(app).select("Final decisions").run()
    assert _event_headings(app) == ["#### Event 7", "#### Event 8"]
    _history_filter(app).select("Event 8 · revision 2 · Final acceptance").run()
    assert _event_headings(app) == ["#### Event 8"]
    assert "Changes since event 7" in [t.value for t in app.caption]
    assert any("Absent IDs · AC-02" in t.value for t in app.text)
    assert app.session_state["selected_criterion"] == target
    assert app.session_state["review_state"].model_dump_json() == original
    app.text_input(key="decision_reviewer").set_value("Second reviewer").run()
    assert _event_headings(app) == [f"#### Event {i}" for i in range(1, 10)]
    _history_filter(app).select("Final decisions").run()
    changed = resolution_audit_state()
    app.session_state["review_state"] = changed
    app.session_state["bundle"] = changed.bundle
    app.run()
    assert _event_headings(app) == [f"#### Event {i}" for i in range(1, 9)]


def test_history_shows_observation_changes_without_inventing_an_execution(tmp_path, monkeypatch):
    from scopeproof_core.storage.json_store import JsonReviewStore
    from tests.apps.test_source_attachment import reopen
    from tests.resolution_audit_fixture import repeated_observation_history

    state = repeated_observation_history()
    storage = tmp_path / "reviews"
    monkeypatch.setenv("SCOPEPROOF_WORKBENCH_STORAGE_DIR", str(storage))
    path = JsonReviewStore(storage).save(state)
    before = path.read_bytes()
    app = reopen(state.review.review_id)
    assert not app.exception
    assert "Observation comparison with event 1" in [c.value for c in app.caption]
    assert any("Changed details · environment, result" in t.value for t in app.text)
    assert any("Same recorded details" in t.value for t in app.text)
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_filtered_history_explains_reused_candidate_ids_at_the_original_event():
    state = changed_requirement_history()
    state.resolution_events[6].comment = "Reviewed AC-02 AC-05 AC-91 and EV-AC-01-02."
    before = state.model_dump_json()
    app = analyzed_demo(new_app())
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    _history_filter(app).select("Event 7 · revision 2 · Final acceptance").run()
    assert _event_headings(app) == ["#### Event 7"]
    assert any("EV-AC-01-02 · Changed line range, excerpt" in item.value for item in app.text)
    assert "IDs outside recorded revision 2" in [item.value for item in app.caption]
    assert "AC-05, AC-91" in [item.value for item in app.text]
    _history_filter(app).select("Event 8 · revision 2 · Final acceptance").run()
    assert _event_headings(app) == ["#### Event 8"]
    assert not any("EV-AC-01-02 · Changed" in item.value for item in app.text)
    assert "IDs outside recorded revision 2" not in [item.value for item in app.caption]
    assert app.session_state["review_state"].model_dump_json() == before


def test_filtered_history_retains_the_saved_note_reference_check():
    state = resolution_audit_state()
    state.resolution_events[-1].comment = "Compare EV-AC-01-01 to EV-AC-01-87, suite-0001-case-0049"
    before = state.model_dump_json()
    app = analyzed_demo(new_app())
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    _history_filter(app).select("Event 8 · revision 2 · Final acceptance").run()
    label = "Candidate IDs absent from current findings"
    assert label in [item.value for item in app.caption]
    assert "EV-AC-01-87" in [item.value for item in app.text]
    assert any("suite-0001-case-0049 · No saved case" in item.value for item in app.text)
    _history_filter(app).select("Event 7 · revision 2 · Final acceptance").run()
    assert label not in [item.value for item in app.caption]
    assert "Saved JUnit case references" not in [item.value for item in app.caption]
    assert app.session_state["review_state"].model_dump_json() == before


def test_history_filter_preserves_draft_and_saved_acceptance():
    from tests.apps.test_final_acceptance_rationale import (
        NOTE,
        open_acceptance_review,
        open_note_editor,
    )

    app, _, path, state = open_acceptance_review()
    before = path.read_bytes()
    app = open_note_editor(app)
    app.text_area(key="final_acceptance_note").set_value(NOTE)
    _history_filter(app).select("Final decisions").run()
    assert len(_event_headings(app)) == 1
    assert app.text_area(key="final_acceptance_note").value == NOTE
    assert all(button.disabled for button in app.download_button)
    assert app.session_state["review_state"] == state
    assert path.read_bytes() == before


def test_history_marks_changed_source_with_identical_confirmed_criteria():
    from tests.resolution_audit_fixture import unchanged_criteria_history

    app = analyzed_demo(new_app())
    state = unchanged_criteria_history(change_source=True)
    original = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    assert not app.exception
    messages = [t.value for t in app.text if "requirements source text differs" in t.value]
    assert len(messages) == 2
    assert all("definitions and order are unchanged" in m for m in messages)
    assert app.session_state["review_state"].model_dump_json() == original


def test_history_distinguishes_reordered_criteria_from_changed_definitions():
    from tests.resolution_audit_fixture import reordered_requirement_history

    app = analyzed_demo(new_app())
    state = reordered_requirement_history()
    before = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    assert not app.exception
    messages = [
        t.value for t in app.text if "new order changes the criteria fingerprint" in t.value
    ]
    assert len(messages) == 2
    assert all("Position 2 previously held AC-02 and now holds AC-03" in m for m in messages)
    assert not any("Reassess AC-" in t.value for t in app.text)
    assert app.session_state["review_state"].model_dump_json() == before


def test_history_checks_the_retained_revision_when_a_ci_note_cites_another_definition():
    from scopeproof_core.schemas.models import normalized_criteria_sha256
    from tests.resolution_audit_fixture import prior_note_history

    app = analyzed_demo(new_app())
    state = prior_note_history()
    before = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    assert not app.exception
    assert [c.value for c in app.caption].count("CI reference check") == 1
    assert [c.value for c in app.caption].count("CI inputs to locate") == 2
    assert [c.value for c in app.text].count("One original manifest.") == 2
    warning, = [t.value for t in app.text if "differs from retained revision 2" in t.value]
    assert normalized_criteria_sha256(state.analysis_history[1].criteria) in warning
    assert "reviewed commit" not in warning
    assert app.session_state["review_state"].model_dump_json() == before


def test_history_flags_a_malformed_ci_paragraph_without_changing_saved_state():
    app = analyzed_demo(new_app())
    state = append_resolution(app.session_state["review_state"], ResolutionEvent(
        event_id="constructed-incomplete", final_acceptance=False,
        comment="Historical CI inputs · criteria revision 1\nReviewed commit · incomplete",
    ))
    before = state.model_dump_json()
    app.session_state["review_state"] = state
    app.session_state["bundle"] = state.bundle
    app.run()
    assert not app.exception
    assert "CI reference check" in [item.value for item in app.caption]
    assert any("partial or repeated" in item.value for item in app.text)
    assert app.session_state["review_state"].model_dump_json() == before
