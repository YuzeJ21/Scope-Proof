"""Withdrawal changes recorded context while retaining artifact and review truth."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
from scopeproof_core.reporting.exporters import export_comparison_json, export_comparison_markdown
from scopeproof_core.reviews.comparison import (
    JUnitImportReference,
    ReviewComparison,
    compare_reviews,
)
from scopeproof_core.reviews.junit_audit import withdraw_junit_evidence_import
from scopeproof_core.reviews.lifecycle import append_junit_evidence_import, append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.junit_audit_fixture import JUNIT_AUDIT_XML, junit_audit_state
from tests.saved_comparison_fixture import _constructed_state

_ACTIVE_CONTEXT_SHA256 = "3a3f316e7bcebe7ce6e8ede90290d2f2f728362587c37e1a61dc4d45df79ff15"
_OCCURRED_AT = datetime(2026, 11, 1, 13, 14, 15, tzinfo=UTC)


def _withdraw(state, *, reason="CONSTRUCTED mapping was assigned to the wrong criterion"):
    return withdraw_junit_evidence_import(
        state,
        import_id="constructed-junit-import",
        reviewer="CONSTRUCTED withdrawal actor",
        reason=reason,
        expected_state_fingerprint=JsonReviewStore.state_fingerprint(state),
        occurred_at=_OCCURRED_AT,
    )


def test_note_case_lookup_keeps_each_import_and_current_assignment_separate():
    from scopeproof_core.reviews.junit_audit import junit_case_mentions, locate_junit_cases
    from tests.junit_audit_fixture import overlapping_junit_reports
    from tests.reporting.test_junit_correction import CASE1, CASE2, IMPORT_ID, correct, mappings

    state = correct(overlapping_junit_reports(), mappings(("AC-01", [CASE1, CASE2])))
    missing = "suite-0001-case-0999"
    note = f"Inspect {CASE2}, {CASE2}. x{CASE1} {CASE1}-old {CASE1}_more {missing}."
    ids = junit_case_mentions(note)
    assert ids == (CASE2, missing)
    for current, active in ((state, True), (_withdraw(state), False)):
        before = current.model_dump_json()
        results = locate_junit_cases(current.bundle, ids)
        assert tuple(results) == ids and not results[missing]
        first, second = results[CASE2]
        assert first.import_id == IMPORT_ID and first.active is active
        assert first.status.value == "failure" and first.criterion_id == "AC-01"
        assert second.import_id == "additional-report" and second.active
        assert second.status.value == "passed" and second.criterion_id is None
        assert first.artifact_sha256 != second.artifact_sha256
        assert "CONSTRUCTED" not in str(results) and "private" not in str(results)
        assert current.model_dump_json() == before
    state.review.criteria_confirmed = False
    state.bundle.review.criteria_confirmed = False
    assert not locate_junit_cases(state.bundle, ids)


def _case_note_pair(comment):
    from tests.junit_audit_fixture import overlapping_junit_reports

    previous = append_resolution(junit_audit_state(), ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
        reviewer="Constructed reviewer", comment=comment,
    ))
    extra = overlapping_junit_reports().bundle.junit_evidence_imports[-1]
    current = append_junit_evidence_import(previous, extra)
    return previous.bundle, current.bundle


def test_prior_note_rechecks_a_case_position_reused_outside_its_mapping():
    case = "suite-0001-case-0001"
    old, new = _case_note_pair(f"Checked {case}, including {case}.")
    before = old.model_dump_json(), new.model_dump_json()
    comparison = compare_reviews(old, new)
    assert comparison.criteria_requiring_decision_review == ["AC-01"]
    reason = f"Prior note · {case} now appears in 2 saved JUnit reports"
    saved = export_comparison_json(comparison)
    restored = ReviewComparison.model_validate_json(saved)
    assert restored.decision_recheck_reasons() == {"AC-01": (reason,)}
    assert reason in export_comparison_markdown(restored)
    assert "private-unassigned-title" not in saved
    reverse = compare_reviews(new, old)
    assert reverse.decision_recheck_reasons() == {
        "AC-01": (f"Prior note · {case} now appears in fewer saved JUnit reports",),
    }
    assert not compare_reviews(new, new).decision_recheck_reasons()
    assert (old.model_dump_json(), new.model_dump_json()) == before
    legacy = restored.model_dump(mode="json")
    legacy["criteria_requiring_decision_review"] = []
    assert ReviewComparison.model_validate(legacy).decision_recheck_reasons() == {
        "AC-01": (reason,),
    }
    for row in legacy["junit_import_changes"]:
        row["current"].pop("retained_test_case_ids")
        row["current"].pop("case_statuses")
    assert not ReviewComparison.model_validate(legacy).decision_recheck_reasons()


@pytest.mark.parametrize("comment", [
    "See https://example.test/suite-0001-case-0001", "suite-0001-case-0001-old",
    "Not previously present suite-0001-case-0003", "Checked separately.",
])
def test_prior_note_requires_a_known_position_and_an_explicit_mention(comment):
    assert not compare_reviews(*_case_note_pair(comment)).decision_recheck_reasons()


def test_prior_unassigned_position_can_disappear_or_change_reports():
    case = "suite-0001-case-0004"
    base, old = _case_note_pair(f"Also checked {case}.")
    lost = compare_reviews(old, base)
    assert lost.decision_recheck_reasons() == {
        "AC-01": (f"Prior note · {case} is absent from current JUnit reports",),
    }
    state = junit_audit_state()
    extra = build_junit_evidence_import(
        state, b"<testsuite>" + b'<testcase name="another"/>' * 4 + b"</testsuite>",
        [JUnitMappingSelection(scope_id="suite-0001-case-0001", criterion_id="AC-02")],
        importer="Constructed reviewer", import_id="other", imported_at=state.review.created_at,
    )
    other = base.model_copy(deep=True)
    other.junit_evidence_imports.append(extra)
    assert compare_reviews(old, other).decision_recheck_reasons() == {
        "AC-01": (f"Prior note · {case} appears in a different set of saved JUnit reports",),
    }


def test_proposed_import_only_compares_its_own_labels_for_the_same_review():
    from scopeproof_core.reviews.junit_audit import cross_import_outcomes
    from tests.junit_audit_fixture import overlapping_junit_reports

    state = overlapping_junit_reports()
    before = state.model_dump_json()
    candidate = build_junit_evidence_import(
        state, b'<testsuite name="other"><testcase name="unrelated"/></testsuite>',
        [JUnitMappingSelection(scope_id="suite-0001", criterion_id="AC-01")],
        importer="Constructed actor", import_id="draft-only", imported_at=state.review.created_at,
    )
    assert cross_import_outcomes(state.bundle)
    assert not cross_import_outcomes(state.bundle, proposed=candidate)
    for changed in (
        {"head_sha": "f" * 40}, {"criteria_revision_number": 7},
        {"confirmed_criteria_sha256": "e" * 64}, {"import_id": "additional-report"},
    ):
        with pytest.raises(ValueError, match="Proposed JUnit import"):
            cross_import_outcomes(state.bundle, proposed=candidate.model_copy(update=changed))
    assert state.model_dump_json() == before


def test_generated_or_redacted_labels_do_not_connect_different_reports():
    from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
    from scopeproof_core.reviews.junit_audit import cross_import_outcomes
    from scopeproof_core.reviews.lifecycle import append_junit_evidence_import

    state = junit_audit_state()
    for number, outcome in enumerate(("", "<failure/>"), 1):
        xml = (
            f'<testsuites><testsuite><testcase name="duplicate">{outcome}</testcase></testsuite>'
            f'<testsuite name="named"><testcase name="path/file-{number}">{outcome}</testcase>'
            f'<testcase name="unique" classname="/tmp/{number}">{outcome}</testcase></testsuite>'
            f'<testsuite name="path/{number}"><testcase name="other">{outcome}</testcase>'
            '</testsuite></testsuites>'
        ).encode()
        imported = build_junit_evidence_import(
            state, xml, [JUnitMappingSelection(scope_id="suite-0001", criterion_id="AC-01")],
            importer="Constructed fixture", import_id=f"redactions-{number}",
            imported_at=state.review.created_at,
        )
        state = append_junit_evidence_import(state, imported)
    assert not cross_import_outcomes(state.bundle)


def test_zero_assertion_warning_survives_handoff_without_changing_outcome():
    from tests.reporting.test_junit_correction import correction_state

    xml = (
        b'<testsuite name="suite"><testcase name="privateCase" assertions="0"/>'
        b'<testcase name="two"/></testsuite>'
    )
    previous = correction_state(xml.replace(b'assertions="0"', b'assertions="2"'))
    current = correction_state(xml)
    original = current.model_dump_json()
    pair = compare_reviews(previous.bundle, current.bundle)
    text = export_comparison_markdown(pair)
    saved = export_comparison_json(pair)
    restored = ReviewComparison.model_validate_json(saved)
    assert "A passing case reports zero assertions" in text
    assert "pass_without_assertions" in saved and "privateCase" not in text + saved
    assert restored.matches_current_junit(current.bundle)
    assert pair.current_gate == pair.previous_gate == previous.bundle.gate.verdict
    assert current.model_dump_json() == original


def test_report_checks_distinguish_new_mismatches_from_historical_warnings():
    from tests.reporting.test_junit_correction import correction_state

    xml = (
        b'<testsuite name="suite" tests="3"><testcase name="private-first"/>'
        b'<testcase name="two"/></testsuite>'
    )
    previous = correction_state(xml)
    current = correction_state(xml.replace(b'tests="3"', b'tests="9" failures="4"'))
    before = current.model_dump_json()
    pair = compare_reviews(previous.bundle, current.bundle)
    text = export_comparison_markdown(pair)
    assert "Active JUnit reports with inconsistent counts · Previous 0 → Current 1" in text
    assert "Declared counts differ from retained cases" in text
    saved = export_comparison_json(pair)
    assert "private-first" not in text + saved
    assert "CONSTRUCTED initially unassigned" not in text + saved
    restored = ReviewComparison.model_validate_json(saved)
    changes = restored.junit_import_changes
    assert [row.previous.warning_codes for row in changes if row.previous] == [()]
    assert [row.current.warning_codes for row in changes if row.current] == [
        ("declared_counts_differ",),
    ]
    assert restored.matches_current_junit(current.bundle)
    assert pair.current_gate == pair.previous_gate == previous.bundle.gate.verdict
    assert current.model_dump_json() == before

    withdrawn = compare_reviews(current.bundle, _withdraw(current).bundle)
    markdown = export_comparison_markdown(withdrawn)
    assert "Active JUnit reports with inconsistent counts · Previous 1 → Current 0" in markdown
    assert markdown.count("Declared counts differ from retained cases") == 2
    assert "resolved" not in markdown.partition("## Imported External")[2].split("\n## ")[0].lower()


def test_result_disagreement_retains_unassigned_and_legacy_boundaries():
    from scopeproof_core.schemas.models import ReviewBundle
    from tests.reporting.test_junit_correction import correction_state

    previous = correction_state().bundle
    payload = previous.model_dump(mode="json")
    report = payload["junit_evidence_imports"][0]
    report["test_cases"].pop()
    report["totals"].update(total=2, passed=1)
    current = ReviewBundle.model_validate(payload)
    pair = compare_reviews(previous, current)
    assert not pair.junit_link_summaries()
    text = export_comparison_markdown(pair)
    assert "Previous passed → Current absent · suite-0001-case-0003" in text
    assert "CONSTRUCTED initially unassigned" not in text
    data = pair.model_dump(mode="json")
    data["junit_import_changes"][0]["previous"].pop("case_statuses")
    legacy = export_comparison_markdown(ReviewComparison.model_validate(data))
    assert "Case result comparison unavailable" in legacy
    assert "Current absent" not in legacy
    assert "Check the original report" not in export_comparison_markdown(
        compare_reviews(previous, previous)
    )


def test_legacy_and_inconsistent_warning_projections_are_not_clean_reports():
    state = junit_audit_state()
    report = state.bundle.junit_evidence_imports[0]
    report.parser_warnings.extend(["Private warning A", "Private warning B"])
    pair = compare_reviews(state.bundle, state.bundle)
    assert "Private warning" not in export_comparison_json(pair) + export_comparison_markdown(pair)
    data = pair.model_dump(mode="json")
    current = data["junit_import_changes"][0]["current"]
    assert current.pop("warning_codes") == ["other_warning"]
    legacy = ReviewComparison.model_validate(data)
    assert "Previous 0 → Current unavailable" in export_comparison_markdown(legacy)
    assert not legacy.matches_current_junit(state.bundle)
    for codes in (["unrecognized"], ["other_warning"] * 2, []):
        current["warning_codes"] = codes
        with pytest.raises(ValidationError):
            ReviewComparison.model_validate(data)


def test_fresh_active_reference_retains_the_pre_audit_context_hash():
    imported = junit_audit_state().bundle.junit_evidence_imports[0]

    reference = JUnitImportReference.from_import(imported)

    assert reference.status == "active"
    assert reference.withdrawal_event is None
    # This literal was recorded before withdrawal projections were implemented.
    assert reference.context_sha256 == _ACTIVE_CONTEXT_SHA256
    assert [(item.criterion_id, item.test_case_ids) for item in reference.mappings] == [
        ("AC-01", ["suite-0001-case-0001"]),
        ("AC-02", ["suite-0001-case-0002"]),
    ]


def test_withdrawal_is_context_modified_and_never_removes_the_retained_artifact():
    previous = junit_audit_state()
    current = _withdraw(previous)
    previous_before = previous.model_dump(mode="json")
    current_before = current.model_dump(mode="json")

    comparison = compare_reviews(previous.bundle, current.bundle)

    assert len(comparison.junit_import_changes) == 1
    change = comparison.junit_import_changes[0]
    assert change.kind.value == "context_modified"
    assert change.artifact_sha256 == (
        "4ade313a449dfcc98c02a483c8adcddfc5edddf9e2a10b16f9e44e2820ed1ccc"
    )
    assert change.previous.import_id == change.current.import_id == "constructed-junit-import"
    assert change.previous.status == "active"
    assert change.previous.withdrawal_event is None
    assert change.previous.context_sha256 == _ACTIVE_CONTEXT_SHA256
    assert change.current.status == "withdrawn"
    assert change.current.withdrawal_event == current.bundle.junit_import_events[0]
    assert change.current.withdrawal_event.review_id == "constructed-junit-audit-review"
    assert change.current.withdrawal_event.criteria_revision_number == 1
    assert change.current.context_sha256 != _ACTIVE_CONTEXT_SHA256
    assert change.previous.mappings == change.current.mappings
    assert [(row.previous, row.current) for row in change.active_mapping_changes()] == [
        ("AC-01", "Withdrawn"), ("AC-02", "Withdrawn"),
    ]
    assert comparison.previous_gate == comparison.current_gate == previous.bundle.gate.verdict
    assert comparison.evidence_changes == []
    assert comparison.changed_finding_statuses == []
    assert comparison.changed_human_resolutions == []
    assert comparison.criteria_requiring_decision_review == []
    assert previous.model_dump(mode="json") == previous_before
    assert current.model_dump(mode="json") == current_before


def test_repository_casing_preserves_each_side_of_audited_evidence_comparison():
    head = "a" * 40

    def reviewed_state(side, repository):
        state = _constructed_state(
            f"case-{side}", head, added_path=False, repository=repository, selected_context=side,
        )
        imported = build_junit_evidence_import(
            state, JUNIT_AUDIT_XML, [
                JUnitMappingSelection(scope_id="suite-0001", criterion_id="AC-01"),
            ],
            importer="Fixture reviewer", imported_at=_OCCURRED_AT,
            import_id="constructed-junit-import",
        )
        return append_junit_evidence_import(state, imported)

    previous = _withdraw(reviewed_state("previous", "Acme/Widget"))
    current = reviewed_state("current", "acme/widget")
    before = previous.model_dump_json(), current.model_dump_json()

    comparison = compare_reviews(previous.bundle, current.bundle)
    exported = ReviewComparison.model_validate_json(export_comparison_json(comparison))

    reference_comparison = exported.selected_reference_comparison
    assert reference_comparison.previous == previous.bundle.reviewer_selected_references
    assert reference_comparison.current == current.bundle.reviewer_selected_references
    assert reference_comparison.previous[0].permalink == (
        f"https://github.com/Acme/Widget/blob/{head}/notes.md#L1-L1"
    )
    assert reference_comparison.current[0].permalink == (
        f"https://github.com/acme/widget/blob/{head}/notes.md#L1-L1"
    )
    assert {change.kind for change in reference_comparison.record_changes} == {
        "only_previous", "only_current",
    }
    junit_change, = exported.junit_import_changes
    assert junit_change.kind.value == "context_modified"
    assert junit_change.current.status == "active"
    assert junit_change.previous.withdrawal_event == previous.bundle.junit_import_events[0]
    assert junit_change.previous.withdrawal_event.repository == "Acme/Widget"
    assert before == (previous.model_dump_json(), current.model_dump_json())

    forged = exported.model_dump(mode="json")
    forged["junit_import_changes"][0]["previous"]["withdrawal_event"]["repository"] = "acme/widget"
    with pytest.raises(ValidationError, match="JUnit audit must match the full owning analysis"):
        ReviewComparison.model_validate(forged)


def test_explicit_withdrawn_projection_matches_the_complete_owned_event():
    state = _withdraw(junit_audit_state())
    event = state.bundle.junit_import_events[0]

    reference = JUnitImportReference.from_import(
        state.bundle.junit_evidence_imports[0], withdrawal_event=event,
    )

    assert reference.status == "withdrawn"
    assert reference.withdrawal_event == event
    assert reference.withdrawal_event.reviewer == "CONSTRUCTED withdrawal actor"
    assert reference.withdrawal_event.occurred_at == _OCCURRED_AT
    assert reference.withdrawal_event.criteria_source_provenance.source_revision == (
        "constructed-junit-audit-v1"
    )
    assert reference.context_sha256 != _ACTIVE_CONTEXT_SHA256


def test_withdrawal_review_guidance_does_not_change_existing_human_decisions():
    previous = junit_audit_state()
    previous = append_resolution(
        previous,
        ResolutionEvent(
            criterion_id="AC-02", decision=HumanDecision.ACCEPTED,
            reviewer="CONSTRUCTED criterion actor", comment="CONSTRUCTED explicit decision",
        ),
    )
    current = _withdraw(previous)

    comparison = compare_reviews(previous.bundle, current.bundle)

    # Both mappings retire, but only the already-resolved criterion needs decision review.
    assert comparison.criteria_requiring_decision_review == ["AC-02"]
    assert comparison.changed_human_resolutions == []
    assert current.bundle.resolutions == previous.bundle.resolutions
    assert current.resolution_events == previous.resolution_events
    assert current.review.final_acceptance == previous.review.final_acceptance
    assert current.bundle.gate == previous.bundle.gate


def test_identical_withdrawn_context_is_unchanged_but_changed_event_is_not():
    withdrawn = _withdraw(junit_audit_state())
    unchanged = compare_reviews(withdrawn.bundle, withdrawn.bundle.model_copy(deep=True))
    assert unchanged.junit_import_changes[0].kind.value == "unchanged"
    assert unchanged.junit_import_changes[0].current.status == "withdrawn"

    changed = withdrawn.bundle.model_copy(deep=True)
    changed.junit_import_events[0] = changed.junit_import_events[0].model_copy(
        update={"reason": "CONSTRUCTED alternate recorded attribution"},
    )
    comparison = compare_reviews(withdrawn.bundle, changed)
    assert comparison.junit_import_changes[0].kind.value == "context_modified"
    assert comparison.junit_import_changes[0].previous.status == "withdrawn"
    assert comparison.junit_import_changes[0].current.status == "withdrawn"


def test_legacy_comparison_references_keep_unavailable_status_instead_of_inventing_active():
    state = junit_audit_state()
    payload = compare_reviews(state.bundle, state.bundle).model_dump(mode="json")
    for side in ("previous", "current"):
        reference = payload["junit_import_changes"][0][side]
        reference.pop("status", None)
        reference.pop("withdrawal_event", None)

    legacy = ReviewComparison.model_validate(payload)

    for reference in (
        legacy.junit_import_changes[0].previous,
        legacy.junit_import_changes[0].current,
    ):
        assert reference.status is None
        assert reference.withdrawal_event is None
        assert reference.context_sha256 == _ACTIVE_CONTEXT_SHA256
    assert legacy.junit_import_changes[0].kind.value == "unchanged"


@pytest.mark.parametrize("status", ["active", None])
def test_a_withdrawal_event_cannot_be_serialized_as_active_or_unavailable(status):
    state = _withdraw(junit_audit_state())
    reference = JUnitImportReference.from_import(
        state.bundle.junit_evidence_imports[0],
        withdrawal_event=state.bundle.junit_import_events[0],
    ).model_dump(mode="json")
    reference["status"] = status

    with pytest.raises(ValidationError):
        JUnitImportReference.model_validate(reference)


def test_withdrawn_status_requires_its_event_instead_of_a_bare_label():
    reference = JUnitImportReference.from_import(
        junit_audit_state().bundle.junit_evidence_imports[0],
    ).model_dump(mode="json")
    reference["status"] = "withdrawn"

    with pytest.raises(ValidationError):
        JUnitImportReference.model_validate(reference)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("import_id", "foreign-import"),
        ("artifact_sha256", "c" * 64),
        ("head_sha", "b" * 40),
        ("review_id", "foreign-review"),
        ("repository", "foreign/repository"),
        ("pr_number", 88),
        ("criteria_revision_number", 2),
        ("confirmed_criteria_sha256", "d" * 64),
    ],
)
def test_comparison_export_contract_rejects_a_foreign_withdrawal_owner(field, value):
    previous = junit_audit_state()
    current = _withdraw(previous)
    payload = compare_reviews(previous.bundle, current.bundle).model_dump(mode="json")
    payload["junit_import_changes"][0]["current"]["withdrawal_event"][field] = value

    with pytest.raises(ValidationError):
        ReviewComparison.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source_revision", "foreign-source-revision"),
        ("source_text_sha256", "e" * 64),
        ("confirmed_by", "CONSTRUCTED foreign criteria actor"),
    ],
)
def test_comparison_rejects_different_complete_withdrawal_provenance(field, value):
    previous = junit_audit_state()
    current = _withdraw(previous)
    payload = compare_reviews(previous.bundle, current.bundle).model_dump(mode="json")
    event = payload["junit_import_changes"][0]["current"]["withdrawal_event"]
    event["criteria_source_provenance"][field] = value

    with pytest.raises(ValidationError):
        ReviewComparison.model_validate(payload)


def test_withdrawn_comparison_cannot_discard_owning_context_and_keep_the_event():
    previous = junit_audit_state()
    current = _withdraw(previous)
    payload = compare_reviews(previous.bundle, current.bundle).model_dump(mode="json")
    # Older comparisons may lack these projections; an owner-bound new audit may not.
    for field in (
        "decision_context_comparison", "final_acceptance_comparison",
        "selected_reference_comparison", "file_scope",
    ):
        payload.pop(field, None)

    with pytest.raises(ValidationError):
        ReviewComparison.model_validate(payload)


@pytest.mark.parametrize("problem", [
    "duplicate artifact", "split artifact", "duplicate import ID", "extra criterion",
    "unknown criterion", "unknown legacy link", "duplicated case", "case outside catalog",
])
def test_portable_comparison_rejects_ambiguous_or_unowned_junit_rows(problem):
    from scopeproof_core.reviews.comparison import JUnitImportChangeKind
    from tests.reviews.test_junit_correction_comparison import _two_import_histories

    original, _ = _two_import_histories()
    comparison = compare_reviews(original.bundle, original.bundle)
    first, second = comparison.junit_import_changes
    if problem == "duplicate artifact":
        comparison.junit_import_changes.append(first.model_copy(deep=True))
    elif problem == "split artifact":
        split = first.model_copy(deep=True)
        first.current = split.previous = None
        first.kind = JUnitImportChangeKind.REMOVED
        split.kind = JUnitImportChangeKind.ADDED
        comparison.junit_import_changes.append(split)
    elif problem == "duplicate import ID":
        second.current.import_id = first.current.import_id
    else:
        for side in (first.previous, first.current):
            if problem == "duplicated case":
                side.original_mappings = None
                side.mappings = [
                    side.mappings[0].model_copy(update={"criterion_id": cid})
                    for cid in ("AC-01", "AC-02")
                ]
            elif problem == "case outside catalog":
                side.original_mappings = None
                side.mappings[0].test_case_ids = ["suite-0001-case-9876"]
            elif problem == "unknown legacy link":
                side.original_mappings = side.confirmed_criterion_ids = None
                side.mappings[-1].criterion_id = "AC-99"
            else:
                side.confirmed_criterion_ids.append("AC-99")
                if problem == "unknown criterion":
                    side.original_mappings[-1].criterion_id = "AC-99"
                    side.mappings[-1].criterion_id = "AC-99"
    for export in (export_comparison_json, export_comparison_markdown):
        with pytest.raises(ValidationError, match="JUnit"):
            export(comparison)


def test_legacy_junit_links_keep_known_criteria_without_inventing_catalogs():
    state = junit_audit_state()
    pair = compare_reviews(state.bundle, state.bundle)
    row, = pair.junit_import_changes
    for side in (row.previous, row.current):
        side.case_statuses = None
        side.confirmed_criterion_ids = side.original_mappings = side.retained_test_case_ids = None
        side.status = None
    restored = ReviewComparison.model_validate_json(export_comparison_json(pair))
    assert restored.junit_import_changes[0].current.confirmed_criterion_ids is None
    assert restored.junit_import_changes[0].active_mapping_changes() is None
    assert not restored.matches_current_junit(state.bundle)
