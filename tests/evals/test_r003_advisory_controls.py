"""Constructed controls for exact-path search as an advisory-only trial."""

from datetime import UTC, datetime

import pytest

from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.retrieval.engine import retrieve_evidence_with_diagnostics
from scopeproof_core.schemas.models import (
    ChangedFile,
    ChangedLine,
    Criterion,
    EvidenceItem,
    EvidenceLevel,
    EvidenceRetrievalResult,
    EvidenceType,
    GateDecision,
    GateVerdict,
    LineChangeType,
    PullRequestSnapshot,
    RetrievalOutcome,
    Review,
)
from scopeproof_core.verification.service import build_findings

_IMPLEMENTATION_PATH = "app/reporting/output.py"
_SIBLING_PATH = "archive/reporting/output.py"
_TEST_PATH = "checks/regression/test_output.py"
_HEAD = "a" * 40


def _file(
    path: str, content: str, change_type: LineChangeType = LineChangeType.ADDED,
) -> ChangedFile:
    return ChangedFile(
        path=path,
        status="modified",
        lines=[ChangedLine(change_type=change_type, line_number=42, content=content)],
    )


def _snapshot(*files: ChangedFile) -> PullRequestSnapshot:
    return PullRequestSnapshot(
        repository="example/scopeproof-fixture",
        pr_number=7,
        title="Constructed batch-order example",
        html_url="https://github.com/example/scopeproof-fixture/pull/7",
        base_sha="b" * 40,
        head_sha=_HEAD,
        fetched_at=datetime(2026, 12, 6, 19, 0, tzinfo=UTC),
        files=list(files),
    )


def _exact_path_probe(
    snapshot: PullRequestSnapshot, criterion: Criterion, path: str,
) -> EvidenceRetrievalResult:
    # The fixture supplies the exact path. This probe only uses the existing
    # retrieval thresholds and has no findings or gate write path.
    query = criterion.model_copy(update={"text": criterion.text.replace(f"`{path}`", "", 1)})
    scoped = snapshot.model_copy(
        update={"files": [changed for changed in snapshot.files if changed.path == path]},
    )
    return retrieve_evidence_with_diagnostics(scoped, [query])


def _gate(
    snapshot: PullRequestSnapshot, criterion: Criterion, evidence: list[EvidenceItem],
) -> GateDecision:
    review = Review(
        review_id="53c8f740-9cca-449e-8368-b68ddb64e7e9",
        repository=snapshot.repository,
        pr_number=snapshot.pr_number,
        base_sha=snapshot.base_sha,
        head_sha=snapshot.head_sha,
        changed_file_inventory=snapshot.scope_inventory(),
    )
    findings = build_findings([criterion], evidence, snapshot.ingestion_state)
    return evaluate_gate(review, [criterion], findings, [], evidence)


@pytest.mark.parametrize(
    ("path", "files", "baseline_paths", "advisory_level", "advisory_outcome"),
    [
        pytest.param(
            _IMPLEMENTATION_PATH, (_file(_IMPLEMENTATION_PATH, "    return batch.sequence"),),
            [], EvidenceLevel.E1, RetrievalOutcome.CANDIDATES_FOUND, id="implementation",
        ),
        pytest.param(
            _IMPLEMENTATION_PATH,
            (
                _file(_IMPLEMENTATION_PATH, "    return total"),
                _file(_SIBLING_PATH, "    return stable_batch_sequence"),
            ),
            [_SIBLING_PATH], None, RetrievalOutcome.NO_TERM_OVERLAP, id="same-basename-sibling",
        ),
        pytest.param(
            _IMPLEMENTATION_PATH, (_file(_IMPLEMENTATION_PATH, "    return batch"),),
            [], None, RetrievalOutcome.BELOW_RELEVANCE_THRESHOLD,
            id="below-implementation-threshold",
        ),
        pytest.param(
            _IMPLEMENTATION_PATH,
            (_file(_IMPLEMENTATION_PATH, "    return batch.sequence", LineChangeType.REMOVED),),
            [], None, RetrievalOutcome.NO_INSPECTABLE_LINES, id="removed-line",
        ),
        pytest.param(
            _TEST_PATH, (_file(_TEST_PATH, "    assert batch.sequence"),),
            [], EvidenceLevel.E2, RetrievalOutcome.CANDIDATES_FOUND, id="test-intent",
        ),
        pytest.param(
            _TEST_PATH, (_file(_TEST_PATH, "    assert batch"),),
            [], None, RetrievalOutcome.BELOW_RELEVANCE_THRESHOLD, id="below-test-threshold",
        ),
    ],
)
def test_constructed_exact_path_controls(
    path: str,
    files: tuple[ChangedFile, ...],
    baseline_paths: list[str],
    advisory_level: EvidenceLevel | None,
    advisory_outcome: RetrievalOutcome,
) -> None:
    snapshot = _snapshot(*files)
    criterion = Criterion(
        criterion_id="AC-01",
        text=f"Preserve stable batch sequence in `{path}`.",
        required_evidence_level=EvidenceLevel.E4,
    )
    baseline = retrieve_evidence_with_diagnostics(snapshot, [criterion])
    advisory = _exact_path_probe(snapshot, criterion, path)

    assert [item.file_path for item in baseline.evidence] == baseline_paths
    assert advisory.diagnostics[0].outcome is advisory_outcome
    assert advisory.diagnostics[0].searched_paths == [path]
    repeated_advisory = _exact_path_probe(snapshot, criterion, path)
    assert repeated_advisory.model_dump_json() == advisory.model_dump_json()
    baseline_gate = _gate(snapshot, criterion, baseline.evidence)
    assert baseline_gate.verdict is GateVerdict.BLOCKED
    assert _gate(snapshot, criterion, advisory.evidence) == baseline_gate

    if advisory_level is None:
        assert advisory.evidence == []
        return

    candidate, = advisory.evidence
    assert candidate.file_path == path
    assert candidate.commit_sha == _HEAD
    assert candidate.line_start == candidate.line_end == 42
    assert candidate.permalink == f"https://github.com/{snapshot.repository}/blob/{_HEAD}/{path}#L42-L42"
    assert candidate.relevance_score == 0.4
    assert candidate.evidence_level is advisory_level
    assert "Candidate evidence does not prove the criterion is satisfied" in candidate.limitations
    if advisory_level is EvidenceLevel.E2:
        assert candidate.evidence_type is EvidenceType.TEST
        assert (
            "Candidate test/eval definition shows test intent, not execution"
            in candidate.limitations
        )
    else:
        assert candidate.evidence_type is EvidenceType.IMPLEMENTATION


def test_automatic_substitution_can_change_verdict_but_advisory_search_preserves_it() -> None:
    path = _IMPLEMENTATION_PATH
    snapshot = _snapshot(_file(path, "    return preserve_stable_batch_sequence()"))
    criterion = Criterion(
        criterion_id="AC-01",
        text=f"Preserve stable batch sequence in `{path}`.",
        required_evidence_level=EvidenceLevel.E1,
    )
    baseline_evidence = retrieve_evidence_with_diagnostics(snapshot, [criterion])
    baseline_gate = _gate(snapshot, criterion, baseline_evidence.evidence)
    advisory = _exact_path_probe(snapshot, criterion, path)

    assert baseline_evidence.evidence[0].relevance_score == 0.444
    assert advisory.evidence[0].relevance_score == 0.8
    assert baseline_gate.verdict is GateVerdict.BLOCKED
    assert baseline_gate.reason_codes == ["blocking_criteria"]
    substituted_gate = _gate(snapshot, criterion, advisory.evidence)
    assert substituted_gate.verdict is GateVerdict.NEEDS_REVIEW
    assert substituted_gate.reason_codes != baseline_gate.reason_codes

    # Display the advisory candidate separately. The original snapshot and
    # criterion still produce the same evidence and the same complete gate.
    unchanged_evidence = retrieve_evidence_with_diagnostics(snapshot, [criterion])
    assert unchanged_evidence == baseline_evidence
    advisory_only_gate = _gate(snapshot, criterion, unchanged_evidence.evidence)
    assert advisory_only_gate.model_dump_json() == baseline_gate.model_dump_json()
