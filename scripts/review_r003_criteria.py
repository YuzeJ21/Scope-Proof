"""Validate an R-003 proposal and record an explicit, digest-bound owner decision."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Literal, Self, TypeVar

from pydantic import Field, ValidationError, field_validator, model_validator

from scopeproof_core.cli import _read_bounded_regular_file
from scopeproof_core.evals.r002_models import (
    R002SourceError,
    R002SourceSpan,
    R002StrictModel,
    Sha256,
    canonical_json_bytes,
    canonical_sha256,
    load_source_manifest,
)
from scopeproof_core.schemas.models import CriterionType
from scopeproof_core.storage.atomic_files import atomic_create_text
from scripts.prepare_r003_cohort import (
    _CASE_IDS,
    _PINNED_EXHAUSTED_REPOSITORIES,
    _R002_MANIFEST,
    R003CohortManifest,
    R003PrivateCriteriaSources,
    _canonical_path,
)

_R003 = Path(__file__).resolve().parents[1] / "docs/research/r003-holdout"
_MIB = 1024 * 1024
_Model = TypeVar("_Model", bound=R002StrictModel)


class R003DraftCriterion(R002StrictModel):
    case_id: str = Field(pattern=r"^R003-(00[1-9]|01\d|020)$")
    criterion_id: Literal["AC-01"] = "AC-01"
    text: str = Field(min_length=1, max_length=512)
    source_span: R002SourceSpan
    problem_statement_sha256: Sha256
    criterion_type: CriterionType
    priority: Literal["must_have"]
    required_evidence_level: Literal["E1"]

    @field_validator("text")
    @classmethod
    def require_single_line(cls, value: str) -> str:
        if value != value.strip() or len(value.splitlines()) != 1:
            raise ValueError("criterion text must be one trimmed line")
        return value


class R003CriteriaProposal(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    classification: Literal["public_engineering_research"] = "public_engineering_research"
    benchmark_owner_confirmed: Literal[False] = False
    source_owner_confirmed: Literal[False] = False
    eligible_for_stage_1: Literal[False] = False
    target_repository_code_executed: Literal[False] = False
    source_manifest_sha256: Sha256
    cases: tuple[R003DraftCriterion, ...] = Field(min_length=20, max_length=20)

    @model_validator(mode="after")
    def require_complete_cohort(self) -> Self:
        if tuple(case.case_id for case in self.cases) != _CASE_IDS:
            raise ValueError("proposal case IDs must match the complete ordered cohort")
        return self


class R003CriteriaConfirmation(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    scope: Literal["criteria_only"] = "criteria_only"
    benchmark_owner_confirmed: Literal[True]
    source_owner_confirmed: Literal[False] = False
    benchmark_owner_confirmed_labels: Literal[False] = False
    confirmed_by: str = Field(min_length=1, max_length=120)
    source_manifest_sha256: Sha256
    criteria_proposal_sha256: Sha256

    @field_validator("confirmed_by")
    @classmethod
    def require_owner_identity(cls, value: str) -> str:
        if value != value.strip() or len(value.splitlines()) != 1:
            raise ValueError("confirmation requires one trimmed owner identity")
        return value


def _read_canonical(path: Path, schema: type[_Model], *, limit: int) -> _Model:
    raw = _read_bounded_regular_file(
        _canonical_path(path), max_bytes=limit, label="R-003 review record",
    )
    record = schema.model_validate_json(raw)
    if raw != canonical_json_bytes(record):
        raise ValueError("R-003 review record must use its frozen canonical bytes")
    return record


def verify_proposal(
    manifest: R003CohortManifest,
    proposal: R003CriteriaProposal,
    statements: R003PrivateCriteriaSources,
) -> None:
    """Bind all 20 proposed criteria to the selected statements, without opening diffs."""
    manifest_sha = canonical_sha256(manifest)
    if (
        proposal.source_manifest_sha256 != manifest_sha
        or statements.source_manifest_sha256 != manifest_sha
    ):
        raise ValueError("proposal or statements are bound to another source manifest")
    for case, item, statement in zip(manifest.cases, proposal.cases, statements.cases, strict=True):
        statement_sha = sha256(statement.problem_statement.encode()).hexdigest()
        if not (
            case.case_id == item.case_id == statement.case_id
            and case.problem_statement_sha256 == item.problem_statement_sha256 == statement_sha
        ):
            raise ValueError("case or problem-statement identity differs")
        _, lines = item.source_span.split(":L")
        _, last = lines.split("-L")
        if int(last) > len(statement.problem_statement.splitlines()):
            raise ValueError("criterion span exceeds its pinned statement")


def verify_confirmation(
    proposal: R003CriteriaProposal, confirmation: R003CriteriaConfirmation,
) -> None:
    if (
        confirmation.criteria_proposal_sha256 != canonical_sha256(proposal)
        or confirmation.source_manifest_sha256 != proposal.source_manifest_sha256
    ):
        raise ValueError("owner confirmation differs from the frozen proposal or source manifest")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=_R003 / "source-manifest.json")
    parser.add_argument("--proposal", type=Path, default=_R003 / "criteria-proposal.json")
    parser.add_argument("--private-statements", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit", help="Check the frozen proposal without recording approval")
    record = commands.add_parser("record", help="Record an explicit owner decision")
    record.add_argument("--confirmed-proposal-sha256", required=True)
    record.add_argument("--confirmed-by", required=True)
    record.add_argument("--receipt", type=Path, required=True)
    check = commands.add_parser("check-receipt", help="Verify an existing criteria-only receipt")
    check.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = _read_canonical(args.manifest, R003CohortManifest, limit=_MIB)
        proposal = _read_canonical(args.proposal, R003CriteriaProposal, limit=_MIB)
        statements = _read_canonical(
            args.private_statements, R003PrivateCriteriaSources, limit=8 * _MIB,
        )
        frozen = load_source_manifest(_R002_MANIFEST)
        excluded = {case.instance_id for case in frozen.cases}
        if (
            manifest.source != frozen.source
            or manifest.excluded_r002_manifest_sha256 != canonical_sha256(frozen)
            or manifest.exhausted_repositories != _PINNED_EXHAUSTED_REPOSITORIES
            or not excluded.isdisjoint(case.instance_id for case in manifest.cases)
        ):
            raise ValueError("source pin or holdout exclusions differ from frozen R-002")
        verify_proposal(manifest, proposal, statements)
        if args.command == "record":
            receipt = R003CriteriaConfirmation(
                benchmark_owner_confirmed=True,
                confirmed_by=args.confirmed_by,
                source_manifest_sha256=proposal.source_manifest_sha256,
                criteria_proposal_sha256=args.confirmed_proposal_sha256,
            )
            verify_confirmation(proposal, receipt)
            atomic_create_text(
                _canonical_path(args.receipt), canonical_json_bytes(receipt).decode(),
            )
        elif args.command == "check-receipt":
            receipt = _read_canonical(args.receipt, R003CriteriaConfirmation, limit=4096)
            verify_confirmation(proposal, receipt)
    except ValidationError:
        print("R-003 review refused a record with an invalid schema.", file=sys.stderr)
        return 2
    except (OSError, ValueError, R002SourceError) as error:
        print(f"R-003 review refused the input. {error}", file=sys.stderr)
        return 2
    print(f"Verified {len(proposal.cases)} R-003 criteria for {canonical_sha256(proposal)}.")
    if args.command != "audit":
        print("The receipt authorizes criteria-only preparation. Labels require their own review.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
