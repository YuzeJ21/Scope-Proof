"""Verify complete R-003 static labels and record an explicit label-owner decision."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, field_validator

from scopeproof_core.evals.r002_models import (
    R002StrictModel,
    Sha256,
    canonical_json_bytes,
    canonical_sha256,
)
from scopeproof_core.storage.atomic_files import atomic_create_text
from scripts.prepare_r003_cohort import _canonical_path
from scripts.prepare_r003_evidence import (
    R003EvidenceInputs,
    R003HeadIndex,
    R003VerifiedEvidence,
)
from scripts.prepare_r003_labels import R003LabelProposal
from scripts.review_r003_criteria import (
    _MIB,
    _R003,
    R003CriteriaConfirmation,
    R003CriteriaProposal,
    _read_canonical,
    verify_confirmation,
)


class R003LabelConfirmation(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    scope: Literal["labels_only"] = "labels_only"
    benchmark_owner_confirmed_labels: Literal[True]
    confirmed_by: str = Field(min_length=1, max_length=120)
    criteria_proposal_sha256: Sha256
    criteria_confirmation_sha256: Sha256
    verified_evidence_sha256: Sha256
    label_proposal_sha256: Sha256

    @field_validator("confirmed_by")
    @classmethod
    def require_owner_identity(cls, value: str) -> str:
        if value != value.strip() or len(value.splitlines()) != 1:
            raise ValueError("label confirmation requires one trimmed owner identity")
        return value


def verify_label_proposal(
    criteria: R003CriteriaProposal,
    criteria_receipt: R003CriteriaConfirmation,
    projection: R003EvidenceInputs,
    head_index: R003HeadIndex,
    verified_evidence: R003VerifiedEvidence,
    label_proposal: R003LabelProposal,
) -> None:
    """Verify the complete blind-label handoff before recording or using approval."""
    verify_confirmation(criteria, criteria_receipt)
    criteria_sha256 = canonical_sha256(criteria)
    receipt_sha256 = canonical_sha256(criteria_receipt)
    if (
        projection.manifest_sha256 != criteria.source_manifest_sha256
        or projection.criteria_proposal_sha256 != criteria_sha256
        or projection.criteria_confirmation_sha256 != receipt_sha256
        or verified_evidence.projection_sha256 != canonical_sha256(projection)
        or verified_evidence.head_index_sha256 != canonical_sha256(head_index)
        or label_proposal.criteria_proposal_sha256 != criteria_sha256
        or label_proposal.criteria_confirmation_sha256 != receipt_sha256
        or label_proposal.verified_evidence_sha256 != canonical_sha256(verified_evidence)
    ):
        raise ValueError("criteria, immutable evidence, or label digest differs")
    if (
        projection.cases != tuple(item.projection for item in verified_evidence.cases)
        or len(head_index.cases) != len(verified_evidence.cases)
    ):
        raise ValueError("the verified projection or head index omits or changes a case")
    if len(label_proposal.labels) != sum(len(item.lines) for item in verified_evidence.cases):
        raise ValueError("label proposal must cover every verified line exactly once")
    labels = iter(label_proposal.labels)
    for case, observed, criterion in zip(
        verified_evidence.cases, head_index.cases, criteria.cases, strict=True,
    ):
        identity = case.projection.case
        required_paths = {item.path for item in case.projection.required_files}
        if (
            case.blocked_reason is not None
            or identity.case_id != observed.case_id
            or identity.case_id != criterion.case_id
            or identity.problem_statement_sha256 != criterion.problem_statement_sha256
            or identity.repository != observed.repository
            or identity.pr_number != observed.pr_number
            or identity.dataset_base_commit != observed.base_sha
            or case.head_sha != observed.head_sha
            or len(observed.files) != len(required_paths)
            or {item.path for item in observed.files} != required_paths
        ):
            raise ValueError("a verified case differs from its criteria or immutable head record")
        for line in case.lines:
            label = next(labels)
            if (
                label.case_id != identity.case_id
                or label.criterion_id != criterion.criterion_id
                or label.line != line
            ):
                raise ValueError("label order or immutable line identity differs from verification")


def verify_label_confirmation(
    label_proposal: R003LabelProposal, receipt: R003LabelConfirmation,
) -> None:
    if (
        receipt.label_proposal_sha256 != canonical_sha256(label_proposal)
        or receipt.criteria_proposal_sha256 != label_proposal.criteria_proposal_sha256
        or receipt.criteria_confirmation_sha256 != label_proposal.criteria_confirmation_sha256
        or receipt.verified_evidence_sha256 != label_proposal.verified_evidence_sha256
    ):
        raise ValueError("owner confirmation differs from the frozen labels or their evidence")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proposal", type=Path, default=_R003 / "criteria-proposal.json")
    parser.add_argument("--criteria-receipt", type=Path, required=True)
    parser.add_argument("--projection", type=Path, required=True)
    parser.add_argument("--head-index", type=Path, required=True)
    parser.add_argument("--verified-evidence", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit", help="Validate the frozen labels without recording approval")
    record = commands.add_parser("record", help="Record an explicit label-owner decision")
    record.add_argument("--confirmed-labels-sha256", required=True)
    record.add_argument("--confirmed-by", required=True)
    record.add_argument("--receipt", type=Path, required=True)
    check = commands.add_parser("check-receipt", help="Verify an existing labels-only receipt")
    check.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        criteria = _read_canonical(args.proposal, R003CriteriaProposal, limit=_MIB)
        criteria_receipt = _read_canonical(
            args.criteria_receipt, R003CriteriaConfirmation, limit=4096,
        )
        projection = _read_canonical(args.projection, R003EvidenceInputs, limit=_MIB)
        head_index = _read_canonical(args.head_index, R003HeadIndex, limit=_MIB)
        verified = _read_canonical(args.verified_evidence, R003VerifiedEvidence, limit=128 * _MIB)
        labels = _read_canonical(args.labels, R003LabelProposal, limit=128 * _MIB)
        verify_label_proposal(criteria, criteria_receipt, projection, head_index, verified, labels)
        if args.command == "record":
            receipt = R003LabelConfirmation(
                benchmark_owner_confirmed_labels=True,
                confirmed_by=args.confirmed_by,
                criteria_proposal_sha256=labels.criteria_proposal_sha256,
                criteria_confirmation_sha256=labels.criteria_confirmation_sha256,
                verified_evidence_sha256=labels.verified_evidence_sha256,
                label_proposal_sha256=args.confirmed_labels_sha256,
            )
            verify_label_confirmation(labels, receipt)
            atomic_create_text(
                _canonical_path(args.receipt), canonical_json_bytes(receipt).decode(),
            )
        elif args.command == "check-receipt":
            receipt = _read_canonical(args.receipt, R003LabelConfirmation, limit=4096)
            verify_label_confirmation(labels, receipt)
    except ValidationError:
        print("R-003 label review refused an invalid record.", file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        print(f"R-003 label review refused the input. {error}", file=sys.stderr)
        return 2
    print(f"Verified {len(labels.labels)} complete R-003 labels for {canonical_sha256(labels)}.")
    if args.command != "audit":
        print("Verified the owner receipt for exactly those labels.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
