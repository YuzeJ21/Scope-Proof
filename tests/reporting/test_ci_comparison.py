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


def test_same_commit_replacement_does_not_call_a_disagreement_resolved():
    state, current, _, before, _ = ci_comparison_inputs()
    current.runs[-1].outcomes.update(category_filter="passed", csv_header="failed")
    html = export_ci_comparison_html(
        compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    )
    assert "Outcome changes 2" in html
    assert "New failures 1" in html and "Failed to passed 1 (unverified)" in html
    assert "Resolved failure" not in html
    assert "Pass after failure · Verify both reports" in html
    panel = html.split("<h3>Conflicting results on the reviewed commit</h3>")[1].split("</ul>")[0]
    assert "<code>category_filter</code> · AC-01 · Previous · <strong>Failed</strong>" in panel
    assert "<code>category_filter</code> · AC-01 · Current · <strong>Passed</strong>" in panel
    assert 'href="#previous-run-2">B</a>' in panel and 'href="#current-run-2">B</a>' in panel
    assert "row_entitlement" not in panel and ">A</a>" not in panel
    assert "Retained failures 0" in html and "Skipped 1" in html
    current.runs.append(current.runs[-1].model_copy(update={
        "run_id": "conflict", "outcomes": {"category_filter": "failed"},
    }))
    html = export_ci_comparison_html(
        compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    )
    assert "Failed to passed 0" in html and "Current conflicts 1 · Across both inputs 2" in html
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


def test_grouped_handoff_flags_passing_tests_with_outstanding_review_and_evidence():
    value = comparison()
    report = export_ci_comparison_html(value, group_by_requirement=True)
    header = report.split("<h3>AC-03</h3>")[1].split("</section>")[0]
    assert "Current · Passed" in header
    assert "Awaiting decision" in header and "Blocking" in header
    assert "Evidence gap" in header and "E3" in header
    assert "3 awaiting a decision" in report
    assert "Check the passing result against the missing evidence" in header
    assert "Awaiting decision" not in export_ci_comparison_html(value)


@pytest.mark.parametrize(("decision", "result", "next_step"), [
    ("accepted", "Accepted", "Recheck the saved decision against the reported failure"),
    ("accepted_exception", "Accepted exception", "Review the exception"),
    ("not_in_scope", "Not in scope", "Check the recorded scope"),
    ("change_required", "Change required", "Verify the requested change"),
    ("rejected_finding", "Rejected finding", "Find alternative evidence"),
])
def test_grouped_handoff_keeps_decision_and_test_result_independent_and_private(
    decision, result, next_step,
):
    from scopeproof_core.gates.evaluator import evaluate_gate
    from scopeproof_core.schemas.models import HumanDecision, HumanResolution

    state, _, _, before, after = ci_comparison_inputs()
    bundle = state.bundle.model_copy(deep=True)
    bundle.resolutions = [HumanResolution(
        criterion_id="AC-02", decision=HumanDecision(decision),
        reviewer="Private Reviewer", comment="Private notes",
    )]
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, bundle.resolutions,
        bundle.evidence, bundle.file_scope_decisions,
    )
    value = compare_ci_status(bundle, before, after)
    report = export_ci_comparison_html(value, group_by_requirement=True)
    assert "2 awaiting a decision" in report
    row = report.split("<h3>AC-02</h3>")[1].split("<h3>AC-03</h3>")[0]
    assert result in row and next_step in row
    assert "Current · Failed" in row and ">B-targeted</a>" in row
    assert "Private Reviewer" not in report and "Private notes" not in report
    assert value.bundle == bundle and not bundle.review.final_acceptance


@pytest.mark.parametrize(("github", "suffix"), [(False, ""), (True, ""), (True, "/job/42")])
def test_missing_attempt_warning_survives_reopening_and_ignores_other_commits(github, suffix):
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, current, _, before, _ = ci_comparison_inputs()
    old, active = current.runs

    def attempt(run, number):
        name = f"supplied-{number}" if github else f"77/attempts/{number}"
        base = "github.com/constructed/export/actions" if github else "example.org"
        return run.model_copy(update={
            "run_id": name, "source_url": f"https://{base}/runs/77/attempts/{number}{suffix}",
            "outcomes": dict.fromkeys(run.outcomes, "passed"),
        })

    current.runs = [attempt(active, 5), attempt(old, 2), attempt(active, 1), attempt(active, 4)]
    value = compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    original = export_ci_continuation(value)
    resumed = load_ci_continuation(state.bundle, original.encode())
    warning = "Run 77 is missing attempts 2 through 3 for this commit."
    assert warning in export_ci_status_snapshot_html(value.current_snapshot)
    for grouped in (True, False):
        html = export_ci_comparison_html(resumed, group_by_requirement=grouped)
        assert warning in html.split("<details>")[0]
        assert "Recorded final acceptance (unchanged): <strong>No</strong>" in html
    assert export_ci_continuation(resumed) == original


def test_complete_attempts_and_opaque_run_names_do_not_imply_gaps():
    state, current, _, before, _ = ci_comparison_inputs()
    active = current.runs[-1]
    current.runs = [
        active.model_copy(update={"run_id": name, "source_url": f"https://ci.example.org/{name}"})
        for name in ("run-3", "job/attempts/2", "job/attempts/1")
    ]
    current.runs.append(active.model_copy(update={
        "run_id": "opaque",
        "source_url": "https://github.com/constructed/export/actions/runs/77/job/42",
    }))
    report = compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    assert "Incomplete attempt history" not in export_ci_comparison_html(report)


def test_sparse_large_attempt_uses_a_bounded_range_in_the_previous_context():
    state, previous, _, _, after = ci_comparison_inputs()
    previous.runs[-1].run_id = "77/attempts/999999"
    report = compare_ci_status(state.bundle, previous.model_dump_json().encode(), after)
    html = export_ci_comparison_html(report)
    assert "Previous · Run 77 is missing attempts 1 through 999998 for this commit." in html
    assert len(html) < 20_000


def test_grouped_comparison_keeps_a_replaced_failure_visible_with_a_passing_current_file():
    state, current, _, before, _ = ci_comparison_inputs()
    current.runs[-1].outcomes = {test: "passed" for test in current.runs[-1].outcomes}
    current.runs[-1].run_id = "new"
    current.runs[-1].source_url = "https://ci.example.org/run/new"
    value = compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    html = export_ci_comparison_html(value, group_by_requirement=True)
    assert "All mapped current tests report a pass" not in html
    assert 'href="#requirement-AC-01">AC-01</a>' in html
    assert 'href="#requirement-AC-02"' not in html
    assert "EV-AC-01-01" not in html
    first = html.split("<h3>AC-01</h3>")[1].split("<h3>AC-02</h3>")[0]
    assert "Current · Passed" in first and "Reconcile conflicting results" in first
    for link in re.findall(r'href="#([^"]+)"', html):
        assert f'id="{link}"' in html
    assert "Recorded final acceptance (unchanged): <strong>No</strong>" in html


@pytest.mark.parametrize(("mode", "reason"), [
    ("removed", "Mapping removed"),
    ("skipped", "Explicitly skipped"),
    ("different_commit", "Different commit only"),
    ("omitted", "No result supplied"),
])
def test_missing_retest_preserves_earlier_failure_and_cites_both_inputs(mode, reason):
    state, current, _, before, _ = ci_comparison_inputs()
    old, active = current.runs
    active.outcomes = {"row_entitlement": "passed", "csv_header": "passed"}
    if mode != "different_commit":
        current.runs = [active]
    if mode == "removed":
        del current.expected_tests["AC-01"]
    elif mode == "skipped":
        active.outcomes["category_filter"] = "skipped"
    pair = compare_ci_status(state.bundle, before, current.model_dump_json().encode())
    gaps = [r for r in pair.test_changes() if r.missing_retest]
    assert [(r.test_id, r.missing_retest) for r in gaps] == [("category_filter", reason)]
    assert not pair.conflicting_observations()
    html = export_ci_comparison_html(pair, group_by_requirement=True)
    section = html.split("<h3>Earlier failures without a current result</h3>")[1].split("</ul>")[0]
    assert f"Current · {reason}" in section
    assert '<code>category_filter</code> · AC-01 · Previous failure' in section
    assert 'href="#previous-run-2">B</a>' in section
    if mode == "different_commit":
        assert f'href="#current-run-1">{old.run_id}</a>' in section
    if mode == "skipped":
        assert 'href="#current-run-2">B</a>' in section
    assert "Follow up the earlier failure" in html
    assert "All mapped current tests report a pass" not in html
    assert "Recorded final acceptance (unchanged): <strong>No</strong>" in html


def _accept_header(bundle):
    from scopeproof_core.gates.evaluator import evaluate_gate
    from scopeproof_core.schemas.models import HumanDecision, HumanResolution

    bundle.resolutions = [HumanResolution(
        criterion_id="AC-03", decision=HumanDecision.ACCEPTED,
        reviewer="Private Reviewer", comment="Private notes",
    )]
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, bundle.resolutions,
        bundle.evidence, bundle.file_scope_decisions,
    )


def test_shared_test_loss_requires_rechecking_only_the_affected_acceptance():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews

    state, previous, _, current, _ = ci_comparison_inputs()
    bundle = state.bundle
    _accept_header(bundle)
    original = bundle.model_dump_json()
    previous.expected_tests["AC-03"].append("category_filter")
    shared = previous.model_dump_json().encode()
    pair = compare_ci_status(bundle, shared, current)
    rows = {row.criterion_id: row for row in requirement_reviews(pair)}
    assert rows["AC-03"].reported_ci == "Passed"
    assert rows["AC-03"].recheck and rows["AC-03"].decision == "Accepted"
    assert "Review the removal of category_filter." in rows["AC-03"].next_action
    assert "Review the removal" not in rows["AC-01"].next_action
    assert not any(row.missing_retest for row in pair.test_changes())
    for grouped in (False, True):
        html = export_ci_comparison_html(pair, group_by_requirement=grouped)
        summary = html.split("<details>")[0]
        assert "Review removed test mappings for AC-03." in summary
        assert "Earlier failures without a current result" not in html
        assert "Private notes" not in html
        if grouped:
            assert "1 prior acceptances or verifications to recheck" in html
            assert "Review the removal of category_filter." in html
    reverse = compare_ci_status(bundle, current, shared)
    assert "Review removed test mappings" not in export_ci_comparison_html(reverse)
    assert bundle.model_dump_json() == original


def test_missing_attempt_qualifies_an_otherwise_passing_handoff():
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html

    state, first, _, _, _ = ci_comparison_inputs()
    active = first.runs[-1]
    active.outcomes = dict.fromkeys(active.outcomes, "passed")
    active.run_id = "71/attempts/1"
    first.runs = [active]
    original = first.model_dump_json().encode()
    retry = active.model_copy(update={
        "run_id": "71/attempts/3", "source_url": "https://ci.example.invalid/third",
    })
    first.runs.append(retry)
    pair = compare_ci_status(state.bundle, original, first.model_dump_json().encode())
    guidance = "Check the missing attempt reports before relying on a pass."
    for html in (
        export_ci_status_snapshot_html(pair.current_snapshot),
        export_ci_comparison_html(pair),
        export_ci_comparison_html(pair, group_by_requirement=True),
    ):
        assert "Run 71 is missing attempt 2" in html and guidance in html
        assert "All mapped" not in html
        assert "Passed" in html
    assert all(row.current.status == "passed" for row in pair.test_changes())
    assert not pair.bundle.review.final_acceptance
    first.runs.insert(1, active.model_copy(update={
        "run_id": "71/attempts/2", "source_url": "https://ci.example.invalid/second",
    }))
    complete = compare_ci_status(state.bundle, original, first.model_dump_json().encode())
    html = export_ci_comparison_html(complete)
    assert "All mapped current tests report a pass" in html and guidance not in html


def test_only_requirements_citing_an_incomplete_run_need_history_review():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, current, _, _, _ = ci_comparison_inputs()
    bundle = state.bundle
    _accept_header(bundle)
    original = bundle.model_dump_json()
    stale, active = current.runs
    active.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}

    def attempt(run, number, **outcomes):
        return run.model_copy(update={
            "run_id": f"report-{number}",
            "source_url": f"https://github.com/constructed/export/actions/runs/71/attempts/{number}",
            "outcomes": outcomes,
        })

    current.runs = [active, attempt(active, 1, csv_header="passed")]
    before = current.model_dump_json().encode()
    current.runs.extend([
        attempt(stale, 2, csv_header="passed"),
        attempt(active, 3, csv_header="passed"),
    ])
    pair = compare_ci_status(bundle, before, current.model_dump_json().encode())
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(bundle, saved)
    rows = {row.criterion_id: row for row in requirement_reviews(reopened)}
    notice = "Run 71 is missing attempt 2 for this commit."
    assert rows["AC-03"].reported_ci == "Passed"
    assert rows["AC-03"].decision == "Accepted" and rows["AC-03"].recheck
    assert notice in rows["AC-03"].next_action
    assert all(not rows[cid].recheck and notice not in rows[cid].next_action
               for cid in ("AC-01", "AC-02"))
    html = export_ci_comparison_html(reopened, group_by_requirement=True)
    assert "1 prior acceptances or verifications to recheck" in html
    assert notice in html.split("<h3>AC-03</h3>")[1]
    assert export_ci_continuation(reopened).encode() == saved

    current.runs[-2] = attempt(active, 2, csv_header="passed")
    complete = compare_ci_status(bundle, before, current.model_dump_json().encode())
    assert all(not row.recheck and notice not in row.next_action
               for row in requirement_reviews(complete))
    assert bundle.model_dump_json() == original


@pytest.mark.parametrize("case", [
    "filled", "disputed", "truncated", "changed", "unrelated", "empty", "reused_source",
    "aliased_source",
])
def test_previous_gap_requires_retained_originals_and_a_distinct_result(case):
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    active = source.runs[-1]

    def attempt(number, workflow="77"):
        return active.model_copy(update={
            "run_id": f"{workflow}/attempts/{number}",
            "source_url": f"https://ci.example.org/{workflow}/{number}",
            "outcomes": dict.fromkeys(active.outcomes, "passed"),
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one, two, three = (attempt(n) for n in (1, 2, 3))
    previous = payload(one, three)
    current = [three, two, one]
    if case == "truncated":
        current = [one]
    elif case == "unrelated":
        current = [attempt(n, "88") for n in (1, 2, 3)]
    elif case == "changed":
        three.source_url += "/replacement"
    elif case == "empty":
        two.outcomes = {}
    elif case == "reused_source":
        two.source_url = one.source_url
    elif case == "aliased_source":
        two.source_url = one.source_url.replace("ci.example.org", "CI.EXAMPLE.ORG:443")
    elif case == "disputed":
        two.outcomes["csv_header"] = "failed"

    pair = compare_ci_status(state.bundle, previous, payload(*current))
    saved = export_ci_continuation(pair).encode()
    restored = load_ci_continuation(state.bundle, saved)
    for grouped in (False, True):
        html = export_ci_comparison_html(restored, group_by_requirement=grouped)
        assert "Previous · Run 77 is missing attempt 2 for this commit." in html
        assert ("All mapped current tests report a pass" in html) == (case == "filled")
        if case in {"filled", "disputed"}:
            assert "The current input fills the earlier gaps" in html
            assert "Earlier gap filled" in html and "Incomplete attempt history" not in html
            assert "Check the missing attempt reports" not in html
        elif case == "empty":
            assert "Run 77 has no reported results for attempt 2 on this commit." in html
            assert "Earlier gap filled" not in html
        else:
            assert "The earlier gaps remain unconfirmed" in html
        if case == "disputed":
            assert "Conflicting results on the reviewed commit" in html
    assert export_ci_continuation(restored).encode() == saved


def test_only_the_acceptance_linked_to_dropped_attempts_stays_flagged_after_partial_recovery():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    before = state.bundle.model_dump_json()
    active = source.runs[-1]

    def attempt(workflow, number, test):
        return active.model_copy(update={
            "run_id": f"{workflow}/attempts/{number}",
            "source_url": f"https://ci.example.org/{workflow}/{number}",
            "outcomes": {test: "passed"},
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    header = [attempt("header", n, "csv_header") for n in (1, 2, 3)]
    rows = [attempt("rows", n, "row_entitlement") for n in (1, 2, 3)]
    category = attempt("category", 1, "category_filter")
    old = payload(header[0], header[2], rows[0], rows[2], category)
    replacement = payload(header[0], *rows, category)
    pair = compare_ci_status(state.bundle, old, replacement)
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(state.bundle, saved)
    results = {r.criterion_id: r for r in requirement_reviews(reopened)}
    assert results["AC-03"].reported_ci == "Passed"
    assert results["AC-03"].decision == "Accepted" and results["AC-03"].recheck
    notice = "Previous · Run header is missing attempt 2 for this commit."
    assert notice in results["AC-03"].next_action
    assert all("Previous ·" not in results[cid].next_action for cid in ("AC-01", "AC-02"))
    grouped = export_ci_comparison_html(reopened, group_by_requirement=True)
    assert "1 prior acceptances or verifications to recheck" in grouped
    assert notice in grouped.split("<h3>AC-03</h3>")[1]
    assert export_ci_continuation(reopened).encode() == saved

    repaired = compare_ci_status(state.bundle, old, payload(*header, *rows, category))
    assert not any(r.recheck for r in requirement_reviews(repaired))
    assert state.bundle.model_dump_json() == before


def test_empty_numbered_attempt_does_not_complete_a_passing_snapshot_or_handoff():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    stale, active = source.runs
    active.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}

    def attempt(run, number, outcomes):
        return run.model_copy(update={
            "run_id": f"77/attempts/{number}", "source_url": f"https://ci.example.org/77/{number}",
            "outcomes": outcomes,
        })

    source.runs = [active, attempt(active, 1, {"csv_header": "passed"})]
    original = source.model_dump_json().encode()
    source.runs.extend([
        attempt(active, 2, {}), attempt(active, 3, {"csv_header": "passed"}), attempt(stale, 4, {}),
    ])
    pair = compare_ci_status(state.bundle, original, source.model_dump_json().encode())
    notice = "Run 77 has no reported results for attempt 2 on this commit."
    for html in (
        export_ci_status_snapshot_html(pair.current_snapshot),
        export_ci_comparison_html(pair, group_by_requirement=True),
    ):
        assert notice in html and "All mapped" not in html
    rows = {r.criterion_id: r for r in requirement_reviews(pair)}
    assert rows["AC-03"].reported_ci == "Passed" and rows["AC-03"].recheck
    assert notice in rows["AC-03"].next_action
    assert all(notice not in rows[cid].next_action for cid in ("AC-01", "AC-02"))

    source.runs[2].outcomes = {"csv_header": "skipped"}
    repaired = compare_ci_status(state.bundle, original, source.model_dump_json().encode())
    snapshot = export_ci_status_snapshot_html(repaired.current_snapshot)
    assert "no reported results" not in snapshot and "All mapped CI tests" in snapshot
    assert not any(row.recheck for row in requirement_reviews(repaired))


@pytest.mark.parametrize("host", ["ci.example.org", "CI.EXAMPLE.ORG:443"])
def test_repeated_attempt_link_qualifies_only_its_workflow_after_reopening(host):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    unchanged = state.bundle.model_dump_json()
    stale, active = source.runs
    active.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}
    one = active.model_copy(update={
        "run_id": "77/attempts/1", "source_url": "https://ci.example.org/77/1",
        "outcomes": {"csv_header": "passed"},
    })
    source.runs = [active, one]
    before = source.model_dump_json().encode()
    two = one.model_copy(update={
        "run_id": "77/attempts/2", "source_url": one.source_url.replace("ci.example.org", host),
    })
    source.runs.extend([two, stale.model_copy(update={"source_url": one.source_url})])
    pair = compare_ci_status(state.bundle, before, source.model_dump_json().encode())
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(state.bundle, saved)
    notice = "Run 77 reuses a source link for attempts 1, 2."
    for html in (
        export_ci_status_snapshot_html(reopened.current_snapshot),
        export_ci_comparison_html(reopened),
        export_ci_comparison_html(reopened, group_by_requirement=True),
    ):
        assert notice in html and "All mapped" not in html
        assert "distinct source link" in html
    rows = {row.criterion_id: row for row in requirement_reviews(reopened)}
    header = rows["AC-03"]
    assert header.decision == "Accepted" and header.reported_ci == "Passed"
    assert header.recheck and notice in header.next_action
    assert all(notice not in rows[cid].next_action for cid in ("AC-01", "AC-02"))
    assert export_ci_continuation(reopened).encode() == saved

    two.source_url = "https://ci.example.org/77/2"
    fixed = compare_ci_status(state.bundle, before, source.model_dump_json().encode())
    assert "All mapped CI tests" in export_ci_status_snapshot_html(fixed.current_snapshot)
    assert not any(row.recheck for row in requirement_reviews(fixed))
    assert state.bundle.model_dump_json() == unchanged


@pytest.mark.parametrize("last_result", ["passed", "skipped"])
def test_shortened_numbered_history_qualifies_only_the_omitted_tests(last_result):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    unchanged = state.bundle.model_dump_json()
    stale, first = source.runs
    first.run_id = "77/attempts/1"
    first.source_url = "https://ci.example.org/77/1"
    first.outcomes = dict.fromkeys(first.outcomes, "passed")
    retry = first.model_copy(update={
        "run_id": "77/attempts/2", "source_url": "https://ci.example.org/77/2",
        "outcomes": {"csv_header": last_result},
    })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    pair = compare_ci_status(state.bundle, payload(retry, first), payload(first))
    saved = export_ci_continuation(pair).encode()
    restored = load_ci_continuation(state.bundle, saved)
    notice = "Run 77 attempt 2 (77/attempts/2) is absent from the current input."
    for grouped in (False, True):
        report = export_ci_comparison_html(restored, group_by_requirement=grouped)
        assert notice in report.split("<details>")[0] and "All mapped" not in report
    rows = {row.criterion_id: row for row in requirement_reviews(restored)}
    assert rows["AC-03"].reported_ci == "Passed" and rows["AC-03"].decision == "Accepted"
    assert rows["AC-03"].recheck and notice in rows["AC-03"].next_action
    assert all(notice not in rows[cid].next_action for cid in ("AC-01", "AC-02"))
    assert "All mapped CI tests" in export_ci_status_snapshot_html(restored.current_snapshot)
    assert export_ci_continuation(restored).encode() == saved

    for before, after in (
        (payload(first), payload(first, retry)),
        (payload(first, retry), payload(first, retry)),
        (payload(first, retry.model_copy(update={"head_sha": stale.head_sha})), payload(first)),
        (payload(first, retry), payload(first.model_copy(update={
            "source_url": "https://other.example.org/77/1",
        }))),
    ):
        control = compare_ci_status(state.bundle, before, after)
        assert "All mapped current tests report a pass" in export_ci_comparison_html(control)
        assert not any(row.recheck for row in requirement_reviews(control))
    assert state.bundle.model_dump_json() == unchanged


@pytest.mark.parametrize("replacement", ["absent", "empty", "stale"])
def test_lost_middle_attempt_flags_its_original_requirement_despite_an_independent_pass(
    replacement,
):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    unchanged = state.bundle.model_dump_json()
    stale, independent = source.runs
    independent.outcomes = {"csv_header": "passed", "row_entitlement": "passed"}

    def attempt(number, **outcomes):
        return independent.model_copy(update={
            "run_id": f"report-{number}", "outcomes": outcomes,
            "source_url": f"https://github.com/constructed/export/actions/runs/77/attempts/{number}",
        })

    def payload(*runs):
        return source.model_copy(update={"runs": [independent, *runs]}).model_dump_json().encode()

    one = attempt(1, category_filter="passed")
    two = attempt(2, csv_header="skipped")
    three = attempt(3, category_filter="passed")
    before = payload(one, two, three)
    current = [three, one]
    if replacement == "empty":
        current.append(attempt(2))
    elif replacement == "stale":
        current.append(two.model_copy(update={"head_sha": stale.head_sha}))
    pair = compare_ci_status(state.bundle, before, payload(*current))
    saved = export_ci_continuation(pair).encode()
    restored = load_ci_continuation(state.bundle, saved)
    rows = {row.criterion_id: row for row in requirement_reviews(restored)}
    header = rows["AC-03"]
    assert header.decision == "Accepted" and header.reported_ci == "Passed"
    assert header.recheck and "Run 77" in header.next_action and "attempt 2" in header.next_action
    assert "Run 77" not in rows["AC-02"].next_action
    html = export_ci_comparison_html(restored, group_by_requirement=True)
    assert "1 prior acceptances or verifications to recheck" in html
    assert html.split("<details>")[0].count("Run 77") == 1
    assert export_ci_continuation(restored).encode() == saved

    repaired = compare_ci_status(state.bundle, before, payload(three, one, two))
    assert not any(row.recheck for row in requirement_reviews(repaired))
    assert state.bundle.model_dump_json() == unchanged


def test_partial_attempt_loss_rechecks_only_the_missing_test_across_jobs():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    stale, independent = source.runs
    independent.outcomes = {"csv_header": "passed", "row_entitlement": "passed"}
    root = "https://github.com/constructed/export/actions/runs/77/attempts/1/job/"

    def job(name, **outcomes):
        return independent.model_copy(update={
            "run_id": f"job-{name}", "source_url": root + name, "outcomes": outcomes,
        })

    def payload(*runs):
        return source.model_copy(update={"runs": [independent, *runs]}).model_dump_json().encode()

    before = payload(job("41", csv_header="passed", category_filter="passed"))
    partial = job("41", category_filter="passed")
    header = job("42", csv_header="passed")
    current = payload(partial, header.model_copy(update={"head_sha": stale.head_sha}))
    pair = compare_ci_status(state.bundle, before, current)
    saved = export_ci_continuation(pair).encode()
    restored = load_ci_continuation(state.bundle, saved)
    notice = "Run 77 attempt 1 (job-41) no longer reports csv_header."
    for grouped in (False, True):
        html = export_ci_comparison_html(restored, group_by_requirement=grouped)
        assert notice in html.split("<details>")[0]
        assert "All mapped current tests report a pass" not in html
    rows = {row.criterion_id: row for row in requirement_reviews(restored)}
    assert rows["AC-03"].decision == "Accepted" and rows["AC-03"].reported_ci == "Passed"
    assert rows["AC-03"].recheck and notice in rows["AC-03"].next_action
    assert all(notice not in rows[cid].next_action for cid in ("AC-01", "AC-02"))
    assert export_ci_continuation(restored).encode() == saved

    complete = compare_ci_status(state.bundle, before, payload(header, partial))
    assert "All mapped current tests report a pass" in export_ci_comparison_html(complete)
    assert not any(row.recheck for row in requirement_reviews(complete))
    assert state.bundle.model_dump_json() == original


@pytest.mark.parametrize(("link", "run_id", "recheck"), [
    ("77/job/42", "job-42", True),
    ("77", "77", True),
    ("77/job/42", "77/attempts/1", False),
    ("88/job/42", "job-42", False),
])
def test_unnumbered_actions_link_cannot_confirm_a_previously_numbered_result(
    link, run_id, recheck,
):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    root = "https://github.com/constructed/export/actions/runs/"
    independent = source.runs[-1]
    independent.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}

    def payload(name, path):
        job = independent.model_copy(update={
            "run_id": name, "source_url": root + path, "outcomes": {"csv_header": "passed"},
        })
        return source.model_copy(update={"runs": [independent, job]}).model_dump_json().encode()

    before = payload("job-41", "77/attempts/1/job/41")
    pair = compare_ci_status(state.bundle, before, payload(run_id, link))
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(state.bundle, saved)
    notice = "Run 77 attempt 1 (job-41) cannot be confirmed from unnumbered links"
    rows = {row.criterion_id: row for row in requirement_reviews(reopened)}
    assert rows["AC-03"].reported_ci == "Passed" and rows["AC-03"].decision == "Accepted"
    assert rows["AC-03"].recheck is recheck
    assert (notice in rows["AC-03"].next_action) is recheck
    assert all(notice not in rows[cid].next_action for cid in ("AC-01", "AC-02"))
    for grouped in (False, True):
        report = export_ci_comparison_html(reopened, group_by_requirement=grouped)
        assert (notice in report.split("<details>")[0]) is recheck
        assert ("All mapped current tests report a pass" in report) is not recheck
    assert export_ci_continuation(reopened).encode() == saved
    assert state.bundle.model_dump_json() == original
