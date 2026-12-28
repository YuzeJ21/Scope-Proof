"""Offline proposed checks are display guidance, never a recorded decision."""

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reporting.exporters import (
    export_csv,
    export_html,
    export_json,
    export_markdown,
)
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import EvidenceLevel, HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.plan import verification_plan
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.reviews.test_runtime_evidence_level import _previous_policy_record, _review_requiring


@pytest.mark.parametrize(("name", "render"), [("html", export_html), ("markdown", export_markdown)])
def test_current_reports_offer_the_same_check_only_for_open_requirements(
    tmp_path, capsys, name, render,
):
    state = append_resolution(ci_comparison_inputs()[0], ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED,
        comment="Constructed acceptance after inspecting access checks.",
    ))
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    plan = verification_plan(state.bundle, "AC-01")
    assert main([
        "export", state.review.review_id, "--storage-dir", str(tmp_path), "--format", name,
    ]) == 0
    text = capsys.readouterr().out
    assert text == render(state)
    assert "Proposed check · AC-01" in text and "Proposed check · AC-03" in text
    assert "Proposed check · AC-02" not in text
    assert "Which input or action triggers" in text and "No cited test source" in text
    assert "No check has been run by ScopeProof" in text
    assert plan.head_sha in text
    assert "Proposed check" not in export_json(state) + export_csv(state)
    assert path.read_bytes() == before


@pytest.mark.parametrize("outcome,counts", [
    ("failure", "Failures 1 · Errors 0 · Skipped 0"),
    ("error", "Failures 0 · Errors 1 · Skipped 0"),
    ("skipped", "Failures 0 · Errors 0 · Skipped 1"),
])
def test_proposed_check_tracks_only_effective_saved_junit_issues(outcome, counts):
    from tests.reporting.test_junit_correction import (
        CASE1,
        CASE2,
        CASE3,
        IMPORT_ID,
        correct,
        correction_state,
        mappings,
    )
    from tests.reviews.test_junit_audit_comparison import _withdraw

    state = correction_state((
        '<testsuite name="private-suite"><testcase name="sample"/>'
        f'<testcase name="private-name"><{outcome}/></testcase></testsuite>'
    ).encode())
    moved = correct(state, mappings(("AC-01", [CASE1]), ("AC-03", [CASE2])))
    expected = f"Saved JUnit · {IMPORT_ID} · {CASE2} · {outcome}"
    for version, target in ((state, "AC-02"), (moved, "AC-03"), (_withdraw(moved), None)):
        before = version.model_dump_json()
        for item in version.bundle.criteria:
            plan = verification_plan(version.bundle, item.criterion_id)
            assert ("Saved JUnit ·" in plan.text()) == (item.criterion_id == target)
            if item.criterion_id == target:
                assert expected in plan.text() and counts in plan.text()
                assert CASE1 not in plan.text() and CASE3 not in plan.text()
                assert "private-" not in plan.text() and "JUnit actor" not in plan.text()
        for render in (export_markdown, export_html):
            report = render(version).replace(r"\-", "-")
            assert report.count(expected) == int(target is not None)
            if target:
                tail = report.split(f"Proposed check · {target}", 1)[1]
                section = tail.split("</details>" if render == export_html else "\n\n", 2)
                block = section[0] if render == export_html else section[1]
                assert expected in block and counts in block and "private-" not in block
        assert version.model_dump_json() == before


def test_proposed_check_keeps_mixed_label_pass_separate_from_unassigned_result():
    from tests.reporting.test_junit_correction import (
        CASE1,
        CASE2,
        IMPORT_ID,
        correct,
        correction_state,
        mappings,
    )

    state = correction_state(
        b'<testsuite name="private-suite"><testcase name="private-name"/>'
        b'<testcase name="private-name"><failure/></testcase></testsuite>'
    )
    state = correct(state, mappings(("AC-01", [CASE1])))
    plan = verification_plan(state.bundle, "AC-01").text()
    assert f"Check reported pass · {IMPORT_ID} · {CASE1}" in plan
    assert "repeated label" in plan and "private-" not in plan
    assert CASE2 not in plan and "Failures 1" not in plan
    assert "Check reported pass" not in verification_plan(state.bundle, "AC-02").text()


def test_open_check_escapes_locator_and_keeps_explicit_human_boundary():
    bundle = _review_requiring(EvidenceLevel.E4).bundle
    injection = "EV-</details><script>alert(1)</script>"
    bundle.evidence[0].evidence_id = injection
    bundle.findings[0].evidence_ids = [injection]
    html, markdown = export_html(bundle), export_markdown(bundle)
    for text in (html, markdown):
        assert "Proposed check · AC-01" in text and "explicit human acceptance" in text
        assert injection not in text and "<script>" not in text
    section = html.split("Proposed check · AC-01", 1)[1].split("</details>", 1)[0]
    assert "&lt;script&gt;" in section
    assert "&lt;script&gt;" in markdown.split("Proposed check · AC-01", 1)[1]


def test_reports_preserve_verification_lock_and_below_level_guidance():
    for render in (export_markdown, export_html):
        assert "Proposed check" not in render(_previous_policy_record(accepted=True))
        assert "Recorded E3 is below" in render(_previous_policy_record(accepted=False))


def test_saved_contradictions_survive_readable_handoffs_as_inert_text(tmp_path):
    import csv
    import io

    state = ci_comparison_inputs()[0]
    finding = state.bundle.findings[0]
    original_csv = export_csv(state)
    finding.contradictions = ["Export omits headers <img>", "Filtered export disagrees"]
    record = JsonReviewStore(tmp_path).save(state)
    saved = JsonReviewStore(tmp_path).load(state.review.review_id)
    before = record.read_bytes()
    assert saved.bundle.findings[0].contradictions == finding.contradictions
    for render in (export_html, export_markdown):
        text = render(saved)
        assert "Recorded contradictions" in text and "Export omits headers" in text
        assert "Filtered export disagrees" in text and "<img>" not in text
    table = csv.DictReader(io.StringIO(export_csv(saved)))
    assert table.fieldnames == csv.DictReader(io.StringIO(original_csv)).fieldnames
    first, *others = table
    assert all(note in first["concern"] for note in finding.contradictions)
    assert all("Export omits headers" not in row["concern"] for row in others)
    plan = verification_plan(saved.bundle, finding.criterion_id)
    assert all(note in plan.text() for note in finding.contradictions)
    assert record.read_bytes() == before and saved == state
