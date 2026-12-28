"""Requirements-only exports retain explicit missing provenance and inert text."""

import json
from importlib import import_module

import pytest

from scopeproof_core.reporting import criteria_comparison as exporters
from scopeproof_core.reviews import saved_comparison as saved_api
from scopeproof_core.schemas.models import EvidenceLevel
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.reviews.test_criteria_comparison import report_for
from tests.saved_comparison_fixture import (
    CURRENT_HEAD,
    CURRENT_REVIEW_ID,
    FOREIGN_HISTORY_HEAD,
    _constructed_state,
    saved_requirements_states,
)

LITERAL_REQUIREMENTS_SOURCE = (
    "\r\n  <code>saved &amp; literal</code> **formatted**  \r\n"
    "\tindented | `value` & tail  \r"
    "~~~~\n\n  \r\n"
)


def test_json_contains_only_validated_requirements_context(tmp_path):
    _, _, _, _, report = report_for(tmp_path)
    exporter = import_module("scopeproof_core.reporting.criteria_comparison")
    text = exporter.export_criteria_comparison_json(report)
    data = json.loads(text)
    assert data["report_kind"] == "scopeproof_criteria_revision_comparison"
    assert data["current"]["confirmed"] is False
    assert data["current"]["source_provenance"] is None
    assert data["previous"]["revision_number"] == 1
    assert "gate" not in data and "evidence" not in data and "resolutions" not in data
    assert text == exporter.export_criteria_comparison_json(report)


def test_markdown_preserves_unknown_history_and_complete_literal_source(tmp_path):
    from tests.reviews.test_historical_analysis import history_only_state

    state = history_only_state()
    state.analysis_history[0].criteria_revision_number = "unknown"
    state.analysis_history[0].file_scope_decisions = []
    state.analysis_history[0].review.criteria_source_provenance = None
    from scopeproof_core.gates.evaluator import evaluate_gate
    old = state.analysis_history[0]
    old.gate = evaluate_gate(old.review, old.criteria, old.findings, old.resolutions, old.evidence)
    state.criteria_revision.source_text = LITERAL_REQUIREMENTS_SOURCE
    _, _, _, _, report = report_for(tmp_path, state)
    exporter = import_module("scopeproof_core.reporting.criteria_comparison")
    text = exporter.export_criteria_comparison_markdown(report)
    assert "# ScopeProof Criteria Revision Changes" in text
    assert "unknown" in text and "Not recorded" in text
    assert "Unconfirmed" in text
    assert "not semantic equivalence" in text
    assert f"\n~~~~~\n{LITERAL_REQUIREMENTS_SOURCE}~~~~~\n" in text
    assert f"\n~~~\n{report.previous.source_text}\n~~~\n" in text
    for field in ("priority", "criterion_type", "criterion_source", "source_span",
                  "required_evidence_level"):
        assert field in text
    assert state.review.head_sha in text


@pytest.mark.parametrize("format", ["json", "markdown"])
def test_export_revalidates_tampered_requirements(tmp_path, format):
    _, _, _, _, report = report_for(tmp_path)
    report.current.criteria[0].text = "Tampered later input"
    exporter = import_module("scopeproof_core.reporting.criteria_comparison")
    with pytest.raises(ValueError):
        getattr(exporter, f"export_criteria_comparison_{format}")(report)


@pytest.mark.parametrize("old,new,expected", [
    ("Allow at most 10 items.", "Allow below 10 items.", "Compare the result at count 10"),
    ("Allow 10 items or more.", "Allow 10 or fewer items.", "Compare the result at count 10"),
    ("Allow 10 or more items.", "Allow 10 items or more.", None),
    ("Allow not more than 5 files.", "Allow more than 5 files.", "Compare the result at count 5"),
    ("Use never over 2 rows.", "Use never over 4 rows.", None),
    ("Allow at most 10 items.", "Allow up to 20 items.", "9, 10, 11, 19, 20 and 21"),
    ("Save between 2 and 5 rows.", "Save between 3 and 6 rows.", "1, 2, 3, 4, 5, 6 and 7"),
    ("Save at least 1 file.", "Save at least 2 files.", "0, 1, 2 and 3"),
    ("Use at most 5 files.", "Use below 5 entries.", None),
    ("Save at most 5 files.", "Delete at most 6 files.", None),
    ("Use at most 5 files.", "Use at most 5 files.", None),
    ("Use at most 5 files.", "Use at most 5 files per day.", None),
    ("Use at most 5 files.", "Use at most 5 files, then 3 files.", None),
    ("Use under 1.5 files.", "Use under 5 files.", None),
])
def test_count_check_only_compares_the_same_confirmed_subject_and_unit(
    tmp_path, old, new, expected,
):
    _check_guidance(tmp_path, old, new, "Boundary check", expected)


@pytest.mark.parametrize("old,new,expected", [
    ("Allow export.", "Allow export only if approved.", "Added condition"),
    ("Save.", "Save only before approval.", "Added condition"),
    ("Save.", "Save if approved.", "Added condition"),
    ("Save when approved.", "Save.", "Removed condition"),
    ("Save when ready.", "Save when approved.", "both conditions"),
    ("Save if approved.", "Save if approved when ready.", None),
    ("Check.", "Check if approved.", None),
    ("Save only until expiry.", "Save.", "Removed condition"),
    ("Save only after review.", "Save only before review.", "At the boundary"),
    ("Save only before review.", "Save ONLY BEFORE review.", None),
    ("Save only after review.", "Save only before approval.", "both conditions"),
    ("Allow export.", "Allow export only for managers.", "Added condition"),
    ("Export invoices except for drafts.", "Export invoices.", "Removed condition"),
    ("Send only to admins.", "Send only to authors.", "both conditions"),
    ("Save only with approval.", "Save only with approval except for drafts.", None),
    ("Save.", "Save only for.", None),
    ("Read only unique events.", "Read only new events.", None),
    ("Allow export, only when approved.", "Allow export.", "Removed condition"),
    ("Block uploads unless approved.", "Block uploads unless signed.", "only the earlier"),
    ("Block uploads unless approved.", "Block uploads only if approved.", "both conditions"),
    ("Retry except when busy.", "Retry except if paused.", "only the current"),
    ("Open. Save only after review.", "Open. Save only after approval.", "both conditions"),
    ("Save only after review.", "Delete only after review.", None),
    ("Save only after review.", "Save only after review.", None),
    ("Save.", "Save only after.", None),
    ("Save.", "Save only after review unless cancelled.", None),
    ("Save.", "Save `only after review`.", None),
    ("Only if approved, save.", "Only if approved, delete.", None),
    ("Save.", "Save. Notify only if approved.", None),
    ("Open. Save.", "Close. Save only if approved.", None),
])
def test_condition_checks_require_one_matching_action(tmp_path, old, new, expected):
    _check_guidance(tmp_path, old, new, "Condition check", expected)


@pytest.mark.parametrize("old,new,expected", [
    ("Read at most 50 files. Save at most 5 rows.",
     "Read at most 50 files. Save at most 7 rows.", "Sentence 2 · Try counts 4, 5, 6, 7 and 8"),
    ("Read at most 50 files. Save at most 5 rows.",
     "Read below 50 files. Save at most 5 rows.", "Sentence 1 · Compare the result at count 50"),
    ("Read at most 50 files. Save at most 5 rows.",
     "Read at most 60 files. Save at most 7 rows.", None),
    ("Read at most 50 files. Save at most 5 rows.",
     "Save at most 5 rows. Read at most 50 files.", None),
    ("Read at most 50 files. Save at most 5 rows.",
     "Read at most 50 files. Save at most 7 files.", None),
    ("Read at most 50 files. Save at most 5 rows.",
     "Read at most 50 files. Save at most 7 rows. Continue.", None),
    ("Version 2. Allow at most 5 rows.", "Version 2. Allow at most 7 rows.",
     "Sentence 2 · Try counts 4, 5, 6, 7 and 8"),
    ("Version 2. Never over 5 rows.", "Version 2. Never over 7 rows.", None),
    ("`Version 2`. Read up to 5 rows.", "`Version 2`. Read up to 7 rows.", None),
])
def test_distinguish_a_single_edited_limit_in_a_multi_sentence_requirement(
    tmp_path, old, new, expected,
):
    _check_guidance(tmp_path, old, new, "Boundary check", expected)


def _check_guidance(tmp_path, old, new, label, expected):
    from tests.saved_comparison_fixture import PREVIOUS_HEAD, PREVIOUS_REVIEW_ID

    current = _constructed_state(
        CURRENT_REVIEW_ID, CURRENT_HEAD, added_path=True, requirement_text=new,
    )
    previous = _constructed_state(
        PREVIOUS_REVIEW_ID, PREVIOUS_HEAD, added_path=False, requirement_text=old,
    )
    store = JsonReviewStore(tmp_path)
    paths = [store.save(state) for state in (current, previous)]
    before = [path.read_bytes() for path in paths]
    selection = saved_api.prepare_saved_requirements_comparison(store, current, PREVIOUS_REVIEW_ID)
    with saved_api.locked_saved_requirements_report(store, selection) as report:
        original = report.model_dump_json()
        text = exporters.export_saved_requirements_markdown(report)
        if expected:
            assert text.count(label) == 1 and expected in text
            assert "expected result for each version" in text
        else:
            assert label not in text
        assert report.model_dump_json() == original and label not in original
    assert [path.read_bytes() for path in paths] == before


@pytest.mark.parametrize("old,new,expected", [
    ("Save. Allow 1 file per minute.", "Save. Allow 2 files per minute.",
     "Sentence 2 · Compare counts"),
    ("Allow 3 requests per minute per user.", "Allow 3 requests per hour per user.",
     "Compare the minute and hour windows"),
    ("Allow 3 requests per user per day.", "Allow 3 requests per day per account.",
     "Compare counters per user and per account"),
    ("Allow 3 calls per hour.", "Allow 3 calls per day per user.", None),
    ("Allow 3 calls per hour.", "Allow 4 calls per day.", None),
    ("Allow 3 calls per hour.", "Allow 3 files per day.", None),
    ("Allow 3 calls per hour.", "Block 3 calls per day.", None),
    ("Allow 3 calls per hour.", "Allow 3 calls per hour per user.", None),
    ("Allow 3 calls per hour.", "Allow 2.5 calls per hour.", None),
    ("Allow 3 calls per hour.", "Allow 4 calls per user per hour per device.", None),
    ("Allow 3 calls per hour. Allow 3 calls per hour.",
     "Allow 3 calls per hour. Allow 5 calls per hour.", None),
])
def test_compare_one_confirmed_rate_dimension(tmp_path, old, new, expected):
    _check_guidance(tmp_path, old, new, "Rate check", expected)


@pytest.mark.parametrize("old,new,expected", [
    ("Guests can export.", "Guests cannot export.", "Added negative wording"),
    ("Guests can export.", "Guests can\u2019t export.", "Added negative wording"),
    ("Save. Users must not send invoices.", "Save. Users must send invoices.",
     "Sentence 2 · Removed negative wording"),
    ("Logs should include tokens.", "Logs should never include tokens.", "Added negative wording"),
    ("Users can send.", "Users may not send.", None),
    ("Users must send.", "Admins must not send.", None),
    ("Users must save.", "Users must not delete.", None),
    ("Users must only save drafts.", "Users must not only save drafts.", None),
    ("Users cannot send.", "Users can not send.", None),
    ("Users must never send.", "Users must not never send.", None),
    ("Users must send and archive.", "Users must not send and archive.", None),
    ("Users can send?", "Users cannot send?", None),
    ("Users can send. Save.", "Users cannot send. Retry.", None),
    ("`Users can send.`", "`Users cannot send.`", None),
])
def test_compare_only_an_isolated_negative_wording_change(tmp_path, old, new, expected):
    _check_guidance(tmp_path, old, new, "Negation check", expected)


@pytest.mark.parametrize("old,new", [
    ("Users can send.", "Users cannot send."),
    ("Allow 3 calls per hour.", "Allow 4 calls per hour."),
    ("Allow at most 10 items.", "Allow below 10 items."),
    ("Allow export.", "Allow export only if approved."),
])
def test_no_boundary_check_for_an_unconfirmed_revision(tmp_path, old, new):
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.schemas.models import Criterion

    current = _constructed_state(
        CURRENT_REVIEW_ID, CURRENT_HEAD, added_path=True,
        requirement_text=old,
    )
    pending = revise_criteria(current, [Criterion(criterion_id="AC-01", text=new)], new)
    _, _, _, _, report = report_for(tmp_path, pending)
    assert report.previous.confirmed and not report.current.confirmed
    markdown = exporters.export_criteria_comparison_markdown(report)
    for kind in ("Boundary", "Condition", "Rate", "Negation"):
        assert f"{kind} check" not in markdown


def change_state(old, new, *, earlier="E2", current_level="E2"):
    current = _constructed_state(
        CURRENT_REVIEW_ID, CURRENT_HEAD, revision_number=2, added_path=True, requirement_text=new,
        required_level=EvidenceLevel(current_level),
    )
    current.analysis_history = [_constructed_state(
        CURRENT_REVIEW_ID, FOREIGN_HISTORY_HEAD, added_path=False, requirement_text=old,
        required_level=EvidenceLevel(earlier),
    ).bundle]
    return current


@pytest.mark.parametrize(("old", "new", "cases"), [
    ("Users must send invoices.", "Users must not send invoices.",
     ["Synthetic positive control", "Same action under both versions"]),
    ("Allow 3 requests per minute.", "Allow 5 requests per minute.",
     [f"Count {n}" for n in range(2, 7)]),
    ("Allow 3 calls per hour per key.", "Allow 3 calls per day per key.",
     ["Earlier hour window", "Current day window"]),
    ("Allow 3 calls per device per hour.", "Allow 3 calls per client per hour.",
     ["Same device, different client", "Different device, same client"]),
    ("Allow at most 10 items.", "Allow below 10 items.", ["Count 9", "Count 10", "Count 11"]),
    ("Save 5 files. Read at least 1 entry.", "Save 5 files. Read at least 2 entries.",
     ["Count 0", "Count 1", "Count 2", "Count 3"]),
    ("Allow export.", "Allow export only if signed.",
     ["Current condition met", "Current condition unmet"]),
    ("Export only before approval.", "Export only after approval.",
     ["Immediately before the boundary", "At the boundary", "Immediately after the boundary"]),
    ("Save unless deleted.", "Save.", ["Earlier condition met", "Earlier condition unmet"]),
    ("Allow export only if approved.", "Allow export only if signed.",
     ["Only earlier condition met", "Only current condition met", "Both met", "Neither met"]),
])
def test_change_worksheet_composes_unrun_cases_from_the_bound_pair(tmp_path, old, new, cases):
    state = change_state(old, new)
    _, _, _, _, report = report_for(tmp_path, state)
    before = report.model_dump_json()
    sheet = exporters.export_change_worksheet(report, "AC-01")
    assert sheet.startswith("Unrun change worksheet · AC-01")
    assert old in sheet and new in sheet
    assert CURRENT_HEAD in sheet and FOREIGN_HISTORY_HEAD in sheet
    assert "Earlier · Revision 1" in sheet and "Current · Revision 2" in sheet
    assert report.selection.previous_criteria_fingerprint in sheet
    assert report.selection.current_criteria_fingerprint in sheet
    assert sheet.count("Case ") == len(cases)
    for i, case in enumerate(cases, 1):
        assert f"Case {i} · {case}" in sheet
    for field in ("Earlier expectation", "Current expectation", "Observed result", "Tested commit"):
        assert sheet.count(field + "  ____") == len(cases)
    assert "No test ran" in sheet and "acceptance" in sheet
    assert report.model_dump_json() == before


@pytest.mark.parametrize("earlier,level,guidance", [
    ("E3", "E4", "E4 requires explicit human acceptance"),
    ("E2", "E3", "observed result and artifact reference for this commit"),
    ("E4", "E2", "test assertions"),
    ("E2", "E1", "implementation"),
    ("E1", "E0", "missing"),
])
def test_proof_change_worksheet_rechecks_the_current_level_without_carrying_acceptance(
    tmp_path, earlier, level, guidance,
):
    state = change_state("Export CSV", "Export CSV", earlier=earlier, current_level=level)
    _, _, _, _, report = report_for(tmp_path, state)
    before = report.model_dump_json()
    sheet = exporters.export_change_worksheet(report, "AC-01")
    for text in (sheet, exporters.export_criteria_comparison_markdown(report)):
        assert f"Required evidence changed from {earlier} to {level}" in text
        assert guidance in text and "Reassess" in text
        assert ("E4 requires explicit human acceptance" in text) == (level == "E4")
    assert sheet.count("Case ") == 1 and "No test ran" in sheet
    assert "Current evidence reference or reason missing  ____" in sheet
    assert ("Observed result  ____" in sheet) == (level in ("E3", "E4"))
    assert CURRENT_HEAD in sheet and FOREIGN_HISTORY_HEAD in sheet
    assert report.model_dump_json() == before
    report.previous.criteria[0].required_evidence_level = EvidenceLevel(level)
    with pytest.raises(ValueError):
        exporters.export_change_worksheet(report, "AC-01")


def test_change_worksheet_requires_a_single_confirmed_edit_and_revalidates(tmp_path):
    from scopeproof_core.reviews.lifecycle import revise_criteria
    from scopeproof_core.schemas.models import Criterion

    old = "Keep at most 2 files."
    current = change_state(old, "Save at most 3 files.")
    _, _, _, _, report = report_for(tmp_path / "unrelated", current)
    for cid in ("AC-01", "AC-99"):
        with pytest.raises(ValueError, match="confirmed"):
            exporters.export_change_worksheet(report, cid)
    report.previous.criteria[0].text = "Save at most 2 files."
    with pytest.raises(ValueError):
        exporters.export_change_worksheet(report, "AC-01")

    initial = _constructed_state(
        CURRENT_REVIEW_ID, CURRENT_HEAD, added_path=True, requirement_text=old,
    )
    new = "Keep at most 4 files."
    pending = revise_criteria(initial, [Criterion(criterion_id="AC-01", text=new)], new)
    level = initial.bundle.criteria[0].model_copy(
        update={"required_evidence_level": EvidenceLevel.E4},
    )
    pending_level = revise_criteria(initial, [level], old)
    for name, state in (("text", pending), ("level", pending_level)):
        _, _, _, _, report = report_for(tmp_path / name, state)
        with pytest.raises(ValueError, match="confirmed"):
            exporters.export_change_worksheet(report, "AC-01")


def test_saved_requirements_markdown_binds_both_records_and_selected_history(tmp_path):
    _, baseline = saved_requirements_states()
    current = _constructed_state(
        CURRENT_REVIEW_ID, CURRENT_HEAD, added_path=True,
        requirement_text=LITERAL_REQUIREMENTS_SOURCE,
    )
    store = JsonReviewStore(tmp_path)
    paths = [store.save(state) for state in (current, baseline)]
    before = [path.read_bytes() for path in paths]
    selection = saved_api.prepare_saved_requirements_comparison(
        store, current, baseline.review.review_id, history_index=0,
    )
    with saved_api.locked_saved_requirements_report(store, selection) as report:
        text = exporters.export_saved_requirements_markdown(report)
        assert text == exporters.export_saved_requirements_markdown(report)
        tampered = report.model_copy(update={
            "previous": report.previous.model_copy(update={"head_sha": "tampered-head"}),
        })
        with pytest.raises(ValueError, match="requirements snapshot"):
            exporters.export_saved_requirements_markdown(tampered)

    assert text.startswith("# ScopeProof Saved Requirements Comparison\n")
    assert "Baseline analysis: Retained history position 1" in text
    assert current.review.review_id in text and baseline.review.review_id in text
    assert CURRENT_HEAD in text and FOREIGN_HISTORY_HEAD in text
    assert selection.current_fingerprint in text and selection.baseline_fingerprint in text
    assert "Recorded requirements only" in text
    assert "Complete ordered criterion records" in text
    assert "\n~~~\nCONSTRUCTED Export XML\n~~~\n" in text
    assert f"\n~~~~~\n{LITERAL_REQUIREMENTS_SOURCE}~~~~~\n" in text
    assert "## Evidence" not in text and "## Resolution History" not in text
    assert [path.read_bytes() for path in paths] == before
