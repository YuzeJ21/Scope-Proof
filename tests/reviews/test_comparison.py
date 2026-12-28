from datetime import timedelta

import pytest
from pydantic import ValidationError

from scopeproof_core.criteria.confirmation import (
    build_criteria_source_provenance,
    normalized_criteria_sha256,
)
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.reporting.exporters import export_comparison_json, export_comparison_markdown
from scopeproof_core.reviews.comparison import (
    ComparisonIncompatible,
    ComparisonRejectionReason,
    EvidenceChange,
    EvidenceChangeKind,
    EvidenceReference,
    ReviewComparison,
    compare_reviews,
)
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.reviews.saved_comparison import (
    locked_saved_comparison,
    prepare_saved_comparison,
)
from scopeproof_core.schemas.models import (
    ChangedFileInventory,
    ChangedFileScope,
    CheckState,
    CIObservation,
    Criterion,
    EvidenceItem,
    EvidenceLevel,
    EvidenceSourceScope,
    EvidenceType,
    Finding,
    FindingStatus,
    GateVerdict,
    HumanDecision,
    HumanResolution,
    IngestionState,
    JUnitEvidenceBoundary,
    JUnitEvidenceImport,
    RepositoryVisibility,
    ResolutionEvent,
    Review,
    ReviewBundle,
    ReviewInputOrigin,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.service import build_findings
from tests.saved_comparison_fixture import _constructed_state


def passing_ci_observation() -> CIObservation:
    return CIObservation(
        state=CheckState.PASSING,
        reason="Fixture",
        total_check_runs=1,
        successful_check_runs=1,
    )


def evidence(
    evidence_id: str,
    *,
    sha: str,
    path: str = "src/export.py",
    line: int = 2,
    excerpt: str = "export_csv()",
    criterion_id: str = "AC-01",
    evidence_type: EvidenceType = EvidenceType.IMPLEMENTATION,
    source_scope: EvidenceSourceScope = EvidenceSourceScope.CHANGED_FILE,
    matching_rule: str = "exact_identifier",
) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=evidence_id,
        criterion_id=criterion_id,
        evidence_type=evidence_type,
        evidence_level=(
            EvidenceLevel.E2 if evidence_type is EvidenceType.TEST else EvidenceLevel.E1
        ),
        source_scope=source_scope,
        file_path=path,
        line_start=line,
        line_end=line,
        commit_sha=sha,
        permalink=f"https://github.com/acme/widget/blob/{sha}/{path}#L{line}-L{line}",
        excerpt=excerpt,
        matching_rule=matching_rule,
        relevance_reason="Matches export criterion",
        relevance_score=1.0,
    )


def bundle_with(*items: EvidenceItem, head_sha: str) -> ReviewBundle:
    criterion_ids = sorted({item.criterion_id for item in items} or {"AC-01"})
    criteria = [
        Criterion(criterion_id=criterion_id, text=f"Requirement {criterion_id}")
        for criterion_id in criterion_ids
    ]
    source_text = "\n".join(criterion.text for criterion in criteria)
    review = Review(
        repository="acme/widget",
        pr_number=1,
        base_sha="base",
        head_sha=head_sha,
        input_origin=ReviewInputOrigin.CONSTRUCTED_DEMO,
        check_state=CheckState.PASSING,
        ci_observation=passing_ci_observation(),
        criteria_confirmed=True,
    )
    review.criteria_source_provenance = build_criteria_source_provenance(
        source_uri="https://example.test/requirements",
        source_text=source_text,
        criteria=criteria,
        confirmed_by="Fixture owner",
        confirmed_at=review.created_at,
    )
    item_list = list(items)
    review.changed_file_inventory = ChangedFileInventory(
        head_sha=head_sha,
        files=[
            ChangedFileScope(path=path, status="modified")
            for path in sorted({
                item.file_path for item in item_list
                if item.source_scope is EvidenceSourceScope.CHANGED_FILE
            })
        ],
    )
    findings = build_findings(criteria, item_list, IngestionState.COMPLETE)
    gate = evaluate_gate(review, criteria, findings, [], item_list)
    return ReviewBundle(
        review=review,
        source_text=source_text,
        criteria=criteria,
        evidence=item_list,
        findings=findings,
        gate=gate,
    )


def with_junit_import(
    bundle: ReviewBundle,
    *,
    artifact_digest: str,
    mapped_case_ids: list[str],
) -> ReviewBundle:
    bundle = bundle.model_copy(deep=True)
    bundle.criteria_revision_number = 1
    provenance = bundle.review.criteria_source_provenance
    assert provenance is not None
    bundle.junit_evidence_imports = [
        JUnitEvidenceImport(
            schema_version="junit-import-v1",
            evidence_boundary=JUnitEvidenceBoundary(),
            import_id=f"import-{artifact_digest[0]}",
            repository=bundle.review.repository,
            pr_number=bundle.review.pr_number,
            head_sha=bundle.review.head_sha,
            criteria_revision_number=1,
            confirmed_criteria_sha256=normalized_criteria_sha256(bundle.criteria),
            criteria_source_provenance=provenance,
            artifact_sha256=artifact_digest,
            imported_by="Fixture owner",
            imported_at=bundle.review.created_at,
            totals={
                "total": 2,
                "passed": 1,
                "failures": 1,
                "errors": 0,
                "skipped": 0,
            },
            test_cases=[
                {
                    "test_case_id": "suite-0001-case-0001",
                    "suite_id": "suite-0001",
                    "suite_name": "unit",
                    "class_name": None,
                    "test_name": "test_one",
                    "status": "passed",
                },
                {
                    "test_case_id": "suite-0001-case-0002",
                    "suite_id": "suite-0001",
                    "suite_name": "unit",
                    "class_name": None,
                    "test_name": "test_two",
                    "status": "failure",
                },
            ],
            criterion_mappings=[
                {
                    "criterion_id": "AC-01",
                    "test_case_ids": mapped_case_ids,
                }
            ],
            limitations=["External non-gating context."],
        )
    ]
    return ReviewBundle.model_validate(bundle.model_dump(mode="python"))


def test_comparison_preserves_legacy_unlinked_manual_verification_as_needs_review() -> None:
    previous = bundle_with(head_sha="old")
    current = bundle_with(head_sha="new")
    current.resolutions = [
        HumanResolution(
            criterion_id="AC-01",
            decision=HumanDecision.MANUALLY_VERIFIED,
            claimed_evidence_level=EvidenceLevel.E3,
            reviewer="QA",
            comment="Observed the scenario",
        )
    ]
    current.gate = evaluate_gate(
        current.review,
        current.criteria,
        current.findings,
        current.resolutions,
    )

    comparison = compare_reviews(previous, current)

    assert current.runtime_evidence == []
    assert current.resolutions[0].runtime_evidence_id is None
    assert current.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert "runtime_verification_reconfirmation_required" in current.gate.reason_codes
    assert comparison.current_gate is GateVerdict.NEEDS_REVIEW


def bundle(*, head_sha: str, status: FindingStatus, with_evidence: bool) -> ReviewBundle:
    review = Review(
        repository="acme/widget",
        pr_number=1,
        base_sha="base",
        head_sha=head_sha,
        input_origin=ReviewInputOrigin.CONSTRUCTED_DEMO,
        check_state=CheckState.PASSING,
        ci_observation=passing_ci_observation(),
        criteria_confirmed=True,
        final_acceptance=with_evidence,
    )
    evidence = []
    if with_evidence:
        evidence.append(
            EvidenceItem(
                evidence_id="EV-new",
                criterion_id="AC-01",
                evidence_type=EvidenceType.IMPLEMENTATION,
                evidence_level=EvidenceLevel.E1,
                file_path="src/export.py",
                line_start=2,
                line_end=2,
                commit_sha=head_sha,
                permalink=f"https://github.com/acme/widget/blob/{head_sha}/src/export.py#L2-L2",
                excerpt="export_csv()",
                matching_rule="exact_identifier",
                relevance_reason="Matches export criterion",
                relevance_score=1.0,
            )
        )
    resolutions = [
        HumanResolution(
            criterion_id="AC-01",
            decision=(HumanDecision.ACCEPTED if with_evidence else HumanDecision.CHANGE_REQUIRED),
            comment="Reviewed candidate evidence" if with_evidence else "",
        )
    ]
    findings = [
        Finding(
            criterion_id="AC-01",
            status=status,
            evidence_level=EvidenceLevel.E1 if with_evidence else EvidenceLevel.E0,
            reason="Result",
            recommended_action="Review",
            evidence_ids=[item.evidence_id for item in evidence],
            missing_evidence=[] if with_evidence else ["Implementation evidence"],
        )
    ]
    criteria = [Criterion(criterion_id="AC-01", text="Export CSV")]
    review.criteria_source_provenance = build_criteria_source_provenance(
        source_uri="https://example.test/requirements",
        source_text="Export CSV",
        criteria=criteria,
        confirmed_by="Fixture owner",
        confirmed_at=review.created_at,
    )
    review.changed_file_inventory = ChangedFileInventory(
        head_sha=head_sha,
        files=[ChangedFileScope(path="src/export.py", status="modified")]
        if with_evidence else [],
    )
    gate = evaluate_gate(
        review,
        criteria,
        findings,
        resolutions,
        evidence,
    )
    return ReviewBundle(
        review=review,
        source_text="Export CSV",
        criteria=criteria,
        evidence=evidence,
        findings=findings,
        resolutions=resolutions,
        gate=gate,
    )


def test_comparison_reports_evidence_status_resolution_and_gate_changes() -> None:
    comparison = compare_reviews(
        bundle(head_sha="oldsha", status=FindingStatus.MISSING, with_evidence=False),
        bundle(head_sha="newsha", status=FindingStatus.EVIDENCE_FOUND, with_evidence=True),
    )

    assert comparison.previous_head_sha == "oldsha"
    assert comparison.current_head_sha == "newsha"
    assert comparison.added_evidence_ids == ["EV-new"]
    assert comparison.removed_evidence_ids == []
    assert comparison.changed_finding_statuses[0].criterion_id == "AC-01"
    assert comparison.changed_human_resolutions[0].current_decision is HumanDecision.ACCEPTED
    assert comparison.previous_gate is GateVerdict.BLOCKED
    assert comparison.current_gate is GateVerdict.READY
    reasons = comparison.gate_reason_comparison
    assert reasons is not None
    assert reasons.current_reason_codes == []
    assert reasons.no_longer_reported == ["blocking_criteria"]
    assert comparison.criteria_requiring_decision_review == ["AC-01"]


def test_unchanged_evidence_does_not_require_prior_decision_review() -> None:
    previous = bundle(
        head_sha="same-head",
        status=FindingStatus.EVIDENCE_FOUND,
        with_evidence=True,
    )
    current = previous.model_copy(deep=True)

    comparison = compare_reviews(previous, current)

    assert comparison.criteria_requiring_decision_review == []


def test_changed_evidence_requires_review_even_when_decision_text_is_unchanged() -> None:
    previous = bundle(
        head_sha="old-head",
        status=FindingStatus.EVIDENCE_FOUND,
        with_evidence=True,
    )
    current = bundle(
        head_sha="new-head",
        status=FindingStatus.EVIDENCE_FOUND,
        with_evidence=True,
    )

    comparison = compare_reviews(previous, current)

    assert comparison.changed_human_resolutions == []
    assert comparison.criteria_requiring_decision_review == ["AC-01"]


def test_exact_candidate_reference_is_unchanged() -> None:
    item = evidence("EV-AC-01-01", sha="same-head")

    comparison = compare_reviews(
        bundle_with(item, head_sha="same-head"),
        bundle_with(item.model_copy(deep=True), head_sha="same-head"),
    )

    assert [change.kind for change in comparison.evidence_changes] == [EvidenceChangeKind.UNCHANGED]


_GUARDED_EXPORT_CONTEXT = "if can_export(user):\n    export_csv(rows)"


@pytest.mark.parametrize(
    ("previous_context", "current_context", "current_head", "kind", "criteria_to_review"),
    [
        pytest.param(
            _GUARDED_EXPORT_CONTEXT, "if can_export(user):\nexport_csv(rows)", "a" * 40,
            EvidenceChangeKind.MODIFIED, ["AC-01"], id="changed-indentation",
        ),
        pytest.param(
            _GUARDED_EXPORT_CONTEXT, _GUARDED_EXPORT_CONTEXT, "b" * 40,
            EvidenceChangeKind.RELOCATED, ["AC-01"], id="same-context-across-heads",
        ),
        pytest.param(
            None, _GUARDED_EXPORT_CONTEXT, "a" * 40,
            EvidenceChangeKind.MODIFIED, ["AC-01"], id="context-now-recorded",
        ),
        pytest.param(
            None, None, "a" * 40,
            EvidenceChangeKind.UNCHANGED, [], id="both-contexts-unavailable",
        ),
    ],
)
def test_saved_comparison_tracks_recorded_candidate_context(
    tmp_path, previous_context, current_context, current_head, kind, criteria_to_review,
) -> None:
    previous_head = "a" * 40
    previous_item = evidence(
        "EV-AC-01-01", sha=previous_head, excerpt="export_csv(rows)",
    ).model_copy(update={"context_excerpt": previous_context})
    current_item = evidence(
        "EV-AC-01-01", sha=current_head, excerpt="export_csv(rows)",
    ).model_copy(update={"context_excerpt": current_context})
    previous = append_resolution(
        new_review_state(bundle_with(previous_item, head_sha=previous_head)),
        ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
            reviewer="Fixture reviewer", comment="Reviewed the recorded candidate.",
        ),
    )
    current = new_review_state(bundle_with(current_item, head_sha=current_head))
    store = JsonReviewStore(tmp_path / "reviews")
    paths = store.save(previous), store.save(current)
    before = tuple(path.read_bytes() for path in paths)

    selection = prepare_saved_comparison(store, current, previous.review.review_id)
    with locked_saved_comparison(store, selection) as comparison:
        exported = ReviewComparison.model_validate_json(export_comparison_json(comparison))

    change, = exported.evidence_changes
    assert change.previous is not None and change.current is not None
    assert change.previous.excerpt == change.current.excerpt == "export_csv(rows)"
    assert change.previous.permalink == previous_item.permalink
    assert change.current.permalink == current_item.permalink
    assert change.previous.context_excerpt == previous_context
    assert change.current.context_excerpt == current_context
    assert change.kind is kind
    if kind is EvidenceChangeKind.MODIFIED:
        assert "recorded candidate excerpt or surrounding context changed in the same file" in (
            change.reason.lower()
        )
    assert exported.criteria_requiring_decision_review == criteria_to_review
    resolution, = exported.changed_human_resolutions
    assert resolution.criterion_id == "AC-01"
    assert resolution.previous_decision is HumanDecision.ACCEPTED
    assert resolution.current_decision is None
    assert tuple(path.read_bytes() for path in paths) == before
    assert store.load(current.review.review_id).resolution_events == []


@pytest.mark.parametrize(
    ("current_head", "expected_kind", "expected_review_criteria"),
    [
        ("a" * 40, EvidenceChangeKind.UNCHANGED, []),
        ("b" * 40, EvidenceChangeKind.RELOCATED, ["AC-01"]),
    ],
    ids=["same-head", "different-head"],
)
def test_saved_comparison_accepts_repository_casing_without_changing_references(
    tmp_path, current_head, expected_kind, expected_review_criteria,
) -> None:
    previous_head = "a" * 40
    previous = _constructed_state(
        "case-previous", previous_head, added_path=False, repository="Acme/Widget",
    )
    current = _constructed_state(
        "case-current", current_head, added_path=False, repository="acme/widget",
    )
    previous = append_resolution(previous, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
        reviewer="Fixture reviewer", comment="Reviewed the candidate and its limitations.",
    ))
    store = JsonReviewStore(tmp_path / "reviews")
    paths = (store.save(previous), store.save(current))
    before = tuple(path.read_bytes() for path in paths)

    selection = prepare_saved_comparison(store, current, previous.review.review_id)
    with locked_saved_comparison(store, selection) as comparison:
        exported = ReviewComparison.model_validate_json(export_comparison_json(comparison))

    change, = exported.evidence_changes
    assert change.kind is expected_kind
    assert change.previous.permalink == (
        f"https://github.com/Acme/Widget/blob/{previous_head}/src/export.py#L1-L1"
    )
    assert change.current.permalink == (
        f"https://github.com/acme/widget/blob/{current_head}/src/export.py#L1-L1"
    )
    assert exported.criteria_requiring_decision_review == expected_review_criteria
    for context in (exported.decision_context_comparison, exported.final_acceptance_comparison):
        assert context.previous.repository == "Acme/Widget"
        assert context.current.repository == "acme/widget"
    assert tuple(path.read_bytes() for path in paths) == before


def test_sha_only_change_is_relocated() -> None:
    comparison = compare_reviews(
        bundle_with(evidence("EV-AC-01-01", sha="old"), head_sha="old"),
        bundle_with(evidence("EV-AC-01-01", sha="new"), head_sha="new"),
    )

    change = comparison.evidence_changes[0]
    assert change.kind is EvidenceChangeKind.RELOCATED
    assert change.previous is not None
    assert change.current is not None
    assert change.previous.commit_sha == "old"
    assert change.current.commit_sha == "new"


def test_line_only_change_is_relocated() -> None:
    comparison = compare_reviews(
        bundle_with(evidence("EV-old", sha="head", line=2), head_sha="head"),
        bundle_with(evidence("EV-new", sha="head", line=8), head_sha="head"),
    )

    assert comparison.evidence_changes[0].kind is EvidenceChangeKind.RELOCATED


def test_path_only_change_is_relocated() -> None:
    comparison = compare_reviews(
        bundle_with(evidence("EV-old", sha="head", path="src/export.py"), head_sha="head"),
        bundle_with(evidence("EV-new", sha="head", path="src/csv/export.py"), head_sha="head"),
    )

    assert comparison.evidence_changes[0].kind is EvidenceChangeKind.RELOCATED


def test_same_positional_id_with_changed_excerpt_is_modified() -> None:
    comparison = compare_reviews(
        bundle_with(evidence("EV-AC-01-01", sha="old", excerpt="return csv"), head_sha="old"),
        bundle_with(evidence("EV-AC-01-01", sha="new", excerpt="return safe_csv"), head_sha="new"),
    )

    change = comparison.evidence_changes[0]
    assert change.kind is EvidenceChangeKind.MODIFIED
    assert change.previous is not None
    assert change.current is not None
    assert change.previous.excerpt == "return csv"
    assert change.current.excerpt == "return safe_csv"


def test_unmatched_candidates_are_added_and_removed_with_compatibility_ids() -> None:
    comparison = compare_reviews(
        bundle_with(evidence("EV-removed", sha="old", path="src/removed.py"), head_sha="old"),
        bundle_with(
            evidence("EV-added", sha="new", path="src/added.py", excerpt="new_candidate()"),
            head_sha="new",
        ),
    )

    assert [change.kind for change in comparison.evidence_changes] == [
        EvidenceChangeKind.ADDED,
        EvidenceChangeKind.REMOVED,
    ]
    assert comparison.added_evidence_ids == ["EV-added"]
    assert comparison.removed_evidence_ids == ["EV-removed"]
    assert comparison.evidence_change_counts.added == 1
    assert comparison.evidence_change_counts.removed == 1


def test_ambiguous_relocation_falls_back_to_removed_and_added() -> None:
    previous = bundle_with(
        evidence("EV-old-1", sha="old", path="src/a.py"),
        evidence("EV-old-2", sha="old", path="src/b.py"),
        head_sha="old",
    )
    current = bundle_with(
        evidence("EV-new-1", sha="new", path="src/c.py", line=4),
        evidence("EV-new-2", sha="new", path="src/d.py", line=4),
        head_sha="new",
    )

    kinds = [change.kind for change in compare_reviews(previous, current).evidence_changes]

    assert kinds.count(EvidenceChangeKind.REMOVED) == 2
    assert kinds.count(EvidenceChangeKind.ADDED) == 2
    assert EvidenceChangeKind.RELOCATED not in kinds


def test_ambiguous_modification_falls_back_to_removed_and_added() -> None:
    previous = bundle_with(
        evidence("EV-old-1", sha="old", excerpt="first old"),
        evidence("EV-old-2", sha="old", excerpt="second old"),
        head_sha="old",
    )
    current = bundle_with(
        evidence("EV-new-1", sha="new", excerpt="first new"),
        evidence("EV-new-2", sha="new", excerpt="second new"),
        head_sha="new",
    )

    kinds = [change.kind for change in compare_reviews(previous, current).evidence_changes]

    assert kinds.count(EvidenceChangeKind.REMOVED) == 2
    assert kinds.count(EvidenceChangeKind.ADDED) == 2
    assert EvidenceChangeKind.MODIFIED not in kinds


def test_comparison_output_is_stable_when_evidence_input_order_changes() -> None:
    old_items = [
        evidence("EV-old-1", sha="old", path="src/a.py"),
        evidence("EV-old-2", sha="old", path="src/b.py", excerpt="removed()"),
    ]
    new_items = [
        evidence("EV-new-1", sha="new", path="src/a.py", excerpt="changed()"),
        evidence("EV-new-2", sha="new", path="src/c.py", excerpt="added()"),
    ]

    previous = bundle_with(*old_items, head_sha="old")
    current = bundle_with(*new_items, head_sha="new")
    ordered = compare_reviews(previous, current)
    reversed_previous = previous.model_copy(deep=True)
    reversed_current = current.model_copy(deep=True)
    reversed_previous.evidence.reverse()
    reversed_current.evidence.reverse()
    reversed_input = compare_reviews(reversed_previous, reversed_current)

    assert ordered.model_dump(mode="json") == reversed_input.model_dump(mode="json")


@pytest.mark.parametrize(
    ("kind", "previous_present", "current_present"),
    [
        (EvidenceChangeKind.UNCHANGED, False, True),
        (EvidenceChangeKind.RELOCATED, True, False),
        (EvidenceChangeKind.MODIFIED, False, False),
        (EvidenceChangeKind.ADDED, True, True),
        (EvidenceChangeKind.REMOVED, True, True),
    ],
)
def test_change_model_rejects_references_that_do_not_match_kind(
    kind: EvidenceChangeKind, previous_present: bool, current_present: bool
) -> None:
    reference = EvidenceReference.from_item(evidence("EV-1", sha="head"))

    with pytest.raises(ValidationError):
        EvidenceChange(
            criterion_id="AC-01",
            kind=kind,
            previous=reference if previous_present else None,
            current=reference if current_present else None,
            reason="Observable change",
        )


def test_change_model_rejects_blank_criterion_identity() -> None:
    reference = EvidenceReference.from_item(evidence("EV-1", sha="head")).model_copy(
        update={"criterion_id": " "}
    )

    with pytest.raises(ValidationError, match="criterion ID"):
        EvidenceChange(
            criterion_id=" ",
            kind=EvidenceChangeKind.ADDED,
            current=reference,
            reason="Candidate appears only in the current review.",
        )


def test_change_model_rejects_blank_reason() -> None:
    reference = EvidenceReference.from_item(evidence("EV-1", sha="head"))

    with pytest.raises(ValidationError, match="non-whitespace text"):
        EvidenceChange(
            criterion_id="AC-01",
            kind=EvidenceChangeKind.ADDED,
            current=reference,
            reason=" ",
        )


def test_change_model_rejects_reference_for_a_different_criterion() -> None:
    reference = EvidenceReference.from_item(evidence("EV-1", sha="head"))

    with pytest.raises(ValidationError, match="change criterion ID"):
        EvidenceChange(
            criterion_id="AC-02",
            kind=EvidenceChangeKind.ADDED,
            current=reference,
            reason="Candidate appears only in the current review.",
        )


@pytest.mark.parametrize(
    ("field_name", "field_value", "message", "reason"),
    [
        (
            "repository", "acme/other", "same repository",
            ComparisonRejectionReason.DIFFERENT_REPOSITORY,
        ),
        ("pr_number", 2, "same pull request", ComparisonRejectionReason.DIFFERENT_PULL_REQUEST),
    ],
)
def test_comparison_relationship_rejects_different_pull_request_identity(
    field_name: str, field_value: str | int, message: str, reason: ComparisonRejectionReason,
) -> None:
    previous = bundle(head_sha="old-head", status=FindingStatus.MISSING, with_evidence=False)
    current = bundle(head_sha="new-head", status=FindingStatus.MISSING, with_evidence=False)
    current.review = current.review.model_copy(update={field_name: field_value})

    with pytest.raises(ComparisonIncompatible, match=message) as rejected:
        compare_reviews(previous, current)
    assert rejected.value.reason is reason


def test_comparison_relationship_rejects_changed_ordered_criteria() -> None:
    previous = bundle_with(
        evidence("EV-AC-01", sha="old-head", criterion_id="AC-01"),
        evidence("EV-AC-02", sha="old-head", criterion_id="AC-02"),
        head_sha="old-head",
    )
    current = bundle_with(
        evidence("EV-AC-01", sha="new-head", criterion_id="AC-01"),
        evidence("EV-AC-02", sha="new-head", criterion_id="AC-02"),
        head_sha="new-head",
    )
    current.criteria = list(reversed(current.criteria))
    current.review = current.review.model_copy(
        update={
            "criteria_source_provenance": build_criteria_source_provenance(
                source_uri="https://example.test/requirements",
                source_text=current.source_text,
                criteria=current.criteria,
                confirmed_by="Fixture owner",
                confirmed_at=current.review.created_at,
            )
        }
    )

    with pytest.raises(
        ComparisonIncompatible, match="identical ordered criterion definitions",
    ) as rejected:
        compare_reviews(previous, current)
    assert rejected.value.reason is ComparisonRejectionReason.DIFFERENT_CRITERIA


@pytest.mark.parametrize(
    ("field_name", "field_value"),
    [
        ("source_uri", "https://example.test/other-requirements"),
        ("source_revision", "revision-2"),
    ],
)
def test_comparison_relationship_rejects_incompatible_criteria_source_provenance(
    field_name: str, field_value: str
) -> None:
    previous = bundle(head_sha="old-head", status=FindingStatus.MISSING, with_evidence=False)
    current = bundle(head_sha="new-head", status=FindingStatus.MISSING, with_evidence=False)
    provenance = current.review.criteria_source_provenance
    assert provenance is not None
    current.review = current.review.model_copy(
        update={
            "criteria_source_provenance": provenance.model_copy(update={field_name: field_value})
        }
    )

    with pytest.raises(
        ComparisonIncompatible, match="compatible criteria-source provenance",
    ) as rejected:
        compare_reviews(previous, current)
    assert rejected.value.reason is ComparisonRejectionReason.DIFFERENT_CRITERIA_SOURCE


def test_comparison_relationship_rejects_missing_criteria_source_provenance() -> None:
    previous = bundle(head_sha="old-head", status=FindingStatus.MISSING, with_evidence=False)
    current = bundle(head_sha="new-head", status=FindingStatus.MISSING, with_evidence=False)
    current.review = current.review.model_copy(update={"criteria_source_provenance": None})

    with pytest.raises(ComparisonIncompatible, match="criteria-source provenance") as rejected:
        compare_reviews(previous, current)
    assert rejected.value.reason is ComparisonRejectionReason.MISSING_CRITERIA_SOURCE


def test_comparison_relationship_allows_new_confirmation_attestation() -> None:
    previous = bundle(head_sha="old-head", status=FindingStatus.MISSING, with_evidence=False)
    current = bundle(head_sha="new-head", status=FindingStatus.MISSING, with_evidence=False)
    provenance = current.review.criteria_source_provenance
    assert provenance is not None
    current.review = current.review.model_copy(
        update={
            "criteria_source_provenance": provenance.model_copy(
                update={
                    "confirmed_by": "Second fixture owner",
                    "confirmed_at": provenance.confirmed_at + timedelta(minutes=5),
                }
            )
        }
    )

    comparison = compare_reviews(previous, current)

    assert comparison.current_head_sha == "new-head"


def test_comparison_relationship_rejects_candidate_from_unrelated_head() -> None:
    previous = bundle_with(
        evidence("EV-old", sha="old-head"),
        head_sha="old-head",
    )
    current = bundle_with(
        evidence("EV-new", sha="new-head"),
        head_sha="new-head",
    )
    current.evidence[0] = current.evidence[0].model_copy(
        update={"commit_sha": "unrelated-head"}
    )

    with pytest.raises(ValueError, match="candidate head must match review head"):
        compare_reviews(previous, current)


def test_comparison_relationship_rejects_non_exact_live_public_head() -> None:
    previous = bundle(head_sha="old-head", status=FindingStatus.MISSING, with_evidence=False)
    current = bundle(head_sha="new-head", status=FindingStatus.MISSING, with_evidence=False)
    for review_bundle in (previous, current):
        review_bundle.review = review_bundle.review.model_copy(
            update={
                "input_origin": ReviewInputOrigin.LIVE_PUBLIC_GITHUB,
                "repository_visibility": RepositoryVisibility.VERIFIED_PUBLIC,
            }
        )

    with pytest.raises(ComparisonIncompatible, match="exact head SHAs") as rejected:
        compare_reviews(previous, current)
    assert rejected.value.reason is ComparisonRejectionReason.MISSING_EXACT_HEAD


def test_comparison_relationship_rejects_non_exact_legacy_unknown_head() -> None:
    previous = bundle(head_sha="old-head", status=FindingStatus.MISSING, with_evidence=False)
    current = bundle(head_sha="new-head", status=FindingStatus.MISSING, with_evidence=False)
    for review_bundle in (previous, current):
        review_bundle.review = review_bundle.review.model_copy(
            update={"input_origin": ReviewInputOrigin.LEGACY_UNKNOWN}
        )

    with pytest.raises(ValueError, match="exact head SHAs"):
        compare_reviews(previous, current)


def test_comparison_projects_unchanged_added_removed_and_mapping_modified_junit_imports() -> None:
    head = "a" * 40
    base = bundle_with(head_sha=head)
    unchanged_previous = with_junit_import(
        base, artifact_digest="b" * 64, mapped_case_ids=["suite-0001-case-0001"]
    )
    unchanged_current = with_junit_import(
        base, artifact_digest="b" * 64, mapped_case_ids=["suite-0001-case-0001"]
    )

    unchanged = compare_reviews(unchanged_previous, unchanged_current)
    assert [item.kind.value for item in unchanged.junit_import_changes] == ["unchanged"]
    assert unchanged.junit_import_changes[0].artifact_sha256 == "b" * 64

    modified_current = with_junit_import(
        base,
        artifact_digest="b" * 64,
        mapped_case_ids=["suite-0001-case-0001", "suite-0001-case-0002"],
    )
    modified = compare_reviews(unchanged_previous, modified_current)
    assert [item.kind.value for item in modified.junit_import_changes] == ["mapping_modified"]
    assert modified.junit_import_changes[0].previous is not None
    assert modified.junit_import_changes[0].current is not None

    different_current = with_junit_import(
        base, artifact_digest="c" * 64, mapped_case_ids=["suite-0001-case-0001"]
    )
    different = compare_reviews(unchanged_previous, different_current)
    assert [item.kind.value for item in different.junit_import_changes] == [
        "removed",
        "added",
    ]
    removed, added = different.junit_import_changes
    assert removed.active_mapping_changes()[0].current == "No import"
    assert added.active_mapping_changes()[0].previous == "No import"


@pytest.mark.parametrize("changed_field", ["parser_warnings", "limitations", "test_cases"])
def test_comparison_reports_changed_sanitized_junit_context(changed_field: str) -> None:
    base = bundle_with(head_sha="a" * 40)
    previous = with_junit_import(
        base, artifact_digest="b" * 64, mapped_case_ids=["suite-0001-case-0001"]
    )
    current = previous.model_copy(deep=True)
    payload = current.junit_evidence_imports[0].model_dump(mode="python")
    if changed_field == "test_cases":
        payload["test_cases"][0]["status"] = "failure"
        payload["totals"]["passed"] = 0
        payload["totals"]["failures"] = 2
    elif changed_field == "parser_warnings":
        payload["parser_warnings"] = ["A sanitized parser warning changed."]
    else:
        payload["limitations"] = ["Different external context limitation."]
    current.junit_evidence_imports = [JUnitEvidenceImport.model_validate(payload)]
    current = ReviewBundle.model_validate(current.model_dump(mode="python"))

    comparison = compare_reviews(previous, current)

    assert [item.kind.value for item in comparison.junit_import_changes] == ["context_modified"]
    assert comparison.junit_import_changes[0].previous.context_sha256 != (
        comparison.junit_import_changes[0].current.context_sha256
    )


def test_changed_junit_mapping_requires_review_only_for_previously_resolved_criteria() -> None:
    head = "a" * 40
    base = bundle_with(
        evidence("EV-AC-01", sha=head, criterion_id="AC-01"),
        evidence("EV-AC-02", sha=head, criterion_id="AC-02"),
        head_sha=head,
    )
    base.resolutions = [
        HumanResolution(
            criterion_id=criterion_id,
            decision=HumanDecision.ACCEPTED,
            comment="Owner reviewed existing evidence.",
        )
        for criterion_id in ("AC-01", "AC-02")
    ]
    base.gate = evaluate_gate(
        base.review, base.criteria, base.findings, base.resolutions, base.evidence
    )
    previous = with_junit_import(
        base, artifact_digest="d" * 64, mapped_case_ids=["suite-0001-case-0001"]
    )
    current = with_junit_import(
        base,
        artifact_digest="d" * 64,
        mapped_case_ids=["suite-0001-case-0001", "suite-0001-case-0002"],
    )

    comparison = compare_reviews(previous, current)

    assert comparison.criteria_requiring_decision_review == ["AC-01"]
    assert previous.resolutions == current.resolutions
    assert previous.gate == current.gate


def test_comparison_revalidates_junit_import_relationships_before_projection() -> None:
    head = "a" * 40
    valid = with_junit_import(
        bundle_with(head_sha=head),
        artifact_digest="e" * 64,
        mapped_case_ids=["suite-0001-case-0001"],
    )
    tampered = valid.model_copy(deep=True)
    imported = tampered.junit_evidence_imports[0]
    object.__setattr__(imported, "head_sha", "f" * 40)

    with pytest.raises(ValidationError, match="JUnit import identity"):
        compare_reviews(valid, tampered)


def citation_pair(
    previous_ids=("A", "B"), current_ids=("A",), *, comment="Reviewed the cited lines.",
):
    sha = "a" * 40
    bundle = bundle_with(
        evidence("A", sha=sha), evidence("B", sha=sha, line=3, excerpt="write_csv()"),
        head_sha=sha,
    )
    bundle.findings[0].evidence_ids = list(previous_ids)
    previous = append_resolution(
        new_review_state(bundle),
        ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
            reviewer="Fixture reviewer", comment=comment,
        ),
    ).bundle
    current = previous.model_copy(deep=True)
    current.findings[0].evidence_ids = list(current_ids)
    return previous, current


@pytest.mark.parametrize(
    "old,new,renumber,started,stopped",
    [
        (("A", "B"), ("A",), False, 0, 1),
        (("A",), ("A", "B"), False, 1, 0),
        (("A",), ("B",), True, 0, 0),  # Same line, different ID
        (("A",), ("A",), True, 1, 1),  # Same ID, different line
    ],
)
def test_finding_citation_change_follows_candidate_identity(old, new, renumber, started, stopped):
    previous, current = citation_pair(old, new)
    if renumber:
        current.evidence[0].evidence_id, current.evidence[1].evidence_id = "B", "A"
    before = previous.model_dump_json(), current.model_dump_json()
    comparison = compare_reviews(previous, current)
    assert comparison.evidence_change_counts.unchanged == 2
    assert comparison.file_scope.previous.cited_paths == comparison.file_scope.current.cited_paths
    assert not comparison.changed_finding_statuses and not comparison.changed_human_resolutions
    assert comparison.previous_gate == comparison.current_gate
    expected = ["AC-01"] if started or stopped else []
    assert comparison.criteria_requiring_decision_review == expected
    restored = ReviewComparison.model_validate_json(export_comparison_json(comparison))
    report = export_comparison_markdown(restored)
    assert report.count("Finding started citing this candidate") == started
    assert report.count("Finding stopped citing this candidate") == stopped
    assert (r"AC\-01 · Finding citations changed" in report) == bool(started or stopped)
    assert (previous.model_dump_json(), current.model_dump_json()) == before


def note_citation_pair(comment="Checked EV-AC-01-01.", *, swap=True):
    previous, current = citation_pair(current_ids=("A", "B"), comment=comment)
    for bundle, numbers in ((previous, (1, 2)), (current, (2, 1) if swap else (3, 2))):
        ids = [f"EV-AC-01-{number:02d}" for number in numbers]
        for item, eid in zip(bundle.evidence, ids, strict=True):
            item.evidence_id = eid
        bundle.findings[0].evidence_ids = sorted(ids)
    return previous, current


@pytest.mark.parametrize("swap,detail", [
    (True, "now points to another candidate"), (False, "is absent from current findings"),
])
def test_prior_note_citations_follow_ids_without_changing_candidate_pairing(swap, detail):
    previous, current = note_citation_pair("Checked EV-AC-01-01 twice. EV-AC-01-01.", swap=swap)
    before = previous.model_dump_json(), current.model_dump_json()
    comparison = compare_reviews(previous, current)
    assert comparison.evidence_change_counts.unchanged == 2
    assert not comparison.citation_recheck_ids()
    assert comparison.criteria_requiring_decision_review == ["AC-01"]
    reason = f"Prior note · EV-AC-01-01 {detail}"
    restored = ReviewComparison.model_validate_json(export_comparison_json(comparison))
    assert restored.decision_recheck_reasons() == {"AC-01": (reason,)}
    assert rf"AC\-01 · {reason}" in export_comparison_markdown(restored)
    assert previous.gate == current.gate
    assert (previous.model_dump_json(), current.model_dump_json()) == before

    legacy = restored.model_dump(mode="json")
    legacy["criteria_requiring_decision_review"] = []
    earlier = ReviewComparison.model_validate(legacy)
    assert earlier.decision_recheck_reasons() == {"AC-01": (reason,)}
    legacy.pop("decision_context_comparison")
    legacy.pop("final_acceptance_comparison")
    assert not ReviewComparison.model_validate(legacy).decision_recheck_reasons()


@pytest.mark.parametrize("comment", [
    "Checked both lines.", "https://example.test/EV-AC-01-01", "EV-AC-01-01-extra",
    "Checked EV-AC-01-03.", "Checked ev-ac-01-01.",
])
def test_renumbering_without_a_previous_explicit_citation_needs_no_recheck(comment):
    old, new = note_citation_pair(comment)
    assert not compare_reviews(old, new).decision_recheck_reasons()
    assert not compare_reviews(old, old).decision_recheck_reasons()


def test_unpaired_duplicate_lines_do_not_prove_a_note_id_was_reassigned():
    old, _ = note_citation_pair()
    old.evidence[1] = old.evidence[0].model_copy(update={"evidence_id": "EV-AC-01-02"})
    pair = compare_reviews(old, old)
    assert pair.evidence_change_counts.removed == 2
    assert pair.decision_recheck_reasons()["AC-01"] == ("Candidate references changed",)


@pytest.mark.parametrize("problem", ["ambiguous", "foreign"])
def test_scope_citation_identity_must_be_unambiguous_at_export(problem):
    pair = compare_reviews(*citation_pair())
    if problem == "ambiguous":
        pair.evidence_changes.append(pair.evidence_changes[-1].model_copy(deep=True))
    else:
        row = pair.evidence_changes[-1]
        row.criterion_id = row.previous.criterion_id = row.current.criterion_id = "AC-02"
        pair.file_scope.previous.finding_evidence_ids["AC-01"] = ["A"]
    with pytest.raises(ValidationError, match="scope candidate"):
        export_comparison_json(pair)


@pytest.mark.parametrize("old,new,kind", [
    ("    export_csv()", "export_csv()", EvidenceChangeKind.MODIFIED),
    ("if allowed:\n\texport_csv()", "if allowed:\nexport_csv()", EvidenceChangeKind.MODIFIED),
    ("if allowed:\r\n    export_csv()", "if allowed:\n    export_csv()",
     EvidenceChangeKind.UNCHANGED),
])
def test_excerpt_only_comparison_preserves_recorded_whitespace(old, new, kind):
    previous, current = citation_pair(("A",), ("A",))
    previous.evidence[0].excerpt, current.evidence[0].excerpt = old, new
    pair = compare_reviews(previous, current)
    change, = [row for row in pair.evidence_changes if row.previous.evidence_id == "A"]
    assert change.kind is kind
    assert change.previous.excerpt == old and change.current.excerpt == new
    assert bool(pair.criteria_requiring_decision_review) == (kind is EvidenceChangeKind.MODIFIED)
    assert pair.previous_gate == pair.current_gate


@pytest.mark.parametrize(("before", "after", "label"), [
    (("A", "B"), ("A",), "E2 → E1"),
    (("A",), ("B",), "E1 → E2"),
    (("B",), (), "E2 → E0"),
    ((), ("B",), "E0 → E2"),
    (("B",), ("A", "B"), ""),
])
def test_cited_levels_follow_only_finding_links_across_saved_comparisons(before, after, label):
    sha = "a" * 40
    first = bundle_with(
        evidence("A", sha=sha),
        evidence("B", sha=sha, evidence_type=EvidenceType.TEST, path="tests/test_export.py"),
        head_sha=sha,
    )
    second = first.model_copy(deep=True)
    for bundle, ids in ((first, before), (second, after)):
        finding = bundle.findings[0]
        finding.evidence_ids = list(ids)
        finding.evidence_level = max(
            (e.evidence_level for e in bundle.evidence if e.evidence_id in ids),
            key=lambda level: level.rank, default=EvidenceLevel.E0,
        )
        finding.status = FindingStatus.PARTIAL
        finding.missing_evidence = ["External verification is still missing"]
        bundle.gate = evaluate_gate(
            bundle.review, bundle.criteria, bundle.findings, [], bundle.evidence,
        )
    original = first.model_dump_json(), second.model_dump_json()
    pair = compare_reviews(first, second)
    assert pair.evidence_change_counts.unchanged == 2
    assert not pair.changed_finding_statuses and not pair.decision_recheck_reasons()
    restored = ReviewComparison.model_validate_json(export_comparison_json(pair))
    assert restored.cited_level_changes() == ({"AC-01": label} if label else {})
    report = export_comparison_markdown(restored)
    if label:
        assert rf"AC\-01 · Cited static evidence · {label}" in report
        assert "E2 is test source" in report and "does not establish execution" in report
    else:
        assert "Cited static evidence ·" not in report
    assert (first.model_dump_json(), second.model_dump_json()) == original
