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


@pytest.mark.parametrize("reverse", [False, True])
def test_dispute_reference_follows_a_test_to_its_other_requirement(reverse):
    from scopeproof_core.reporting.ci_comparison import decision_ci_positions, worksheet_ci_rechecks

    state, source, *_ = ci_comparison_inputs()
    run = source.runs[-1]
    source.expected_tests = {"AC-01": ["private_test"]}
    run.outcomes = {"private_test": "skipped"}
    source.runs = [run]
    skipped = source.model_dump_json().encode()
    source.expected_tests = {"AC-02": ["unrelated", "private_test"]}
    source.runs = [
        run.model_copy(update={"run_id": outcome, "outcomes": {"private_test": outcome}})
        for outcome in ("passed", "failed")
    ]
    mixed = source.model_dump_json().encode()
    pair = compare_ci_status(state.bundle, *((mixed, skipped) if reverse else (skipped, mixed)))
    original = pair.model_dump_json()
    inputs = tuple(
        (s.manifest_sha256, s.criteria) for s in (pair.previous_snapshot, pair.current_snapshot)
    )
    trace = decision_ci_positions(pair, "AC-01", decision_event=2, historical=True)
    worksheet = worksheet_ci_rechecks("AC-01", inputs, pair.conflicting_observations())
    for text, side in (
        (trace, "input 1" if reverse else "input 2"),
        (worksheet, "the previous input" if reverse else "the current input"),
    ):
        assert f"See the disagreement in {side} · AC-02 #2" in text
        assert "No tests mapped to AC-01" in text and "Explicitly skipped" in text
        assert "private_test" not in text and "https://" not in text
    assert original == pair.model_dump_json()


def test_worksheet_checks_bind_the_ordered_inputs_and_omit_private_source_details():
    from scopeproof_core.reporting.ci_comparison import (
        WorksheetSourceChecks,
        requirement_reviews,
        worksheet_ci_rechecks,
    )
    from tests.ci_comparison_fixture import revised_job_inputs

    state, before, after = revised_job_inputs()
    pair = compare_ci_status(state.bundle, before, after)
    inputs = tuple(
        (s.manifest_sha256, s.criteria) for s in (pair.previous_snapshot, pair.current_snapshot)
    )
    sources = WorksheetSourceChecks.for_requirement(
        "AC-03", requirement_reviews(pair), pair.previous_sha256, pair.current_sha256,
    )
    text = worksheet_ci_rechecks("AC-03", inputs, sources=sources)
    assert "Changed job result" in text and "Repeated source" not in text
    for private in ("csv_header", "job 42", "original ·", "https://"):
        assert private not in text and private not in sources.model_dump_json()
    for cid, order in (("AC-01", inputs), ("AC-03", inputs[::-1]), ("AC-03", inputs[1:])):
        with pytest.raises(ValueError, match="ordered CI inputs"):
            worksheet_ci_rechecks(cid, order, sources=sources)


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


def test_grouped_conflict_labels_belong_to_each_input_and_the_selected_test():
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    stale, active = source.runs

    def payload(first, second):
        runs = [stale, *(active.model_copy(update={
            "run_id": name, "source_url": f"https://ci.example.org/{name}",
            "outcomes": {"category_filter": result, "csv_header": "passed"},
        }) for name, result in (("linux", first), ("mac", second), ("win", "skipped")))]
        return source.model_copy(update={"runs": runs}).model_dump_json().encode()

    pair = compare_ci_status(state.bundle, payload("failed", "passed"), payload("passed", "failed"))
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(state.bundle, saved)
    html = export_ci_comparison_html(reopened, group_by_requirement=True)
    section = html.split("<h3>AC-01</h3>")[1].split("</div>")[0]
    for side, first, second in (("previous", "Failed", "Passed"), ("current", "Passed", "Failed")):
        assert f'href="#{side}-run-2">linux ({first})</a>' in section
        assert f'href="#{side}-run-3">mac ({second})</a>' in section
        assert f'href="#{side}-run-4">win</a>' in section
        assert f'href="#{side}-run-1">' not in section
    assert section.count("Exact-build results conflict.") == 2
    header = html.split("<h3>AC-03</h3>")[1].split("</div>")[0]
    assert "linux (" not in header and "mac (" not in header
    assert export_ci_continuation(reopened).encode() == saved


def test_github_actions_labels_distinguish_jobs_from_report_order_after_reopening():
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    active = source.runs[-1]
    root = f"https://github.com/{source.repository}/actions/runs/91/"

    def report(name, path, outcome):
        return active.model_copy(update={
            "run_id": name, "source_url": root + path, "outcomes": {"csv_header": outcome},
        })

    source.runs = [report("linux", "attempts/1/job/41#step:2", "failed")]
    before = source.model_dump_json().encode()
    source.runs.extend([
        report("mac", "attempts/1/job/42?focus=1", "passed"),
        report("opaque", "job/43", "passed"),
    ])
    pair = compare_ci_status(state.bundle, before, source.model_dump_json().encode())
    saved = export_ci_continuation(pair).encode()
    restored = load_ci_continuation(state.bundle, saved)
    for html in (
        export_ci_status_snapshot_html(restored.current_snapshot),
        export_ci_comparison_html(restored),
        export_ci_comparison_html(restored, group_by_requirement=True),
    ):
        assert "Run 91 · Attempt 1 · Job 41" in html
        assert "Run 91 · Attempt 1 · Job 42" in html
        assert "Run 91 · Attempt absent from link · Job 43" in html
        assert "Attempt 2" not in html
        assert "Exact-build results conflict." in html
    assert "Job 41" not in export_ci_comparison_html(restored, include_summary=False)
    assert export_ci_continuation(restored).encode() == saved


def test_original_report_formats_regenerate_their_pinned_bytes():
    from scripts.prepare_owner_pilot import CURRENT_REPORT_SHA256, LEGACY_REPORT_SHA256

    value = comparison()
    for options, digest in [
        ({"include_criteria_revision": False}, LEGACY_REPORT_SHA256),
        ({"include_summary": False}, CURRENT_REPORT_SHA256),
        ({}, SUMMARY_REPORT_SHA256),
    ]:
        assert sha256(export_ci_comparison_html(value, **options).encode()).hexdigest() == digest


def test_grouped_handoff_counts_supplementary_skips_on_each_side():
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, _, source, before, _ = ci_comparison_inputs()
    stale, _, rerun = source.runs
    source.runs.append(rerun.model_copy(update={
        "run_id": "one-more", "source_url": "https://ci.example.org/more",
        "outcomes": {"csv_header": "skipped"},
    }))
    stale.outcomes["csv_header"] = "skipped"
    after = source.model_dump_json().encode()
    for left, right, side in ((before, after, "Current"), (after, before, "Previous")):
        comparison = compare_ci_status(state.bundle, left, right)
        saved = export_ci_continuation(comparison).encode()
        restored = load_ci_continuation(state.bundle, saved)
        report = export_ci_comparison_html(restored, group_by_requirement=True)
        header = report.split("<h3>AC-03</h3>")[1].split("</div>")[0]
        note = "2 other reports explicitly skipped this test on this commit."
        assert header.count(note) == 1
        sources = header.split(f"{side} · Passed</p>")[1].split("</ul>")[0]
        assert note in sources
        effective, skipped = sources.split("Also skipped in · ")
        assert ">B</a>" in effective and ">B</a>" not in skipped
        for run_id in ("B-targeted", "one-more"):
            assert f">{run_id}</a>" in skipped and f">{run_id}</a>" not in effective
        assert ">A</a>" not in skipped and skipped.count("<a ") == 2
        assert skipped.count(f'href="#{side.lower()}-run-') == 2
        assert "1 other report explicitly skipped this test" in report
        row, = [r for r in restored.test_changes() if r.test_id == "csv_header"]
        assert row.change == "unchanged" and row.previous.run_ids == row.current.run_ids == ("B",)
        assert export_ci_continuation(restored).encode() == saved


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
    needs_recheck = decision in {"accepted", "accepted_exception"}
    assert ('<nav aria-label="Decisions to recheck">' in report) == needs_recheck
    assert ('href="#requirement-AC-02"' in report) == needs_recheck
    assert "Current · Failed" in row and ">B-targeted</a>" in row
    assert "Private Reviewer" not in report and "Private notes" not in report
    assert value.bundle == bundle and not bundle.review.final_acceptance


@pytest.mark.parametrize("superseded", [False, True])
def test_passing_ci_keeps_current_change_observation_separate_from_verification(superseded):
    import json

    from scopeproof_core.reporting.ci_comparison import (
        check_ci_text,
        check_manifest_context,
        requirement_reviews,
    )
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
    from scopeproof_core.reviews.lifecycle import append_resolution, append_runtime_change_request
    from scopeproof_core.schemas.models import EvidenceLevel, HumanDecision, ResolutionEvent
    from tests.reviews.test_lifecycle import scoped_runtime_evidence
    from tests.reviews.test_runtime_evidence_level import _review_requiring

    state = _review_requiring(EvidenceLevel.E4)
    observation = scoped_runtime_evidence(
        head_sha=state.review.head_sha, result="private_result", scenario="private_scenario",
        runtime_evidence_id="private_link", reviewer="private_reviewer",
    )
    state = append_runtime_change_request(state, observation, comment="private_note")
    if superseded:
        state = append_resolution(state, ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED, comment="Other fix",
        ))
    before = state.model_dump_json()
    payload = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["export"]},
        "runs": [{"run_id": "current", "head_sha": state.review.head_sha,
                  "source_url": "https://ci.example.org/current",
                  "outcomes": {"export": "passed"}}],
    }).encode()
    pair = compare_ci_status(state.bundle, payload, payload)
    saved = export_ci_continuation(pair).encode()
    resumed = load_ci_continuation(state.bundle, saved)
    row, = requirement_reviews(resumed)
    assert row.gate_effect == "Blocking" and row.reported_ci == "Passed"
    assert not row.recheck and not row.outstanding_verification
    assert "Recorded verification level" not in row.evidence
    _, single = check_manifest_context(state.bundle, pair.current_manifest, payload, "AC-01")
    for output in (row.next_action, single, check_ci_text(pair, "AC-01")):
        if superseded:
            assert "Verify the requested change" in output
            assert "observation linked to the change request" not in output
        else:
            assert "observation linked to the change request" in output
            assert "E4 requires explicit human acceptance" in output
        assert "private_" not in output
    for grouped in (True, False):
        report = export_ci_comparison_html(resumed, group_by_requirement=grouped)
        opening = report.split("<details>")[0]
        assert "private_" not in report
        if superseded:
            assert "observation linked to the change request" not in report
        else:
            assert "AC-01" in opening and "observation linked to the change request" in opening
            assert "Passing CI cannot resolve" in opening
            assert "All mapped current tests report a pass" not in opening
    assert state.model_dump_json() == before


@pytest.mark.parametrize("kind", ["linked", "below", "unlinked", "superseded"])
def test_grouped_handoff_shows_only_current_linked_verification_despite_passing_ci(kind):
    import json

    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.resolution_events import current_resolutions
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
    from tests.reviews.test_final_acceptance_blockers import _recompute_gate
    from tests.reviews.test_runtime_evidence_level import _previous_policy_record
    from tests.saved_comparison_fixture import saved_comparison_states

    if kind == "linked":
        _, state = saved_comparison_states(decision_context=True)
    else:
        state = _previous_policy_record(accepted=kind == "below")
    if kind == "unlinked":
        state.resolution_events[0].runtime_evidence_id = None
        state.bundle.resolutions = current_resolutions(
            state.resolution_events, state.criteria_revision.number,
        )
        _recompute_gate(state)
    elif kind == "superseded":
        state = append_resolution(state, ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.ACCEPTED, comment="Private exception",
        ))
    before = state.model_dump_json()
    payload = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["export"]},
        "runs": [{"run_id": "current", "head_sha": state.review.head_sha,
                  "source_url": "https://ci.example.org/current",
                  "outcomes": {"export": "passed"}}],
    }).encode()
    pair = compare_ci_status(state.bundle, payload, payload)
    saved = export_ci_continuation(pair).encode()
    resumed = load_ci_continuation(state.bundle, saved)
    report = export_ci_comparison_html(resumed, group_by_requirement=True)
    row, = requirement_reviews(resumed)
    for html in (report, export_ci_comparison_html(resumed)):
        opening = html.split("<details>")[0]
        if kind == "below":
            assert "before recording acceptance" not in opening
            assert "revoke final acceptance first" in opening
        elif kind == "linked":
            assert "before recording acceptance" in opening
        needs_review = kind in {"below", "unlinked"}
        assert ("Verification needs review" in opening) == needs_review
        if needs_review:
            assert "All mapped current tests report a pass" not in opening
            assert "AC-01" in opening
            reason = "below the required evidence level" if kind == "below" else "no linked"
            assert reason in opening
            assert opening.index("Verification needs review") < opening.index("What to check next")
    assert row.reported_ci == "Passed" and "E1 found" in row.evidence
    assert "Passing results awaiting external verification" not in report
    assert "record the actual scenario" not in row.next_action
    assert row.recheck == (kind in {"below", "unlinked"})
    if kind == "linked":
        assert "Recorded verification level · E3" in row.evidence
        assert "below required" not in row.evidence
    elif kind == "below":
        assert "Recorded verification level · E3 (below required E4)" in row.evidence
        assert "explicit human acceptance" in row.next_action
        assert "revoke final acceptance" in row.next_action
        assert "Recorded final acceptance (unchanged): <strong>Yes</strong>" in report
    else:
        assert "Recorded verification level · E3" not in report
        if kind == "unlinked":
            assert "No linked verification" in row.evidence
    assert row.evidence in report
    runtime, = state.bundle.runtime_evidence
    for private in (runtime.reviewer, runtime.runtime_evidence_id, runtime.artifact_reference,
                    "Private exception"):
        assert private not in report
    assert export_ci_continuation(resumed).encode() == saved
    assert state.model_dump_json() == before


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


@pytest.mark.parametrize("reverse", [False, True])
def test_whole_attempt_and_job_cannot_together_confirm_recovery(reverse):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, *_ = ci_comparison_inputs()
    _accept_header(state.bundle)
    before = state.bundle.model_dump_json()
    active = source.runs[-1]

    def report(number, job=None):
        path = f"77/attempts/{number}" + (f"/job/{job}" if job else "")
        return active.model_copy(update={
            "run_id": path,
            "source_url": f"https://github.com/{source.repository}/actions/runs/{path}",
            "outcomes": dict.fromkeys(active.outcomes, "passed"),
        })

    def payload(*middle):
        runs = [report(1), *middle, report(3)]
        return source.model_copy(update={"runs": runs}).model_dump_json().encode()

    whole, job = report(2), report(2, 43)
    middle = (job, whole) if reverse else (whole, job)
    pair = compare_ci_status(state.bundle, payload(), payload(*middle))
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(state.bundle, saved)
    warning = "Run 77 attempt 2 cites both the whole attempt and individual jobs."
    html = export_ci_comparison_html(reopened, group_by_requirement=True)
    assert "The earlier gaps remain unconfirmed" in html
    assert "All mapped" not in html
    assert warning in export_ci_status_snapshot_html(reopened.current_snapshot)
    header = next(row for row in requirement_reviews(reopened) if row.criterion_id == "AC-03")
    assert header.recheck and warning in header.next_action
    assert export_ci_continuation(reopened).encode() == saved
    other = job.model_copy(update={"head_sha": "c" * 40})
    for corrected in ((whole,), (job, report(2, 44)), (whole, other)):
        resolved = compare_ci_status(state.bundle, payload(), payload(*corrected))
        assert "Earlier gap filled" in export_ci_comparison_html(resolved)
        assert not any(row.recheck for row in requirement_reviews(resolved))
    assert state.bundle.model_dump_json() == before


@pytest.mark.parametrize("retry_path", [
    "attempts/2/job/42", "job/42?check_suite_focus=true#step:3",
])
def test_one_actions_job_cannot_fill_two_attempts(retry_path):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    before = state.bundle.model_dump_json()
    root = "https://github.com/constructed/export/actions/runs/77/"
    active = source.runs[-1]

    def attempt(number, path):
        return active.model_copy(update={
            "run_id": f"77/attempts/{number}", "source_url": root + path,
            "outcomes": dict.fromkeys(active.outcomes, "passed"),
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one = attempt(1, "attempts/1/job/42")
    three = attempt(3, "attempts/3/job/44")
    previous = payload(one, three)
    current = payload(one, attempt(2, retry_path), three)
    pair = compare_ci_status(state.bundle, previous, current)
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(state.bundle, saved)
    html = export_ci_comparison_html(reopened, group_by_requirement=True)
    assert "The earlier gaps remain unconfirmed" in html
    assert "All mapped" not in html
    assert "GitHub Actions job 42" in export_ci_status_snapshot_html(reopened.current_snapshot)
    header = next(row for row in requirement_reviews(reopened) if row.criterion_id == "AC-03")
    assert header.recheck and "GitHub Actions job 42" in header.next_action
    assert export_ci_continuation(reopened).encode() == saved
    fixed = payload(one, attempt(2, retry_path.replace("job/42", "job/43")), three)
    resolved = compare_ci_status(state.bundle, previous, fixed)
    assert "Earlier gap filled" in export_ci_comparison_html(resolved)
    assert not any(row.recheck for row in requirement_reviews(resolved))
    assert state.bundle.model_dump_json() == before


@pytest.mark.parametrize(("before", "after", "warning"), [
    ("76/attempts/1/job/42", "77/job/42#step:2", True),
    ("77/attempts/2/job/42", "77/attempts/1/job/42", True),
    ("77/job/42", "77/attempts/1/job/42", False),
    ("77/attempts/1/job/42", "77/job/42?check_suite_focus=true", False),
    ("77/attempts/1/job/42", "77/attempts/1/job/43", False),
])
def test_job_coordinates_must_remain_consistent_between_handoff_inputs(before, after, warning):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, *_ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    root = f"https://github.com/{source.repository}/actions/runs/"
    active = source.runs[-1]
    active.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}

    def payload(path):
        job = active.model_copy(update={
            "run_id": "header", "source_url": root + path, "outcomes": {"csv_header": "passed"},
        })
        return source.model_copy(update={"runs": [active, job]}).model_dump_json().encode()

    pair = compare_ci_status(state.bundle, payload(before), payload(after))
    saved = export_ci_continuation(pair).encode()
    resumed = load_ci_continuation(state.bundle, saved)
    notice = "GitHub Actions job 42 has different source details across inputs"
    rows = requirement_reviews(resumed)
    assert [r.criterion_id for r in rows if r.reused_source] == (["AC-03"] if warning else [])
    assert all(row.reported_ci == "Passed" for row in rows)
    header = next(r for r in rows if r.criterion_id == "AC-03")
    assert (notice in header.next_action) == warning
    if warning:
        assert header.recheck
        assert "Previous" in header.next_action and "Current" in header.next_action
    for grouped in (False, True):
        html = export_ci_comparison_html(resumed, group_by_requirement=grouped)
        assert (notice in html) == warning
        assert ("Reports for disputed GitHub jobs" in html) == warning
        if warning:
            assert "All mapped current tests" not in html
            section = html.split("Reports for disputed GitHub jobs")[1].split("</ul>")[0]
            links = re.findall(r'href="#([^"]+)">header</a>', section)
            assert len(links) == 2 and links[0].startswith("previous-run-")
            assert links[1].startswith("current-run-")
            assert all(html.count(f'id="{ref}"') == 1 for ref in links)
            assert "AC-03" in section and "AC-01" not in section
    assert "Reports for disputed GitHub jobs" not in export_ci_comparison_html(
        resumed, include_summary=False,
    )
    assert notice not in export_ci_status_snapshot_html(resumed.current_snapshot)
    assert export_ci_continuation(resumed).encode() == saved
    assert original == state.bundle.model_dump_json()


@pytest.mark.parametrize(("old", "new", "job", "move", "expected"), [
    ("skipped", "passed", "42", False, {"AC-03"}),
    ("failed", "passed", "42", True, {"AC-03", "AC-01"}),
    ("passed", "skipped", "42", False, {"AC-03"}),
    ("skipped", "passed", "43", False, set()),
    ("passed", "passed", "42", False, set()),
])
def test_revised_results_for_one_job_follow_only_the_changed_test(old, new, job, move, expected):
    from scopeproof_core.reporting.ci_comparison import check_ci_text, requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
    from tests.ci_comparison_fixture import revised_job_inputs

    state, previous, current = revised_job_inputs(old, new, job, move=move)
    _accept_header(state.bundle)
    before = state.model_dump_json()
    saved = export_ci_continuation(compare_ci_status(state.bundle, previous, current))
    pair = load_ci_continuation(state.bundle, saved.encode())
    rows = requirement_reviews(pair)
    message = (
        "GitHub Actions job 42 reports different results across inputs · "
        f"csv_header ({old} → {new})"
    )
    assert {r.criterion_id for r in rows if message in r.next_action} == expected
    header = next(r for r in rows if r.criterion_id == "AC-03")
    assert header.recheck == bool(expected)
    assert not any(r.reused_source for r in rows)
    if not move:
        assert header.reported_ci == ("Explicitly skipped" if new == "skipped" else "Passed")
    for row in rows:
        assert (message in check_ci_text(pair, row.criterion_id)) == (row.criterion_id in expected)
    for grouped in (False, True):
        html = export_ci_comparison_html(pair, group_by_requirement=grouped)
        assert (message in html) == bool(expected)
        if expected:
            assert "All mapped current tests" not in html
    assert export_ci_continuation(pair) == saved and state.model_dump_json() == before


def test_parallel_pass_cannot_hide_rewritten_job_or_turn_subsets_into_conflicts():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest
    from tests.ci_comparison_fixture import revised_job_inputs

    state, previous, current = revised_job_inputs()
    _accept_header(state.bundle)
    original = load_ci_status_manifest(previous)
    job, = original.runs
    parallel = job.model_copy(update={
        "source_url": job.source_url.replace("job/42", "job/43"),
        "run_id": "parallel", "outcomes": {"csv_header": "passed"},
    })
    original.runs.append(parallel)

    def header():
        pair = compare_ci_status(state.bundle, original.model_dump_json().encode(), current)
        return next(r for r in requirement_reviews(pair) if r.criterion_id == "AC-03")

    row = header()
    assert row.previous_ci == row.reported_ci == "Passed"
    assert row.recheck and row.changed_job_result
    job.outcomes.pop("csv_header")
    assert not header().changed_job_result
    job.outcomes["csv_header"] = "skipped"
    job.head_sha = "c" * 40
    assert not header().changed_job_result


@pytest.mark.parametrize("old_run", ["76", "77"])
def test_shared_actions_job_across_tested_commits_flags_only_the_current_citation(old_run):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import (
        attempts_to_inspect,
        export_ci_status_snapshot_html,
    )
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, *_ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.model_dump_json()
    stale, current = source.runs
    root = f"https://github.com/{source.repository}/actions/runs/"
    stale.source_url = f"{root}{old_run}/attempts/1/job/42"
    stale.outcomes = {"csv_header": "failed"}
    current.source_url = root + "77/job/42#step:2"
    current.outcomes = {"csv_header": "passed"}
    source.runs.append(current.model_copy(update={
        "run_id": "parallel", "source_url": root + "77/attempts/1/job/43",
        "outcomes": {"category_filter": "passed", "row_entitlement": "passed"},
    }))
    data = source.model_dump_json().encode()
    saved = export_ci_continuation(compare_ci_status(state.bundle, data, data)).encode()
    pair = load_ci_continuation(state.bundle, saved)
    report, = attempts_to_inspect(pair.current_manifest, state.review.head_sha)
    assert report.run_id == current.run_id
    assert "GitHub Actions job 42" in report.warning
    for run_id, head in (("77", current.head_sha), (old_run, stale.head_sha)):
        assert f"run {run_id} at {head}" in report.warning
    for html in (
        export_ci_status_snapshot_html(pair.current_snapshot),
        export_ci_comparison_html(pair, group_by_requirement=True),
    ):
        assert report.warning in html and "All mapped" not in html
    rows = requirement_reviews(pair)
    assert all(row.reported_ci == "Passed" for row in rows)
    assert [r.criterion_id for r in rows if r.reused_source] == ["AC-03"]
    assert [r.criterion_id for r in rows if r.recheck] == ["AC-03"]
    assert export_ci_continuation(pair).encode() == saved
    # The same attribution gap can span two internally consistent files.
    parallel = source.runs[-1]
    first = source.model_copy(update={"runs": [parallel, stale]}).model_dump_json().encode()
    second = source.model_copy(update={"runs": [parallel, current]}).model_dump_json().encode()
    split = compare_ci_status(state.bundle, first, second)
    rows = requirement_reviews(split)
    assert [r.criterion_id for r in rows if r.reused_source] == ["AC-03"]
    assert any(stale.head_sha in r.next_action and current.head_sha in r.next_action for r in rows)
    stale.source_url = stale.source_url.replace("job/42", "job/44")
    fixed = compare_ci_status(state.bundle, data, source.model_dump_json().encode())
    assert not any(r.recheck or r.reused_source for r in requirement_reviews(fixed))
    assert "Previous input · " + report.warning in export_ci_comparison_html(fixed)
    assert state.model_dump_json() == original


@pytest.mark.parametrize("segment", ["..", "%2e%2e", ".%2E"])
def test_relative_source_cannot_fill_an_attempt_even_after_reopening(segment):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    root = f"https://github.com/{source.repository}/actions/runs/77/attempts/"

    def job(number, suffix):
        return source.runs[-1].model_copy(update={
            "run_id": f"77/attempts/{number}", "source_url": root + f"{number}/{suffix}",
            "outcomes": dict.fromkeys(source.runs[-1].outcomes, "passed"),
        })

    source.runs = [job(1, "job/42"), job(3, "job/44")]
    previous = source.model_dump_json().encode()
    source.runs.insert(1, job(2, f"{segment}/1/job/42"))
    current = source.model_dump_json().encode()
    saved = export_ci_continuation(compare_ci_status(state.bundle, previous, current)).encode()
    pair = load_ci_continuation(state.bundle, saved)
    assert pair.current_payload == current and export_ci_continuation(pair).encode() == saved
    notice = "Use a direct source link for 77/attempts/2"
    for html in (
        export_ci_status_snapshot_html(pair.current_snapshot),
        export_ci_comparison_html(pair, group_by_requirement=True),
    ):
        assert notice in html
        assert "Earlier gap filled" not in html and "All mapped current tests" not in html
        assert "Run 77 · Attempt 2" not in html
        assert "Run 77 is missing attempt 2" in html
    header = next(row for row in requirement_reviews(pair) if row.criterion_id == "AC-03")
    assert header.recheck and notice in header.next_action
    source.runs[1] = job(2, "job/43")
    direct = source.model_dump_json().encode()
    recovered = compare_ci_status(state.bundle, previous, direct)
    assert "Earlier gap filled" in export_ci_comparison_html(recovered)
    # Replacing an ambiguous original cannot prove which job that earlier link cited.
    replaced = compare_ci_status(state.bundle, current, direct)
    assert "The earlier gaps remain unconfirmed" in export_ci_comparison_html(replaced)
    assert state.bundle.model_dump_json() == original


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
    assert 'href="#verification-AC-01"' not in html
    assert 'href="#verification-AC-02"' in html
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
    ("other_skip", "Skipped only on a different commit"),
    ("omitted", "No result supplied"),
])
def test_missing_retest_preserves_earlier_failure_and_cites_both_inputs(mode, reason):
    state, current, _, before, _ = ci_comparison_inputs()
    old, active = current.runs
    active.outcomes = {"row_entitlement": "passed", "csv_header": "passed"}
    if mode == "other_skip":
        old.outcomes = {"category_filter": "skipped"}
    elif mode != "different_commit":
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
    if mode in {"other_skip", "different_commit"}:
        assert f'href="#current-run-1">{old.run_id}</a>' in section
    if mode == "other_skip":
        assert gaps[0].current.status == "unknown" and not gaps[0].current.run_ids
        assert 'href="#current-run-2">' not in section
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
    from scopeproof_core.reporting.ci_comparison import note_result_warnings, requirement_reviews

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
    assert rows["AC-03"].previous_ci == "Failed"
    assert rows["AC-03"].test_changes == "category_filter · Failed → Not mapped"
    assert "Not mapped" not in rows["AC-01"].test_changes
    assert "Review the removal" not in rows["AC-01"].next_action
    assert "Review removed test mappings for AC-03." in note_result_warnings(pair)
    assert "category_filter" not in " ".join(note_result_warnings(pair))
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
    assert "Review removed test mappings" not in " ".join(note_result_warnings(reverse))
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


def test_skipped_workflow_keeps_its_own_history_despite_an_independent_pass():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, manifest, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    stale, passing = manifest.runs
    passing.outcomes = {"category_filter": "passed", "row_entitlement": "passed",
                        "csv_header": "passed"}

    def payload(*reports):
        runs = [passing, *reports]
        return manifest.model_copy(update={"runs": runs}).model_dump_json().encode()

    skipped = passing.model_copy(update={
        "run_id": "71/attempts/2", "source_url": "https://ci.example.org/second",
        "outcomes": {"csv_header": "skipped"},
    })
    first = skipped.model_copy(update={
        "run_id": "71/attempts/1", "source_url": "https://ci.example.org/first",
    })
    stale_skip = skipped.model_copy(update={"head_sha": stale.head_sha})
    notice = "Run 71 is missing attempt 1 for this commit."

    def check(previous, current, expected=None):
        pair = compare_ci_status(state.bundle, previous, current)
        saved = export_ci_continuation(pair).encode()
        reopened = load_ci_continuation(state.bundle, saved)
        rows = {row.criterion_id: row for row in requirement_reviews(reopened)}
        assert rows["AC-03"].reported_ci == "Passed"
        assert rows["AC-03"].recheck is bool(expected)
        assert [key for key, row in rows.items() if row.incomplete_history] == (
            ["AC-03"] if expected else []
        )
        if expected:
            assert expected in rows["AC-03"].next_action
            html = export_ci_comparison_html(reopened, group_by_requirement=True)
            assert expected in html.split("<h3>AC-03</h3>")[1]
        assert export_ci_continuation(reopened).encode() == saved
        assert state.bundle.model_dump_json() == original

    check(payload(), payload(skipped), notice)
    check(payload(skipped), payload(), f"Previous · {notice}")
    check(payload(skipped), payload(first, skipped))
    check(payload(), payload(stale_skip))


@pytest.mark.parametrize("missing_test", [False, True])
def test_undecided_conflict_keeps_independent_attempt_warnings(missing_test):
    from scopeproof_core.reporting.ci_comparison import (
        manifest_requirement_reviews,
        requirement_reviews,
    )
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses

    state, manifest, *_ = ci_comparison_inputs()
    original = state.model_dump_json()
    other = manifest.runs[-1]
    other.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}
    first = other.model_copy(update={
        "run_id": "71/attempts/1", "source_url": "https://ci.example.org/71/shared",
        "outcomes": {"csv_header": "passed"},
    })
    manifest.runs = [other, first]
    before = manifest.model_dump_json().encode()
    manifest.runs.append(first.model_copy(update={
        "run_id": "71/attempts/3", "outcomes": {"csv_header": "failed"},
    }))
    if missing_test:
        manifest.expected_tests["AC-03"].append("header_encoding")
    current = manifest.model_dump_json().encode()
    statuses = criterion_ci_statuses(state.bundle, manifest)
    pair = compare_ci_status(state.bundle, before, current)
    for rows in (
        manifest_requirement_reviews(state.bundle, manifest, statuses),
        requirement_reviews(pair),
    ):
        header, = [row for row in rows if row.criterion_id == "AC-03"]
        assert header.awaiting and not header.recheck and header.reported_ci == "Unknown"
        assert header.incomplete_history and header.reused_source
        assert "Reconcile conflicting results" in header.next_action
        assert "Run 71 is missing attempt 2" in header.next_action
        assert "Run 71 reuses a source link for attempts 1, 3" in header.next_action
        assert ("Obtain the missing" in header.next_action) == missing_test
        assert all("Run 71" not in row.next_action for row in rows if row != header)
    html = export_ci_comparison_html(pair, group_by_requirement=True)
    assert header.next_action in html.split("<h3>AC-03</h3>")[1]
    assert state.model_dump_json() == original
    assert manifest.model_dump_json().encode() == current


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
    "equivalent_source",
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
    elif case == "equivalent_source":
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


@pytest.mark.parametrize(("middle", "complete", "unsupported"), [
    ("https://www.github.com:443/constructed/export/actions/runs/77/attempts/2", True, False),
    ("https://github.com/constructed/export/actions/runs/77/attempts/2/?q=%2F#x://2", True, False),
    ("https://github.com//constructed/export/actions/runs/77/attempts/2", False, True),
    ("https://github.com/constructed/export/actions/runs/77/attempts/2//", False, True),
    ("https://github.com/constructed/export/actions/runs/77%2fattempts%2F2", False, True),
    ("https://github.com/constructed/export/actions/runs/77/attempts/2%2Fjob%2f43", False, True),
    ("https://github.com:8443/constructed/export/actions/runs/77/attempts/2", False, True),
    ("https://github.com/constructed/export/issues/2", False, True),
    ("https://ci.example.org/reports/2", False, False),
    ("https://github.com/constructed/export/actions/runs/77/job/43?x=1#step:2", True, False),
    ("https://github.com/constructed/export/actions/runs/77/artifacts/123", False, True),
    ("https://github.com/constructed/export/actions/runs/77/job/not-a-number", False, True),
    ("https://github.com/constructed/export/actions/runs/77/job/0", False, True),
    ("https://github.com/constructed/export/actions/runs/77/attempts/2/job/43/logs", False, True),
])
def test_only_the_same_ci_origin_and_workflow_can_complete_a_history(middle, complete, unsupported):
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, _, _, _ = ci_comparison_inputs()
    active = source.runs[-1]

    def attempt(number):
        return active.model_copy(update={
            "run_id": f"77/attempts/{number}",
            "source_url": f"https://github.com/constructed/export/actions/runs/77/attempts/{number}",
            "outcomes": dict.fromkeys(active.outcomes, "passed"),
        })

    one, two, three = (attempt(n) for n in (1, 2, 3))
    two.source_url = middle
    source.runs = [one, three]
    previous = source.model_dump_json().encode()
    source.runs.insert(1, two)
    pair = compare_ci_status(state.bundle, previous, source.model_dump_json().encode())
    saved = export_ci_continuation(pair).encode()
    resumed = load_ci_continuation(state.bundle, saved)
    assert export_ci_continuation(resumed).encode() == saved
    for grouped in (True, False):
        html = export_ci_comparison_html(resumed, group_by_requirement=grouped)
        assert ("Earlier gap filled" in html) == complete
        assert ("All mapped current tests report a pass" in html) == complete
        if not complete:
            assert "Current · Run 77 is missing attempt 2 for this commit." in html
            if unsupported:
                notice = "Use a direct GitHub Actions run, attempt or job link for 77/attempts/2"
                assert notice in html
                assert "Current · Run 77 is missing attempt 1 for this commit." not in html
            else:
                assert "Current · Run 77 is missing attempt 1 for this commit." in html


@pytest.mark.parametrize("label", [
    "77/attempts/2/job/41", "76/attempts/2/job/42", "77/attempts/1/job/42",
])
def test_edited_job_label_cannot_complete_an_attempt_history(label):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
    from scopeproof_core.reviews.ci_preparation import SuppliedAttempt, prepare_ci_inputs

    state, source, *_ = ci_comparison_inputs()
    _accept_header(state.bundle)
    before = state.model_dump_json()
    active = source.runs[-1]
    root = f"https://github.com/{source.repository}/actions/runs/"

    def job(number):
        name = f"77/attempts/{number}/job/{40 + number}"
        return active.model_copy(update={
            "run_id": name, "source_url": root + name,
            "outcomes": dict.fromkeys(active.outcomes, "passed"),
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one, two, three = (job(n) for n in (1, 2, 3))
    previous = payload(one, three)
    valid = compare_ci_status(state.bundle, previous, payload(one, two, three))
    assert "Earlier gap filled" in export_ci_comparison_html(valid)
    two.run_id = label
    with pytest.raises(ValueError, match="does not match report"):
        prepare_ci_inputs(
            state.bundle, SuppliedAttempt(payload=payload(two)), None,
            expected_tests=source.expected_tests,
        )
    pair = compare_ci_status(state.bundle, previous, payload(one, two, three))
    saved = export_ci_continuation(pair).encode()
    pair = load_ci_continuation(state.bundle, saved)
    for html in (export_ci_status_snapshot_html(pair.current_snapshot),
                 export_ci_comparison_html(pair, group_by_requirement=True)):
        assert "does not match report " + label in html
        assert "missing attempt 2" in html and "Earlier gap filled" not in html
        assert "All mapped" not in html
    assert any(row.recheck for row in requirement_reviews(pair))
    assert export_ci_continuation(pair).encode() == saved
    assert state.model_dump_json() == before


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


def test_opaque_source_aliases_cannot_hide_repeated_citations():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reporting.ci_snapshot import (
        attempts_to_inspect,
        export_ci_status_snapshot_html,
    )

    state, source, *_ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    stale, other = source.runs
    other.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}
    first = other.model_copy(update={
        "run_id": "linux", "source_url": "https://ci.example.org/reports/shared",
        "outcomes": {"csv_header": "passed"},
    })
    stale.source_url = first.source_url
    source.runs = [other, first, stale]
    before = source.model_dump_json().encode()
    retry = first.model_copy(update={
        "run_id": "retry", "source_url": "https://CI.example.org:443/reports/shared",
    })
    source.runs.append(retry)
    pair = compare_ci_status(state.bundle, before, source.model_dump_json().encode())
    notice = "Reports linux, retry cite the same source link."
    checks = attempts_to_inspect(pair.current_manifest, state.review.head_sha)
    assert {item.run_id for item in checks} == {"linux", "retry"}
    for html in (
        export_ci_status_snapshot_html(pair.current_snapshot),
        export_ci_comparison_html(pair, group_by_requirement=True),
    ):
        assert notice in html and "All mapped" not in html
        assert "is missing attempt" not in html
    flagged, = [row for row in requirement_reviews(pair) if row.recheck]
    assert flagged.criterion_id == "AC-03" and flagged.reported_ci == "Passed"
    assert flagged.reused_source and notice in flagged.next_action
    retry.source_url += "?report=2"
    fixed = compare_ci_status(state.bundle, before, source.model_dump_json().encode())
    assert not any(row.recheck for row in requirement_reviews(fixed))
    assert state.bundle.model_dump_json() == original


def test_decision_trace_marks_conflicting_job_sources_using_each_inputs_own_mappings():
    from scopeproof_core.reporting.ci_comparison import decision_ci_positions
    from tests.ci_comparison_fixture import job_check_inputs

    state, previous, current, *_ = job_check_inputs()
    pair = compare_ci_status(state.bundle, previous, current)
    original = pair.model_dump_json()
    for criterion, expected in (("AC-01", 0), ("AC-03", 2)):
        trace = decision_ci_positions(pair, criterion, decision_event=2, historical=True)
        assert trace.count("Check source attribution · Report row #1") == expected
        assert "job/42" not in trace and "csv_header" not in trace
    assert original == pair.model_dump_json()


def test_distinct_current_links_retain_prior_source_context_only_where_cited():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation

    state, source, *_ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    active = source.runs[-1]
    active.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}
    one = active.model_copy(update={
        "run_id": "77/attempts/1", "source_url": "https://ci.example.org/77/1",
        "outcomes": {"csv_header": "passed"},
    })
    two = one.model_copy(update={"run_id": "77/attempts/2"})
    source.runs = [active, one, two]
    previous = source.model_dump_json().encode()
    two.source_url = "https://ci.example.org/77/2"
    current = source.model_dump_json().encode()
    pair = compare_ci_status(state.bundle, previous, current)
    saved = export_ci_continuation(pair).encode()
    reopened = load_ci_continuation(state.bundle, saved)
    notice = "Previous input · Run 77 reuses a source link for attempts 1, 2."
    rows = requirement_reviews(reopened)
    assert [row.criterion_id for row in rows if notice in row.next_action] == ["AC-03"]
    assert not any(row.recheck or row.reused_source for row in rows)
    assert [row.criterion_id for row in rows if row.previous_source_warning] == ["AC-03"]
    for grouped in (False, True):
        html = export_ci_comparison_html(reopened, group_by_requirement=grouped)
        assert notice in html.split("<details>")[0]
        assert "All mapped current tests report a pass" in html
        assert "Supply a distinct source link" not in html
        if grouped:
            assert notice in html.split("<h3>AC-03</h3>")[1]
    same = compare_ci_status(state.bundle, previous, previous)
    assert notice not in export_ci_comparison_html(same)
    assert any(row.reused_source and row.recheck for row in requirement_reviews(same))
    assert not any(row.previous_source_warning for row in requirement_reviews(same))
    assert export_ci_continuation(reopened).encode() == saved
    assert state.bundle.model_dump_json() == original


@pytest.mark.parametrize("host", ["ci.example.org", "CI.EXAMPLE.ORG", "ci.example.org:443"])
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
        "run_id": "77/attempts/2", "source_url": f"https://{host}/77/1",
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


@pytest.mark.parametrize(("prior", "latest"), [("", ""), ("attempts/1/", ""), ("", "attempts/1/")])
def test_same_job_with_an_unnumbered_link_loses_one_observation(prior, latest):
    from scopeproof_core.reporting.ci_comparison import decision_ci_positions, requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
    from scopeproof_core.reviews.ci_history import missing_attempt_results

    state, source, *_ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    independent = source.runs[-1]
    independent.outcomes = dict.fromkeys(independent.outcomes, "passed")
    root = "https://github.com/constructed/export/actions/runs/77/"
    job = independent.model_copy(update={
        "run_id": "prior-job", "source_url": root + prior + "job/41#step:1",
        "outcomes": {"csv_header": "passed", "category_filter": "passed"},
    })
    partial = job.model_copy(update={
        "run_id": "replacement", "source_url": root + latest + "job/41#step:2",
        "outcomes": {"category_filter": "passed"},
    })

    def payload(*runs):
        return source.model_copy(update={"runs": [independent, *runs]}).model_dump_json().encode()

    before = payload(job)
    pair = compare_ci_status(state.bundle, before, payload(partial))
    saved = export_ci_continuation(pair).encode()
    restored = load_ci_continuation(state.bundle, saved)
    rows = {row.criterion_id: row for row in requirement_reviews(restored)}
    header = rows["AC-03"]
    assert header.decision == "Accepted" and header.reported_ci == "Passed"
    assert header.recheck and header.incomplete_history and header.lost_report_rows == (2,)
    notice = "Run 77 job 41 (prior-job) no longer reports csv_header."
    assert notice in header.next_action
    assert not any(rows[cid].incomplete_history for cid in ("AC-01", "AC-02"))
    trace = decision_ci_positions(restored, "AC-03", decision_event=1, historical=True)
    assert "Check previous report row #2" in trace and "csv_header" not in trace
    for grouped in (False, True):
        html = export_ci_comparison_html(restored, group_by_requirement=grouped)
        assert notice in html and "All mapped current tests report a pass" not in html

    def losses(*jobs):
        current = compare_ci_status(state.bundle, before, payload(*jobs)).current_manifest
        return missing_attempt_results(pair.previous_manifest, current, state.review.head_sha)

    assert not losses(partial.model_copy(update={"outcomes": job.outcomes}))
    assert not losses(partial.model_copy(update={"source_url": root + latest + "job/42"}))
    assert not losses(partial.model_copy(update={"head_sha": "c" * 40}))
    duplicate = partial.model_copy(update={"run_id": "duplicate"})
    assert not losses(partial, duplicate)
    sibling = job.model_copy(update={
        "source_url": root + "attempts/1/job/42", "run_id": "parallel",
    })
    lost, = losses(partial, sibling)
    assert lost.notice == notice and lost.missing_tests == {"csv_header"}
    assert export_ci_continuation(restored).encode() == saved
    assert state.bundle.model_dump_json() == original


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


@pytest.mark.parametrize("original_outcome", ["passed", "failed"])
def test_replaced_execution_with_only_skips_rechecks_its_own_requirement(original_outcome):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
    from scopeproof_core.reviews.ci_history import missing_attempt_results

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    original = state.bundle.model_dump_json()
    stale, independent = source.runs
    independent.outcomes = dict.fromkeys(independent.outcomes, "passed")
    root = "https://github.com/constructed/export/actions/runs/77/attempts/1/job/"

    def job(name, **outcomes):
        return independent.model_copy(update={
            "run_id": f"job-{name}", "source_url": root + name, "outcomes": outcomes,
        })

    def payload(*runs):
        return source.model_copy(update={"runs": [independent, *runs]}).model_dump_json().encode()

    before = payload(job("41", csv_header=original_outcome, category_filter="passed"))
    skip = job("41", csv_header="skipped", category_filter="passed")
    restored_job = job("42", csv_header=original_outcome)
    after = payload(skip, restored_job.model_copy(update={"head_sha": stale.head_sha}))
    pair = compare_ci_status(state.bundle, before, after)
    saved = export_ci_continuation(pair).encode()
    restored = load_ci_continuation(state.bundle, saved)
    notice = "Run 77 attempt 1 (job-41) now reports only a skip for csv_header."
    rows = {row.criterion_id: row for row in requirement_reviews(restored)}
    header = rows["AC-03"]
    assert header.reported_ci == "Passed" and header.decision == "Accepted"
    assert header.recheck and header.incomplete_history and notice in header.next_action
    if original_outcome == "passed":
        assert header.previous_ci == header.reported_ci
        assert header.test_changes == "Effective results and mappings unchanged."

    assert all(not rows[cid].incomplete_history for cid in ("AC-01", "AC-02"))
    for grouped in (False, True):
        html = export_ci_comparison_html(restored, group_by_requirement=grouped)
        assert notice in html.split("<details>")[0]
        assert "All mapped current tests report a pass" not in html
    assert export_ci_continuation(restored).encode() == saved

    def losses(current):
        return missing_attempt_results(
            pair.previous_manifest, current.current_manifest, state.review.head_sha,
        )

    # A split report can retain the execution under another job on the same attempt.
    assert not losses(compare_ci_status(state.bundle, before, payload(restored_job, skip)))
    mixed = compare_ci_status(state.bundle, before, payload(job("41", csv_header="skipped")))
    by_test = {loss.missing_tests: loss.notice for loss in losses(mixed)}
    assert by_test == {
        frozenset({"csv_header"}): notice,
        frozenset({"category_filter"}): (
            "Run 77 attempt 1 (job-41) no longer reports category_filter."
        ),
    }
    assert state.bundle.model_dump_json() == original


def test_recheck_distinguishes_missing_results_from_conflicting_reports():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews

    state, source, _, _, _ = ci_comparison_inputs()
    _accept_header(state.bundle)
    run = source.runs[-1]
    run.outcomes.pop("csv_header")
    source.runs = [run]
    previous = source.model_dump_json().encode()
    for name, outcome in [("new-pass", "passed"), ("new-fail", "failed")]:
        source.runs.append(run.model_copy(update={
            "run_id": name, "source_url": f"https://ci.example.org/{name}",
            "outcomes": {"csv_header": outcome},
        }))
    pair = compare_ci_status(state.bundle, previous, source.model_dump_json().encode())
    header, = [row for row in requirement_reviews(pair) if row.recheck]
    assert header.previous_ci == header.reported_ci == "Unknown"
    assert header.test_changes == "csv_header · Missing result → Conflicting results"
    assert header.test_changes in export_ci_comparison_html(pair, group_by_requirement=True)


def test_recheck_navigation_keeps_exceptions_visible_for_a_replaced_failure():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent

    state, current, _, before, _ = ci_comparison_inputs()
    for cid in ("AC-01", "AC-03"):
        state = append_resolution(state, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Local exception note", reviewer="Private reviewer",
        ))
    original = state.model_dump_json()
    active = current.runs[-1]
    active.outcomes = dict.fromkeys(active.outcomes, "passed")
    active.run_id = "replacement"
    active.source_url = "https://ci.example.org/replacement"
    after = current.model_dump_json().encode()
    pair = compare_ci_status(state.bundle, before, after)
    flagged, = [row for row in requirement_reviews(pair) if row.recheck]
    assert flagged.criterion_id == "AC-01" and flagged.reported_ci == "Passed"
    assert "Reconcile conflicting results" in flagged.next_action
    assert flagged.previous_ci == "Failed"
    assert flagged.test_changes == "category_filter · Failed → Passed"
    report = export_ci_comparison_html(pair, group_by_requirement=True)
    assert "Previous input · Failed → Current input · Passed" in report
    assert flagged.test_changes in report
    links = report.split('<nav aria-label="Decisions to recheck">')[1].split("</nav>")[0]
    assert re.findall(r'href="#requirement-([^"]+)"', links) == ["AC-01"]
    assert "Accepted exception" in links
    assert "Private reviewer" not in report and "Local exception note" not in report
    clean = compare_ci_status(state.bundle, after, after)
    assert not any(r.recheck for r in requirement_reviews(clean))
    assert "Decisions to recheck" not in export_ci_comparison_html(clean, group_by_requirement=True)
    assert state.model_dump_json() == original


def test_job_from_another_workflow_cannot_clear_an_acceptance_recheck():
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
    from tests.ci_comparison_fixture import disputed_retry_inputs

    state, previous, current, corrected = disputed_retry_inputs()
    _accept_header(state.bundle)
    before = state.bundle.model_dump_json()
    saved = export_ci_continuation(compare_ci_status(state.bundle, previous, current))
    resumed = load_ci_continuation(state.bundle, saved.encode())
    rows = {r.criterion_id: r for r in requirement_reviews(resumed)}
    assert rows["AC-01"].reused_source
    assert rows["AC-03"].reported_ci == "Passed"
    assert rows["AC-03"].incomplete_history and rows["AC-03"].recheck
    assert not rows["AC-02"].incomplete_history
    for grouped in (False, True):
        html = export_ci_comparison_html(resumed, group_by_requirement=grouped)
        assert "The earlier gaps remain unconfirmed" in html
        assert "Earlier gap filled" not in html
    fixed = compare_ci_status(state.bundle, previous, corrected)
    assert "Earlier gap filled" in export_ci_comparison_html(fixed)
    assert not any(r.recheck for r in requirement_reviews(fixed))
    assert export_ci_continuation(resumed) == saved and state.bundle.model_dump_json() == before


@pytest.mark.parametrize("level", ["E2", "E3", "E4"])
def test_passing_ci_points_to_the_remaining_verification_for_this_commit(level):
    import json

    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.schemas.models import EvidenceLevel
    from tests.reporting.test_ci_snapshot import _run
    from tests.reviews.test_runtime_evidence_level import _review_requiring

    state = _review_requiring(EvidenceLevel(level))
    before = state.model_dump_json()
    payload = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["export"]},
        "runs": [_run("current", state.review.head_sha, export="passed")],
    }).encode()
    comparison = compare_ci_status(state.bundle, payload, payload)
    row, = requirement_reviews(comparison)
    report = export_ci_comparison_html(comparison, group_by_requirement=True)
    assert row.awaiting and not row.recheck and row.next_action in report
    external = level in ("E3", "E4")
    assert ("Passing results awaiting external verification" in report) == external
    assert ('href="#verification-AC-01"' in report) == external
    assert report.count('id="verification-AC-01"') == int(external)
    assert ("record the actual scenario, environment, observed result and artifact reference "
            "for this commit" in row.next_action) == external
    assert ("explicit human acceptance" in row.next_action) == (level == "E4")
    assert state.model_dump_json() == before


def test_job_source_summary_tracks_each_inputs_criteria_and_other_commits():
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest
    from tests.ci_comparison_fixture import disputed_retry_inputs

    state, previous, current, _ = disputed_retry_inputs()

    first = load_ci_status_manifest(previous)
    first.runs[1].head_sha = "c" * 40
    first.runs[1].run_id = "older-filter"
    first.expected_tests["AC-02"].append("category_filter")
    pair = compare_ci_status(state.bundle, first.model_dump_json().encode(), current)
    report = export_ci_comparison_html(pair)
    items = report.split("Reports for disputed GitHub jobs")[1].split("</ul>")[0].split("<li>")
    assert len(items) == 3
    assert "older-filter" in items[1] and "Other commit" in items[1] and "AC-01, AC-02" in items[1]
    assert "report-42" in items[2] and "Reviewed commit" in items[2] and "AC-01" in items[2]
    assert "AC-02" not in items[2] and "AC-03" not in "".join(items)


@pytest.mark.parametrize(("first", "second", "warning"), [
    (b'<testcase name="private"/>', b'<testcase name="other"><failure/></testcase>',
     "Failures 1"),
    (b'<testcase name="private"/>', b'<testcase name="other"><error/></testcase>', "Errors 1"),
    (b'<testcase name="private"/>', b'<testcase name="other"><skipped/></testcase>', "Skipped 1"),
    (b'<testcase name="private"/>', b'<testcase name="other" assertions="0"/>',
     "zero assertions"),
    (b'<testcase name="private"><failure/></testcase>', b'<testcase name="private"/>',
     "repeated label"),
    (b'<testcase name="private"/>', b'<testcase name="other"/>', "declared totals differ"),
    (b'<testcase name="private"/>', b'<testcase name="other" assertions="0"/>', "case unknown"),
])
def test_saved_junit_recheck_follows_effective_links_despite_passing_ci(first, second, warning):
    from scopeproof_core.reporting.ci_comparison import (
        manifest_requirement_reviews,
        requirement_reviews,
    )
    from scopeproof_core.reviews.ci_status import (
        CIStatusManifest,
        CIStatusRun,
        criterion_ci_statuses,
    )
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import (
        HumanDecision,
        ResolutionEvent,
        normalized_criteria_sha256,
    )
    from tests.reporting.test_junit_correction import (
        CASE2,
        IMPORT_ID,
        correct,
        correction_state,
        mappings,
    )
    from tests.reviews.test_junit_audit_comparison import _withdraw

    totals = b' tests="9"' if warning == "declared totals differ" else b""
    state = correction_state(b"<testsuite" + totals + b' name="internal">'
                             + first + second + b"</testsuite>")
    if warning == "case unknown":
        legacy = state.model_dump()
        saved_cases = legacy["bundle"]["junit_evidence_imports"][0]["test_cases"]
        saved_cases[1].pop("zero_assertions_reported")
        state = type(state).model_validate(legacy)
    for criterion in state.bundle.criteria:
        state = append_resolution(state, ResolutionEvent(
            criterion_id=criterion.criterion_id, decision=HumanDecision.ACCEPTED,
            comment="Private rationale",
        ))
    state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    expected = {c.criterion_id: [f"check-{i}"] for i, c in enumerate(state.bundle.criteria)}
    manifest = CIStatusManifest(
        schema_version="criterion-ci-status-v1", repository=state.review.repository,
        pr_number=state.review.pr_number,
        criteria_sha256=normalized_criteria_sha256(state.bundle.criteria),
        expected_tests=expected, runs=[CIStatusRun(
            run_id="fresh", head_sha=state.review.head_sha, source_url="https://example.org/run",
            outcomes={ids[0]: "passed" for ids in expected.values()},
        )],
    )
    data = manifest.model_dump_json().encode()
    for saved, target in (
        (correct(state, mappings(("AC-02", [CASE2]))), "AC-02"),
        (correct(state, mappings(("AC-03", [CASE2]))), "AC-03"),
        (_withdraw(state), None),
    ):
        bundle = saved.bundle
        before = bundle.model_dump_json()
        pair = compare_ci_status(bundle, data, data)
        single = manifest_requirement_reviews(
            bundle, manifest, criterion_ci_statuses(bundle, manifest),
        )
        for rows in (single, requirement_reviews(pair)):
            assert [r.criterion_id for r in rows if r.recheck] == ([target] if target else [])
            for row in rows:
                assert row.reported_ci == "Passed"
                if row.criterion_id == target:
                    assert "Saved JUnit · report 1" in row.next_action
                    assert warning in row.next_action
                    assert "separately" in row.next_action
                else:
                    assert "Saved JUnit" not in row.next_action
        html = export_ci_comparison_html(pair, group_by_requirement=True)
        assert ("Decisions to recheck" in html) == bool(target)
        assert (warning in html) == bool(target)
        for private in ("private", "Private rationale", IMPORT_ID, "JUnit actor"):
            assert private not in html
        assert bundle.model_dump_json() == before and bundle.review.final_acceptance
        assert bundle.gate == state.bundle.gate


def test_passing_results_cannot_conceal_a_recorded_finding_contradiction():
    from scopeproof_core.reporting.ci_comparison import (
        manifest_requirement_reviews,
        requirement_reviews,
    )
    from scopeproof_core.reviews.ci_status import criterion_ci_statuses

    state, source, _, _, _ = ci_comparison_inputs()
    bundle = state.bundle
    _accept_header(bundle)
    source.runs = [source.runs[-1]]
    source.runs[0].outcomes = {t: "passed" for ids in source.expected_tests.values() for t in ids}
    payload = source.model_dump_json().encode()
    baseline = requirement_reviews(compare_ci_status(bundle, payload, payload))
    assert not any(row.recheck for row in baseline)
    item = next(f for f in bundle.findings if f.criterion_id == "AC-03")
    item.contradictions = ["Private contradictory observation", "Private second detail"]
    original = bundle.model_dump_json()
    pair = compare_ci_status(bundle, payload, payload)
    single = manifest_requirement_reviews(bundle, source, criterion_ci_statuses(bundle, source))
    for rows in (single, requirement_reviews(pair)):
        warned, = [row for row in rows if row.recheck]
        assert warned.criterion_id == "AC-03" and warned.reported_ci == "Passed"
        assert "2 recorded contradictions" in warned.evidence
        assert "Review the recorded contradictions" in warned.next_action
        assert "Private" not in warned.model_dump_json()
        assert all("contradiction" not in row.evidence for row in rows if not row.recheck)
    grouped = export_ci_comparison_html(pair, group_by_requirement=True)
    assert "2 recorded contradictions" in grouped and "Decisions to recheck" in grouped
    assert "Private" not in grouped
    assert bundle.model_dump_json() == original
