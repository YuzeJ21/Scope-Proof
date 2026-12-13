"""Reproduce the R-003 blind review inputs without scoring or recording any decision."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from scopeproof_core.evals.r002_models import R002SourceError, R002StrictModel, canonical_sha256
from scripts.prepare_r003_cohort import _canonical_path
from scripts.prepare_r003_evidence import (
    R003EvidenceInputs,
    R003HeadIndex,
    R003VerifiedEvidence,
    _project_evidence,
    load_reviewed_cohort,
    verify_head_inputs,
)
from scripts.prepare_r003_labels import R003LabelProposal
from scripts.review_r003_criteria import _MIB, R003CriteriaProposal, _read_canonical
from scripts.review_r003_labels import verify_label_proposal


class R003ReviewInputs(R002StrictModel):
    """Private export data in the canonical case, file and line order of the proposal."""

    criteria: R003CriteriaProposal
    proposal: R003LabelProposal
    sources: tuple[str, ...] = Field(min_length=1, max_length=250000)

    @model_validator(mode="after")
    def bind_source_lines(self) -> Self:
        if canonical_sha256(self.criteria) != self.proposal.criteria_proposal_sha256:
            raise ValueError("The label proposal refers to different criteria")
        for label, text in zip(self.proposal.labels, self.sources, strict=True):
            if sha256(text.encode()).hexdigest() != label.line.normalized_line_sha256:
                raise ValueError("A reviewed coordinate differs from its verified source text")
        return self


def load_review_inputs(
    *,
    manifest: Path,
    proposal: Path,
    criteria_receipt: Path,
    private_statements: Path,
    projection: Path,
    head_index: Path,
    head_root: Path,
    verified_evidence: Path,
    labels: Path,
    parquet: Path,
) -> R003ReviewInputs:
    """Return receipt-checked criteria, pending labels and their verified positive-side text."""
    try:
        cohort, receipt = load_reviewed_cohort(
            manifest, proposal, private_statements, criteria_receipt,
        )
        criteria = _read_canonical(proposal, R003CriteriaProposal, limit=_MIB)
        projected = _read_canonical(projection, R003EvidenceInputs, limit=_MIB)
        index = _read_canonical(head_index, R003HeadIndex, limit=_MIB)
        verified = _read_canonical(verified_evidence, R003VerifiedEvidence, limit=128 * _MIB)
        pending = _read_canonical(labels, R003LabelProposal, limit=128 * _MIB)
        verify_label_proposal(criteria, receipt, projected, index, verified, pending)
        parsed = _project_evidence(cohort, parquet)
    except R002SourceError as error:
        raise ValueError("The source differs from the pinned review dataset") from error
    if tuple(item for item, _ in parsed) != projected.cases:
        raise ValueError("The pinned dataset does not reproduce the reviewed projection")
    if verify_head_inputs(parsed, projected, index, _canonical_path(head_root)) != verified:
        raise ValueError("The immutable head files do not reproduce the reviewed evidence")

    # Reuse the parsed text that just matched the immutable files. A second filesystem
    # read could show different content and expose lines outside the reviewed patch.
    lines = {
        (item.case.case_id, file.path, line.new_line_number): line.content
        for item, files in parsed
        for file in files
        for hunk in file.hunks
        for line in hunk.lines
        if line.new_line_number is not None
    }
    if len(lines) != len(pending.labels):
        raise ValueError("The source and reviewed line inventories differ")
    try:
        sources = tuple(
            lines[label.case_id, label.line.path, label.line.new_line_number]
            for label in pending.labels
        )
    except KeyError as error:
        raise ValueError("A reviewed coordinate is missing") from error
    return R003ReviewInputs(criteria=criteria, proposal=pending, sources=sources)
