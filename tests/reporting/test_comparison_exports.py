import json

import pytest
from pydantic import ValidationError

from scopeproof_core.gates.evaluator import unresolved_changed_file_paths
from scopeproof_core.reporting.exporters import (
    export_comparison_json,
    export_comparison_markdown,
)
from scopeproof_core.reviews.comparison import (
    EvidenceChange,
    EvidenceChangeKind,
    EvidenceReference,
    JUnitImportChange,
    JUnitImportChangeKind,
    JUnitImportReference,
    JUnitMappingReference,
    ResolutionChange,
    ReviewComparison,
    compare_reviews,
)
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import (
    EvidenceLevel,
    EvidenceSourceScope,
    EvidenceType,
    GateVerdict,
    HumanDecision,
    RepositoryVisibility,
    ResolutionEvent,
    ReviewInputOrigin,
)
from tests.saved_comparison_fixture import (
    CURRENT_HEAD,
    PREVIOUS_HEAD,
    _constructed_state,
    saved_comparison_states,
)


def reference(
    evidence_id: str,
    *,
    sha: str,
    path: str = "src/export.py",
    line: int = 4,
    excerpt: str = "export_csv()",
) -> EvidenceReference:
    return EvidenceReference(
        evidence_id=evidence_id,
        criterion_id="AC-01",
        commit_sha=sha,
        file_path=path,
        line_start=line,
        line_end=line,
        excerpt=excerpt,
        permalink=f"https://github.com/acme/widget/blob/{sha}/{path}#L{line}-L{line}",
        evidence_type=EvidenceType.IMPLEMENTATION,
        evidence_level=EvidenceLevel.E1,
        source_scope=EvidenceSourceScope.CHANGED_FILE,
        matching_rule="keyword_overlap",
        relevance_reason="Matched export",
    )


def example_comparison() -> ReviewComparison:
    old = reference("EV-old", sha="old")
    new = reference("EV-new", sha="new", line=8, excerpt="safe_export_csv()")
    return ReviewComparison(
        previous_head_sha="old",
        current_head_sha="new",
        evidence_changes=[
            EvidenceChange(
                criterion_id="AC-01",
                kind=EvidenceChangeKind.MODIFIED,
                previous=old,
                current=new,
                reason="Candidate excerpt changed; review the current evidence.",
            ),
            EvidenceChange(
                criterion_id="AC-01",
                kind=EvidenceChangeKind.ADDED,
                current=reference("EV-added", sha="new", path="src/added.py"),
                reason="Candidate appears only in the current review.",
            ),
            EvidenceChange(
                criterion_id="AC-01",
                kind=EvidenceChangeKind.REMOVED,
                previous=reference("EV-removed", sha="old", path="src/removed.py"),
                reason="Candidate appears only in the previous review.",
            ),
        ],
        changed_finding_statuses=[],
        changed_human_resolutions=[],
        previous_gate=GateVerdict.BLOCKED,
        current_gate=GateVerdict.NEEDS_REVIEW,
        ruleset_version_changed=False,
        criteria_requiring_decision_review=["AC-01"],
    )


def test_comparison_json_is_validated_deterministic_and_counted() -> None:
    comparison = example_comparison()

    first = export_comparison_json(comparison)
    second = export_comparison_json(comparison)
    payload = json.loads(first)

    assert first == second
    assert first.endswith("\n")
    assert payload["previous_head_sha"] == "old"
    assert payload["current_head_sha"] == "new"
    assert payload["evidence_change_counts"]["modified"] == 1
    assert payload["evidence_change_counts"]["added"] == 1
    assert payload["evidence_change_counts"]["removed"] == 1
    assert payload["evidence_changes"][0]["previous"]["commit_sha"] == "old"
    assert payload["evidence_changes"][0]["current"]["commit_sha"] == "new"
    assert payload["criteria_requiring_decision_review"] == ["AC-01"]


@pytest.mark.parametrize("reverse", [False, True])
def test_comparison_explains_reason_changes_with_identical_blocked_verdicts(reverse: bool) -> None:
    current, previous = saved_comparison_states(previous_checks_failing=True)
    if reverse:
        previous, current = current, previous
    assert previous.bundle is not None and current.bundle is not None
    comparison = compare_reviews(previous.bundle, current.bundle)
    assert comparison.previous_gate == comparison.current_gate == GateVerdict.BLOCKED

    codes = json.loads(export_comparison_json(comparison))["gate_reason_comparison"]
    assert codes == {
        "previous_reason_codes": previous.bundle.gate.reason_codes,
        "current_reason_codes": current.bundle.gate.reason_codes,
        "newly_reported": ["required_checks_failing"] if reverse else [],
        "no_longer_reported": [] if reverse else ["required_checks_failing"],
        "still_reported": ["blocking_criteria"],
    }
    markdown = export_comparison_markdown(comparison)
    label = "Newly reported" if reverse else "No longer reported"
    assert f"**{label}:** <code>required_checks_failing</code>" in markdown
    assert "**Still reported:** <code>blocking_criteria</code>" in markdown
    assert "when another condition takes priority" in markdown


def test_legacy_comparison_keeps_missing_reason_context_unknown() -> None:
    comparison = example_comparison()
    assert json.loads(export_comparison_json(comparison))["gate_reason_comparison"] is None
    markdown = export_comparison_markdown(comparison)
    assert "Gate reasons are unavailable in this older comparison." in markdown
    assert "**Newly reported:**" not in markdown


def test_comparison_keeps_unresolved_scope_visible_when_failing_checks_suppress_its_reason():
    bundles = []
    for head, failing_checks in ((PREVIOUS_HEAD, False), (CURRENT_HEAD, True)):
        state = _constructed_state(
            f"constructed-{head[0]}", head, added_path=False, failing_checks=failing_checks,
        )
        bundle = append_resolution(state, ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.ACCEPTED_EXCEPTION,
            reviewer="Constructed reviewer", comment="Constructed exception for the CSV criterion.",
        )).bundle
        assert bundle is not None
        assert unresolved_changed_file_paths(
            bundle.review, bundle.findings, bundle.evidence, bundle.file_scope_decisions,
        ) == {"notes.md"}
        bundles.append(bundle)

    comparison = compare_reviews(*bundles)
    assert comparison.gate_reason_comparison is not None
    assert comparison.gate_reason_comparison.no_longer_reported == ["uncited_changed_files"]
    assert comparison.gate_reason_comparison.newly_reported == ["required_checks_failing"]
    assert comparison.file_scope is not None
    assert comparison.file_scope.current.unresolved_paths == ["notes.md"]


@pytest.mark.parametrize("exporter", [export_comparison_json, export_comparison_markdown])
def test_comparison_revalidates_reason_codes_before_deriving_changes(exporter) -> None:
    current, previous = saved_comparison_states()
    assert previous.bundle is not None and current.bundle is not None
    comparison = compare_reviews(previous.bundle, current.bundle)
    reasons = comparison.gate_reason_comparison
    assert reasons is not None
    reasons.current_reason_codes.append({})

    with pytest.raises(ValidationError, match="current_reason_codes"):
        exporter(comparison)


def test_base_only_change_rechecks_prior_decisions_without_altering_recorded_outcomes():
    from scopeproof_core.schemas.models import FindingStatus
    from tests.reviews.test_comparison import bundle

    previous = bundle(head_sha="same", status=FindingStatus.EVIDENCE_FOUND, with_evidence=True)
    current = previous.model_copy(deep=True)
    current.review.base_sha = "next-base"
    before = previous.model_dump_json(), current.model_dump_json()

    comparison = compare_reviews(previous, current)
    assert comparison.criteria_requiring_decision_review == ["AC-01"]
    assert comparison.evidence_change_counts.unchanged == 1
    assert comparison.previous_gate == comparison.current_gate == GateVerdict.READY
    data = json.loads(export_comparison_json(comparison))
    assert data["file_scope"]["base_changed"] is True
    assert data["file_scope"]["previous"]["base_sha"] == "base"
    assert data["file_scope"]["current"]["base_sha"] == "next-base"
    report = export_comparison_markdown(comparison)
    assert "PR base changed" in report and "<code>base</code>" in report
    assert "<code>next-base</code>" in report
    assert (previous.model_dump_json(), current.model_dump_json()) == before

    comparison.criteria_requiring_decision_review.clear()
    with pytest.raises(ValueError, match="base"):
        export_comparison_json(comparison)


def test_missing_base_identity_in_legacy_scope_stays_unknown():
    current, previous = saved_comparison_states()
    raw = compare_reviews(previous.bundle, current.bundle).model_dump(exclude_computed_fields=True)
    for side in ("previous", "current"):
        raw["file_scope"][side].pop("base_sha", None)
    raw["file_scope"]["base_changed"] = True
    restored = ReviewComparison.model_validate(raw)
    assert restored.file_scope.base_changed is None
    assert "PR base changed" not in export_comparison_markdown(restored)


def test_comparison_markdown_shows_two_sides_and_evidence_boundary() -> None:
    report = export_comparison_markdown(example_comparison())

    assert "# ScopeProof Re-review Comparison" in report
    assert "Previous head" in report and "old" in report
    assert "Current head" in report and "new" in report
    assert "Modified: 1" in report
    assert "Previous candidate" in report
    assert "Current candidate" in report
    assert "EV-old" in report and "EV-new" in report
    assert "does not prove criterion satisfaction" in report
    assert "review the current evidence" in report.lower()
    assert "Prior Decisions Requiring Review" in report
    assert "AC\\-01" in report
    assert "does not carry a prior decision forward automatically" in report
    assert "changed head" not in report


@pytest.mark.parametrize("exporter", [export_comparison_json, export_comparison_markdown])
@pytest.mark.parametrize(("kind", "level"), [
    (EvidenceType.IMPLEMENTATION, EvidenceLevel.E2),
    (EvidenceType.TEST, EvidenceLevel.E3),
    (EvidenceType.RUNTIME, EvidenceLevel.E4),
    (EvidenceType.CI, EvidenceLevel.E1),
])
def test_re_review_rejects_relabelled_static_candidates(exporter, kind, level):
    comparison = example_comparison()
    current = comparison.evidence_changes[1].current
    current.evidence_type = kind
    current.evidence_level = level
    with pytest.raises(ValidationError, match="candidate evidence type and level"):
        exporter(comparison)


def test_comparison_marks_test_source_and_implementation_as_static():
    comparison = example_comparison()
    test = reference("EV-test", sha="new", path="tests/test_export.py")
    test.evidence_type = EvidenceType.TEST
    test.evidence_level = EvidenceLevel.E2
    test.source_scope = EvidenceSourceScope.UNCHANGED_CANDIDATE
    comparison.evidence_changes[1].current = test
    report = export_comparison_markdown(comparison)
    assert "Implementation · E1 · Changed file · Static evidence only" in report
    assert "Test source · E2 · Unchanged file · This citation does not show a test run" in report


def test_comparison_exports_do_not_carry_a_previous_decision_into_current() -> None:
    comparison = example_comparison()
    comparison.changed_human_resolutions = [
        ResolutionChange(
            criterion_id="AC-01",
            previous_decision=HumanDecision.ACCEPTED,
            current_decision=None,
        )
    ]

    payload = json.loads(export_comparison_json(comparison))
    report = export_comparison_markdown(comparison)

    assert payload["changed_human_resolutions"] == [
        {
            "criterion_id": "AC-01",
            "previous_decision": "accepted",
            "current_decision": None,
        }
    ]
    assert "<code>accepted</code> → <code>none</code>" in report
    assert "does not carry forward a prior human decision" in report


def _junit_comparison() -> ReviewComparison:
    comparison = example_comparison()
    comparison.evidence_changes = []
    comparison.previous_head_sha = "b" * 40
    comparison.current_head_sha = "c" * 40
    artifact_digest = "a" * 64
    previous = JUnitImportReference(
        import_id="import-old",
        artifact_sha256=artifact_digest,
        head_sha="b" * 40,
        asserted_importer="<owner-old>",
        context_sha256="e" * 64,
        mappings=[
            JUnitMappingReference(
                criterion_id="AC-01",
                test_case_ids=["suite-0001-case-0001"],
            )
        ],
    )
    current = JUnitImportReference(
        import_id="import-new",
        artifact_sha256=artifact_digest,
        head_sha="c" * 40,
        asserted_importer="=owner-new <unsafe>",
        context_sha256="d" * 64,
        mappings=[
            JUnitMappingReference(
                criterion_id="AC-01",
                test_case_ids=[
                    "suite-0001-case-0001",
                    "suite-0001-case-0002",
                ],
            )
        ],
    )
    comparison.junit_import_changes = [
        JUnitImportChange(
            artifact_sha256=artifact_digest,
            kind=JUnitImportChangeKind.MAPPING_AND_CONTEXT_MODIFIED,
            previous=previous,
            current=current,
        )
    ]

    return comparison


@pytest.mark.parametrize("exporter", [export_comparison_json, export_comparison_markdown])
@pytest.mark.parametrize("side, other", [("current", "previous"), ("previous", "current")])
def test_exports_reject_wrong_build_evidence_even_without_file_scope(exporter, side, other):
    comparison = example_comparison()
    change = comparison.evidence_changes[0]
    setattr(change, side, getattr(change, other))
    with pytest.raises(ValidationError, match=f"{side} evidence"):
        exporter(comparison)


@pytest.mark.parametrize("exporter", [export_comparison_json, export_comparison_markdown])
@pytest.mark.parametrize("side, other", [("current", "previous"), ("previous", "current")])
def test_exports_reject_wrong_build_imports_even_without_junit_audit(exporter, side, other):
    comparison = _junit_comparison()
    imported = getattr(comparison.junit_import_changes[0], side)
    imported.head_sha = getattr(comparison, f"{other}_head_sha")
    with pytest.raises(ValidationError, match=f"{side} JUnit"):
        exporter(comparison)


def test_comparison_exports_show_inert_non_gating_junit_context_and_mapping_changes() -> None:
    comparison = _junit_comparison()
    artifact_digest = comparison.junit_import_changes[0].artifact_sha256
    payload = json.loads(export_comparison_json(comparison))
    report = export_comparison_markdown(comparison)

    assert payload["junit_import_changes"][0]["kind"] == "mapping_and_context_modified"
    assert payload["junit_import_changes"][0]["previous"]["evidence_boundary"][
        "criterion_mapping"
    ] == "organizational_context_not_proof"
    assert payload["junit_import_changes"][0]["current"]["evidence_boundary"][
        "gate_effect"
    ] == "non_gating"
    assert artifact_digest in report
    assert "Sanitized context digest" in report
    assert "Imported External Test Result Changes" in report
    assert "Active JUnit mapping changes" not in report
    assert "Cannot compare active mappings" in report
    assert "externally supplied, non-gating context" in report
    assert "artifact digest covers imported bytes only" in report
    assert "importer identity is asserted, not authenticated" in report
    assert "criterion mapping is organizational context, not proof" in report
    assert "<owner-old>" not in report
    assert "<unsafe>" not in report
    assert "&lt;owner-old&gt;" in report
    assert "&lt;unsafe&gt;" in report


@pytest.mark.parametrize("exporter", [export_comparison_json, export_comparison_markdown])
@pytest.mark.parametrize("side", ["previous", "current"])
def test_live_comparison_links_must_match_each_source_location(exporter, side):
    previous = _constructed_state(
        "live-previous", PREVIOUS_HEAD, added_path=False, repository="Acme/Widget",
    ).bundle
    current = _constructed_state("live-current", CURRENT_HEAD, added_path=False).bundle
    for bundle in (previous, current):
        bundle.review = bundle.review.model_copy(
            update={
                "input_origin": ReviewInputOrigin.LIVE_PUBLIC_GITHUB,
                "repository_visibility": RepositoryVisibility.VERIFIED_PUBLIC,
            },
        )
    comparison = compare_reviews(previous, current)
    source = getattr(comparison.decision_context_comparison, side)
    assert source.input_origin is ReviewInputOrigin.LIVE_PUBLIC_GITHUB
    change, = comparison.evidence_changes
    candidate = getattr(change, side)
    link = candidate.permalink.removesuffix("-L1")
    candidate.permalink = link
    assert link in exporter(comparison)

    for wrong in (
        link.replace(candidate.commit_sha, "d" * 40),
        link.replace("src/export.py", "src/other.py"),
        link.replace("#L1", "#L2"),
        link.replace(source.repository, "different-owner/widget"),
    ):
        candidate.permalink = wrong
        with pytest.raises(ValidationError, match=f"{side} evidence permalink"):
            exporter(comparison)


def test_comparison_shows_changed_source_context_with_whitespace_and_inert_markup():
    comparison = example_comparison()
    change = comparison.evidence_changes[0]
    old, new = change.previous, change.current
    new.excerpt = old.excerpt
    old.context_excerpt = "if allowed:\n    export_csv()"
    new.context_excerpt = "if allowed:\nexport_csv()\n</code></pre><img src=x>"
    report = export_comparison_markdown(comparison)
    assert "<pre><code>if allowed:\n    export_csv()</code></pre>" in report
    assert "<pre><code>if allowed:\nexport_csv()\n&lt;/code&gt;&lt;/pre&gt;" in report
    assert "<img" not in report and "&lt;img src=x&gt;" in report
    assert report.count("Recorded source context") == 2

    old.context_excerpt = None
    report = export_comparison_markdown(comparison)
    assert report.count("No surrounding context was recorded.") == 1
    assert report.index("No surrounding context") < report.index("Current candidate")
    old.context_excerpt = new.context_excerpt
    assert "Recorded source context" not in export_comparison_markdown(comparison)


def test_comparison_markdown_escapes_repository_controlled_text() -> None:
    comparison = example_comparison()
    unsafe = reference(
        "EV-unsafe",
        sha="new",
        path="src/<script>.py",
        excerpt="**claim** <img src=x>",
    )
    comparison.evidence_changes.append(
        EvidenceChange(
            criterion_id="AC-01",
            kind=EvidenceChangeKind.ADDED,
            current=unsafe,
            reason="Candidate <b>appears</b> only in the current review.",
        )
    )

    report = export_comparison_markdown(comparison)

    assert "<script>" not in report
    assert "<img src=x>" not in report
    assert "<b>appears</b>" not in report
    assert "&lt;script&gt;" in report
    assert "&lt;img src=x&gt;" in report


@pytest.mark.parametrize(
    "exporter", [export_comparison_json, export_comparison_markdown]
)
def test_comparison_exporters_revalidate_mutated_input(exporter) -> None:
    comparison = example_comparison()
    change = comparison.evidence_changes[1]
    invalid = change.model_copy(update={"previous": change.current})
    comparison.evidence_changes[1] = invalid

    with pytest.raises(ValidationError, match="added evidence changes"):
        exporter(comparison)


def test_comparison_preserves_indented_excerpt_without_context():
    pair = example_comparison()
    change = pair.evidence_changes[0]
    change.previous.excerpt = "    export_csv()\n    </code></pre><img src=x>"
    change.current.excerpt = "export_csv()"
    report = export_comparison_markdown(pair)
    assert "<pre><code>    export_csv()\n    &lt;/code&gt;&lt;/pre&gt;" in report
    assert "<img" not in report and "&lt;img src=x&gt;" in report
    assert change.previous.excerpt == "    export_csv()\n    </code></pre><img src=x>"


@pytest.mark.parametrize("cause", ["commit", "ruleset", "excerpt", "junit", "invented"])
def test_comparison_export_rechecks_its_prior_decision_list(cause):
    from tests.reviews.test_comparison import citation_pair, with_junit_import

    previous, current = citation_pair(("A",), ("A",))
    if cause == "commit":
        states = saved_comparison_states(final_acceptance_context=True)
        current, previous = (s.bundle for s in states)
    elif cause == "ruleset":
        current.review.ruleset_version += ".new"
    elif cause == "excerpt":
        current.evidence[0].excerpt = "export_other()"
    elif cause == "junit":
        current = with_junit_import(
            current, artifact_digest="b" * 64, mapped_case_ids=["suite-0001-case-0001"],
        )
    pair = compare_reviews(previous, current)
    if cause == "invented":
        pair.criteria_requiring_decision_review = ["AC-99"]
    else:
        assert pair.criteria_requiring_decision_review == ["AC-01"]
        pair.criteria_requiring_decision_review.clear()
    for export in (export_comparison_json, export_comparison_markdown):
        with pytest.raises(ValidationError, match="decision review"):
            export(pair)


def test_historical_citation_change_still_explained_without_rewriting_original_list():
    from tests.reviews.test_comparison import citation_pair

    data = compare_reviews(*citation_pair()).model_dump(exclude_computed_fields=True)
    data["criteria_requiring_decision_review"] = []
    historical = ReviewComparison.model_validate(data)
    assert r"AC\-01 · Finding citations changed" in export_comparison_markdown(historical)
    exported = json.loads(export_comparison_json(historical))
    assert exported["criteria_requiring_decision_review"] == []
