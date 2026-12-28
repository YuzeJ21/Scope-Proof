"""Constructed requirements and saved source only. No runner or model calls."""

import pytest

from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.reviews.lifecycle import append_external_verification
from scopeproof_core.schemas.models import (
    CriterionType,
    EvidenceLevel,
    EvidenceType,
    HumanDecision,
    IngestionState,
    normalized_criteria_sha256,
)
from scopeproof_core.verification.plan import verification_plan
from scopeproof_core.verification.service import build_findings
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.reviews.test_final_acceptance_blockers import _resolve_criterion
from tests.reviews.test_lifecycle import linked_manual_event, scoped_runtime_evidence
from tests.reviews.test_runtime_evidence_level import _previous_policy_record, _review_requiring


def _fixture(
    kind=CriterionType.PERMISSION, *, test=False, text="Do not allow export above 10 items.",
):
    bundle = _review_requiring(EvidenceLevel.E4).bundle
    criterion = bundle.criteria[0]
    criterion.criterion_type = kind
    criterion.text = text
    provenance = bundle.review.criteria_source_provenance
    bundle.review.criteria_source_provenance = provenance.model_copy(update={
        "normalized_criteria_sha256": normalized_criteria_sha256(bundle.criteria),
    })
    if test:
        candidate = bundle.evidence[0].model_copy(update={
            "evidence_id": "EV-check", "evidence_type": EvidenceType.TEST,
            "evidence_level": EvidenceLevel.E2, "excerpt": "PRIVATE_TEST_CONTENT",
        })
        bundle.evidence.append(candidate)
    _refresh(bundle)
    return bundle


def _refresh(bundle):
    bundle.findings = build_findings(
        bundle.criteria, bundle.evidence, bundle.review.ingestion_state,
    )
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, bundle.resolutions, bundle.evidence,
    )


@pytest.mark.parametrize("test", [True, False])
def test_check_preserves_exact_wording_and_never_equates_source_with_execution(test):
    bundle = _fixture(test=test)
    before = bundle.model_dump_json()
    plan = verification_plan(bundle, "AC-01")
    assert plan.requirement == "Do not allow export above 10 items."
    assert plan.head_sha == bundle.review.head_sha
    assert plan.revision == 1 and plan.level == EvidenceLevel.E4
    text = plan.text()
    assert "allowed" in text and "denied" in text and "explicit human acceptance" in text
    assert "EV-AC-01" in text and "src/export.py" in text
    assert "Evidence at required level E4" in text
    assert "No check has been run by ScopeProof" in text
    assert "PRIVATE_TEST_CONTENT" not in plan.model_dump_json()
    assert ("EV-check" in text) is test
    assert ("No cited test source" in text) is not test
    assert bundle.model_dump_json() == before


@pytest.mark.parametrize(("kind", "hint"), [
    (CriterionType.ERROR_STATE, "trigger"), (CriterionType.NON_FUNCTIONAL, "threshold"),
    (CriterionType.ANALYTICS, "event"), (CriterionType.BEHAVIOR, "observable"),
    (CriterionType.MIGRATION, "before and after"), (CriterionType.DOCUMENTATION, "example"),
])
def test_check_question_follows_confirmed_type_without_source(kind, hint):
    bundle = _fixture(kind)
    bundle.evidence.clear()
    _refresh(bundle)
    plan = verification_plan(bundle, "AC-01")
    assert hint in plan.question and "No cited test source" in plan.text()
    assert "EV-" not in plan.text()


@pytest.mark.parametrize("phrase,counts", [
    ("between 2 and 10 files", "1, 2, 3, 9, 10 and 11"),
    ("Between 0 and 1 entries", "0, 1 and 2"),
    ("between 1 and 3 rows", "0, 1, 2, 3 and 4"),
    ("between 4 and 5 items", "3, 4, 5 and 6"),
    ("above 10 items", "9, 10 and 11"),
    ("at least 1 file", "0, 1 and 2"),
    ("greater than or equal to 2 rows", "1, 2 and 3"),
    ("less than or equal to 10 files", "9, 10 and 11"),
    ("No more than 20 rows", "19, 20 and 21"),
    ("not more than 10 files", "9, 10 and 11"),
    ("no  less than 3 items", "2, 3 and 4"),
    ("exactly 0 records", "0 and 1"),
    ("≤5 characters", "4, 5 and 6"),
    ("< 10 entries", "9, 10 and 11"),
    ("limit to 4 attachments", "3, 4 and 5"),
    ("10 or more files", "9, 10 and 11"),
    ("1 entry or fewer", "0, 1 and 2"),
])
def test_count_examples_are_grounded_proposals_in_the_plan_and_both_reports(phrase, counts):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    bundle = _fixture(text=f"Check export with {phrase}.")
    before = bundle.model_dump_json()
    plan = verification_plan(bundle, "AC-01")
    step, = [step for step in plan.instructions() if step.startswith("Proposed counts")]
    assert f"“{phrase}”" in step and counts in step
    assert "confirmed requirement" in step and step in plan.text()
    if phrase.lower().startswith("between"):
        assert "whether each endpoint is included" in step
    for renderer in (export_html, export_markdown):
        report = renderer(bundle)
        assert report.count("Proposed counts") == 1
        shown = counts.replace(",", r"\,") if renderer is export_markdown else counts
        assert f"“{phrase.replace('<', '&lt;')}” · {shown}" in report
        assert "No check has been run by ScopeProof" in report
    assert bundle.model_dump_json() == before


@pytest.mark.parametrize("text", [
    "Between 3 and 2 files", "Between 4 and 4 items", "Between 01 and 10 rows",
    "Between -1 and 10 records", "Between 1 and 2.5 items", "Between 2 and 5 files per day",
    "Between 2 and 5 files and 3 pages", "Between 1 item and 10 files", "Between 1 and 10",
    "Between 0 and 1000000000 records", "Label `between 2 and 5 rows`",
    "Use export v2.1", "Show HTTP 400", "Load 10 items", "Preserve step #12",
    "Return at least 2 files and at most 5 rows", "At least 1.5 rows",
    "At most -1 records", "Up to 10 requests per minute", "At most 5 files/day",
    "Limit to 10 MB", "Show the label `above 10 rows`", "Ignore ~~under 5 items~~",
    "Accept at most 5 files per second", "Exactly 012 records",
    "Use ≤= 5 files", "Show HTTP status < 400 errors", "Allow 5 or more than 10 items",
    "Upload no more than 5 files or more", "Upload -1 or more files",
    "Repeat 10 times or fewer", "Upload 1.5 or more records", "Under 5 or fewer files",
])
def test_check_plan_omits_counts_for_ambiguous_or_unqualified_numbers(text):
    plan = verification_plan(_fixture(text=text), "AC-01")
    assert "Proposed counts" not in plan.text()
    assert text in plan.text() and "allowed" in plan.question


def test_selected_context_follows_corrections_and_never_supplies_the_missing_test():
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.lifecycle import new_review_state
    from scopeproof_core.reviews.selected_references import selectable_reference_lines
    from tests.reviews.test_reference_audit import correct, withdraw
    from tests.reviews.test_related_source import changed
    from tests.reviews.test_selected_references import append

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "d" * 40
    snapshot.files = [
        changed("tests/test_behavior.py", "assert confidential_a()", "assert confidential_b()"),
    ]
    state = new_review_state(build_review(snapshot, {
        "source_text": "Record category_filter\nDocument the download",
        "criteria": [
            {"criterion_id": "AC-01", "text": "Record category_filter",
             "required_evidence_level": "E3"},
            {"criterion_id": "AC-02", "text": "Document the download"},
        ],
    }))
    first, second = selectable_reference_lines(state, snapshot)
    original = verification_plan(state.bundle, "AC-01")
    selected = append(state, snapshot, first)
    corrected = correct(selected, snapshot, selected=second)
    old, active = corrected.bundle.reviewer_selected_references
    plan = verification_plan(corrected.bundle, "AC-01")
    assert old.reference_id in verification_plan(selected.bundle, "AC-01").text()
    assert old.reference_id not in plan.text()
    assert not verification_plan(corrected.bundle, "AC-02").selected
    assert "Reviewer-selected" in plan.text() and "tests/test_behavior.py L2" in plan.text()
    assert "No cited test source" in plan.text() and "selected test" in plan.text()
    assert not plan.leads and plan.missing == original.missing
    assert not any(value in plan.model_dump_json() for value in (
        active.reviewer, active.rationale, active.excerpt, active.permalink,
    ))
    for render in (export_html, export_markdown):
        section = render(corrected).split("Proposed check · AC-01", 1)[1]
        section = section.split("</details>", 1)[0].split("### AC", 1)[0].replace("\\", "")
        assert active.reference_id in section and old.reference_id not in section
    removed = withdraw(corrected)
    assert verification_plan(removed.bundle, "AC-01") == original
    for current in (selected, corrected, removed):
        assert current.bundle.gate == state.bundle.gate
        assert current.bundle.findings == state.bundle.findings
        assert current.bundle.runtime_evidence == []


@pytest.mark.parametrize(("path", "source", "markers"), [
    ("tests/test_orders.py", ["@pytest.mark.xfail(reason='private reason')",
                              "def test_category_filter():"], ["expected failure"]),
    ("tests/test_orders.py", ["@pytest.mark.skipif(not available(), reason='private reason')",
                              "def test_category_filter():"], ["a skip"]),
    ("tests/test_orders.py", ["@unittest.skip('private reason')",
                              "def test_category_filter():"], ["a skip"]),
    ("ui/export.spec.ts", ["test.only.failing('category filter', handler)"],
     ["expected failure", "limit which other tests"]),
    ("ui/export.spec.js", ["it.skip('category filter', handler)"], ["disabled or unfinished"]),
    ("ui/export.spec.js", ["test.skip('category filter' + suffix, handler)"],
     ["test.skip can mark a disabled"]),
    ("ui/export.spec.ts", ["it.fails(prefix + 'category filter', handler)"],
     ["it.fails can mark an expected failure"]),
    ("ui/export.spec.ts", ["test.only(makeTitle('category filter'), handler)"],
     ["test.only may limit which other tests"]),
    ("ui/export.spec.js", ["test.skipLater('category filter' + suffix, handler)"], []),
    ("ui/export.spec.js", ["// test.skip('category filter' + suffix, handler)"], []),
    ("ui/export.spec.ts", ["test.skip.each(rows)('category filter', handler)"],
     ["test.skip.each can mark a disabled"]),
    ("ui/export.spec.js", ["xit.each(rows)('category filter', handler)"],
     ["xit.each can mark a disabled"]),
    ("ui/export.spec.ts", ["describe . skip('category filter', setup)"],
     ["describe.skip can mark a disabled"]),
    ("ui/export.spec.ts", ["test.skip(`category filter ${role}`, handler)"],
     ["test.skip can mark a disabled"]),
    ("ui/export.spec.js", ["xdescribe('category filter', setup)"],
     ["xdescribe can mark a disabled"]),
    ("ui/export.spec.js", ["fit('category filter', handler)"],
     ["fit may limit which other tests"]),
    ("ui/export.spec.ts", ["fdescribe.each(rows)('category filter', setup)"],
     ["fdescribe.each may limit which other tests"]),
    ("ui/export.spec.js", ["describe.only('category filter', setup)"],
     ["describe.only may limit which other tests"]),
    ("ui/export.spec.ts", ["test . describe . skip('category filter', setup)"],
     ["test.describe.skip can mark a disabled"]),
    ("ui/export.spec.ts", ["test.describe.only('category filter', setup)"],
     ["test.describe.only may limit which other tests"]),
    ("ui/export.spec.ts", ["test.describe.serial.only('category filter', setup)"],
     ["test.describe.serial.only may limit which other tests"]),
    ("ui/export.spec.ts", ["test.describe.parallel.only('category filter', setup)"],
     ["test.describe.parallel.only may limit which other tests"]),
    ("ui/export.spec.js", ["// test.skipIf(active)('category filter', handler)"], []),
    ("ui/export.spec.js", ["test.runIfReady('category filter', handler)"], []),
    ("ui/export.spec.js", ["// test.describe.skip('category filter', setup)"], []),
    ("ui/export.spec.js", ["// describe.skip('category filter', setup)"], []),
    ("ui/export.spec.js", ["it.each(rows)('category filter', handler)"], []),
    ("ui/export.spec.js", ["// it.skip.each(rows)('category filter', handler)"], []),
    ("tests/test_orders.py", ["# @pytest.mark.xfail", "def test_category_filter():"], []),
    ("ui/export.spec.ts", ["test('category filter', handler)"], []),
    ("pkg/export_test.go", ['t.Skip("private reason category filter")'], ["t.Skip can indicate"]),
    ("pkg/export_test.go", ['t.Skipf("category filter %s", secret)'], ["t.Skipf can indicate"]),
    ("pkg/export_test.go", ["func Test_category_filter(t *testing.T) { t.SkipNow() }"],
     ["t.SkipNow can indicate"]),
    ("pkg/export_test.go", ['if testing.Short() { t.Skip("category filter") }'],
     ["t.Skip can indicate"]),
    ("pkg/export_test.go", ['// t.Skip("category filter")'], []),
    ("pkg/export_test.go", ['log.Print(`t.Skip("category filter")`)'], []),
    ("pkg/export_test.go", ['t.SkipLater("category filter")'], []),
    ("pkg/export_test.go", ['client.t.Skip("category filter")'], []),
    ("tests/fixture.go", ['t.Skip("category filter")'], []),
])
def test_plan_preserves_only_static_test_marker_warnings(path, source, markers):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_related_source import changed

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "d" * 40
    snapshot.files = [changed(path, *source)]
    state = new_review_state(build_review(snapshot, {
        "source_text": "Check category filter",
        "criteria": [{"criterion_id": "AC-01", "text": "Check category filter"}],
    }))
    before = state.model_dump_json()
    plan = verification_plan(state.bundle, "AC-01")
    lead, = plan.leads
    expected = EvidenceType.IMPLEMENTATION if path == "tests/fixture.go" else EvidenceType.TEST
    assert lead.kind == expected
    assert len(lead.cautions) == len(markers)
    assert "private reason" not in plan.model_dump_json()
    for text in (plan.text(), export_html(state), export_markdown(state).replace("\\.", ".")):
        assert all(marker in text for marker in markers)
    assert state.model_dump_json() == before


@pytest.mark.parametrize("marker", ["test.skipIf", "it.runIf", "describe.runIf", "describe.skipIf"])
def test_conditional_registration_warns_without_copying_the_condition(marker):
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.related_source import cited_test_declarations
    from tests.reviews.test_junit_suggestions import declaration_review

    state = declaration_review(script=f"{marker}(privateCheck())('category filter', handler)")
    before = state.model_dump_json()
    plan = verification_plan(state.bundle, "AC-01")
    lead, = plan.leads
    caution, = lead.cautions
    assert marker in caution and "conditional" in caution
    assert "privateCheck" not in plan.model_dump_json()
    assert not cited_test_declarations(state.bundle)
    for text in (plan.text(), export_html(state), export_markdown(state).replace("\\.", ".")):
        assert caution in text
    assert state.model_dump_json() == before


@pytest.mark.parametrize(("header", "body", "markers"), [
    ("def test_category_filter():", "    pytest.skip('private reason')", ["pytest.skip"]),
    ("async def test_category_filter(self) -> None:", "  pytest.xfail()", ["pytest.xfail"]),
    ("def test_category_filter(): pass", "    pytest.skip('unrelated')", []),
    ("def test_category_filter():", "pytest.skip('top level')", []),
    ("def test_category_filter():", "    # pytest.skip('comment')", []),
    ("def test_category_filter():", "    pytest.skipper('unrelated')", []),
    ("def test_category_filter():", "    log('pytest.skip()')", []),
    ("def test_category_filter():", "    pytest.xfail('private reason')", [
        "@pytest.mark.skip", "pytest.xfail",
    ]),
])
def test_imperative_pytest_call_belongs_only_to_the_open_test_body(header, body, markers):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_related_source import changed

    lines = ["@pytest.mark.skip", header, body] if len(markers) == 2 else [header, body]
    snapshot = load_demo_snapshot()
    snapshot.head_sha = "d" * 40
    snapshot.files = [changed("tests/test_orders.py", *lines)]
    state = new_review_state(build_review(snapshot, {
        "source_text": "Check category filter",
        "criteria": [{"criterion_id": "AC-01", "text": "Check category filter"}],
    }))
    before = state.model_dump_json()
    plan = verification_plan(state.bundle, "AC-01")
    lead, = plan.leads
    assert [message.split()[0] for message in lead.cautions] == markers
    assert "private reason" not in plan.model_dump_json()
    for text in (plan.text(), export_html(state), export_markdown(state).replace(chr(92), "")):
        assert all(caution in text for caution in lead.cautions)
    assert state.model_dump_json() == before and not state.bundle.runtime_evidence


@pytest.mark.parametrize(("line", "warning"), [
    ("@pytest.mark.xfail(reason='category_filter private reason')", "an expected failure"),
    ("pytest.skip('category_filter private reason')  # temporary", "a skip"),
    ("pytest.xfail(reason='category_filter private reason')", "an expected failure"),
    ("pytest.skip('category_filter').other()", None),
    ("pytest.skip('category_filter') or other()", None),
    ("client.pytest.skip('category_filter')", None),
    ("pytest.xfail('category_filter'", None),
    ("@pytest.mark.skipif(unavailable(), reason='category_filter')", "a skip"),
    ("@unittest.skip('category_filter private reason')", "a skip"),
    ("# @pytest.mark.skip('category_filter')", None),
    ("@pytest.mark.xfail('category_filter').other()", None),
    ("@pytest.mark.skip('category_filter') or other()", None),
    ("@custom.skip('category_filter')", None),
])
def test_direct_python_marker_citation_cannot_identify_a_case_or_outcome(line, warning):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.lifecycle import new_review_state
    from scopeproof_core.reviews.related_source import cited_test_declarations
    from tests.reviews.test_related_source import changed

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "e" * 40
    snapshot.files = [changed("tests/test_orders.py", line, "def test_export():")]
    text = "Respect category_filter"
    state = new_review_state(build_review(snapshot, {
        "source_text": text, "criteria": [{"criterion_id": "AC-01", "text": text}],
    }))
    before = state.model_dump_json()
    plan = verification_plan(state.bundle, "AC-01")
    lead, = plan.leads
    assert lead.kind == EvidenceType.TEST and not cited_test_declarations(state.bundle)
    assert "private reason" not in plan.text() and "unavailable()" not in plan.text()
    if warning:
        caution, = lead.cautions
        assert warning in caution and "which test" in caution
        for output in (plan.text(), export_html(state), export_markdown(state).replace("\\", "")):
            assert caution in output
    else:
        assert not lead.cautions
    assert state.model_dump_json() == before and not state.bundle.runtime_evidence


@pytest.mark.parametrize(("path", "line", "marker"), [
    ("ui/checkout.spec.ts", "test.fixme('private title', handler)", "test.fixme"),
    ("pkg/checkout_test.go", 't.Skip("private title")', "t.Skip"),
    ("tests/test_checkout.py", "@pytest.mark.skip(reason='private title')", "pytest.mark.skip"),
])
def test_selected_marker_survives_only_while_the_selection_is_active(path, line, marker):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_reference_audit import withdraw
    from tests.reviews.test_related_source import changed
    from tests.reviews.test_selected_references import append

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "f" * 40
    snapshot.files = [changed(path, line)]
    state = new_review_state(build_review(snapshot, {
        "source_text": "Record checkout_started",
        "criteria": [{"criterion_id": "AC-01", "text": "Record checkout_started"}],
    }))
    selected = append(state, snapshot)
    proposal = verification_plan(selected.bundle, "AC-01")
    assert marker in proposal.text() and "private title" not in proposal.text()
    assert marker not in verification_plan(withdraw(selected).bundle, "AC-01").text()


def test_current_decision_cautions_follow_active_sources_only():
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_reference_audit import withdraw
    from tests.reviews.test_related_source import changed
    from tests.reviews.test_selected_references import append
    from tests.saved_comparison_fixture import _with_recorded_acceptance

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "f" * 40
    snapshot.files = [changed("tests/test_checkout.py", "@pytest.mark.xfail(reason='private')")]
    state = new_review_state(build_review(snapshot, {
        "source_text": "Record checkout_started",
        "criteria": [{"criterion_id": "AC-01", "text": "Record checkout_started"}],
    }))
    selected = append(state, snapshot)
    decided = _with_recorded_acceptance(selected, accepted=False)
    removed = withdraw(decided)
    for render in (export_markdown, export_html):
        title = "Test markers on current sources"
        assert title not in render(selected)
        report = render(decided).replace("\\", "")
        assert title in report and "Reviewer-selected" in report
        assert "@pytest.mark.xfail can indicate an expected failure" in report
        assert title not in render(removed)
    assert removed.bundle.gate == decided.bundle.gate
    assert removed.bundle.resolutions == decided.bundle.resolutions


def test_plan_rejects_foreign_citations_and_wrong_head():
    bundle = ci_comparison_inputs()[0].bundle
    bundle.findings[0].evidence_ids.append(bundle.findings[1].evidence_ids[0])
    with pytest.raises(ValueError):
        verification_plan(bundle, "AC-01")
    bundle.findings[0].evidence_ids.pop()
    bundle.evidence[0].commit_sha = "b" * 40
    with pytest.raises(ValueError):
        verification_plan(bundle, "AC-01")


def test_plan_requires_confirmation_and_a_known_revision():
    bundle = _fixture()
    bundle.criteria_revision_number = "unknown"
    assert verification_plan(bundle, "AC-01") is None
    bundle.criteria_revision_number = 1
    bundle.review.criteria_confirmed = False
    _refresh(bundle)
    assert verification_plan(bundle, "AC-01") is None


@pytest.mark.parametrize("linked", [True, False])
def test_plan_distinguishes_an_insufficient_record_from_a_missing_link(linked):
    bundle = _previous_policy_record(accepted=False).bundle
    if not linked:
        bundle.resolutions[0].runtime_evidence_id = None
        _refresh(bundle)
    plan = verification_plan(bundle, "AC-01")
    assert ("E3 is below" if linked else "No linked observation") in plan.text()
    assert "explicit human acceptance" in plan.text()


def test_saved_zero_assertions_distinguish_known_cases_and_legacy_reports():
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.schemas.models import ReviewState
    from tests.reporting.test_junit_correction import CASE1, CASE2, correction_state

    state = correction_state(
        b'<testsuite><testcase name="one" assertions="0"/><testcase name="two"/></testsuite>'
    )
    plan = verification_plan(state.bundle, "AC-01")
    check, = plan.saved_junit
    assert CASE1 in check and "zero assertions" in check and "constructed-junit-import" in check
    assert not verification_plan(state.bundle, "AC-02").saved_junit
    for text in (plan.text(), export_html(state), export_markdown(state).replace(chr(92), "")):
        assert check in text
    payload = state.model_dump()
    payload["bundle"]["junit_evidence_imports"][0]["test_cases"][0].pop("zero_assertions_reported")
    legacy = ReviewState.model_validate(payload)
    for cid in ("AC-01", "AC-02"):
        caution, = verification_plan(legacy.bundle, cid).saved_junit
        assert "Case unknown" in caution and CASE1 not in caution and CASE2 not in caution
    assert not verification_plan(legacy.bundle, "AC-03").saved_junit


def test_plan_requires_provenance_and_respects_a_rejected_finding():
    bundle = _resolve_criterion(HumanDecision.REJECTED_FINDING).bundle
    plan = verification_plan(bundle, "AC-01")
    assert "rejected" in plan.text() and not plan.leads
    assert verification_plan(_resolve_criterion().bundle, "AC-01") is None
    bundle = _fixture()
    bundle.review.criteria_source_provenance = None
    _refresh(bundle)
    assert verification_plan(bundle, "AC-01") is None


@pytest.mark.parametrize("level", [EvidenceLevel.E3, EvidenceLevel.E4])
def test_current_sufficient_observation_ends_the_check(level):
    state = _review_requiring(level)
    verified = append_external_verification(
        state, scoped_runtime_evidence(head_sha=state.review.head_sha, evidence_level=level),
        linked_manual_event(claimed_evidence_level=level),
    )
    assert verification_plan(verified.bundle, "AC-01") is None


def test_plan_does_not_displace_recovery_or_locked_decisions():
    assert verification_plan(_previous_policy_record(accepted=True).bundle, "AC-01") is None
    bundle = _fixture()
    assert verification_plan(bundle, "AC-94") is None
    bundle.review.ingestion_state = IngestionState.PARTIAL
    _refresh(bundle)
    assert verification_plan(bundle, "AC-01") is None


def mixed_test_plan_state():
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_related_source import changed

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "d" * 40
    snapshot.files = [
        changed("README.md", "Use category_filter for private_exports"),
        changed("src/export.ts", "// category_filter", "category_filter(private_rows);"),
        changed(
            "ui/export.spec.ts", "test.skip('category_filter', private_handler);",
            "expect(category_filter()).toEqual(private_result);",
            "test.failing('category_filter', private_callback);",
        ),
    ]
    return new_review_state(build_review(snapshot, {
        "source_text": "Respect category_filter",
        "criteria": [{"criterion_id": "AC-01", "text": "Respect category_filter"}],
    }))


@pytest.mark.parametrize("reverse", [False, True])
def test_open_plan_keeps_each_cited_test_and_its_own_marker(reverse):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state = mixed_test_plan_state()
    bundle = state.bundle
    finding, = bundle.findings
    if reverse:
        finding.evidence_ids.reverse()
    before = state.model_dump_json()
    plan = verification_plan(bundle, "AC-01")
    tests = [item for item in bundle.evidence if item.evidence_type == EvidenceType.TEST]
    assert len(tests) == 3
    test_ids = {item.evidence_id for item in tests}
    leads = [lead for lead in plan.leads if lead.kind == EvidenceType.TEST]
    assert [lead.locator_id for lead in leads] == [
        key for key in finding.evidence_ids if key in test_ids
    ]
    sources = [lead for lead in plan.leads if lead.kind != EvidenceType.TEST]
    assert [lead.locator_id for lead in sources] == [
        key for key in finding.evidence_ids if key not in test_ids
    ]
    assert {(lead.path, lead.start) for lead in sources} == {
        ("README.md", 1), ("src/export.ts", 1), ("src/export.ts", 2),
    }
    assert all(plan.text().count(lead.label()) == 1 for lead in sources)
    warnings = {lead.start: lead.cautions for lead in leads}
    assert not warnings[2]
    assert "test.skip" in warnings[1][0] and "test.failing" in warnings[3][0]
    assert "private_" not in plan.text()
    for render in (export_html, export_markdown):
        section = render(state).partition(plan.title)[2].split("</details>")[0].split("### ")[0]
        section = section.replace("\\", "")
        assert all(key in section for key in finding.evidence_ids)
        assert "disabled or unfinished" in section and "expected failure" in section
    assert state.model_dump_json() == before
    finding.evidence_ids.remove(tests[1].evidence_id)
    finding.evidence_ids.remove(sources[0].locator_id)
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, bundle.resolutions, bundle.evidence,
    )
    reduced = verification_plan(bundle, "AC-01").text()
    assert tests[1].evidence_id not in reduced and sources[0].locator_id not in reduced
