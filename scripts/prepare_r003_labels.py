"""Freeze blind R-003 labels over a complete, verified static evidence universe."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from scopeproof_core.cli import _read_bounded_regular_file
from scopeproof_core.evals.r002_models import (
    R002_STATIC_EVIDENCE_TYPES,
    R002DiffStream,
    R002LogicalPath,
    R002StrictModel,
    Sha256,
    canonical_json_bytes,
    canonical_sha256,
)
from scopeproof_core.retrieval.engine import classify_changed_path_evidence_type
from scopeproof_core.schemas.models import EvidenceType
from scopeproof_core.storage.atomic_files import atomic_create_text
from scripts.prepare_r003_cohort import _CASE_IDS, _canonical_path, _CaseId
from scripts.prepare_r003_evidence import (
    SUPPORT_CASE_ID,
    R003EvidenceInputs,
    R003HeadIndex,
    R003VerifiedCase,
    R003VerifiedEvidence,
    R003VerifiedLine,
)
from scripts.review_r003_criteria import (
    _MIB,
    _R003,
    R003CriteriaConfirmation,
    R003CriteriaProposal,
    _read_canonical,
    verify_confirmation,
)

_ReviewReason = Literal[
    "direct_static_candidate",
    "supporting_static_candidate",
    "test_intent_candidate",
    "insufficient_context",
]
_LabelReason = Literal[_ReviewReason, "unrelated_candidate", "test_support_context"]
_POSITIVE = {"direct_static_candidate", "supporting_static_candidate", "test_intent_candidate"}


class R003AnnotationRange(R002StrictModel):
    path: R002LogicalPath
    start: int = Field(ge=1)
    end: int = Field(ge=1)
    reason: _ReviewReason

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.end < self.start or self.end - self.start >= 50000:
            raise ValueError("annotation range must be ordered and bounded")
        return self


class R003BlindCaseReview(R002StrictModel):
    case_id: _CaseId
    reviewed_all_lines: Literal[True]
    ranges: tuple[R003AnnotationRange, ...] = Field(max_length=50000)


class R003CandidateLabel(R002StrictModel):
    case_id: _CaseId
    criterion_id: Literal["AC-01"] = "AC-01"
    line: R003VerifiedLine
    relevant: bool
    reason: _LabelReason
    evidence_type: EvidenceType | None

    @model_validator(mode="after")
    def preserve_evidence_role(self) -> Self:
        if self.relevant != (self.reason in _POSITIVE):
            raise ValueError("label relevance must agree with the reason")
        if self.line.role == "test_support_context":
            if self.case_id != SUPPORT_CASE_ID:
                raise ValueError("test support belongs only to the pinned case")
            if self.reason != "test_support_context" or self.evidence_type is not None:
                raise ValueError("test support must remain context only")
        elif (
            self.reason == "test_support_context"
            or self.evidence_type != classify_changed_path_evidence_type(self.line.path)
            or (
                self.relevant
                and (self.line.stream is R002DiffStream.TEST_PATCH)
                != (self.reason == "test_intent_candidate")
            )
        ):
            raise ValueError("label evidence type must match the verified file and stream")
        return self


class R003ExpectedGap(R002StrictModel):
    case_id: _CaseId
    criterion_id: Literal["AC-01"] = "AC-01"
    evidence_type: EvidenceType
    reason: Literal["no_reviewed_relevant_candidate"] = "no_reviewed_relevant_candidate"


class R003LabelProposal(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    classification: Literal["public_engineering_research"] = "public_engineering_research"
    benchmark_owner_confirmed_labels: Literal[False] = False
    criteria_proposal_sha256: Sha256
    criteria_confirmation_sha256: Sha256
    verified_evidence_sha256: Sha256
    labels: tuple[R003CandidateLabel, ...] = Field(min_length=1, max_length=250000)
    expected_gaps: tuple[R003ExpectedGap, ...] = Field(max_length=80)

    @model_validator(mode="after")
    def check_order_and_gaps(self) -> Self:
        keys = tuple(
            (item.case_id, item.line.stream.value, item.line.path, item.line.new_line_number)
            for item in self.labels
        )
        if (
            keys != tuple(sorted(keys))
            or len(keys) != len(set(keys))
            or tuple(dict.fromkeys(key[0] for key in keys)) != _CASE_IDS
        ):
            raise ValueError("label keys must be ordered, complete by case, and unique")
        relevant = {
            (item.case_id, item.evidence_type) for item in self.labels if item.relevant
        }
        expected = tuple(
            R003ExpectedGap(case_id=case, evidence_type=evidence_type)
            for case in _CASE_IDS for evidence_type in R002_STATIC_EVIDENCE_TYPES
            if (case, evidence_type) not in relevant
        )
        if self.expected_gaps != expected:
            raise ValueError("expected evidence gaps must agree with the complete labels")
        return self


def label_case(
    evidence: R003VerifiedCase, review: R003BlindCaseReview,
) -> tuple[R003CandidateLabel, ...]:
    if evidence.blocked_reason is not None or evidence.projection.case.case_id != review.case_id:
        raise ValueError("blind review requires a matching, unblocked verified case")
    lines = {(item.path, item.new_line_number): item for item in evidence.lines}
    reasons: dict[tuple[str, int], _ReviewReason] = {}
    for span in review.ranges:
        for number in range(span.start, span.end + 1):
            key = (span.path, number)
            if key not in lines or key in reasons or lines[key].role == "test_support_context":
                raise ValueError(
                    f"{review.case_id} range includes a missing, duplicate or support line",
                )
            reasons[key] = span.reason
    labels = []
    for key, line in lines.items():
        support = line.role == "test_support_context"
        reason = "test_support_context" if support else reasons.get(key, "unrelated_candidate")
        labels.append(
            R003CandidateLabel(
                case_id=review.case_id, line=line, relevant=reason in _POSITIVE, reason=reason,
                evidence_type=None if support else classify_changed_path_evidence_type(line.path),
            )
        )
    return tuple(labels)


def assemble_labels(
    proposal: R003CriteriaProposal,
    receipt: R003CriteriaConfirmation,
    projection: R003EvidenceInputs,
    index: R003HeadIndex,
    verified: R003VerifiedEvidence,
    reviews: Sequence[R003BlindCaseReview],
) -> R003LabelProposal:
    verify_confirmation(proposal, receipt)
    if (
        projection.manifest_sha256 != proposal.source_manifest_sha256
        or projection.criteria_proposal_sha256 != canonical_sha256(proposal)
        or projection.criteria_confirmation_sha256 != canonical_sha256(receipt)
        or verified.projection_sha256 != canonical_sha256(projection)
        or verified.head_index_sha256 != canonical_sha256(index)
        or projection.cases != tuple(case.projection for case in verified.cases)
        or tuple((case.projection.case.case_id, case.head_sha) for case in verified.cases)
        != tuple((case.case_id, case.head_sha) for case in index.cases)
    ):
        raise ValueError("criteria, evidence projection or immutable head bindings differ")
    ordered = sorted(reviews, key=lambda item: item.case_id)
    if tuple(item.case_id for item in ordered) != _CASE_IDS:
        raise ValueError("the blind review must cover each case once")
    labels = tuple(
        label
        for evidence, review in zip(verified.cases, ordered, strict=True)
        for label in label_case(evidence, review)
    )
    relevant = {(item.case_id, item.evidence_type) for item in labels if item.relevant}
    gaps = tuple(
        R003ExpectedGap(case_id=case, evidence_type=evidence_type)
        for case in _CASE_IDS for evidence_type in R002_STATIC_EVIDENCE_TYPES
        if (case, evidence_type) not in relevant
    )
    return R003LabelProposal(
        criteria_proposal_sha256=canonical_sha256(proposal),
        criteria_confirmation_sha256=canonical_sha256(receipt),
        verified_evidence_sha256=canonical_sha256(verified),
        labels=labels,
        expected_gaps=gaps,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proposal", type=Path, default=_R003 / "criteria-proposal.json")
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--projection", type=Path, required=True)
    parser.add_argument("--head-index", type=Path, required=True)
    parser.add_argument("--verified-evidence", type=Path, required=True)
    parser.add_argument("--review", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        proposal = _read_canonical(args.proposal, R003CriteriaProposal, limit=_MIB)
        receipt = _read_canonical(args.receipt, R003CriteriaConfirmation, limit=4096)
        verify_confirmation(proposal, receipt)
        projection = _read_canonical(args.projection, R003EvidenceInputs, limit=_MIB)
        index = _read_canonical(args.head_index, R003HeadIndex, limit=_MIB)
        evidence = _read_canonical(args.verified_evidence, R003VerifiedEvidence, limit=128 * _MIB)
        ranges = TypeAdapter(Annotated[
            tuple[R003BlindCaseReview, ...], Field(min_length=1, max_length=20),
        ])
        reviews = [
            item for path in args.review
            for item in ranges.validate_json(_read_bounded_regular_file(
                _canonical_path(path), max_bytes=_MIB, label="R-003 blind review ranges",
            ))
        ]
        labels = assemble_labels(proposal, receipt, projection, index, evidence, reviews)
        atomic_create_text(_canonical_path(args.output), canonical_json_bytes(labels).decode())
    except ValidationError:
        print("R-003 labelling refused an invalid review or evidence record.", file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        print(f"R-003 labelling refused the input. {error}", file=sys.stderr)
        return 2
    print(
        f"Prepared {len(labels.labels)} blind labels and "
        f"{len(labels.expected_gaps)} evidence gaps.",
    )
    print(f"Owner label review pending for {canonical_sha256(labels)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
