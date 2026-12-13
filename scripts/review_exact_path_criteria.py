"""Review the four frozen exact-path cases using only issue statements."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from scopeproof_core.evals.r002_models import (
    R002SourceError,
    R002SourceSpan,
    R002StrictModel,
    Sha256,
    canonical_json_bytes,
    canonical_sha256,
)
from scopeproof_core.storage.atomic_files import atomic_create_text
from scripts.prepare_exact_path_followup import (
    ExactPathCase,
    ExactPathPreselection,
    declared_path,
    select_statements,
)
from scripts.prepare_r003_cohort import _STATEMENT_LIMIT, _private_output
from scripts.review_r003_criteria import _MIB, _R003, _read_canonical

# The published selection fixes the issue order before any changes are inspected.
_SELECTION_SHA256 = "0014ac66f08679272b3d9087f64d3cdf6fe5d301643be579000f90da07b70b26"
_ROLES = ("example", "suggested_test", "reproduction_dependency", "implementation_hint")
_Threshold = Literal["include", "exclude"]
# The second draft has two possible readings. Pin its normalized wording (UTF-8)
# with "including" or "excluding" so a flag alone cannot change the requirement.
_ROC_TEXT_SHA256 = {
    "include": "4bf8a7bd29123635e27b9f2eeb20532dc498aec8a6426cef3a5da01fa9d17e17",
    "exclude": "7968124bd3b5d647d5e58d2e0a4b1d7257f1a076d52a9ed577463d4418d40e84",
}


def _single_line(value: str) -> str:
    if not value.isprintable() or not value.strip() or value != value.strip():
        raise ValueError("Expected a single trimmed line")
    return value


class ExactPathCriterion(R002StrictModel):
    source: ExactPathCase
    criterion_id: Literal["AC-01"] = "AC-01"
    criterion_type: Literal["behavior"] = "behavior"
    text: Annotated[str, Field(max_length=512), AfterValidator(_single_line)]
    source_span: R002SourceSpan
    path_role: Literal[
        "example", "suggested_test", "reproduction_dependency", "implementation_hint",
    ]


class ExactPathProposal(R002StrictModel):
    scope: Literal["exact_path_criteria_proposal"] = "exact_path_criteria_proposal"
    classification: Literal["public_engineering_research"] = "public_engineering_research"
    preselection_sha256: Sha256
    roc_initial_threshold: _Threshold
    cases: tuple[ExactPathCriterion, ...] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def bind_threshold_to_wording(self) -> Self:
        wording = sha256(self.cases[1].text.encode()).hexdigest()
        if wording != _ROC_TEXT_SHA256[self.roc_initial_threshold]:
            raise ValueError("The proposed initial threshold and criterion wording disagree")
        return self


class ExactPathReview(R002StrictModel):
    """Private source text is used only for the cited excerpts in the offline view."""

    selection: ExactPathPreselection
    proposal: ExactPathProposal
    statements: tuple[str, ...] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def verify_bindings(self) -> Self:
        if not (
            canonical_sha256(self.selection) == self.proposal.preselection_sha256
            == _SELECTION_SHA256
        ):
            raise ValueError("This is not the frozen exact-path selection")
        for source, item, statement, role in zip(
            self.selection.selected, self.proposal.cases, self.statements, _ROLES, strict=True,
        ):
            if item.source != source or item.path_role != role:
                raise ValueError("A case or path role differs from the selected order")
            raw = statement.encode()
            if (
                len(raw) > _STATEMENT_LIMIT
                or sha256(raw).hexdigest() != source.problem_statement_sha256
            ):
                raise ValueError("Statement bytes differ from the selected issue")
            start, end = map(int, item.source_span.split(":L")[1].split("-L"))
            lines = statement.splitlines()
            if end > len(lines) or not any(line.strip() for line in lines[start - 1:end]):
                raise ValueError("Criterion must cite a nonempty statement excerpt")
            # A path may be a separate hint outside the criterion's own source range.
            found = declared_path(statement)
            if (
                not found or found[0] != source.declared_path
                or f"problem_statement:L{found[1]}-L{found[1]}" != source.declared_path_span
            ):
                raise ValueError("Declared path or its first prose occurrence differs")
        return self


class ExactPathConfirmation(R002StrictModel):
    scope: Literal["exact_path_criteria_only"] = "exact_path_criteria_only"
    benchmark_owner_confirmed: Literal[True]
    source_owner_confirmed: Literal[False] = False
    benchmark_owner_confirmed_labels: Literal[False] = False
    confirmed_by: Annotated[str, Field(max_length=120), AfterValidator(_single_line)]
    preselection_sha256: Sha256
    criteria_proposal_sha256: Sha256
    roc_initial_threshold: _Threshold


def load_review(*, parquet: Path, manifest: Path, proposal: Path) -> ExactPathReview:
    draft = _read_canonical(proposal, ExactPathProposal, limit=_MIB)
    selection, statements = select_statements(parquet, manifest=manifest)
    return ExactPathReview(
        proposal=draft, selection=selection,
        statements=tuple(statements[source.instance_id] for source in selection.selected),
    )


def verify_confirmation(review: ExactPathReview, receipt: ExactPathConfirmation) -> None:
    if (
        receipt.preselection_sha256 != review.proposal.preselection_sha256
        or receipt.criteria_proposal_sha256 != canonical_sha256(review.proposal)
        or receipt.roc_initial_threshold != review.proposal.roc_initial_threshold
    ):
        raise ValueError("The recorded choice or proposal differs from the reviewed criteria")


def load_confirmed_criteria(
    *, parquet: Path, manifest: Path, proposal: Path, receipt: Path,
) -> ExactPathProposal:
    """Recheck all source bindings and authority before a later evidence preparation step."""
    review = load_review(parquet=parquet, manifest=manifest, proposal=proposal)
    verify_confirmation(review, _read_canonical(receipt, ExactPathConfirmation, limit=4096))
    return review.proposal


class _ReviewParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Invalid exact-path review arguments. Use --help for supported options.\n")


class _DecisionArgument(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error("An owner decision must be unambiguous")
        setattr(namespace, self.dest, values)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _ReviewParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--parquet", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=_R003 / "source-manifest.json")
    parser.add_argument("--proposal", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit", help="Verify the four draft criteria without recording approval")
    export = commands.add_parser("export", help="Create a private offline review")
    export.add_argument("--output", type=Path, required=True)
    record = commands.add_parser(
        "record", allow_abbrev=False, help="Record an explicit criteria-only owner decision",
    )
    record.add_argument("--confirmed-proposal-sha256", required=True, action=_DecisionArgument)
    record.add_argument("--confirmed-by", required=True, action=_DecisionArgument)
    record.add_argument(
        "--roc-initial-threshold", choices=("include", "exclude"),
        required=True, action=_DecisionArgument,
    )
    record.add_argument("--receipt", type=Path, required=True, action=_DecisionArgument)
    check = commands.add_parser("check-receipt", help="Recheck a criteria-only decision")
    check.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    inputs = {"parquet": args.parquet, "manifest": args.manifest, "proposal": args.proposal}
    try:
        if args.command == "check-receipt":
            proposal = load_confirmed_criteria(**inputs, receipt=args.receipt)
        else:
            review = load_review(**inputs)
            proposal = review.proposal
            if args.command == "export":
                from scripts.exact_path_review_html import render_review

                if args.output.suffix != ".html":
                    raise ValueError("Expected a new private HTML file")
                atomic_create_text(_private_output(args.output), render_review(review))
            elif args.command == "record":
                if args.receipt.suffix != ".json":
                    raise ValueError("Expected a new private JSON receipt")
                receipt = ExactPathConfirmation(
                    benchmark_owner_confirmed=True, confirmed_by=args.confirmed_by,
                    criteria_proposal_sha256=args.confirmed_proposal_sha256,
                    preselection_sha256=proposal.preselection_sha256,
                    roc_initial_threshold=args.roc_initial_threshold,
                )
                verify_confirmation(review, receipt)
                atomic_create_text(
                    _private_output(args.receipt), canonical_json_bytes(receipt).decode(),
                )
    except (OSError, ValueError, R002SourceError):
        print("Exact-path review refused the inputs, decision or output location.", file=sys.stderr)
        return 2
    print(f"Verified four criteria against the frozen issues for {canonical_sha256(proposal)}.")
    if args.command in {"record", "check-receipt"}:
        print("Criteria only. Evidence, label approval and scoring remain separate.")
    else:
        print("Owner review pending. No decision recorded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
