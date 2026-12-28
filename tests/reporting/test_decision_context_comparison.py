"""Comparison handoff retains complete asserted context and safe boundaries."""

import json

import pytest
from pydantic import ValidationError

from scopeproof_core.reporting.exporters import export_comparison_json, export_comparison_markdown
from scopeproof_core.reviews.comparison import ReviewComparison, compare_reviews
from tests.reviews.test_decision_context_comparison import decision_bundle


def test_previous_active_reference_change_is_advisory_and_survives_round_trip():
    from tests.reviews.test_reference_audit import withdraw
    from tests.saved_comparison_fixture import saved_comparison_states

    _, old = saved_comparison_states(selected_references=True, final_acceptance_context=True)
    current = withdraw(old)
    pair = compare_reviews(old.bundle, current.bundle)
    original = export_comparison_json(pair)
    report = export_comparison_markdown(ReviewComparison.model_validate_json(original))
    section = report.partition("## Prior Decisions Requiring Review")[2].split("## ")[0]
    assert r"AC\-01 · A selected reference changed or is no longer active" in section
    assert section.count(r"AC\-01") == 1 and "Reviewer-selected Reference Comparison" in section
    assert "Constructed" not in section and "record a new decision" not in section
    assert not pair.criteria_requiring_decision_review and pair.previous_gate == pair.current_gate
    assert export_comparison_json(pair) == original


@pytest.mark.parametrize("base_changed", [False, True])
def test_runtime_rechecks_join_prior_decisions_once_without_changing_the_gate(base_changed):
    from tests.reviews.test_decision_context_comparison import redirected_runtime_pair

    previous, current = redirected_runtime_pair()
    if base_changed:
        current.review.base_sha = "f" * 40
    before = previous.model_dump_json(), current.model_dump_json()
    pair = compare_reviews(previous, current)
    assert pair.previous_gate == pair.current_gate
    assert pair.criteria_requiring_decision_review == (["AC-01"] if base_changed else [])
    original = export_comparison_json(pair)
    report = export_comparison_markdown(ReviewComparison.model_validate_json(original))
    section = report.partition("## Prior Decisions Requiring Review")[2].split("## ")[0]
    assert r"AC\-01 · Runtime evidence changed" in section
    assert section.count(r"AC\-01") == 1 and r"AC\-02" not in section
    assert "Recorded decision and runtime context" in section
    assert "constructed-runtime" not in section and "Constructed" not in section
    if not base_changed:
        assert "record a new decision" not in section
    assert export_comparison_json(pair) == original
    assert (previous.model_dump_json(), current.model_dump_json()) == before


def test_runtime_recheck_requires_a_previous_decision_and_changed_observations_or_links():
    previous = decision_bundle()
    changed = previous.model_copy(deep=True)
    changed.resolutions[0].comment = "Clarified rationale"
    assert "Prior Decisions Requiring Review" not in export_comparison_markdown(
        compare_reviews(previous, changed)
    )
    changed.runtime_evidence[0].result = "Constructed new result"
    assert r"AC\-01 · Runtime evidence changed" in export_comparison_markdown(
        compare_reviews(previous, changed)
    )
    unreviewed = decision_bundle(decision=False)
    assert "Prior Decisions Requiring Review" not in export_comparison_markdown(
        compare_reviews(unreviewed, changed)
    )


def test_markdown_summarizes_runtime_changes_with_literal_ids():
    from tests.reviews.test_decision_context_comparison import redirected_runtime_pair

    previous, current = redirected_runtime_pair()
    unsafe = "<img src=x>\n**Ready**"
    for bundle in (previous, current):
        next(item for item in bundle.runtime_evidence
             if item.runtime_evidence_id == "constructed-runtime-2").runtime_evidence_id = unsafe
    current.resolutions[0].runtime_evidence_id = unsafe
    current.runtime_evidence[0].limitations = ["New limitation"]
    pair = compare_reviews(previous, current)
    summary = export_comparison_markdown(pair).split("### Previous decision context")[0]
    assert 'AC-01 · Decision link · ID &quot;constructed-runtime-1&quot; → ID &quot;' in summary
    assert "&lt;img src=x&gt;" in summary and "<img" not in summary
    assert "Changed fields · limitations" in summary
    assert "runtime_differences" not in export_comparison_json(pair)


def test_json_round_trip_retains_complete_same_label_context_and_no_source_mutation():
    previous = decision_bundle()
    current = previous.model_copy(deep=True)
    current.resolutions[0].comment = "Constructed new note, same decision label"
    current.runtime_evidence[0].limitations = ["Constructed newly observed limitation"]
    before = previous.model_dump_json(), current.model_dump_json()
    result = compare_reviews(previous, current)
    rendered = export_comparison_json(result)
    payload = json.loads(rendered)
    assert payload["changed_human_resolutions"] == []
    context = payload["decision_context_comparison"]
    assert context["current"]["resolutions"][0] == current.resolutions[0].model_dump(mode="json")
    assert context["current"]["runtime_evidence"][0] == current.runtime_evidence[0].model_dump(
        mode="json"
    )
    assert context["record_changes"][0]["kind"] == "recorded_context_changed"
    assert ReviewComparison.model_validate_json(rendered) == result
    assert before == (previous.model_dump_json(), current.model_dump_json())


def test_markdown_shows_both_owners_decision_notes_and_complete_recorded_runtime_fields():
    previous = decision_bundle()
    current = previous.model_copy(deep=True)
    current.resolutions[0].comment = "Constructed new note, same decision label"
    current.runtime_evidence[0].limitations = ["Constructed newly observed limitation"]
    markdown = export_comparison_markdown(compare_reviews(previous, current))
    assert "## Recorded decision and runtime context" in markdown
    assert "Previous decision context" in markdown and "Current decision context" in markdown
    assert "recorded context changed" in markdown
    assert "Constructed new note\\, same decision label" in markdown
    assert "Constructed external observation" in markdown
    for value in (
        previous.review.review_id, previous.review.head_sha, "Criteria revision: 2",
        "Constructed automatic actor", "constructed-runtime-1",
        "Constructed CSV scenario", "Constructed disposable environment",
        "Constructed passed result", "Constructed newly observed limitation",
        "https://example.test/constructed-observation", "E3", "2026-10-30T12:00:00+00:00",
    ):
        assert value in markdown
    assert "ScopeProof did not execute" in markdown
    assert "asserted" in markdown and "gates are unchanged" in markdown


def test_legacy_missing_context_known_empty_and_legacy_unlinked_are_distinct_in_markdown():
    bundle = decision_bundle(linked=False)
    result = compare_reviews(bundle, bundle)
    assert "Legacy unlinked" in export_comparison_markdown(result)
    data = result.model_dump(mode="json")
    data.pop("decision_context_comparison")
    data.pop("final_acceptance_comparison")
    old = ReviewComparison.model_validate(data)
    assert "Decision context was not included in this older comparison" in (
        export_comparison_markdown(old)
    )
    for snapshot in (data["file_scope"]["previous"], data["file_scope"]["current"]):
        assert snapshot["review_id"] == bundle.review.review_id
    empty = decision_bundle(decision=False)
    empty.runtime_evidence = []
    markdown = export_comparison_markdown(compare_reviews(empty, empty))
    assert "No criterion decisions or runtime observations recorded on either side" in markdown


def test_notes_results_and_unsafe_artifact_references_are_inert_in_markdown():
    bundle = decision_bundle()
    bundle.resolutions[0].comment = '<script>alert(1)</script> **Accepted** [click](javascript:bad)'
    bundle.resolutions[0].evidence_url = "javascript:alert(1)"
    bundle.runtime_evidence[0].artifact_reference = "data:text/html,<img src=x onerror=bad>"
    bundle.runtime_evidence[0].result = '<img src=x onerror=bad>\n# False Ready'
    markdown = export_comparison_markdown(compare_reviews(bundle, bundle))
    section = markdown.split("## Recorded decision and runtime context", 1)[1].split(
        "## Evidence Changes", 1
    )[0]
    assert "<script>" not in section and "<img" not in section
    assert "**Accepted**" not in section and "\n# False Ready" not in section
    assert "[click](javascript:" not in section and "](data:" not in section
    assert "&lt;script&gt;" in section and "&lt;img" in section


@pytest.mark.parametrize("renderer", [export_comparison_json, export_comparison_markdown])
def test_all_comparison_exports_revalidate_changed_nested_runtime_links(renderer):
    bundle = decision_bundle()
    result = compare_reviews(bundle, bundle)
    result.decision_context_comparison.current.resolutions[0].runtime_evidence_id = "not-recorded"
    with pytest.raises(ValidationError):
        renderer(result)


@pytest.mark.parametrize(("before", "after", "notice"), [
    ("old", "new", "Replaced"), ("old", None, "Removed"), (None, "new", "Added"),
    ("same", "same", None), (None, "  ", None),
])
def test_decision_evidence_reference_gets_a_private_advisory_without_a_runtime_change(
    before, after, notice,
):
    previous = decision_bundle()
    current = previous.model_copy(deep=True)
    for bundle, value in ((previous, before), (current, after)):
        bundle.resolutions[0].evidence_url = (
            f"https://private.example.test/{value}" if value and value.strip() else value
        )
    current.resolutions[0].comment = "Updated rationale"
    states = previous.model_dump_json(), current.model_dump_json()
    saved = export_comparison_json(compare_reviews(previous, current))
    pair = ReviewComparison.model_validate_json(saved)
    report = export_comparison_markdown(pair)
    summary = report.partition("## Prior Decisions Requiring Review")[2].split("## ")[0]
    assert not pair.runtime_recheck_ids() and not pair.criteria_requiring_decision_review
    assert pair.previous_gate == pair.current_gate and not pair.changed_human_resolutions
    assert "private.example.test" not in summary
    if notice:
        assert summary.count(r"AC\-01 · Decision evidence reference changed") == 1
        assert "Recorded decision and runtime context" in summary
        assert f"AC-01 · Decision evidence reference · {notice}" in report
    else:
        assert not summary and not pair.decision_recheck_reasons()
    assert export_comparison_json(pair) == saved
    assert (previous.model_dump_json(), current.model_dump_json()) == states
