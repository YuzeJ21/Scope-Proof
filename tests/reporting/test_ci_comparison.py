"""Offline comparison reports expose supplied context and retain acceptance boundaries."""

import re
from hashlib import sha256

import pytest

from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reviews.ci_comparison import CI_COMPARISON_BOUNDARY, compare_ci_status
from tests.ci_comparison_fixture import SUMMARY_REPORT_SHA256, ci_comparison_inputs
from tests.test_offline_handoff_sample import ReportParser


def comparison():
    state, _, _, before, after = ci_comparison_inputs()
    result = compare_ci_status(state.bundle, before, after)
    return result


def test_report_cites_both_contexts_and_unchanged_recorded_gate():
    value = comparison()
    original = value.model_dump(mode="python")
    html = export_ci_comparison_html(value)
    assert "ScopeProof CI Context Comparison" in html
    assert CI_COMPARISON_BOUNDARY in html
    assert value.previous_sha256 in html and value.current_sha256 in html
    assert value.bundle.review.head_sha in html
    assert "Action required" in html and "Recorded final acceptance" in html
    assert "No" in html
    assert "Explicitly skipped" in html and "Failed" in html
    assert "Retained effective result" in html
    assert "Introduced in current manifest" in html
    assert "not verified chronology" in html
    assert "does not erase" in html
    assert "AC-01" in html and "AC-02" in html and "AC-03" in html
    assert value.model_dump(mode="python") == original
    assert html == export_ci_comparison_html(value)


@pytest.mark.parametrize("revision", [1, 2, "unknown"])
def test_report_identifies_criteria_revision_for_identical_manifest_inputs(revision):
    state, previous, current, before, after = ci_comparison_inputs()
    assert state.bundle is not None
    bundle = state.bundle.model_copy(update={"criteria_revision_number": revision})
    value = compare_ci_status(bundle, before, after)
    original = value.model_dump(mode="python")

    html = export_ci_comparison_html(value)

    assert f"<dt>Confirmed criteria revision</dt><dd><code>{revision}</code></dd>" in html
    assert value.bundle.review.head_sha in html
    assert previous.criteria_sha256 == current.criteria_sha256
    assert previous.criteria_sha256 in html
    assert sha256(before).hexdigest() in html and sha256(after).hexdigest() in html
    assert "Recorded review status (unchanged): <strong>Action required</strong>" in html
    assert "Recorded final acceptance (unchanged): <strong>No</strong>" in html
    assert value.model_dump(mode="python") == original
    assert export_ci_comparison_html(value) == html


def test_report_has_one_test_row_and_resolving_citations_for_every_source():
    html = export_ci_comparison_html(comparison())
    for test_id in ("category_filter", "row_entitlement", "csv_header"):
        assert html.count(f'data-test-id="{test_id}"') == 1
    links = re.findall(r'href="(#[^"]+)"', html)
    assert links
    for link in links:
        assert f'id="{link[1:]}"' in html
    for label in ("A", "B", "B-targeted"):
        assert f"https://ci.example.invalid/builds/{label}" in html


def test_report_is_self_contained_and_tables_are_keyboard_scrollable():
    html = export_ci_comparison_html(comparison())
    parser = ReportParser()
    parser.feed(html)
    assert parser.resources == []
    assert not {"script", "iframe", "form", "object", "embed"}.intersection(parser.tags)
    assert 'aria-label="CI result comparison"' in html
    assert 'aria-label="CI run comparison"' in html
    assert html.count('tabindex="0"') == 2
    assert "overflow-x:auto" in html


def test_report_revalidates_context_after_nested_input_mutation():
    value = comparison()
    value.current_manifest.repository = "different/repository"
    with pytest.raises(ValueError):
        export_ci_comparison_html(value)


@pytest.mark.parametrize("change", ["outcome", "reference"])
def test_valid_nested_edits_cannot_reuse_the_original_manifest_digest(change):
    value = comparison()
    if change == "outcome":
        value.current_manifest.runs[-1].outcomes["row_entitlement"] = "passed"
    else:
        value.current_manifest.runs[-1].source_url += "?different=assertion"
    with pytest.raises(ValueError):
        export_ci_comparison_html(value)


def test_identical_inputs_still_disclose_both_digests_and_no_effective_changes():
    state, _, _, before, _ = ci_comparison_inputs()
    differently_formatted = before + b"\n"
    value = compare_ci_status(state.bundle, before, differently_formatted)
    html = export_ci_comparison_html(value)
    assert "No changes to effective test rows" in html
    assert sha256(before).hexdigest() in html
    assert sha256(differently_formatted).hexdigest() in html


def test_run_reference_query_parameters_are_escaped():
    state, _, current, before, _ = ci_comparison_inputs()
    current.runs[-1].source_url += "?task=one&scope=two"
    after = (current.model_dump_json(indent=2) + "\n").encode()
    value = compare_ci_status(state.bundle, before, after)
    html = export_ci_comparison_html(value)
    assert "?task=one&amp;scope=two" in html
    assert "?task=one&scope=two" not in html
    assert sha256(after).hexdigest() in html


def test_executive_summary_separates_link_changes_from_failed_tests():
    state, current, _, before, _ = ci_comparison_inputs()
    current.runs[-1].source_url += "?renamed"
    value = compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    html = export_ci_comparison_html(value)
    summary = html.split("<details>")[0]
    assert "Outcome changes 0" in summary
    assert "Source changes 3" in summary
    assert "Retained failures 1" in summary
    assert "New failures 0" in summary
    assert "Recorded final acceptance (unchanged): <strong>No</strong>" in summary
    assert "What to check next" in summary and "category_filter" in summary
    assert "Expected and observed values" in summary
    assert value.previous_sha256 not in summary


def test_follow_up_requests_mapping_only_for_current_gaps():
    state, _, current, before, _ = ci_comparison_inputs()

    def summary():
        report = compare_ci_status(state.bundle, before, current.model_dump_json().encode())
        return export_ci_comparison_html(report).split("<details>")[0]

    complete = summary()
    assert "Resolve missing mappings" not in complete
    assert "Confirm test mappings" not in complete
    assert "original test output" in complete

    del current.expected_tests["AC-03"]
    for run in current.runs:
        del run.outcomes["csv_header"]
    assert "Confirm test mappings for AC-03." in summary()


def test_first_failure_resolution_and_conflict_stay_distinct():
    state, current, _, before, _ = ci_comparison_inputs()
    current.runs[-1].outcomes.update(category_filter="passed", csv_header="failed")
    html = export_ci_comparison_html(
        compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    )
    assert "Outcome changes 2" in html
    assert "New failures 1" in html and "Resolved failures 1" in html
    assert "Retained failures 0" in html and "Skipped 1" in html
    current.runs.append(current.runs[-1].model_copy(update={
        "run_id": "conflict", "outcomes": {"category_filter": "failed"},
    }))
    html = export_ci_comparison_html(
        compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    )
    assert "Resolved failures 0" in html and "Conflicts 1" in html
    assert "Unknown 1" in html and "Exact-build results conflict" in html


def test_original_report_formats_regenerate_their_pinned_bytes():
    from scripts.prepare_owner_pilot import CURRENT_REPORT_SHA256, LEGACY_REPORT_SHA256

    value = comparison()
    for options, digest in [
        ({"include_criteria_revision": False}, LEGACY_REPORT_SHA256),
        ({"include_summary": False}, CURRENT_REPORT_SHA256),
        ({}, SUMMARY_REPORT_SHA256),
    ]:
        assert sha256(export_ci_comparison_html(value, **options).encode()).hexdigest() == digest


def test_grouped_requirement_handoff_keeps_wording_once_and_retains_run_links():
    from html import escape

    value = comparison()
    report = export_ci_comparison_html(value, group_by_requirement=True)
    default = export_ci_comparison_html(value)
    assert "Confirmed requirements and supplied results" in report
    for criterion in value.bundle.criteria:
        assert report.count(escape(criterion.text)) == default.count(escape(criterion.text)) == 1
    row = report.split("<h3>AC-02</h3>")[1].split("<h3>AC-03</h3>")[0]
    assert "Previous · Explicitly skipped" in row and "Current · Failed" in row
    assert ">B-targeted</a>" in row
    for link in re.findall(r'href="#([^"]+)"', report):
        assert report.count(f'id="{link}"') == 1
    assert export_ci_comparison_html(value, group_by_requirement=True) == report
    assert "Recorded final acceptance (unchanged): <strong>No</strong>" in report
