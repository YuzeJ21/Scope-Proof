"""Score a confirmed R-003 static holdout with the active ScopeProof core."""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, ValidationError, model_validator

from scopeproof_core.build_identity import CoreSourceIdentity, current_core_source_identity
from scopeproof_core.evals.r002_models import (
    R002_STATIC_EVIDENCE_TYPES,
    GitSha,
    R002DiffStream,
    R002Metric,
    R002ParsedFile,
    R002SourceError,
    R002StrictModel,
    Sha256,
    canonical_json_bytes,
    canonical_sha256,
)
from scopeproof_core.evals.r002_runner import metric
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.retrieval.engine import (
    classify_changed_path_evidence_type,
    retrieve_evidence_with_diagnostics,
)
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    ChangedFile,
    ChangedLine,
    CheckState,
    Criterion,
    EvidenceItem,
    EvidenceLevel,
    EvidenceSourceScope,
    EvidenceType,
    Finding,
    FindingStatus,
    GateDecision,
    GateVerdict,
    LineChangeType,
    PullRequestSnapshot,
    RetrievalOutcome,
    Review,
    ReviewInputOrigin,
)
from scopeproof_core.storage.atomic_files import atomic_create_text
from scopeproof_core.verification.service import build_findings
from scopeproof_core.version import __version__
from scripts.prepare_exact_path_followup import declared_path
from scripts.prepare_r003_cohort import (
    _CASE_IDS,
    R003PrivateCriteriaSources,
    _canonical_path,
    _CaseId,
)
from scripts.prepare_r003_evidence import (
    R003EvidenceInputs,
    R003HeadIndex,
    R003VerifiedCase,
    R003VerifiedEvidence,
    R003VerifiedLine,
    _project_evidence,
    load_reviewed_cohort,
    verify_head_inputs,
)
from scripts.prepare_r003_labels import R003CandidateLabel, R003ExpectedGap, R003LabelProposal
from scripts.review_r003_criteria import (
    _MIB,
    _R003,
    R003CriteriaProposal,
    R003DraftCriterion,
    _read_canonical,
    verify_proposal,
)
from scripts.review_r003_labels import (
    R003LabelConfirmation,
    verify_label_confirmation,
    verify_label_proposal,
)

_CANDIDATE_LIMIT = 8
_GapReason = Literal[
    "no_candidate_retrieved_for_type",
    "retrieved_only_owner_labelled_irrelevant",
]


class R003BaselineCandidate(R002StrictModel):
    line: R003VerifiedLine
    evidence_type: EvidenceType
    evidence_level: EvidenceLevel
    owner_label_relevant: bool
    matching_rule: Literal["exact_identifier", "keyword_overlap"]
    relevance_score: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def enforce_static_evidence_role(self) -> Self:
        expected_type = classify_changed_path_evidence_type(self.line.path)
        is_test = self.line.stream is R002DiffStream.TEST_PATCH
        if (
            self.line.role != "candidate"
            or is_test != (expected_type is EvidenceType.TEST)
            or self.evidence_type is not expected_type
            or self.evidence_level is not (EvidenceLevel.E2 if is_test else EvidenceLevel.E1)
        ):
            raise ValueError("retrieved candidate violates implementation/test separation")
        return self


class R003ExplainedGap(R002StrictModel):
    gap: R003ExpectedGap
    reason: _GapReason


def _gap_reason(
    gap: R003ExpectedGap, candidates: tuple[R003BaselineCandidate, ...],
) -> _GapReason:
    # Findings describe the required level. Only typed candidates and their
    # reviewed labels establish why a specific evidence type is missing.
    matches = [item for item in candidates if item.evidence_type is gap.evidence_type]
    if any(item.owner_label_relevant for item in matches):
        raise ValueError("expected evidence gap differs from retrieved and labelled evidence")
    if matches:
        return "retrieved_only_owner_labelled_irrelevant"
    return "no_candidate_retrieved_for_type"


class R003BaselineCase(R002StrictModel):
    case_id: _CaseId
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN, max_length=140)
    pr_number: int = Field(gt=0)
    head_sha: GitSha
    criterion_sha256: Sha256
    relevant_label_count: int = Field(ge=0, le=50000)
    relevant_label_types: tuple[EvidenceType, ...] = Field(max_length=4)
    exact_path_applicable: bool
    check_state: Literal[CheckState.UNAVAILABLE] = CheckState.UNAVAILABLE
    retrieval_outcome: RetrievalOutcome
    finding_status: FindingStatus
    gate: GateDecision
    candidates: tuple[R003BaselineCandidate, ...] = Field(max_length=_CANDIDATE_LIMIT)
    explained_gaps: tuple[R003ExplainedGap, ...] = Field(max_length=4)

    @property
    def expected_gap_types(self) -> tuple[EvidenceType, ...]:
        # Use the full label inventory, even when retrieval returned no results.
        return tuple(kind for kind in R002_STATIC_EVIDENCE_TYPES
                     if kind not in self.relevant_label_types)

    @model_validator(mode="after")
    def enforce_static_case(self) -> Self:
        keys = {(item.line.path, item.line.new_line_number) for item in self.candidates}
        gaps = tuple(item.gap.evidence_type for item in self.explained_gaps)
        labelled = tuple(kind for kind in R002_STATIC_EVIDENCE_TYPES
                         if kind in self.relevant_label_types)
        relevant_candidates = sum(item.owner_label_relevant for item in self.candidates)
        expected_prefix = f"https://github.com/{self.repository}/blob/{self.head_sha}/"
        if (
            self.gate.verdict is GateVerdict.READY
            or len(keys) != len(self.candidates)
            or labelled != self.relevant_label_types
            or len(labelled) > self.relevant_label_count
            or bool(labelled) != bool(self.relevant_label_count)
            or gaps != self.expected_gap_types
            or any(item.gap.case_id != self.case_id for item in self.explained_gaps)
            or any(
                item.reason != _gap_reason(item.gap, self.candidates)
                for item in self.explained_gaps
            )
            or relevant_candidates > self.relevant_label_count
            or any(
                item.line.head_sha != self.head_sha
                or not item.line.permalink.startswith(expected_prefix)
                for item in self.candidates
            )
        ):
            raise ValueError("baseline case violates the static holdout boundary")
        return self


class R003BaselineResult(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    scope: Literal["static_baseline"] = "static_baseline"
    classification: Literal["public_engineering_research"] = "public_engineering_research"
    eligible_for_stage_1: Literal[False] = False
    source_owner_confirmed: Literal[False] = False
    target_repository_code_executed: Literal[False] = False
    ci_observed: Literal[False] = False
    runtime_evidence_count: Literal[0] = 0
    final_acceptance: Literal[False] = False
    implementation_test_separation_errors: Literal[0] = 0
    immutable_reference_integrity_errors: Literal[0] = 0
    unexpected_ready_count: Literal[0] = 0
    scopeproof_version: str = Field(min_length=1, max_length=40)
    core_source_identity: CoreSourceIdentity
    source_manifest_sha256: Sha256
    criteria_proposal_sha256: Sha256
    criteria_confirmation_sha256: Sha256
    verified_evidence_sha256: Sha256
    label_proposal_sha256: Sha256
    label_confirmation_sha256: Sha256
    criterion_candidate_coverage: R002Metric
    owner_confirmed_label_candidate_precision: R002Metric
    missing_evidence_explanation_completeness: R002Metric
    exact_path_applicability: R002Metric
    cases: tuple[R003BaselineCase, ...] = Field(min_length=20, max_length=20)

    @model_validator(mode="after")
    def bind_results(self) -> Self:
        if tuple(item.case_id for item in self.cases) != _CASE_IDS:
            raise ValueError("baseline must cover each frozen case once in order")
        retrieved = [candidate for case in self.cases for candidate in case.candidates]
        hit_count = sum(
            any(candidate.owner_label_relevant for candidate in case.candidates)
            for case in self.cases
        )
        relevant_retrieved = sum(candidate.owner_label_relevant for candidate in retrieved)
        explained = sum(len(case.explained_gaps) for case in self.cases)
        expected = sum(len(case.expected_gap_types) for case in self.cases)
        if (
            self.criterion_candidate_coverage
            != metric(hit_count, sum(case.relevant_label_count > 0 for case in self.cases))
            or self.owner_confirmed_label_candidate_precision
            != metric(relevant_retrieved, len(retrieved))
            or self.exact_path_applicability
            != metric(sum(case.exact_path_applicable for case in self.cases), len(self.cases))
            or self.missing_evidence_explanation_completeness != metric(explained, expected)
        ):
            raise ValueError("baseline metrics differ from the redacted case results")
        return self


def _static_files(
    files: tuple[R002ParsedFile, ...], verified: R003VerifiedCase,
) -> tuple[list[ChangedFile], dict[tuple[str, int], str], set[str]]:
    verified_by_key = {(line.path, line.new_line_number): line for line in verified.lines}
    requirements = {file.path: file for file in verified.projection.required_files}
    if tuple(file.path for file in files) != tuple(requirements):
        raise ValueError("parsed and verified file inventories differ")
    changed: list[ChangedFile] = []
    raw_lines: dict[tuple[str, int], str] = {}
    support_paths = {path for path, item in requirements.items() if item.role != "candidate"}
    for file in files:
        requirement = requirements[file.path]
        is_test = classify_changed_path_evidence_type(file.path) is EvidenceType.TEST
        if (
            file.stream is not requirement.stream
            or (
                file.path not in support_paths
                and (file.stream is R002DiffStream.TEST_PATCH) != is_test
            )
        ):
            raise ValueError("parsed and verified file roles must keep test intent separate")
        lines: list[ChangedLine] = []
        for hunk in file.hunks:
            for line in hunk.lines:
                if line.change_type is LineChangeType.REMOVED:
                    continue
                if line.new_line_number is None:
                    raise ValueError("positive-side line is missing a head coordinate")
                key = (file.path, line.new_line_number)
                pinned = verified_by_key.get(key)
                if (
                    pinned is None
                    or key in raw_lines
                    or (pinned.stream, pinned.hunk_id, pinned.role)
                    != (file.stream, hunk.hunk_id, requirement.role)
                    or sha256(line.content.encode()).hexdigest() != pinned.normalized_line_sha256
                ):
                    raise ValueError("parsed line differs from its verified head coordinate")
                raw_lines[key] = line.content
                lines.append(ChangedLine(
                    change_type=line.change_type, line_number=line.new_line_number,
                    content=line.content,
                ))
        original_file_empty = (
            len(file.hunks) == 1
            and file.hunks[0].old_count == 0
            and file.hunks[0].new_start == 1
        )
        changed.append(ChangedFile(
            path=file.path, status="added" if original_file_empty else "modified",
            additions=file.additions, deletions=file.deletions,
            changes=file.additions + file.deletions, lines=lines,
        ))
    if set(raw_lines) != set(verified_by_key):
        raise ValueError("parsed and verified static line universes differ")
    return changed, raw_lines, support_paths


def _score_candidate(
    item: EvidenceItem, label: R003CandidateLabel | None,
    raw_lines: dict[tuple[str, int], str],
) -> R003BaselineCandidate:
    key = (item.file_path, item.line_start)
    context = "\n".join(
        raw_lines[item.file_path, number]
        for number in range(item.line_start - 1, item.line_start + 2)
        if (item.file_path, number) in raw_lines
    )
    if (
        label is None
        or label.line.role != "candidate"
        or label.evidence_type is not item.evidence_type
        or label.criterion_id != item.criterion_id
        or item.source_scope is not EvidenceSourceScope.CHANGED_FILE
        or item.line_start != item.line_end
        or item.commit_sha != label.line.head_sha
        or item.permalink != label.line.permalink
        or item.excerpt != raw_lines.get(key, "").strip()
        or item.context_excerpt != context
    ):
        raise ValueError("retrieved candidate is outside the verified and labelled static universe")
    return R003BaselineCandidate(
        line=label.line, evidence_type=item.evidence_type, evidence_level=item.evidence_level,
        owner_label_relevant=label.relevant, matching_rule=item.matching_rule,
        relevance_score=item.relevance_score,
    )


def _explain_gaps(
    gaps: Sequence[R003ExpectedGap],
    finding: Finding,
    candidates: tuple[R003BaselineCandidate, ...],
) -> tuple[R003ExplainedGap, ...]:
    if any(gap.criterion_id != finding.criterion_id for gap in gaps):
        raise ValueError("expected evidence gap differs from the finding criterion")
    if finding.status is not FindingStatus.EVIDENCE_FOUND and not any(
        item.strip() for item in finding.missing_evidence
    ):
        raise ValueError("a provisionally missing finding lacks an explanation")
    return tuple(
        R003ExplainedGap(gap=gap, reason=_gap_reason(gap, candidates)) for gap in gaps
    )


def _has_applicable_path(
    source_span: str, statement: str, files: Sequence[ChangedFile],
) -> bool:
    _, start_and_end = source_span.split(":L")
    start, end = (int(value) for value in start_and_end.split("-L"))
    declared = declared_path(statement, line_range=(start, end))
    return declared is not None and any(file.path == declared[0] for file in files)


def _evaluate_case(
    criterion_draft: R003DraftCriterion,
    statement: str,
    files: tuple[R002ParsedFile, ...],
    verified: R003VerifiedCase,
    labels: Sequence[R003CandidateLabel],
    gaps: Sequence[R003ExpectedGap],
) -> R003BaselineCase:
    case = verified.projection.case
    if (
        verified.blocked_reason is not None
        or verified.head_sha is None
        or criterion_draft.case_id != case.case_id
        or tuple(label.line for label in labels) != verified.lines
        or any(label.case_id != case.case_id for label in labels)
    ):
        raise ValueError("case inputs must bind to a complete verified and labelled snapshot")
    changed, raw_lines, support_paths = _static_files(files, verified)
    criterion = Criterion(
        criterion_id=criterion_draft.criterion_id, text=criterion_draft.text,
        priority=criterion_draft.priority, criterion_type=criterion_draft.criterion_type,
        source_span=criterion_draft.source_span,
        required_evidence_level=criterion_draft.required_evidence_level,
    )
    snapshot = PullRequestSnapshot(
        repository=case.repository, pr_number=case.pr_number,
        title=f"R-003 {case.case_id}", html_url=case.pr_url,
        base_sha=case.dataset_base_commit, head_sha=verified.head_sha, files=changed,
    )
    review = Review(
        repository=case.repository, pr_number=case.pr_number, base_sha=case.dataset_base_commit,
        head_sha=verified.head_sha, criteria_confirmed=True, ci_observation=snapshot.ci_observation,
        changed_file_inventory=snapshot.scope_inventory(),
        input_origin=ReviewInputOrigin.LOCAL_FIXTURE,
    )
    # The support file stays in the verified inventory and supplies no E1/E2 candidates.
    search_snapshot = snapshot.model_copy(update={
        "files": [file for file in changed if file.path not in support_paths],
    })
    retrieved = retrieve_evidence_with_diagnostics(search_snapshot, [criterion])
    by_line = {(label.line.path, label.line.new_line_number): label for label in labels}
    candidates = tuple(
        _score_candidate(item, by_line.get((item.file_path, item.line_start)), raw_lines)
        for item in retrieved.evidence
    )
    diagnostic, = retrieved.diagnostics
    if (
        diagnostic.criterion_id != criterion.criterion_id
        or diagnostic.accepted_candidate_count != len(candidates)
    ):
        raise ValueError("retrieval diagnostics disagree with the verified candidates")
    finding, = build_findings([criterion], retrieved.evidence, snapshot.ingestion_state)
    gate = evaluate_gate(review, [criterion], [finding], [], retrieved.evidence)
    relevant_types = {item.evidence_type for item in labels if item.relevant}
    return R003BaselineCase(
        case_id=case.case_id, repository=case.repository, pr_number=case.pr_number,
        head_sha=verified.head_sha, criterion_sha256=canonical_sha256(criterion),
        exact_path_applicable=_has_applicable_path(
            criterion_draft.source_span, statement, search_snapshot.files,
        ),
        relevant_label_count=sum(item.relevant for item in labels),
        relevant_label_types=tuple(
            kind for kind in R002_STATIC_EVIDENCE_TYPES if kind in relevant_types
        ),
        retrieval_outcome=diagnostic.outcome, finding_status=finding.status, gate=gate,
        candidates=candidates, explained_gaps=_explain_gaps(gaps, finding, candidates),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=_R003 / "source-manifest.json")
    parser.add_argument("--proposal", type=Path, default=_R003 / "criteria-proposal.json")
    for name in (
        "private-statements", "criteria-receipt", "label-proposal", "label-receipt", "parquet",
        "projection", "head-index", "head-root", "verified-evidence", "output",
    ):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        label_receipt = _read_canonical(args.label_receipt, R003LabelConfirmation, limit=4096)
        labels = _read_canonical(args.label_proposal, R003LabelProposal, limit=128 * _MIB)
        verify_label_confirmation(labels, label_receipt)
        manifest, criteria_receipt = load_reviewed_cohort(
            args.manifest, args.proposal, args.private_statements, args.criteria_receipt,
        )
        proposal = _read_canonical(args.proposal, R003CriteriaProposal, limit=_MIB)
        statements = _read_canonical(
            args.private_statements, R003PrivateCriteriaSources, limit=8 * _MIB,
        )
        verify_proposal(manifest, proposal, statements)
        projection = _read_canonical(args.projection, R003EvidenceInputs, limit=_MIB)
        head_index = _read_canonical(args.head_index, R003HeadIndex, limit=_MIB)
        verified = _read_canonical(args.verified_evidence, R003VerifiedEvidence, limit=128 * _MIB)
        verify_label_proposal(proposal, criteria_receipt, projection, head_index, verified, labels)
        if (
            projection.manifest_sha256 != canonical_sha256(manifest)
            or projection.cases != tuple(case.projection for case in verified.cases)
        ):
            raise ValueError("verified scoring snapshots differ from the frozen cohort")
        parsed = _project_evidence(manifest, args.parquet)
        if tuple(item for item, _ in parsed) != projection.cases or verify_head_inputs(
            parsed, projection, head_index, _canonical_path(args.head_root),
        ) != verified:
            raise ValueError("immutable scoring inputs no longer reproduce the verified evidence")
        labels_by_case: dict[str, list[R003CandidateLabel]] = defaultdict(list)
        for label in labels.labels:
            labels_by_case[label.case_id].append(label)
        gaps_by_case: dict[str, list[R003ExpectedGap]] = defaultdict(list)
        for gap in labels.expected_gaps:
            gaps_by_case[gap.case_id].append(gap)
        identity = current_core_source_identity()
        cases = tuple(
            _evaluate_case(
                draft, statement.problem_statement, files, case,
                labels_by_case[draft.case_id], gaps_by_case[draft.case_id],
            )
            for draft, statement, (_, files), case in zip(
                proposal.cases, statements.cases, parsed, verified.cases, strict=True,
            )
        )
        candidates = [item for case in cases for item in case.candidates]
        result = R003BaselineResult(
            scopeproof_version=__version__, core_source_identity=identity,
            source_manifest_sha256=canonical_sha256(manifest),
            criteria_proposal_sha256=canonical_sha256(proposal),
            criteria_confirmation_sha256=canonical_sha256(criteria_receipt),
            verified_evidence_sha256=canonical_sha256(verified),
            label_proposal_sha256=canonical_sha256(labels),
            label_confirmation_sha256=canonical_sha256(label_receipt),
            criterion_candidate_coverage=metric(
                sum(any(item.owner_label_relevant for item in case.candidates) for case in cases),
                sum(case.relevant_label_count > 0 for case in cases),
            ),
            owner_confirmed_label_candidate_precision=metric(
                sum(item.owner_label_relevant for item in candidates), len(candidates),
            ),
            missing_evidence_explanation_completeness=metric(
                sum(len(case.explained_gaps) for case in cases), len(labels.expected_gaps),
            ),
            exact_path_applicability=metric(
                sum(case.exact_path_applicable for case in cases), len(cases),
            ),
            cases=cases,
        )
        atomic_create_text(_canonical_path(args.output), canonical_json_bytes(result).decode())
    except ValidationError:
        print("R-003 baseline refused an invalid record or static safety result.", file=sys.stderr)
        return 2
    except (OSError, ValueError, R002SourceError) as error:
        print(f"R-003 baseline refused the input. {error}", file=sys.stderr)
        return 2
    coverage = result.criterion_candidate_coverage
    precision = result.owner_confirmed_label_candidate_precision
    gaps = result.missing_evidence_explanation_completeness
    print(
        f"Scored {len(result.cases)} offline cases. "
        f"Coverage {coverage.numerator}/{coverage.denominator}; "
        f"precision {precision.numerator}/{precision.denominator}; "
        f"explained gaps {gaps.numerator}/{gaps.denominator}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
