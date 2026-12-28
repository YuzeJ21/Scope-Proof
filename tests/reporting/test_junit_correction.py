"""Constructed handoffs distinguish retained originals, effective mappings and audit."""

import csv
import html
import io
import json
import re
import string
from datetime import UTC, datetime

import pytest

from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
from scopeproof_core.reporting.exporters import (
    export_csv,
    export_html,
    export_json,
    export_markdown,
)
from scopeproof_core.reviews.junit_audit import (
    effective_junit_mappings,
    junit_mapping_correction_events,
)
from scopeproof_core.reviews.junit_correction import correct_junit_mappings
from scopeproof_core.reviews.lifecycle import append_junit_evidence_import, new_review_state
from scopeproof_core.schemas.models import Criterion, JUnitCriterionMapping, ReviewBundle
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.service import build_findings
from tests.junit_audit_fixture import JUNIT_AUDIT_XML, junit_audit_state

IMPORT_ID = "constructed-junit-import"
CASE1, CASE2, CASE3 = (f"suite-0001-case-000{i}" for i in (1, 2, 3))
REVIEWER = 'CONSTRUCTED <script>alert("actor")</script> [actor](javascript:1)'
REASON = 'CONSTRUCTED <img src=x onerror="alert(1)"> [details](https://evil.test/) `reason`'
OCCURRED_AT = datetime(2026, 11, 1, 13, 14, 15, tzinfo=UTC)


def correction_state(xml=JUNIT_AUDIT_XML):
    """Rebuild a valid confirmed analysis; never mutate bound import provenance."""
    base = junit_audit_state()
    criteria = [
        *base.bundle.criteria,
        Criterion(
            criterion_id="AC-03",
            text="CONSTRUCTED third behavior",
        ),
    ]
    source = base.bundle.source_text + "; CONSTRUCTED third behavior"
    provenance = build_criteria_source_provenance(
        source_uri=base.review.criteria_source_provenance.source_uri,
        source_revision="constructed-three-criterion-v1",
        source_text=source,
        criteria=criteria,
        confirmed_by="CONSTRUCTED criteria actor",
        confirmed_at=base.review.created_at,
    )
    review = base.review.model_copy(update={"criteria_source_provenance": provenance})
    findings = build_findings(criteria, [], review.ingestion_state)
    state = new_review_state(
        ReviewBundle(
            review=review,
            source_text=source,
            criteria=criteria,
            evidence=[],
            findings=findings,
            gate=evaluate_gate(review, criteria, findings, [], []),
        )
    )
    artifact = xml.replace(
        b"</testsuite>",
        b'<testcase name="CONSTRUCTED initially unassigned"/></testsuite>',
    )
    imported = build_junit_evidence_import(
        state,
        artifact,
        [
            JUnitMappingSelection(scope_id=CASE1, criterion_id="AC-01"),
            JUnitMappingSelection(scope_id=CASE2, criterion_id="AC-02"),
        ],
        importer="CONSTRUCTED JUnit actor",
        import_id=IMPORT_ID,
        imported_at=base.review.created_at,
    )
    return append_junit_evidence_import(state, imported)


def mappings(*groups):
    return [
        JUnitCriterionMapping(criterion_id=criterion, test_case_ids=sorted(cases))
        for criterion, cases in sorted(groups)
    ]


def correct(state, replacement, *, reason=REASON):
    return correct_junit_mappings(
        state,
        import_id=IMPORT_ID,
        criterion_mappings=replacement,
        reviewer=REVIEWER,
        reason=reason,
        confirm_whole_import=True,
        expected_state_fingerprint=JsonReviewStore.state_fingerprint(state),
        occurred_at=OCCURRED_AT,
    )


def moved(state):
    return correct(state, mappings(("AC-02", [CASE2, CASE3]), ("AC-03", [CASE1])))


def csv_rows(state):
    reader = csv.DictReader(io.StringIO(export_csv(state)))
    return reader.fieldnames, {row["criterion_id"]: row for row in reader}


@pytest.mark.parametrize("as_state", [True, False], ids=["state", "bundle"])
def test_json_retains_originals_and_complete_events_separately_from_effective_projection(as_state):
    original = correction_state()
    state = moved(original)
    before = state.model_dump(mode="json")
    payload = json.loads(export_json(state if as_state else state.bundle))
    bundle = payload["bundle"] if as_state else payload
    assert (
        bundle["junit_evidence_imports"]
        == original.bundle.model_dump(mode="json")["junit_evidence_imports"]
    )
    assert bundle["effective_junit_mappings"][IMPORT_ID] == [
        item.model_dump(mode="json") for item in effective_junit_mappings(state.bundle, IMPORT_ID)
    ]
    events = junit_mapping_correction_events(state.bundle, IMPORT_ID)
    assert bundle["junit_import_events"] == [events[0].model_dump(mode="json")]
    event = bundle["junit_import_events"][0]
    assert event["schema_version"] == "junit-mapping-correction-v1"
    assert event["action"] == "mapping_corrected"
    assert event["previous_correction_event_id"] is None
    assert event["reviewer"] == REVIEWER and event["reason"] == REASON
    assert event["criterion_mappings"] == bundle["effective_junit_mappings"][IMPORT_ID]
    assert bundle["active_junit_import_ids"] == [IMPORT_ID]
    assert bundle["gate"] == original.bundle.model_dump(mode="json")["gate"]
    assert state.model_dump(mode="json") == before


@pytest.mark.parametrize("exporter", [export_markdown, export_html], ids=["markdown", "html"])
def test_readable_reports_label_original_effective_mapping_and_full_inert_audit(exporter):
    state = moved(correction_state())
    event = state.bundle.junit_import_events[-1]
    report = exporter(state)
    decoded = (
        re.sub(r"\\([" + re.escape(string.punctuation) + r"])", r"\1", report)
        if exporter is export_markdown
        else report
    )
    displayed = html.unescape(decoded)
    assert "original" in report.lower() and "effective" in report.lower()
    assert "correction" in report.lower()
    for value in (
        IMPORT_ID,
        event.event_id,
        event.previous_mapping_sha256,
        event.artifact_sha256,
        event.review_id,
        event.repository,
        event.head_sha,
        event.confirmed_criteria_sha256,
        event.criteria_source_provenance.source_revision,
        event.criteria_source_provenance.source_text_sha256,
        event.criteria_source_provenance.confirmed_by,
        event.schema_version,
        event.action,
        event.criteria_source_provenance.source_uri,
        event.criteria_source_provenance.normalized_criteria_sha256,
        "2026-11-01T12:00:00",
        "externally_supplied",
        "non_gating",
        "not_executed_by_scopeproof",
        "2026-11-01T13:14:15",
        "AC-01",
        "AC-02",
        "AC-03",
        CASE1,
        CASE2,
        CASE3,
        REVIEWER,
        REASON,
    ):
        assert value in displayed
    assert "<script>" not in report and "<img src=x" not in report
    assert '<a href="javascript:' not in report and '<a href="https://evil.test/' not in report
    if exporter is export_markdown:
        assert "[actor](" not in report and "[details](" not in report
    assert "non-gating" in report


def test_csv_current_cases_move_but_original_and_intermediate_groups_keep_complete_audit():
    original = correction_state()
    first = moved(original)
    state = correct(first, mappings(("AC-01", [CASE1]), ("AC-02", [CASE2, CASE3])))
    old_columns, old_rows = csv_rows(original)
    columns, rows = csv_rows(state)
    assert columns == old_columns
    assert json.loads(rows["AC-03"]["junit_mapped_cases"]) == []
    assert json.loads(rows["AC-03"]["junit_artifact_digests"]) == []
    assert [item["test_case_id"] for item in json.loads(rows["AC-01"]["junit_mapped_cases"])] == [
        CASE1,
    ]
    assert [item["test_case_id"] for item in json.loads(rows["AC-02"]["junit_mapped_cases"])] == [
        CASE2,
        CASE3,
    ]
    expected = [item.model_dump(mode="json") for item in state.bundle.junit_import_events]
    for criterion in ("AC-01", "AC-02", "AC-03"):
        audit = json.loads(rows[criterion]["junit_import_audit"])
        assert len(audit) == 1 and audit[0]["import_id"] == IMPORT_ID
        assert audit[0]["mapping_correction_events"] == expected
        assert audit[0]["status"] == "active"
        for name in columns:
            if not name.startswith("junit_"):
                assert rows[criterion][name] == old_rows[criterion][name]


def test_uncorrected_import_keeps_its_csv_columns_and_values_when_another_import_is_corrected():
    state = correction_state()
    second = build_junit_evidence_import(
        state,
        JUNIT_AUDIT_XML.replace(b"audit suite", b"unmodified suite"),
        [JUnitMappingSelection(scope_id=CASE1, criterion_id="AC-03")],
        importer="CONSTRUCTED uncorrected actor",
        import_id="constructed-uncorrected-import",
        imported_at=state.review.created_at,
    )
    original = append_junit_evidence_import(state, second)
    current = correct(original, mappings(("AC-02", [CASE1, CASE2, CASE3])))
    columns, before = csv_rows(original)
    after_columns, after = csv_rows(current)
    assert columns == after_columns
    assert before["AC-03"] == after["AC-03"]


@pytest.mark.parametrize("exporter", [export_json, export_markdown, export_html, export_csv])
def test_all_exports_revalidate_forged_correction_ownership(exporter):
    state = moved(correction_state())
    state.bundle.junit_import_events[0] = state.bundle.junit_import_events[0].model_copy(
        update={"review_id": "constructed-foreign-review"},
    )
    with pytest.raises(ValueError):
        exporter(state)


def test_zero_assertion_handoff_tracks_the_case_even_when_unassigned():
    state = correction_state(
        b'<testsuite><testcase name="one" assertions="0"/><testcase name="two"/></testsuite>'
    )
    before = state.model_dump_json()
    rows = csv_rows(moved(state))[1]
    marked, = json.loads(rows["AC-03"]["junit_mapped_cases"])
    assert marked["test_case_id"] == CASE1 and marked["zero_assertions_reported"] is True
    assert "zero_assertions_reported" not in rows["AC-02"]["junit_mapped_cases"]
    extra = build_junit_evidence_import(
        state,
        b'<testsuite><testcase name="assigned"/><testcase name="privatePass" assertions="0"/>'
        b'</testsuite>',
        [JUnitMappingSelection(scope_id=CASE1, criterion_id="AC-02")],
        importer="Constructed reviewer", import_id="second-report",
        imported_at=state.review.created_at,
    )
    combined = append_junit_evidence_import(state, extra)
    for export in (export_markdown, export_html):
        text = export(combined)
        assert "privatePass" not in text
        assert "Reported zero assertions" in text.split("second-report")[0]
        assert f"{CASE2} · passed · Reported zero assertions" in text
    assert state.model_dump_json() == before


@pytest.mark.parametrize("exporter", [export_markdown, export_html])
def test_handoff_shows_unassigned_results_separately_without_disclosing_titles(exporter):
    state = junit_audit_state()
    report = build_junit_evidence_import(
        state,
        b'<testsuite><testcase name="assigned"/><testcase name="private-pass"/>'
        b'<testcase name="private-failure"><failure>private trace</failure></testcase>'
        b'<testcase name="private-skip"><skipped/></testcase>'
        b'<testcase name="private-error"><error/></testcase></testsuite>',
        [JUnitMappingSelection(scope_id=CASE1, criterion_id="AC-02")],
        importer="Constructed reviewer", import_id="second-report",
        imported_at=state.review.created_at,
    )
    current = append_junit_evidence_import(state, report)
    before = current.model_dump_json()
    rendered = exporter(current)
    assert rendered.count("Unassigned cases ·") == 1
    assert "Unassigned cases · 1 passed · 1 failed · 1 error · 1 skipped" in rendered
    assert rendered.index("second-report") < rendered.index("Unassigned cases ·")
    for number, status in ((3, "failure"), (4, "skipped"), (5, "error")):
        assert f"suite-0001-case-000{number} · {status}" in rendered
    assert "private-" not in rendered and "private trace" not in rendered
    assert all("private-" not in row["junit_mapped_cases"]
               for row in csv_rows(current)[1].values())
    assert current.model_dump_json() == before


@pytest.mark.parametrize("exporter", [export_markdown, export_html])
def test_unassigned_results_follow_corrections_and_label_withdrawal_as_history(exporter):
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correction_state()
    assert "Unassigned cases · 1 passed" in exporter(state)
    assert "Unassigned cases ·" not in exporter(moved(state))
    dropped = correct(state, mappings(("AC-01", [CASE1, CASE3])))
    active = exporter(dropped)
    assert "Unassigned cases · 0 passed · 1 failed" in active
    assert f"{CASE2} · failure" in active
    historical = exporter(_withdraw(dropped))
    assert "Unassigned cases ·" not in historical
    assert "Unassigned at withdrawal · 0 passed · 1 failed" in historical
    assert f"{CASE2} · failure" in historical


@pytest.mark.parametrize("reassign", [False, True])
def test_handoff_distinguishes_same_named_mapped_cases_through_corrections(reassign):
    state = junit_audit_state()
    report = build_junit_evidence_import(
        state,
        b'<testsuite name="forms"><testcase classname="&lt;Basket&gt;" name="test_save"/>'
        b'<testcase classname="Profile" name="test_save"><failure/></testcase>'
        b'<testcase classname="UnlinkedClass" name="other"><error/></testcase></testsuite>',
        [JUnitMappingSelection(scope_id=CASE1, criterion_id="AC-01"),
         JUnitMappingSelection(scope_id=CASE2, criterion_id="AC-02")],
        importer="Constructed reviewer", import_id="duplicate-titles",
        imported_at=state.review.created_at,
    )
    state = append_junit_evidence_import(state, report)
    if reassign:
        state = correct_junit_mappings(
            state, import_id=report.import_id,
            criterion_mappings=mappings(("AC-01", [CASE2]), ("AC-02", [CASE1])),
            reviewer=REVIEWER, reason=REASON, confirm_whole_import=True,
            expected_state_fingerprint=JsonReviewStore.state_fingerprint(state),
            occurred_at=OCCURRED_AT,
        )
    before = state.model_dump_json()
    for exporter in (export_html, export_markdown):
        text = exporter(state)
        assert "UnlinkedClass" not in text and "<Basket>" not in text
        assert text.count("Basket") == text.count("Profile") == (2 if reassign else 1)
        assert "Unassigned cases" in text
    _, rows = csv_rows(state)
    for criterion in ("AC-01", "AC-02"):
        cases = json.loads(rows[criterion]["junit_mapped_cases"])
        assert "class_name" not in cases[0]
        sample, = [case for case in cases if case["import_id"] == report.import_id]
        basket = (criterion == "AC-01") != reassign
        assert sample["class_name"] == ("<Basket>" if basket else "Profile")
        assert sample["test_name"] == "test_save"
        assert sample["test_case_id"] == (CASE1 if basket else CASE2)
    assert state.model_dump_json() == before


@pytest.mark.parametrize("exporter", [export_html, export_markdown])
def test_cross_import_notice_reproduces_active_links_without_unassigned_names(exporter):
    from scopeproof_core.schemas.models import ReviewState
    from tests.junit_audit_fixture import overlapping_junit_reports
    from tests.reviews.test_junit_audit_comparison import _withdraw

    initial = overlapping_junit_reports()
    heading = "Different results across active JUnit imports"
    original = exporter(initial)
    assert original.count(heading) == 1
    assert f"Group 1 · {IMPORT_ID} · {CASE2} · failure · AC-02" in original
    assert f"Group 1 · additional-report · {CASE2} · passed · Unassigned" in original
    assert "private-unassigned-title" not in original
    assert "cannot establish retries" in original
    state = correct(initial, mappings(("AC-01", [CASE1, CASE2])))
    before = state.model_dump_json()
    updated = exporter(state)
    assert f"Group 1 · {IMPORT_ID} · {CASE2} · failure · AC-01" in updated
    assert f"Group 1 · {IMPORT_ID} · {CASE2} · failure · AC-02" not in updated
    assert updated == exporter(ReviewState.model_validate_json(export_json(state)))
    retired = exporter(_withdraw(state))
    assert heading not in retired and IMPORT_ID in retired
    assert state.model_dump_json() == before


@pytest.mark.parametrize("exporter", [export_html, export_markdown])
def test_repeated_pass_check_keeps_its_import_and_assignment_in_handoffs(exporter):
    from tests.junit_audit_fixture import repeated_zero_assertion_report

    state = repeated_zero_assertion_report()
    before = state.model_dump_json()
    text = exporter(state)
    checked = f"{CASE2} · passed · AC-01 · Reported zero assertions"
    assert f"Group 1 · check-counts · {checked}" in text
    assert f"Group 1 · {checked}" in text
    assert f"{CASE2} · failure · AC-02 · Reported zero assertions" not in text
    assert state.model_dump_json() == before


@pytest.mark.parametrize("exporter", [export_html, export_markdown])
def test_repeated_label_warning_tracks_corrected_links_and_retired_imports(exporter):
    from tests.reviews.test_junit_audit_comparison import _withdraw

    xml = (
        b'<testsuite name="jobs"><testcase name="check"/>'
        b'<testcase name="check"><failure/></testcase>'
        b'<testcase name="private-title"><error/></testcase>'
        b'<testcase name="private-title"><skipped/></testcase></testsuite>'
    )
    state = correction_state(xml)
    active = exporter(state)
    heading = "Repeated labels with different results"
    assert active.count(heading) == 1
    assert f"Group 1 · {CASE1} · passed · AC-01" in active
    assert f"Group 1 · {CASE2} · failure · AC-02" in active
    assert f"Group 2 · {CASE3} · error · Unassigned" in active
    assert "Group 2 · suite-0001-case-0004 · skipped · Unassigned" in active
    assert "private-title" not in active
    changed = correct(state, mappings(("AC-03", [CASE1])))
    corrected = exporter(changed)
    assert f"Group 1 · {CASE1} · passed · AC-03" in corrected
    assert f"Group 1 · {CASE2} · failure · Unassigned" in corrected
    assert f"Group 1 · {CASE2} · failure · AC-02" not in corrected
    withdrawn = _withdraw(changed)
    before = withdrawn.model_dump_json()
    retired = exporter(withdrawn)
    assert heading not in retired
    assert "Repeated labels at withdrawal" in retired
    assert f"Group 1 · {CASE1} · passed · AC-03" in retired
    assert "private-title" not in retired
    assert withdrawn.model_dump_json() == before
