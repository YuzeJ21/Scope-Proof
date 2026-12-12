"""Exercise the R-003 runner using only a constructed 20-case research fixture."""

from hashlib import sha1, sha256

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from scopeproof_core.evals.r002_models import (
    R002_SCHEMA,
    SWEbenchSourcePin,
    canonical_json_bytes,
    canonical_sha256,
)
from scopeproof_core.schemas.models import (
    ChangedFile,
    CriterionType,
    EvidenceType,
    FindingStatus,
    GateDecision,
    GateVerdict,
)
from scripts import prepare_r003_evidence as evidence
from scripts import prepare_r003_labels as labels
from scripts import run_r003_baseline as baseline
from scripts.prepare_r003_cohort import (
    _CASE_IDS,
    R003CohortCase,
    R003CohortManifest,
    R003PrivateCriteriaSources,
    _PrivateStatement,
)
from scripts.review_r003_criteria import (
    R003CriteriaConfirmation,
    R003CriteriaProposal,
    R003DraftCriterion,
)
from scripts.review_r003_labels import R003LabelConfirmation

_STATEMENT = "Preserve the stable sequence in each returned batch."
_TEXT = "Preserve stable batch sequence."
_IMPLEMENTATION = "src/sequence.py"
_TEST = "tests/test_sequence.py"
_SUPPORT = "sphinx/testing/util.py"


def _change(path, added_line):
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -1,2 +1,2 @@\n context\n-previous\n+{added_line}\n"
    )


def _head_file(root, path, added_line):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = f"context\n{added_line}\n".encode()
    target.write_bytes(raw)
    header = f"blob {len(raw)}\x00".encode()
    return evidence.R003HeadFile(
        path=path, git_blob_sha=sha1(header + raw, usedforsecurity=False).hexdigest(),
    )


@pytest.fixture
def constructed_inputs(tmp_path, monkeypatch, request):
    cases, rows, heads, drafts, statements, annotations = [], [], [], [], [], []
    head_root = tmp_path / "heads"
    criterion_text = getattr(request, "param", _TEXT)
    statement_hash = sha256(_STATEMENT.encode()).hexdigest()
    repositories = [f"constructed/part{index:02d}" for index in range(8)]
    repositories += ["sphinx-doc/sphinx", "vetted/part09"]
    for index, case_id in enumerate(_CASE_IDS):
        repository = repositories[index // 2]
        number = 101 + index
        case = R003CohortCase(
            case_id=case_id, repository=repository, pr_number=number,
            pr_url=f"https://github.com/{repository}/pull/{number}",
            instance_id=f"{repository.replace('/', '__')}-{number}", dataset_base_commit="a" * 40,
            row_index=index, difficulty="constructed", problem_statement_sha256=statement_hash,
        )
        cases.append(case)
        test_path = _SUPPORT if case_id == "R003-017" else _TEST
        implementation_line = "return stable_batch_sequence"
        test_line = "assert stable_batch_sequence"
        rows.append(dict(
            dict.fromkeys(R002_SCHEMA, ""),
            repo=repository, instance_id=case.instance_id, base_commit=case.dataset_base_commit,
            difficulty="constructed", problem_statement=_STATEMENT,
            patch=_change(_IMPLEMENTATION, implementation_line),
            test_patch=_change(test_path, test_line),
        ))
        heads.append(evidence.R003HeadCase(
            case_id=case_id, repository=repository, pr_number=number,
            base_sha=case.dataset_base_commit, head_sha="b" * 40, state="closed", merged=True,
            files=(
                _head_file(head_root / case_id, _IMPLEMENTATION, implementation_line),
                _head_file(head_root / case_id, test_path, test_line),
            ),
        ))
        drafts.append(R003DraftCriterion(
            case_id=case_id, text=criterion_text, source_span="problem_statement:L1-L1",
            problem_statement_sha256=statement_hash, criterion_type=CriterionType.BEHAVIOR,
            priority="must_have", required_evidence_level="E1",
        ))
        statements.append(_PrivateStatement(case_id=case_id, problem_statement=_STATEMENT))
        annotations.append(labels.R003BlindCaseReview(
            case_id=case_id, reviewed_all_lines=True, ranges=(labels.R003AnnotationRange(
                path=_IMPLEMENTATION, start=2, end=2, reason="direct_static_candidate",
            ),),
        ))
    parquet = tmp_path / "constructed.parquet"
    pq.write_table(pa.Table.from_pylist(rows), parquet)
    raw = parquet.read_bytes()
    pin = SWEbenchSourcePin(
        dataset_id="constructed/fixture", config="default", split="test", revision="c" * 40,
        source_url="https://huggingface.co/constructed/source.parquet",
        parquet_path="data/source.parquet", byte_length=len(raw), sha256=sha256(raw).hexdigest(),
        row_count=20, repository_count=12, unique_instance_count=20, schema=R002_SCHEMA,
    )
    manifest = R003CohortManifest(
        source=pin, excluded_r002_manifest_sha256="d" * 64,
        exhausted_repositories=("other/absent", "other/exhausted"), cases=tuple(cases),
    )
    manifest_sha = canonical_sha256(manifest)
    proposal = R003CriteriaProposal(source_manifest_sha256=manifest_sha, cases=tuple(drafts))
    criteria_receipt = R003CriteriaConfirmation(
        benchmark_owner_confirmed=True, confirmed_by="Constructed fixture",
        source_manifest_sha256=manifest_sha, criteria_proposal_sha256=canonical_sha256(proposal),
    )
    projected = evidence._project_evidence(manifest, parquet)
    projection = evidence.R003EvidenceInputs(
        manifest_sha256=manifest_sha, criteria_proposal_sha256=canonical_sha256(proposal),
        criteria_confirmation_sha256=canonical_sha256(criteria_receipt),
        cases=tuple(item for item, _ in projected),
    )
    head_index = evidence.R003HeadIndex(cases=tuple(heads))
    verified = evidence.verify_head_inputs(projected, projection, head_index, head_root)
    label_proposal = labels.assemble_labels(
        proposal, criteria_receipt, projection, head_index, verified, annotations,
    )
    label_receipt = R003LabelConfirmation(
        benchmark_owner_confirmed_labels=True, confirmed_by="Constructed fixture",
        criteria_proposal_sha256=canonical_sha256(proposal),
        criteria_confirmation_sha256=canonical_sha256(criteria_receipt),
        verified_evidence_sha256=canonical_sha256(verified),
        label_proposal_sha256=canonical_sha256(label_proposal),
    )
    # Only the production source pin is substituted. The research parser, real
    # blob verification, complete labels, receipt checks, and product core run.
    monkeypatch.setattr(
        baseline, "load_reviewed_cohort", lambda *args: (manifest, criteria_receipt),
    )
    inputs = {
        "manifest": manifest,
        "proposal": proposal,
        "private-statements": R003PrivateCriteriaSources(
            source_manifest_sha256=manifest_sha, cases=tuple(statements),
        ),
        "criteria-receipt": criteria_receipt,
        "projection": projection,
        "head-index": head_index,
        "verified-evidence": verified,
        "label-proposal": label_proposal,
        "label-receipt": label_receipt,
    }
    args = ["--parquet", str(parquet), "--head-root", str(head_root)]
    paths = {}
    for name, record in inputs.items():
        path = tmp_path / f"{name}.json"
        path.write_bytes(canonical_json_bytes(record))
        args.extend((f"--{name}", str(path)))
        paths[name] = path
    return args, paths, head_root, label_receipt


def test_full_constructed_baseline_is_redacted_and_byte_identical(
    constructed_inputs, tmp_path, monkeypatch,
):
    args, _, _, _ = constructed_inputs
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    original_retrieve = baseline.retrieve_evidence_with_diagnostics
    observed = []

    def visit(snapshot, criteria):
        observed.append((snapshot.head_sha, len(criteria)))
        assert _SUPPORT not in {item.path for item in snapshot.files}
        return original_retrieve(snapshot, criteria)

    monkeypatch.setattr(baseline, "retrieve_evidence_with_diagnostics", visit)
    assert baseline.main([*args, "--output", str(first)]) == 0
    assert baseline.main([*args, "--output", str(second)]) == 0
    assert len(observed) == 40 and set(observed) == {("b" * 40, 1)}
    assert first.read_bytes() == second.read_bytes()
    result = baseline.R003BaselineResult.model_validate_json(first.read_bytes())
    assert result.criterion_candidate_coverage == baseline.metric(20, 20)
    assert result.owner_confirmed_label_candidate_precision == baseline.metric(20, 39)
    assert result.missing_evidence_explanation_completeness == baseline.metric(60, 60)
    assert result.exact_path_applicability == baseline.metric(0, 20)
    assert not result.unexpected_ready_count
    assert not result.runtime_evidence_count
    assert not result.ci_observed
    assert result.cases[16].gate.reason_codes == [
        "unresolved_criteria", "criteria_source_provenance_missing",
        "checks_not_passing", "uncited_changed_files",
    ]
    reasons = {item.gap.evidence_type: item.reason for item in result.cases[16].explained_gaps}
    assert reasons[EvidenceType.TEST] == "no_candidate_retrieved_for_type"
    raw = first.read_text()
    assert _STATEMENT not in raw and _TEXT not in raw and "return stable_batch_sequence" not in raw


@pytest.mark.parametrize(("constructed_inputs", "status", "test_reason"), [
    ("Maintain item ordering.", FindingStatus.MISSING, "no_candidate_retrieved_for_type"),
    ("Preserve stable batch sequence ordering.", FindingStatus.PARTIAL,
     "retrieved_only_owner_labelled_irrelevant"),
], indirect=["constructed_inputs"])
def test_generic_level_gap_cannot_explain_individual_types(
    constructed_inputs, tmp_path, status, test_reason,
):
    args, _, _, _ = constructed_inputs
    output = tmp_path / "baseline.json"
    assert baseline.main([*args, "--output", str(output)]) == 0
    case = baseline.R003BaselineResult.model_validate_json(output.read_bytes()).cases[0]
    assert case.finding_status is status
    assert {item.gap.evidence_type: item.reason for item in case.explained_gaps} == {
        EvidenceType.TEST: test_reason,
        EvidenceType.DOCUMENTATION: "no_candidate_retrieved_for_type",
        EvidenceType.CONTRACT: "no_candidate_retrieved_for_type",
    }


def test_saved_gap_reason_must_match_retrieved_type(constructed_inputs, tmp_path):
    args, _, _, _ = constructed_inputs
    output = tmp_path / "baseline.json"
    assert baseline.main([*args, "--output", str(output)]) == 0
    case = baseline.R003BaselineResult.model_validate_json(output.read_bytes()).cases[0]
    data = case.model_dump()
    test_gap = next(
        item for item in data["explained_gaps"] if item["gap"]["evidence_type"] is EvidenceType.TEST
    )
    test_gap["reason"] = "no_candidate_retrieved_for_type"
    with pytest.raises(ValidationError):
        baseline.R003BaselineCase.model_validate(data)


@pytest.mark.parametrize("constructed_inputs", ["Maintain item ordering."], indirect=True)
def test_missing_finding_still_requires_its_own_explanation(
    constructed_inputs, tmp_path, monkeypatch,
):
    args, _, _, _ = constructed_inputs
    original_build = baseline.build_findings

    def drop_explanation(*args):
        finding, = original_build(*args)
        return [finding.model_copy(update={"missing_evidence": []})]

    monkeypatch.setattr(baseline, "build_findings", drop_explanation)
    output = tmp_path / "must-not-exist.json"
    assert baseline.main([*args, "--output", str(output)]) == 2
    assert not output.exists()


@pytest.mark.parametrize("damage", ["missing-receipt", "drifted-receipt", "changed-head"])
def test_baseline_refuses_unconfirmed_or_drifted_inputs_before_retrieval(
    damage, constructed_inputs, tmp_path, monkeypatch,
):
    args, paths, head_root, receipt = constructed_inputs
    if damage == "missing-receipt":
        paths["label-receipt"].unlink()
    elif damage == "drifted-receipt":
        paths["label-receipt"].write_bytes(canonical_json_bytes(
            receipt.model_copy(update={"label_proposal_sha256": "f" * 64}),
        ))
    else:
        (head_root / "R003-001" / _IMPLEMENTATION).write_text("altered head\n")

    def unexpected(*args):
        pytest.fail("retrieval ran on unconfirmed or altered inputs")

    monkeypatch.setattr(baseline, "retrieve_evidence_with_diagnostics", unexpected)
    output = tmp_path / "must-not-exist.json"
    assert baseline.main([*args, "--output", str(output)]) == 2
    assert not output.exists()


@pytest.mark.parametrize("field", ["excerpt", "context_excerpt", "permalink"])
def test_baseline_refuses_an_unverified_retrieved_reference(
    field, constructed_inputs, tmp_path, monkeypatch,
):
    args, _, _, _ = constructed_inputs
    original_retrieve = baseline.retrieve_evidence_with_diagnostics

    def wrong_line(snapshot, criteria):
        result = original_retrieve(snapshot, criteria)
        item = result.evidence[0].model_copy(update={field: "unverified source text"})
        return result.model_copy(update={"evidence": [item, *result.evidence[1:]]})

    monkeypatch.setattr(baseline, "retrieve_evidence_with_diagnostics", wrong_line)
    output = tmp_path / "must-not-exist.json"
    assert baseline.main([*args, "--output", str(output)]) == 2
    assert not output.exists()


def test_baseline_refuses_unexpected_ready(constructed_inputs, tmp_path, monkeypatch):
    args, _, _, _ = constructed_inputs
    monkeypatch.setattr(
        baseline, "evaluate_gate", lambda *args: GateDecision(verdict=GateVerdict.READY),
    )
    output = tmp_path / "must-not-exist.json"
    assert baseline.main([*args, "--output", str(output)]) == 2
    assert not output.exists()


@pytest.mark.parametrize(("statement", "span", "expected"), [
    ("Fix `src/sequence.py`.", "problem_statement:L1-L1", True),
    ("Fix `src/sequence.py`.\nBehavior goes here.", "problem_statement:L2-L2", False),
    ("Fix `src/sequence.py`.\nIn `src/sequence.py`.", "problem_statement:L2-L2", True),
    ("\x60\x60\x60\nFix `src/sequence.py`.\n\x60\x60\x60", "problem_statement:L2-L2", False),
    ("<!-- Fix `src/sequence.py`. -->", "problem_statement:L1-L1", False),
    ("    Fix `src/sequence.py`.", "problem_statement:L1-L1", False),
    ("Fix `archive/sequence.py`.", "problem_statement:L1-L1", False),
    ("Fix `src/sequence.py` and `src/output.py`.", "problem_statement:L1-L1", False),
])
def test_exact_path_applicability_uses_only_one_verified_prose_path(statement, span, expected):
    candidate_file = ChangedFile(path=_IMPLEMENTATION, status="modified")
    assert baseline._has_applicable_path(span, statement, [candidate_file]) is expected


@pytest.mark.parametrize("constructed_inputs", ["Maintain item ordering."], indirect=True)
@pytest.mark.parametrize("change", ["drop-and-recount", "substitute-type"])
def test_result_cannot_hide_a_labelled_gap_when_recounting_explanations(
    constructed_inputs, tmp_path, change,
):
    args, _, _, _ = constructed_inputs
    output = tmp_path / "baseline.json"
    assert baseline.main([*args, "--output", str(output)]) == 0
    payload = baseline.R003BaselineResult.model_validate_json(output.read_bytes()).model_dump()
    # This missing finding has no retrieved candidates. Its implementation labels
    # still count as relevant, while test, documentation and contract are gaps.
    case = payload["cases"][16]
    assert not case["candidates"]
    gaps = case["explained_gaps"]
    if change == "drop-and-recount":
        case["explained_gaps"] = gaps[:-1]
        payload["missing_evidence_explanation_completeness"] = baseline.metric(59, 59)
    else:
        gaps[-1]["gap"]["evidence_type"] = EvidenceType.IMPLEMENTATION
    with pytest.raises(ValidationError):
        baseline.R003BaselineResult.model_validate(payload)
