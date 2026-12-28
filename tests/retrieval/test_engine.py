import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import scopeproof_core.retrieval.engine as retrieval_engine
from scopeproof_core.retrieval.engine import (
    _evidence_type,
    classify_changed_path_evidence_type,
    retrieve_evidence,
)
from scopeproof_core.schemas.models import (
    ChangedFile,
    ChangedLine,
    CheckState,
    Criterion,
    EvidenceLevel,
    EvidenceType,
    FindingStatus,
    LineChangeType,
    PullRequestSnapshot,
    RetrievalOutcome,
    RetrievedFile,
)
from scopeproof_core.verification.service import build_findings


def r001_structural_snapshot() -> PullRequestSnapshot:
    payload = json.loads(
        (Path(__file__).parents[1] / "fixtures" / "r001_structural_pr.json").read_text(
            encoding="utf-8"
        )
    )
    return PullRequestSnapshot.model_validate(payload)


def snapshot_with_files(files: list[ChangedFile]) -> PullRequestSnapshot:
    return PullRequestSnapshot(
        repository="acme/widget",
        pr_number=7,
        title="Export CSV",
        description="Adds export",
        html_url="https://github.com/acme/widget/pull/7",
        base_sha="base123",
        head_sha="head123",
        check_state=CheckState.PASSING,
        fetched_at=datetime.now(UTC),
        files=files,
    )


def changed_file(path: str, lines: list[tuple[LineChangeType, int, str]]) -> ChangedFile:
    return ChangedFile(
        path=path,
        status="modified",
        lines=[
            ChangedLine(change_type=kind, line_number=number, content=content)
            for kind, number, content in lines
        ],
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/test_widget.py", EvidenceType.TEST),
        ("DOCS/guide.txt", EvidenceType.DOCUMENTATION),
        ("src/alembic/versions/v1.py", EvidenceType.CONTRACT),
        ("src/widget.py", EvidenceType.IMPLEMENTATION),
        ("src/evaluations/widget.py", EvidenceType.IMPLEMENTATION),
    ],
)
def test_public_path_classifier_preserves_existing_file_classifier(
    path: str, expected: EvidenceType
) -> None:
    file = ChangedFile(path=path, status="modified")

    assert classify_changed_path_evidence_type(path) is expected
    assert _evidence_type(file) is expected


def test_retrieval_links_identifier_and_excludes_deleted_lines() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/analytics.py",
                [
                    (LineChangeType.REMOVED, 4, 'track("research_exported_old")'),
                    (LineChangeType.ADDED, 5, 'track("research_exported")'),
                ],
            )
        ]
    )
    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-01", text="Record research_exported")]
    )
    assert [item.excerpt for item in evidence] == ['track("research_exported")']
    assert all(item.commit_sha == "head123" for item in evidence)
    assert evidence[0].matching_rule == "exact_identifier"


@pytest.mark.parametrize(
    ("required", "lookalike"),
    [
        ("export_csv", "_export_csv"),
        ("_export_csv", "export_csv"),
        ("_helper", "helper"),
        ("export_csv", "éexport_csv"),
        ("éexport_csv", "export_csv"),
    ],
)
def test_exact_identifier_retrieval_requires_the_complete_token(
    required: str, lookalike: str,
) -> None:
    criteria = [Criterion(criterion_id="AC-01", text=f"Expose `{required}` for callers")]
    lookalike_source = changed_file(
        "src/report.py", [(LineChangeType.ADDED, 7, f"def {lookalike}(rows):")]
    )
    without_match = retrieval_engine.retrieve_evidence_with_diagnostics(
        snapshot_with_files([lookalike_source]), criteria,
    )
    diagnostic, = without_match.diagnostics
    assert diagnostic.exact_identifiers == [required]
    assert diagnostic.outcome is RetrievalOutcome.EXACT_IDENTIFIER_NOT_FOUND
    assert without_match.evidence == []

    lookalike_source.lines.append(ChangedLine(
        change_type=LineChangeType.ADDED, line_number=8, content=f"def {required}(rows):",
    ))
    match = retrieval_engine.retrieve_evidence_with_diagnostics(
        snapshot_with_files([lookalike_source]), criteria,
    )
    item, = match.evidence
    assert item.line_start == 8
    assert item.matching_rule == "exact_identifier"


def test_underscore_placeholders_do_not_create_a_required_identifier() -> None:
    criteria = [Criterion(criterion_id="AC-01", text="Export printable receipts ___")]
    snapshot = snapshot_with_files([
        changed_file("src/report.py", [(LineChangeType.ADDED, 7, "Export printable receipts")])
    ])
    result = retrieval_engine.retrieve_evidence_with_diagnostics(snapshot, criteria)

    assert result.diagnostics[0].exact_identifiers == []
    assert result.evidence[0].matching_rule == "keyword_overlap"


def test_test_filename_alone_does_not_create_test_evidence() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "tests/test_export.py",
                [(LineChangeType.ADDED, 3, "def test_unrelated_dashboard_title():")],
            )
        ]
    )
    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-01", text="Failed export shows an error")]
    )
    assert not any(item.evidence_type is EvidenceType.TEST for item in evidence)


def test_matching_test_line_is_e2_candidate_evidence() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "tests/test_export.py",
                [(LineChangeType.ADDED, 3, "def test_export_csv_download():")],
            )
        ]
    )
    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-01", text="User can export CSV")]
    )
    assert evidence[0].evidence_type is EvidenceType.TEST
    assert evidence[0].evidence_level.value == "E2"
    assert "Candidate test evidence requires reviewer confirmation" in evidence[0].limitations


@pytest.mark.parametrize("path", [
    "tests/README.md", "test_guide.rst", "EVALS/guide.SPEC.MD", "tests/README.markdown",
    "EVALS/Guide.MDOWN", "tests/guide.mkdn", "tests/guide.mkd", "eval/guide.mdwn",
    "test_guide.adoc", "docs/export.spec.AsciiDoc",
    "src/guide.markdown", "contracts/export.adoc", "tests/guide.MDX", "eval/test_intro.qmd",
])
@pytest.mark.parametrize("unchanged", [False, True])
def test_documentation_preserves_the_test_evidence_gap(path: str, unchanged: bool) -> None:
    _check_static_gap(path, unchanged, EvidenceType.DOCUMENTATION)


@pytest.mark.parametrize("path", [
    "web/__tests__/__snapshots__/orders.spec.ts.snap", "tests/orders.test.js.snap",
    "web/__snapshots__/orders.ts.snap",
    "tests/types.d.ts", "orders.test.d.cts", "test_schema.d.mts", "src/orders.d.ts",
])
@pytest.mark.parametrize("unchanged", [False, True])
def test_declarations_and_expected_outputs_preserve_the_test_evidence_gap(path, unchanged):
    _check_static_gap(path, unchanged, EvidenceType.CONTRACT)


def _check_static_gap(path: str, unchanged: bool, expected: EvidenceType) -> None:
    text = "Export printable receipts"
    snapshot = snapshot_with_files(
        [] if unchanged else [changed_file(path, [(LineChangeType.ADDED, 1, text)])]
    )
    candidates = []
    if unchanged:
        candidates.append(RetrievedFile(
            path=path, content=text, commit_sha=snapshot.head_sha, retrieval_reason="Fixture",
        ))
    criteria = [
        Criterion(criterion_id="AC-01", text=text, required_evidence_level=EvidenceLevel.E2)
    ]

    evidence = retrieve_evidence(snapshot, criteria, unchanged_files=candidates)
    item, = evidence
    finding, = build_findings(criteria, evidence, snapshot.ingestion_state)

    assert item.file_path == path
    assert item.evidence_type is expected
    assert item.evidence_level is EvidenceLevel.E1
    assert finding.status is FindingStatus.PARTIAL
    assert finding.missing_evidence == ["Evidence at required level E2"]


@pytest.mark.parametrize(("path", "text"), [
    ("src/payments/orders_test.py", "assert order_cancelled()"),
    ("pkg/orders_test.go", "func TestCancel(t *testing.T) { order_cancelled() }"),
    ("cypress/e2e/orders.cy.ts", "expect(event.type).to.eq('order_cancelled')"),
    ("web/cypress/e2e/admin/orders.cy.tsx", "expect(order_cancelled()).to.be.true"),
    ("cypress/e2e/checkout.cy.js", "cy.contains('order_cancelled')"),
    ("cypress/e2e/store.cy.jsx", "expect(result).to.eq('order_cancelled')"),
    ("web/__tests__/orders.ts", "expect(order_cancelled()).toBe(true)"),
    ("web/__tests__/units/orders.jsx", 'it("order_cancelled", runCase)'),
    ("web/__tests__/orders.mjs", "expect(order_cancelled()).toBe(true)"),
    ("web/__tests__/orders.cts", "expect(order_cancelled()).toBe(true)"),
    ("__tests__/orders.tsx", 'test.skip("order_cancelled", handler)'),
])
@pytest.mark.parametrize("unchanged", [False, True])
def test_conventional_test_sources_require_a_matching_line(path, text, unchanged):
    from scopeproof_core.reviews.related_source import saved_test_cautions

    snapshot = snapshot_with_files(
        [] if unchanged else [changed_file(path, [(LineChangeType.ADDED, 1, text)])]
    )
    candidates = [RetrievedFile(
        path=path, content=text, commit_sha=snapshot.head_sha, retrieval_reason="Fixture",
    )] if unchanged else []
    criteria = [
        Criterion(criterion_id="AC-01", text="Record order_cancelled",
                  required_evidence_level=EvidenceLevel.E3),
        Criterion(criterion_id="AC-02", text="Record shipment_received"),
    ]
    result = retrieval_engine.retrieve_evidence_with_diagnostics(snapshot, criteria, candidates)
    item, = result.evidence
    assert item.criterion_id == "AC-01" and item.file_path == path
    assert item.evidence_type is EvidenceType.TEST and item.evidence_level is EvidenceLevel.E2
    assert result.diagnostics[0].searched_evidence_types == [EvidenceType.TEST]
    assert "Candidate test evidence requires reviewer confirmation" in item.limitations
    assert any("not execution" in note for note in item.limitations)
    if text.startswith("test.skip"):
        assert "disabled or unfinished" in saved_test_cautions(item)[0]
    finding = build_findings(criteria, result.evidence, snapshot.ingestion_state)[0]
    assert finding.status is FindingStatus.PARTIAL and finding.evidence_ids == [item.evidence_id]
    assert finding.missing_evidence == ["Evidence at required level E3"]


@pytest.mark.parametrize("path", [
    "src/orders.cy.ts", "cypress/support/orders.cy.ts", "mycypress/e2e/orders.cy.ts",
    "cypress/e2e-old/orders.cy.js", "cypress/e2e/orders.cy.ts.bak", "cypress/e2e/.cy.ts",
    "cypress/e2e/orders.CY.ts", "cypress/e2e/orders.cy.mts", "cypress/e2e/orders.cy.d.ts",
    "cypress/e2e/orders.cy.ts.snap", "cypress/e2e/orders.cy.ts/fixture.ts",
    "cypress/e2e/fixtures/orders.cy.ts", "cypress/e2e/__mocks__/orders.cy.ts",
    "cypress/e2e/support/orders.cy.ts", "docs/cypress/e2e/orders.cy.ts",
    "cypress/e2e/helpers/orders.cy.ts", "cypress/e2e/mocks/orders.cy.ts",
    "cypress/e2e/.draft.cy.jsx",
    "node_modules/shop/cypress/e2e/orders.cy.ts", "cypress/e2e/helper.ts",
])
def test_cypress_lookalikes_do_not_fill_static_test_gaps(path):
    assert classify_changed_path_evidence_type(path) is not EvidenceType.TEST


@pytest.mark.parametrize("path", [
    "src/orders_test.py.bak", "src/orders_test.pyx", "src/orders_tests.py",
    "src/orders_test.PY", "src/contest.py", "src/orders_test.py/fixture.py",
    "docs/orders_test.py", "DOCS/examples/orders_test.py", "src/_test.py",
])
def test_pytest_suffix_does_not_promote_unrelated_files(path):
    assert classify_changed_path_evidence_type(path) is not EvidenceType.TEST


@pytest.mark.parametrize("path", [
    "pkg/orders_test.go.bak", "pkg/orders_test.GO", "pkg/orders_tests.go",
    "pkg/_internal_test.go", "pkg/.editor_test.go", "pkg/testdata/orders_test.go",
    "vendor/pkg/orders_test.go", "docs/orders_test.go", "web/__tests__/orders.json",
    "web/__tests__/__mocks__/orders.ts", "web/__tests__/fixtures/orders.ts",
    "web/__tests__/__snapshots__/orders.js", "web/__tests__/types.d.ts",
    "web/__tests__/types.d.cts", "web/__tests__/orders.js.snap", "web/__tests__/example.py",
    "web/my__tests__/orders.ts", "node_modules/lib/__tests__/orders.js",
    "docs/__tests__/examples.tsx", "web/__tests__/guide.md",
])
def test_script_and_go_test_paths_exclude_lookalikes_and_support_files(path):
    assert classify_changed_path_evidence_type(path) is not EvidenceType.TEST


@pytest.mark.parametrize("path", [
    "vendor/acme/tests/test_export.py", "tests/fixtures/test_export.py",
    "node_modules/acme/export.spec.js", "lib/__mocks__/export.test.ts",
    "lib/__fixtures__/test_export.jsx", "src/testdata/export_test.py",
    "src/__snapshots__/export.spec.js", "TESTS/Fixtures/test_export.ts",
])
@pytest.mark.parametrize("unchanged", [False, True])
def test_test_names_inside_support_directories_do_not_fill_a_test_gap(path, unchanged):
    _check_static_gap(path, unchanged, EvidenceType.IMPLEMENTATION)


@pytest.mark.parametrize("path", [
    "tests/helper.go", "pkg/test_orders.go", "tests/_draft_test.go",
    "tests/.draft_test.go", "tests/orders_test.GO", "pkg/orders.spec.go",
])
@pytest.mark.parametrize("unchanged", [False, True])
def test_go_helpers_in_test_paths_leave_static_test_evidence_missing(path, unchanged):
    _check_static_gap(path, unchanged, EvidenceType.IMPLEMENTATION)


def test_go_helper_matches_keep_test_threshold_and_explain_file_rule():
    snapshot = snapshot_with_files([
        changed_file("tests/helper.go", [(LineChangeType.ADDED, 1, "export_cancelled()"),
                                         (LineChangeType.ADDED, 2, "export")]),
        changed_file("tests/orders_test.go", [(LineChangeType.ADDED, 3, "export_cancelled()")]),
    ])
    items = retrieve_evidence(snapshot, [
        Criterion(criterion_id="AC-01", text="Record export_cancelled"),
        Criterion(criterion_id="AC-02", text="Export printable receipts"),
    ])
    helper, test = sorted(items, key=lambda item: item.file_path)
    assert test.evidence_type is EvidenceType.TEST
    assert helper.line_start == 1 and any("_test.go" in note for note in helper.limitations)


def test_support_caution_retains_the_test_threshold_and_matches_whole_directories():
    path = "vendor/acme/tests/test_export.py"
    snapshot = snapshot_with_files([
        changed_file(path, [(LineChangeType.ADDED, 1, "export_cancelled()"),
                            (LineChangeType.ADDED, 2, "export")]),
        changed_file("tests/vendor_payments/test_export.py", [
            (LineChangeType.ADDED, 3, "assert export_cancelled()"),
        ]),
    ])
    strong, weak = [
        Criterion(criterion_id="AC-01", text="Record export_cancelled"),
        Criterion(criterion_id="AC-02", text="Export printable receipts"),
    ]
    items = retrieve_evidence(snapshot, [strong, weak])
    assert [item.file_path for item in items if item.evidence_type is EvidenceType.TEST] == [
        "tests/vendor_payments/test_export.py",
    ]
    support, = [item for item in items if item.file_path == path]
    assert support.line_start == 1 and any("support directory" in s for s in support.limitations)


def test_path_segment_classification_is_casefolded_but_not_substring_matched() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "EVALS/export_result.yaml",
                [(LineChangeType.ADDED, 3, "scenario: export evidence result")],
            ),
            changed_file(
                "DOCS/export_result.txt",
                [(LineChangeType.ADDED, 4, "Export evidence result guidance")],
            ),
            changed_file(
                "evaluations/export_result.yaml",
                [(LineChangeType.ADDED, 5, "scenario: export evidence result")],
            ),
        ]
    )
    criterion = Criterion(criterion_id="AC-99", text="Export evidence result")

    evidence = retrieve_evidence(snapshot, [criterion])

    by_path = {item.file_path: item for item in evidence}
    assert by_path["EVALS/export_result.yaml"].evidence_type is EvidenceType.TEST
    assert by_path["EVALS/export_result.yaml"].evidence_level.value == "E2"
    assert (
        "Candidate test/eval definition shows test intent, not execution"
        in by_path["EVALS/export_result.yaml"].limitations
    )
    assert by_path["DOCS/export_result.txt"].evidence_type is EvidenceType.DOCUMENTATION
    assert by_path["evaluations/export_result.yaml"].evidence_type is EvidenceType.IMPLEMENTATION


@pytest.mark.parametrize("segment", ["test", "tests", "eval", "evals"])
def test_exact_test_and_eval_path_segments_are_e2_candidates(segment: str) -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                f"source/{segment}/export_result.yaml",
                [(LineChangeType.ADDED, 3, "scenario: export evidence result")],
            )
        ]
    )

    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-99", text="Export evidence result")]
    )

    assert evidence[0].evidence_type is EvidenceType.TEST
    assert evidence[0].evidence_level.value == "E2"


@pytest.mark.parametrize("segment", ["contest", "evaluations"])
def test_nonexact_test_and_eval_path_segments_remain_non_test_candidates(segment: str) -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                f"source/{segment}/export_result.yaml",
                [(LineChangeType.ADDED, 3, "scenario: export evidence result")],
            )
        ]
    )

    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-99", text="Export evidence result")]
    )

    assert evidence[0].evidence_type is EvidenceType.IMPLEMENTATION
    assert evidence[0].evidence_level.value == "E1"


def test_r001_structural_matches_diversify_relevant_static_evidence() -> None:
    snapshot = r001_structural_snapshot()
    criterion = Criterion(criterion_id="AC-99", text="Export evidence result")

    evidence = retrieve_evidence(snapshot, [criterion])

    assert len(evidence) == 8
    assert [(item.evidence_type, item.file_path, item.line_start) for item in evidence[:3]] == [
        (EvidenceType.DOCUMENTATION, "docs/INSTRUCTIONS.md", 1),
        (EvidenceType.TEST, "evals/export_result.yaml", 4),
        (EvidenceType.IMPLEMENTATION, "src/export.py", 42),
    ]
    assert evidence[1].evidence_level.value == "E2"
    assert (
        "Candidate test/eval definition shows test intent, not execution"
        in evidence[1].limitations
    )
    assert all(
        item.evidence_type not in {EvidenceType.CI, EvidenceType.RUNTIME} for item in evidence
    )
    assert all(item.commit_sha == snapshot.head_sha for item in evidence)
    assert all(f"/blob/{snapshot.head_sha}/" in item.permalink for item in evidence)


def test_r001_structural_diversity_order_is_stable_and_does_not_force_noise() -> None:
    snapshot = r001_structural_snapshot()
    criterion = Criterion(criterion_id="AC-99", text="Export evidence result")

    first = retrieve_evidence(snapshot, [criterion])
    second = retrieve_evidence(snapshot, [criterion])

    assert [item.evidence_id for item in first] == [item.evidence_id for item in second]
    assert [item.permalink for item in first] == [item.permalink for item in second]
    assert all(item.file_path != "notes/unrelated.txt" for item in first)


def test_evidence_permalink_is_anchored_to_head_sha_and_lines() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/export.py",
                [(LineChangeType.ADDED, 42, "def export_csv(rows):")],
            )
        ]
    )
    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-01", text="Export CSV")]
    )
    assert evidence[0].permalink == (
        "https://github.com/acme/widget/blob/head123/src/export.py#L42-L42"
    )


def test_retrieval_adds_one_inspectable_neighbor_on_each_side() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/export.py",
                [
                    (LineChangeType.CONTEXT, 40, "def prepare_rows():"),
                    (LineChangeType.ADDED, 41, "    filtered_rows = active_rows()"),
                    (LineChangeType.ADDED, 42, "    return export_csv(filtered_rows)"),
                    (LineChangeType.CONTEXT, 43, "def unrelated_footer():"),
                ],
            )
        ]
    )

    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-01", text="Export CSV filtered rows")]
    )

    matched = next(item for item in evidence if item.line_start == 42)
    assert matched.excerpt == "return export_csv(filtered_rows)"
    assert matched.context_excerpt == (
        "    filtered_rows = active_rows()\n"
        "    return export_csv(filtered_rows)\n"
        "def unrelated_footer():"
    )
    assert matched.line_start == matched.line_end == 42


def test_evidence_permalink_encodes_repository_controlled_path_characters() -> None:
    snapshot = snapshot_with_files(
        [
            ChangedFile(
                path="src/export #unsafe>.py",
                status="modified",
                lines=[
                    ChangedLine(
                        change_type=LineChangeType.ADDED,
                        line_number=42,
                        content="def export_csv(rows):",
                    )
                ],
            )
        ]
    )
    criterion = Criterion(criterion_id="AC-01", text="Export CSV")

    evidence = retrieve_evidence(snapshot, [criterion])

    assert evidence[0].file_path == "src/export #unsafe>.py"
    assert evidence[0].permalink == (
        "https://github.com/acme/widget/blob/head123/src/export%20%23unsafe%3E.py#L42-L42"
    )


def test_ci_is_not_created_as_criterion_evidence() -> None:
    snapshot = snapshot_with_files([])
    evidence = retrieve_evidence(
        snapshot, [Criterion(criterion_id="AC-01", text="Export CSV")]
    )
    assert evidence == []


def test_retrieval_result_reports_candidate_search_scope_without_changing_evidence() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/export.py",
                [(LineChangeType.ADDED, 42, "def export_csv(rows):")],
            )
        ]
    )
    criterion = Criterion(criterion_id="AC-01", text="Export CSV")

    result = retrieval_engine.retrieve_evidence_with_diagnostics(snapshot, [criterion])

    assert result.evidence == retrieve_evidence(snapshot, [criterion])
    assert len(result.diagnostics) == 1
    diagnostic = result.diagnostics[0]
    assert diagnostic.criterion_id == "AC-01"
    assert diagnostic.outcome.value == "candidates_found"
    assert diagnostic.searched_terms == ["csv", "export"]
    assert diagnostic.exact_identifiers == []
    assert diagnostic.searched_paths == ["src/export.py"]
    assert diagnostic.searched_evidence_types == [EvidenceType.IMPLEMENTATION]
    assert diagnostic.changed_file_count == 1
    assert diagnostic.unchanged_candidate_file_count == 0
    assert diagnostic.inspectable_line_count == 1
    assert diagnostic.exact_identifier_match_line_count == 0
    assert diagnostic.term_overlap_line_count == 1
    assert diagnostic.below_threshold_line_count == 0
    assert diagnostic.accepted_candidate_count == 1


def test_retrieval_result_reports_no_searchable_terms_for_each_criterion() -> None:
    snapshot = snapshot_with_files([])
    criterion = Criterion(criterion_id="AC-01", text="The user should be on the current")

    result = retrieval_engine.retrieve_evidence_with_diagnostics(snapshot, [criterion])

    assert result.evidence == []
    assert result.diagnostics[0].outcome.value == "no_searchable_terms"
    assert result.diagnostics[0].searched_terms == []
    assert result.diagnostics[0].inspectable_line_count == 0


def test_retrieval_result_reports_no_inspectable_lines() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/export.py",
                [(LineChangeType.REMOVED, 42, "def export_csv(rows):")],
            )
        ]
    )

    result = retrieval_engine.retrieve_evidence_with_diagnostics(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Export CSV")],
    )

    assert result.evidence == []
    assert result.diagnostics[0].outcome.value == "no_inspectable_lines"
    assert result.diagnostics[0].searched_paths == ["src/export.py"]
    assert result.diagnostics[0].inspectable_line_count == 0


def test_retrieval_result_reports_missing_exact_identifier_before_overlap() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/analytics.py",
                [(LineChangeType.ADDED, 5, 'track("record_export_event")')],
            )
        ]
    )

    result = retrieval_engine.retrieve_evidence_with_diagnostics(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Record research_exported")],
    )

    diagnostic = result.diagnostics[0]
    assert result.evidence == []
    assert diagnostic.outcome.value == "exact_identifier_not_found"
    assert diagnostic.exact_identifiers == ["research_exported"]
    assert diagnostic.exact_identifier_match_line_count == 0
    assert diagnostic.term_overlap_line_count == 1
    assert diagnostic.below_threshold_line_count == 0


def test_retrieval_result_reports_no_term_overlap() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/unrelated.py",
                [(LineChangeType.ADDED, 5, "def render_dashboard():")],
            )
        ]
    )

    result = retrieval_engine.retrieve_evidence_with_diagnostics(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Export CSV")],
    )

    diagnostic = result.diagnostics[0]
    assert result.evidence == []
    assert diagnostic.outcome.value == "no_term_overlap"
    assert diagnostic.term_overlap_line_count == 0
    assert diagnostic.below_threshold_line_count == 0


def test_retrieval_result_reports_lines_below_existing_threshold() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "src/export.py",
                [(LineChangeType.ADDED, 5, "export = True")],
            )
        ]
    )

    result = retrieval_engine.retrieve_evidence_with_diagnostics(
        snapshot,
        [
            Criterion(
                criterion_id="AC-01",
                text="Export archive report dashboard widget safely",
            )
        ],
    )

    diagnostic = result.diagnostics[0]
    assert result.evidence == []
    assert diagnostic.outcome.value == "below_relevance_threshold"
    assert diagnostic.term_overlap_line_count == 1
    assert diagnostic.below_threshold_line_count == 1


def test_retrieval_result_sorts_changed_and_unchanged_search_scope() -> None:
    snapshot = snapshot_with_files(
        [
            changed_file(
                "tests/test_export.py",
                [(LineChangeType.ADDED, 3, "def test_export_csv():")],
            ),
            changed_file(
                "src/export.py",
                [(LineChangeType.ADDED, 42, "def export_csv(rows):")],
            ),
        ]
    )
    unchanged = RetrievedFile(
        path="docs/export.md",
        content="Export CSV guidance",
        commit_sha=snapshot.head_sha,
        retrieval_reason="Requirement names this document",
    )

    result = retrieval_engine.retrieve_evidence_with_diagnostics(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Export CSV")],
        unchanged_files=[unchanged],
    )

    diagnostic = result.diagnostics[0]
    assert diagnostic.searched_paths == [
        "docs/export.md",
        "src/export.py",
        "tests/test_export.py",
    ]
    assert diagnostic.searched_evidence_types == [
        EvidenceType.DOCUMENTATION,
        EvidenceType.IMPLEMENTATION,
        EvidenceType.TEST,
    ]
    assert diagnostic.changed_file_count == 2
    assert diagnostic.unchanged_candidate_file_count == 1
    assert diagnostic.inspectable_line_count == 3
    assert diagnostic.term_overlap_line_count == 3
    assert diagnostic.accepted_candidate_count == 3
