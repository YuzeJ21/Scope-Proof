"""Re-verification guides are projections of a selected, saved comparison only."""

import pytest
from streamlit.testing.v1 import AppTest

from apps.web.reverification import _next_check
from scopeproof_core.schemas.models import Criterion, EvidenceLevel, HumanDecision, HumanResolution
from tests.apps.test_saved_comparison_ui import rendered


def _guide(case):
    from apps.web.reverification import render_reverification_guide
    from scopeproof_core.reviews.comparison import compare_reviews
    from tests.reviews.test_comparison import bundle_with, with_junit_import
    from tests.saved_comparison_fixture import saved_comparison_states

    current, previous = saved_comparison_states()
    if case in ("change_required", "rejected_finding"):
        from scopeproof_core.reviews.lifecycle import append_resolution
        from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent

        _, previous = saved_comparison_states(decision_context=True)
        current = append_resolution(current, ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision(case),
            reviewer="Fixture reviewer", comment="Follow up on the export.",
        ))
        assert current.bundle.gate.blocking_criteria == ["AC-01"]
    elif case == "unlinked":
        from tests.reviews.test_final_acceptance_blockers import _recompute_gate

        current, previous = saved_comparison_states(decision_context=True)
        current.bundle.resolutions[0].runtime_evidence_id = None
        _recompute_gate(current)
    elif case == "retained":
        _, previous = saved_comparison_states(decision_context=True)
    elif case == "renewed":
        current, previous = saved_comparison_states(decision_context=True)
    elif case == "exception":
        current, previous = saved_comparison_states(final_acceptance_context=True)
    elif case in ("base_only", "stale_base"):
        previous = current.model_copy(deep=True)
        previous.bundle.review.base_sha = "a" * 40
    elif case == "same":
        previous = current
    elif case == "junit":
        previous.bundle = with_junit_import(
            bundle_with(head_sha="a" * 40), artifact_digest="c" * 64,
            mapped_case_ids=["suite-0001-case-0001"],
        )
        current.bundle = bundle_with(head_sha="b" * 40)
    comparison = compare_reviews(previous.bundle, current.bundle)
    if case == "stale_base":
        current.bundle.review.base_sha = "e" * 40
    elif case == "missing":
        comparison.decision_context_comparison = None
    elif case == "stale":
        current, _ = saved_comparison_states(decision_context=True)
    original = [item.model_dump_json() for item in (previous.bundle, current.bundle, comparison)]
    render_reverification_guide(comparison, current.bundle)
    assert original == [
        item.model_dump_json() for item in (previous.bundle, current.bundle, comparison)
    ]


def test_prior_manual_decision_only_links_to_the_current_unresolved_criterion():
    app = AppTest.from_function(_guide, args=("retained",)).run()
    assert not app.exception and not app.button and not app.download_button
    text = rendered(app)
    assert "Decisions recorded only on the baseline · 1" in text
    assert "Current decisions · 0 of 1" in text
    assert "Runtime records 1 · Decision Manually verified" in text
    assert "Runtime records 0 · Decision None" in text
    assert "[Recheck AC-01 on this commit](#review-ac-01)" in text


@pytest.mark.parametrize(("case", "label", "action"), [
    ("change_required", "Change required", "Check the requested change"),
    ("rejected_finding", "Rejected finding", "Revisit the rejected finding"),
    ("unlinked", "Manually verified", "No observation is linked"),
])
def test_recorded_blocker_keeps_a_visible_follow_up_on_the_new_commit(case, label, action):
    app = AppTest.from_function(_guide, args=(case,)).run()
    assert not app.exception
    assert "Current decisions · 1 of 1" in rendered(app)
    assert "Recorded final acceptance · Baseline No → Current No" in rendered(app)
    warning, = app.warning
    assert "Recorded decisions needing follow-up · 1" in warning.value
    assert f"AC-01 · {label}" in warning.value and action in warning.value
    assert "[Open Criterion Review](#4-criterion-review) and select AC-01" in warning.value
    assert "#review-ac-01" not in rendered(app)


@pytest.mark.parametrize(("case", "flag", "message"), [
    ("renewed", "No", "Check the linked observation and its limitations."),
    ("exception", "Yes", "Check whether the recorded exception still applies."),
])
def test_current_decision_has_separate_action_and_acceptance(case, flag, message):
    app = AppTest.from_function(_guide, args=(case,)).run()
    assert not app.exception
    text = rendered(app)
    assert f"Recorded final acceptance · Baseline No → Current {flag}" in text
    assert "Current decisions · 1 of 1" in text
    assert "Decisions recorded only on the baseline · 0" in text
    assert not app.warning
    assert message in text
    assert "#review-ac-01" not in text


def test_base_only_change_shows_both_bases_and_recheck_guidance():
    app = AppTest.from_function(_guide, args=("base_only",)).run()
    assert not app.exception
    text = rendered(app)
    assert "PR base changed" in text and "a" * 40 in text and "d" * 40 in text
    assert "[Recheck AC-01 on this commit](#review-ac-01)" in text


def test_baseline_artifact_does_not_count_as_current_evidence():
    app = AppTest.from_function(_guide, args=("junit",)).run()
    assert not app.exception
    assert "Baseline · Candidates 0 · Active JUnit imports 1" in rendered(app)
    assert "Current · Candidates 0 · Active JUnit imports 0" in rendered(app)


@pytest.mark.parametrize("case", ["same", "missing", "stale", "stale_base"])
def test_no_cross_commit_guidance_without_distinct_bound_records(case):
    app = AppTest.from_function(_guide, args=(case,)).run()
    assert not app.exception and not app.expander and not app.text and not app.markdown
    if case != "same":
        assert "Reopen both saved analyses" in rendered(app)


def test_external_verification_guidance_does_not_infer_manual_acceptance():
    criterion = Criterion(criterion_id="AC-01", text="Export CSV", required_evidence_level="E4")
    assert "Check for E4 evidence" in _next_check(criterion, None, below_required=False)
    resolution = HumanResolution(
        criterion_id="AC-01", decision=HumanDecision.MANUALLY_VERIFIED,
        claimed_evidence_level=EvidenceLevel.E3, comment="Constructed fixture",
    )
    assert "link a current observation" in _next_check(criterion, resolution, below_required=False)
    resolution.runtime_evidence_id = "observed"
    assert "below the required level" in _next_check(criterion, resolution, below_required=True)


@pytest.mark.parametrize("decided", [False, True])
def test_edited_requirements_get_a_current_commit_prompt_without_evidence_transfer(decided):
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import ResolutionEvent
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_streamlit_app import new_app
    from tests.saved_comparison_fixture import saved_requirements_states

    store = JsonReviewStore(default_local_review_directory())
    current, previous = saved_requirements_states()
    if decided:
        current = append_resolution(current, ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED,
            reviewer="Constructed reviewer", comment="Verify the changed format.",
        ))
    store.save(current)
    store.save(previous)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = new_app()
    app = app.selectbox(key="saved_reopen_review_id").set_value(current.review.review_id).run()
    app = app.button(key="reopen_review").click().run()
    app = app.selectbox(key="saved_comparison_baseline").set_value(
        f"saved:{previous.review.review_id}"
    ).run()
    app = app.button(key="compare_saved_requirements").click().run()
    assert not app.exception
    prompt = "Review the new or edited definitions against the current commit · AC-01"
    assert prompt in rendered(app)
    link = (
        "[Open Criterion Review](#4-criterion-review) and select AC-01"
        if decided else "[Review current AC-01](#review-ac-01)"
    )
    assert link in rendered(app)
    assert ("#### Review AC-01" in rendered(app)) == (not decided)
    assert "What to recheck on this commit" not in rendered(app)
    app = app.selectbox(key="saved_comparison_analysis").set_value("history:0").run()
    assert not app.exception
    assert link not in rendered(app)
    assert app.session_state["review_state"].review.review_id == current.review.review_id
    assert before == {p.name: p.read_bytes() for p in store.directory.glob("*.json")}


def test_saved_guide_links_to_real_controls_and_expires_with_the_selection():
    from tests.apps.test_saved_comparison_ui import apply_other_baseline, reopened_comparison_app

    app, store = reopened_comparison_app()
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = apply_other_baseline(app)
    assert not app.exception
    text = rendered(app)
    assert "What to recheck on this commit" in text
    assert "Candidate changes · 1 relocated" in text
    assert "[Recheck AC-01 on this commit](#review-ac-01)" in text
    assert "#### Review AC-01" in text
    app = app.selectbox(key="saved_comparison_baseline").set_value("history:0").run()
    assert not app.exception
    assert "What to recheck on this commit" not in rendered(app)
    assert before == {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
