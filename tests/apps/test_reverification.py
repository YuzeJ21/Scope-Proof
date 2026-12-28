"""Re-verification guides are projections of a selected, saved comparison only."""

import pytest
from streamlit.testing.v1 import AppTest

from apps.web.reverification import next_check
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
    elif case == "accepted_below":
        from tests.reviews.test_runtime_evidence_level import _previous_policy_record

        current = _previous_policy_record(accepted=True)
        previous = current.model_copy(deep=True)
        previous.bundle.review.base_sha = "f" * 40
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


def test_recheck_guide_explains_the_lock_on_recorded_verification():
    app = AppTest.from_function(_guide, args=("accepted_below",)).run()
    assert not app.exception
    notice, = [w.value for w in app.warning if "follow-up" in w.value]
    assert "revoke final acceptance first" in notice and "#final-review-acceptance" in notice
    assert "link a current observation" not in rendered(app)
    assert any("revoke final acceptance first" in c.value for c in app.caption)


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
    assert "Check for E4 evidence" in next_check(criterion, None, below_required=False)
    resolution = HumanResolution(
        criterion_id="AC-01", decision=HumanDecision.MANUALLY_VERIFIED,
        claimed_evidence_level=EvidenceLevel.E3, comment="Constructed fixture",
    )
    assert "link a current observation" in next_check(criterion, resolution, below_required=False)
    resolution.runtime_evidence_id = "observed"
    assert "below the required level" in next_check(criterion, resolution, below_required=True)


@pytest.mark.parametrize("decision", [
    None, HumanDecision.CHANGE_REQUIRED, HumanDecision.ACCEPTED_EXCEPTION,
])
def test_edited_requirements_get_a_current_commit_prompt_without_evidence_transfer(decision):
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import ResolutionEvent
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_streamlit_app import _criterion_card, new_app
    from tests.saved_comparison_fixture import saved_requirements_states

    store = JsonReviewStore(default_local_review_directory())
    current, previous = saved_requirements_states()
    decided = decision is not None
    if decided:
        current = append_resolution(current, ResolutionEvent(
            criterion_id="AC-01", decision=decision,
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
    key = "recheck_queue_AC-01" if decided else "inspect_queue_AC-01"
    card = _criterion_card(app, key)
    assert any("Definition differs from baseline" in c.value for c in card.caption)
    assert any("Baseline text · Export CSV" in t.value for t in card.text)
    assert any("CONSTRUCTED Export JSON <img" in t.value for t in card.text)
    assert all("<img" not in t.value for t in card.markdown)
    assert any("#saved-requirements-comparison" in m.value for m in card.markdown)
    assert not any("#re-review-comparison" in m.value for m in card.markdown)
    if decision == HumanDecision.ACCEPTED_EXCEPTION:
        assert any("Recheck decision" in c.value for c in card.caption)
        assert not any("Awaiting decision" in c.value for c in card.caption)
    assert app.session_state["review_state"] == current
    app = app.selectbox(key="saved_comparison_analysis").set_value("history:0").run()
    assert not app.exception
    assert link not in rendered(app)
    assert "Definition differs from baseline" not in rendered(app)
    if decision == HumanDecision.ACCEPTED_EXCEPTION:
        assert not any(b.key == key for b in app.button)
    assert app.session_state["review_state"].review.review_id == current.review.review_id
    assert before == {p.name: p.read_bytes() for p in store.directory.glob("*.json")}


@pytest.mark.parametrize("accepted", [False, True])
def test_summary_prioritizes_changed_definitions_without_overriding_acceptance(accepted):
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.saved_comparison_fixture import _with_recorded_acceptance, saved_requirements_states

    store = JsonReviewStore(default_local_review_directory())
    current, previous = saved_requirements_states()
    current = _with_recorded_acceptance(current, accepted=accepted)
    record = store.save(current)
    store.save(previous)
    before = record.read_bytes()
    app = _reopen(new_app(), current.review.review_id)
    prompt = "Save the validated review locally" if accepted else "[Record final acceptance after"
    assert prompt in rendered(app)
    app.selectbox(key="saved_comparison_baseline").set_value(
        f"saved:{previous.review.review_id}"
    ).run()
    app.button(key="compare_saved_requirements").click().run()
    assert not app.exception
    link = "[Recheck the flagged decisions](#reviewer-queue)"
    assert f"**Next** · {link}." in rendered(app)
    assert link in [m.value for m in app.markdown]
    assert prompt not in rendered(app)
    assert "Record final acceptance only after" not in rendered(app)
    assert app.button(key="record_final_acceptance").disabled == accepted
    assert not app.download_button(key="download_html").disabled
    assert record.read_bytes() == before and app.session_state["review_state"] == current
    app.selectbox(key="saved_comparison_analysis").set_value("history:0").run()
    assert not app.exception and prompt in rendered(app)
    assert not any("#reviewer-queue" in m.value for m in app.markdown)
    assert record.read_bytes() == before and app.session_state["review_state"] == current


@pytest.mark.parametrize("old,new,hint,quote", [
    ("Allow at most 10 items.", "Allow below 10 items.",
     "Boundary check · Compare the result at count 10", "below 10 items"),
    ("Guests can edit invoices.", "Guests cannot edit invoices.",
     "Negation check · Sentence 1 · Added negative wording", "Guests cannot edit invoices"),
    ("Allow export only if approved.", "Allow export only if signed.",
     "Condition check · Edited condition", "Allow export only if signed"),
    ("Allow export only for managers.", "Allow export only with written approval.",
     "Condition check · Edited condition", "Allow export only with written approval"),
])
def test_plan_shows_changed_limit_but_only_sends_current_wording_to_the_assistant(
    old, new, hint, quote,
):
    import json

    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.saved_comparison_fixture import (
        CURRENT_HEAD,
        CURRENT_REVIEW_ID,
        PREVIOUS_HEAD,
        PREVIOUS_REVIEW_ID,
        _constructed_state,
    )

    store = JsonReviewStore(default_local_review_directory())
    current = _constructed_state(
        CURRENT_REVIEW_ID, CURRENT_HEAD, added_path=True, requirement_text=new,
    )
    previous = _constructed_state(
        PREVIOUS_REVIEW_ID, PREVIOUS_HEAD, added_path=False, requirement_text=old,
    )
    record = store.save(current)
    store.save(previous)
    before = record.read_bytes()
    app = _reopen(new_app(), CURRENT_REVIEW_ID)

    def plan():
        assert not app.exception
        panel, = [e for e in app.expander if e.label.startswith("Plan this check")]
        return panel

    assert not any(old in t.value for t in plan().text)
    app.selectbox(key="saved_comparison_baseline").set_value(f"saved:{PREVIOUS_REVIEW_ID}").run()
    app.button(key="compare_saved_requirements").click().run()
    assert any(t.value == "Baseline text · " + old for t in plan().text)
    assert any(hint in t.value for t in plan().text)
    assert new in plan().code[0].value
    if hint.startswith("Boundary"):
        assert "9, 10 and 11" in plan().code[0].value
    next(t for t in plan().toggle if t.label.startswith("Explore test ideas")).set_value(True).run()
    assert all(old not in c.value for c in plan().code)
    prompt, = [c.value for c in plan().code if "untrusted" in c.value]
    request = json.loads(prompt.splitlines()[-1])
    assert request["requirement"] == new
    assert hint not in prompt and old not in prompt
    focus = "boundary" if hint.startswith("Boundary") else "exception"
    question = "just above" if focus == "boundary" else "no longer apply"
    payload = json.dumps({
        "context": request["context"], "ideas": [{"quote": quote, "focus": focus}],
    })
    reply = next(a for a in plan().text_area if a.label == "Assistant reply (JSON)")
    if "only" in quote:
        reply.set_value(payload.replace(quote, "Allow export")).run()
        assert not any(question in t.value for t in plan().text)
        reply = next(a for a in plan().text_area if a.label == "Assistant reply (JSON)")
    reply.set_value(payload).run()
    assert any(question in t.value for t in plan().text)
    toggle, = [t for t in plan().toggle if t.label.startswith("Prepare a change worksheet")]
    assert not toggle.value
    toggle.set_value(True).run()
    sheet, = [c.value for c in plan().code if c.value.startswith("Unrun change worksheet")]
    assert old in sheet and new in sheet
    assert PREVIOUS_HEAD in sheet and CURRENT_HEAD in sheet
    assert next(c.value for c in plan().code if "untrusted" in c.value) == prompt
    assert next(a for a in plan().text_area if a.label == "Assistant reply (JSON)").value == payload
    # A pending decision draft makes the saved comparison ineligible.
    app.text_area(key="resolution_note").set_value("Check the exact boundary").run()
    assert app.selectbox(key="saved_comparison_baseline").disabled
    assert not any(old in t.value or question in t.value for t in plan().text)
    assert not any(hint in t.value for t in plan().text)
    assert not any(old in c.value for c in plan().code)
    assert not any(t.label.startswith("Prepare a change worksheet") for t in plan().toggle)
    assert app.text_area(key="resolution_note").value == "Check the exact boundary"
    assert record.read_bytes() == before and app.session_state["review_state"] == current


@pytest.mark.parametrize("kind", ["count", "level", "rate", "negation"])
def test_retained_change_worksheet_matches_cli_and_expires_with_history(capsys, kind):
    from scopeproof_core.cli import main
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.cli.test_criteria_changes import args
    from tests.reporting.test_criteria_comparison import change_state

    if kind == "negation":
        state = change_state("Guests cannot edit invoices.", "Guests can edit invoices.")
    elif kind == "rate":
        state = change_state("Allow 8 calls per minute.", "Allow 8 calls per hour.")
    elif kind == "level":
        state = change_state("Export CSV", "Export CSV", earlier="E3", current_level="E4")
    else:
        state = change_state("Allow at most 5 files.", "Allow at most 7 files.")
    store = JsonReviewStore(default_local_review_directory())
    file = store.save(state)
    before = file.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.selectbox(key="historical_analysis_index").set_value(0).run()
    app.button(key="inspect_historical_analysis").click().run()
    app.button(key="compare_saved_criteria").click().run()
    choice, = [t for t in app.toggle if "change worksheet · Retained" in t.label]
    choice.set_value(True).run()
    assert not app.exception
    sheet, = [c.value for c in app.code if c.value.startswith("Unrun change worksheet")]
    capsys.readouterr()
    assert main([*args(state, store), "--worksheet", "AC-01"]) == 0
    assert sheet.strip() == capsys.readouterr().out.strip()
    if kind == "negation":
        assert "Removed negative wording" in sheet and "inconclusive" in sheet
        assert "Earlier expectation  ____" in sheet and "Current expectation  ____" in sheet
    if kind == "rate":
        assert "simulated clock" in sheet and "Do not generate live traffic" in sheet
        assert "Earlier minute window" in sheet and "Current hour window" in sheet
    if kind == "level":
        assert "E4 requires explicit human acceptance" in sheet
        assert "Required evidence changed from E3 to E4" in sheet
    app.selectbox(key="historical_analysis_index").set_value(None).run()
    assert not app.exception
    assert not any(c.value.startswith("Unrun change worksheet") for c in app.code)
    assert not any("change worksheet" in t.label for t in app.toggle)
    assert file.read_bytes() == before and app.session_state["review_state"] == state


def test_retained_decision_stays_historical_when_a_second_baseline_is_selected():
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_streamlit_app import _criterion_card, new_app
    from tests.saved_comparison_fixture import (
        CURRENT_HEAD,
        CURRENT_REVIEW_ID,
        HISTORY_HEAD,
        PREVIOUS_HEAD,
        PREVIOUS_REVIEW_ID,
        _constructed_state,
        _with_recorded_acceptance,
    )

    historical = _with_recorded_acceptance(_constructed_state(
        CURRENT_REVIEW_ID, HISTORY_HEAD, added_path=False, requirement_text="Export CSV",
    ), accepted=True)
    current = _constructed_state(
        CURRENT_REVIEW_ID, CURRENT_HEAD, added_path=True, revision_number=2,
        requirement_text="Export JSON",
    )
    current.analysis_history = [historical.bundle]
    current.resolution_events = historical.resolution_events
    other = _constructed_state(
        PREVIOUS_REVIEW_ID, PREVIOUS_HEAD, added_path=False, requirement_text="Export XML",
    )
    store = JsonReviewStore(default_local_review_directory())
    store.save(current)
    store.save(other)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = new_app()
    app.selectbox(key="saved_reopen_review_id").set_value(CURRENT_REVIEW_ID).run()
    app.button(key="reopen_review").click().run()
    app.selectbox(key="historical_analysis_index").set_value(0).run()
    app.button(key="inspect_historical_analysis").click().run()

    def card():
        assert not app.exception
        return _criterion_card(app, "inspect_queue_AC-01")

    assert not any("Retained revision" in m.value for m in card().caption)
    app.button(key="compare_saved_criteria").click().run()
    assert any("Retained revision 1" in c.value for c in card().caption)
    assert any("Historical decision · Accepted exception" in c.value for c in card().caption)
    assert any("Awaiting decision" in c.value for c in card().caption)
    assert any("#saved-criteria-revision-changes" in m.value for m in card().markdown)
    assert any("Baseline text · Export CSV" in m.value for m in card().text)

    def plan():
        panel, = [e for e in app.expander if e.label.startswith("Plan this check")]
        return panel

    assert any("Historical decision · Accepted exception" in c.value for c in plan().caption)
    assert any(t.value == "Baseline text · Export CSV" for t in plan().text)
    assert "Export CSV" not in plan().code[0].value
    app.selectbox(key="saved_comparison_baseline").set_value(f"saved:{PREVIOUS_REVIEW_ID}").run()
    app.button(key="compare_saved_requirements").click().run()
    assert sum(b.key == "inspect_queue_AC-01" for b in app.button) == 1
    assert any("Baseline text · Export XML" in m.value for m in card().text)
    assert sum("Historical decision" in c.value for c in card().caption) == 1
    app.selectbox(key="historical_analysis_index").set_value(None).run()
    assert not any("Historical decision" in c.value for c in card().caption)
    assert not any("Export CSV" in m.value for m in card().text)
    assert not any("Export CSV" in t.value for t in plan().text)
    assert not any("Historical decision" in c.value for c in plan().caption)
    assert any(t.value == "Baseline text · Export XML" for t in plan().text)
    assert any("Baseline text · Export XML" in m.value for m in card().text)
    assert not app.session_state["review_state"].review.final_acceptance
    assert app.session_state["review_state"] == current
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
