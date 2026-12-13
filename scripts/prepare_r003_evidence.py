"""Project bounded R-003 evidence after an explicit criteria-only confirmation."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha1, sha256
from io import BytesIO
from pathlib import Path
from typing import Literal, Self
from urllib.parse import quote

from pydantic import Field, ValidationError, model_validator

from scopeproof_core.cli import _read_bounded_regular_file
from scopeproof_core.evals.r002_diff import R002DiffError, parse_unified_diff
from scopeproof_core.evals.r002_models import (
    GitSha,
    R002DiffLimits,
    R002DiffStream,
    R002HeadFileLimits,
    R002LogicalPath,
    R002ParsedFile,
    R002SourceError,
    R002StrictModel,
    R002VerifiedLine,
    Sha256,
    canonical_json_bytes,
    canonical_sha256,
    load_source_manifest,
)
from scopeproof_core.evals.r002_source import _validate_parquet_container
from scopeproof_core.evals.r002_verify import R002ReferenceError, _normalized_file_lines
from scopeproof_core.retrieval.engine import classify_changed_path_evidence_type
from scopeproof_core.schemas.models import EvidenceType, LineChangeType
from scopeproof_core.storage.atomic_files import (
    atomic_create_text,
    ensure_safe_directory,
    read_text_no_follow,
)
from scripts.prepare_r003_cohort import (
    _CASE_IDS,
    _PINNED_EXHAUSTED_REPOSITORIES,
    _R002_MANIFEST,
    R003CohortCase,
    R003CohortManifest,
    R003PrivateCriteriaSources,
    _canonical_path,
)
from scripts.review_r003_criteria import (
    _MIB,
    _R003,
    R003CriteriaConfirmation,
    R003CriteriaProposal,
    _read_canonical,
    verify_confirmation,
    verify_proposal,
)

_COLUMNS = ("repo", "instance_id", "base_commit", "problem_statement", "patch", "test_patch")
_DIFF_LIMITS = R002DiffLimits()
_HEAD_LIMITS = R002HeadFileLimits()
_Role = Literal["candidate", "test_support_context"]
SUPPORT_CASE_ID = "R003-017"
_SUPPORT_REPOSITORY = "sphinx-doc/sphinx"
_SUPPORT_PATH = "sphinx/testing/util.py"


def _stream_role(stream: R002DiffStream, path: str) -> _Role:
    is_test = classify_changed_path_evidence_type(path) is EvidenceType.TEST
    if stream is R002DiffStream.PATCH and is_test:
        raise ValueError("implementation patch contains a test path")
    if stream is R002DiffStream.TEST_PATCH and not is_test:
        return "test_support_context"
    return "candidate"


def _file_role(case: R003CohortCase, stream: R002DiffStream, path: str) -> _Role:
    role = _stream_role(stream, path)
    if (
        role == "test_support_context"
        and (case.case_id, case.repository, path)
        != (SUPPORT_CASE_ID, _SUPPORT_REPOSITORY, _SUPPORT_PATH)
    ):
        raise ValueError("projected test stream contains an unrecognized non-test path")
    return role


class R003RequiredFile(R002StrictModel):
    stream: R002DiffStream
    path: R002LogicalPath
    role: _Role


class R003EvidenceProjection(R002StrictModel):
    case: R003CohortCase
    patch_sha256: Sha256
    test_patch_sha256: Sha256
    required_files: tuple[R003RequiredFile, ...] = Field(max_length=32)
    blocked_reason: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def bind_file_roles(self) -> Self:
        if (
            len({file.path for file in self.required_files}) != len(self.required_files)
            or (self.blocked_reason is not None and self.required_files)
        ):
            raise ValueError("projected files must be complete, distinct, and unblocked")
        for file in self.required_files:
            if file.role != _file_role(self.case, file.stream, file.path):
                raise ValueError("projected role differs from the pinned case and path")
        return self


class R003EvidenceInputs(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    scope: Literal["dataset_patch_projection"] = "dataset_patch_projection"
    manifest_sha256: Sha256
    criteria_proposal_sha256: Sha256
    criteria_confirmation_sha256: Sha256
    cases: tuple[R003EvidenceProjection, ...] = Field(min_length=20, max_length=20)


class R003HeadFile(R002StrictModel):
    path: R002LogicalPath
    git_blob_sha: GitSha


class R003HeadCase(R002StrictModel):
    case_id: str = Field(pattern=r"^R003-(00[1-9]|01\d|020)$")
    repository: str = Field(min_length=3, max_length=140)
    pr_number: int = Field(gt=0)
    base_sha: GitSha
    head_sha: GitSha
    state: Literal["closed"]
    merged: Literal[True]
    files: tuple[R003HeadFile, ...] = Field(max_length=32)


class R003HeadIndex(R002StrictModel):
    cases: tuple[R003HeadCase, ...] = Field(max_length=20)


class R003VerifiedLine(R002VerifiedLine):
    role: _Role

    @model_validator(mode="after")
    def check_stream_role(self) -> Self:
        # A standalone blind label embeds the line without its file projection.
        if self.role != _stream_role(self.stream, self.path):
            raise ValueError("verified line differs from the evidence role of its stream")
        if self.role == "test_support_context" and self.permalink != _permalink(
            _SUPPORT_REPOSITORY, self.head_sha, _SUPPORT_PATH, self.new_line_number,
        ):
            raise ValueError("test support must cite the pinned repository and file")
        return self


class R003VerifiedCase(R002StrictModel):
    projection: R003EvidenceProjection
    head_sha: GitSha | None = None
    lines: tuple[R003VerifiedLine, ...] = Field(max_length=50000)
    blocked_reason: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def bind_head_and_lines(self) -> Self:
        if self.blocked_reason is not None:
            if self.head_sha is not None or self.lines:
                raise ValueError("blocked case must not supply verified lines")
            return self
        if self.head_sha is None or self.projection.blocked_reason is not None:
            raise ValueError("verified case requires an immutable head and valid projection")
        expected = {item.path: (item.stream, item.role) for item in self.projection.required_files}
        order = [(line.stream.value, line.path, line.new_line_number) for line in self.lines]
        identity = {(line.path, line.new_line_number) for line in self.lines}
        if order != sorted(order) or len(identity) != len(self.lines):
            raise ValueError("verified case lines must be ordered and unique")
        repository = self.projection.case.repository
        file_hashes = {line.path: line.head_file_sha256 for line in self.lines}
        for line in self.lines:
            permalink = _permalink(repository, self.head_sha, line.path, line.new_line_number)
            if (
                line.head_sha != self.head_sha
                or expected.get(line.path) != (line.stream, line.role)
                or file_hashes[line.path] != line.head_file_sha256
                or line.permalink != permalink
            ):
                raise ValueError("verified line differs from its originating case or file")
        return self


class R003VerifiedEvidence(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    scope: Literal["verified_static_line_candidates"] = "verified_static_line_candidates"
    projection_sha256: Sha256
    head_index_sha256: Sha256
    cases: tuple[R003VerifiedCase, ...] = Field(min_length=20, max_length=20)

    @model_validator(mode="after")
    def bind_cohort_order(self) -> Self:
        if tuple(item.projection.case.case_id for item in self.cases) != _CASE_IDS:
            raise ValueError("verified evidence must preserve the complete cohort order")
        return self


@dataclass
class _HeadBudget:
    pack_remaining: int = _HEAD_LIMITS.bytes_per_pack


def load_reviewed_cohort(
    manifest_path: Path, proposal_path: Path, statement_path: Path, receipt_path: Path,
) -> tuple[R003CohortManifest, R003CriteriaConfirmation]:
    manifest = _read_canonical(manifest_path, R003CohortManifest, limit=_MIB)
    proposal = _read_canonical(proposal_path, R003CriteriaProposal, limit=_MIB)
    receipt = _read_canonical(receipt_path, R003CriteriaConfirmation, limit=4096)
    verify_confirmation(proposal, receipt)
    statements = _read_canonical(statement_path, R003PrivateCriteriaSources, limit=8 * _MIB)
    verify_proposal(manifest, proposal, statements)
    frozen = load_source_manifest(_R002_MANIFEST)
    excluded = {case.instance_id for case in frozen.cases}
    if (
        manifest.source != frozen.source
        or manifest.excluded_r002_manifest_sha256 != canonical_sha256(frozen)
        or manifest.exhausted_repositories != _PINNED_EXHAUSTED_REPOSITORIES
        or not excluded.isdisjoint(case.instance_id for case in manifest.cases)
    ):
        raise ValueError("R-003 source pin or exclusions differ from frozen R-002")
    return manifest, receipt


def _parse(patch: bytes, test_patch: bytes) -> tuple[R002ParsedFile, ...]:
    parsed = (
        parse_unified_diff(
            patch, stream=R002DiffStream.PATCH, allow_regular_file_additions=True,
        ),
        parse_unified_diff(
            test_patch, stream=R002DiffStream.TEST_PATCH, allow_regular_file_additions=True,
        ),
    )
    if (
        sum(diff.file_count for diff in parsed) > _DIFF_LIMITS.files
        or sum(diff.hunk_count for diff in parsed) > _DIFF_LIMITS.hunks
        or sum(diff.diff_line_count for diff in parsed) > _DIFF_LIMITS.diff_lines
    ):
        raise ValueError("projected case exceeds combined diff limits")
    files = tuple(file for diff in parsed for file in diff.files)
    if len({file.path for file in files}) != len(files):
        raise ValueError("implementation and test streams overlap")
    return files


def _required_file(case: R003CohortCase, file: R002ParsedFile) -> R003RequiredFile:
    return R003RequiredFile(
        stream=file.stream, path=file.path, role=_file_role(case, file.stream, file.path),
    )


def _project_case(
    case: R003CohortCase, row: dict[str, str],
) -> tuple[R003EvidenceProjection, tuple[R002ParsedFile, ...]]:
    if (
        row["repo"] != case.repository
        or row["instance_id"] != case.instance_id
        or row["base_commit"] != case.dataset_base_commit
        or sha256(row["problem_statement"].encode()).hexdigest() != case.problem_statement_sha256
    ):
        raise ValueError("projected row differs from the confirmed case")
    patch = row["patch"].encode()
    test_patch = row["test_patch"].encode()
    reason = None
    try:
        if max(len(patch), len(test_patch)) > 512 * 1024:
            raise ValueError("proposed patch exceeds the dataset case bound")
        files = _parse(patch, test_patch)
        required = tuple(_required_file(case, file) for file in files)
    except R002DiffError as error:
        reason, files, required = error.reason_code, (), ()
    except ValueError as error:
        reason, files, required = str(error), (), ()
    return R003EvidenceProjection(
        case=case,
        patch_sha256=sha256(patch).hexdigest(),
        test_patch_sha256=sha256(test_patch).hexdigest(),
        required_files=required,
        blocked_reason=reason,
    ), files


def _project_evidence(
    manifest: R003CohortManifest, parquet_path: Path,
) -> tuple[tuple[R003EvidenceProjection, tuple[R002ParsedFile, ...]], ...]:
    import pyarrow as pa
    import pyarrow.parquet as pq

    raw = _read_bounded_regular_file(
        _canonical_path(parquet_path), max_bytes=manifest.source.byte_length,
        label="pinned Parquet",
    )
    parquet = _validate_parquet_container(BytesIO(raw), manifest.source, pa=pa, pq=pq)
    indices = pa.array([case.row_index for case in manifest.cases], type=pa.int64())
    rows = parquet.read(columns=list(_COLUMNS)).take(indices).to_pylist()
    return tuple(
        _project_case(case, row) for case, row in zip(manifest.cases, rows, strict=True)
    )


def _permalink(repository: str, head: str, path: str, line: int) -> str:
    return f"https://github.com/{repository}/blob/{head}/{quote(path, safe='/')}#L{line}-L{line}"


def _verify_file(
    file: R002ParsedFile,
    role: _Role,
    case: R003HeadCase,
    head_file: R003HeadFile,
    raw: bytes,
) -> tuple[R003VerifiedLine, ...]:
    header = f"blob {len(raw)}\x00".encode()
    if sha1(header + raw, usedforsecurity=False).hexdigest() != head_file.git_blob_sha:
        raise ValueError("head_file_git_blob_mismatch")
    lines = _normalized_file_lines(raw, max_bytes=_HEAD_LIMITS.bytes_per_file)
    if (
        len(file.hunks) == 1
        and file.hunks[0].old_count == 0
        and file.hunks[0].new_start == 1
        and len(lines) != file.hunks[0].new_count
    ):
        raise ValueError("whole_file_addition_line_count_mismatch")
    file_sha256 = sha256(raw).hexdigest()
    result: list[R003VerifiedLine] = []
    for hunk in file.hunks:
        for line in hunk.lines:
            if line.change_type is LineChangeType.REMOVED:
                continue
            number = line.new_line_number
            if number is None or not 1 <= number <= len(lines):
                raise ValueError("head_line_out_of_range")
            if lines[number - 1] != line.content:
                raise ValueError("head_line_mismatch")
            result.append(R003VerifiedLine(
                role=role,
                stream=file.stream,
                path=file.path,
                hunk_id=hunk.hunk_id,
                new_line_number=number,
                normalized_line_sha256=sha256(line.content.encode()).hexdigest(),
                head_file_sha256=file_sha256,
                head_sha=case.head_sha,
                permalink=_permalink(case.repository, case.head_sha, file.path, number),
            ))
    return tuple(result)


def _verify_case(
    projection: R003EvidenceProjection,
    files: tuple[R002ParsedFile, ...],
    case: R003HeadCase,
    head_root: Path,
    budget: _HeadBudget,
) -> tuple[R003VerifiedLine, ...]:
    expected = projection.case
    if (
        case.repository != expected.repository
        or case.pr_number != expected.pr_number
        or case.base_sha != expected.dataset_base_commit
    ):
        raise ValueError("pinned_pr_identity_or_base_mismatch")
    indexed = {item.path: item for item in case.files}
    if len(indexed) != len(case.files) or set(indexed) != {item.path for item in files}:
        raise ValueError("immutable_head_file_set_mismatch")
    bytes_read = 0
    verified: list[R003VerifiedLine] = []
    for file, requirement in zip(files, projection.required_files, strict=True):
        input_file = head_root / case.case_id / file.path
        limit = min(
            _HEAD_LIMITS.bytes_per_file, _HEAD_LIMITS.bytes_per_case - bytes_read,
            budget.pack_remaining,
        )
        if limit <= 0:
            raise ValueError("immutable_head_byte_budget_exhausted")
        try:
            raw = read_text_no_follow(input_file, max_bytes=limit, preserve_newlines=True).encode()
        except UnicodeDecodeError:
            budget.pack_remaining -= limit
            raise ValueError("head_file_not_utf8") from None
        bytes_read += len(raw)
        budget.pack_remaining -= len(raw)
        verified.extend(_verify_file(file, requirement.role, case, indexed[file.path], raw))
    return tuple(verified)


def verify_head_inputs(
    projected: tuple[tuple[R003EvidenceProjection, tuple[R002ParsedFile, ...]], ...],
    inputs: R003EvidenceInputs,
    head_index: R003HeadIndex,
    head_root: Path,
) -> R003VerifiedEvidence:
    indexed = {case.case_id: case for case in head_index.cases}
    if (
        len(indexed) != len(head_index.cases)
        or not set(indexed) <= {item.case.case_id for item in inputs.cases}
        or sum(len(case.files) for case in head_index.cases) > _HEAD_LIMITS.request_count
    ):
        raise ValueError("immutable head index contains repeated, unknown, or too many records")
    safe_root = ensure_safe_directory(head_root, create=False)
    budget = _HeadBudget()
    results: list[R003VerifiedCase] = []
    for projection, files in projected:
        case = indexed.get(projection.case.case_id)
        lines: tuple[R003VerifiedLine, ...] = ()
        reason = projection.blocked_reason
        if reason is None:
            if case is None:
                reason = "immutable_head_observation_missing"
            else:
                try:
                    lines = _verify_case(projection, files, case, safe_root, budget)
                except R002ReferenceError as error:
                    reason = error.reason_code
                except OSError:
                    reason = "immutable_head_file_unreadable"
                except ValueError as error:
                    reason = str(error)
                    if not reason.replace("_", "").isalpha() or not reason.isascii():
                        reason = "immutable_head_file_invalid"
        results.append(R003VerifiedCase(
            projection=projection,
            head_sha=case.head_sha if case and reason is None else None,
            lines=lines,
            blocked_reason=reason,
        ))
    return R003VerifiedEvidence(
        projection_sha256=canonical_sha256(inputs),
        head_index_sha256=canonical_sha256(head_index),
        cases=tuple(results),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=_R003 / "source-manifest.json")
    parser.add_argument("--proposal", type=Path, default=_R003 / "criteria-proposal.json")
    parser.add_argument("--private-statements", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--parquet", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--head-index", type=Path)
    parser.add_argument("--head-root", type=Path)
    args = parser.parse_args(argv)
    try:
        if bool(args.head_index) != bool(args.head_root):
            raise ValueError("immutable head verification requires both index and file root")
        manifest, receipt = load_reviewed_cohort(
            args.manifest, args.proposal, args.private_statements, args.receipt,
        )
        projected = _project_evidence(manifest, args.parquet)
        inputs = R003EvidenceInputs(
            manifest_sha256=canonical_sha256(manifest),
            criteria_proposal_sha256=receipt.criteria_proposal_sha256,
            criteria_confirmation_sha256=canonical_sha256(receipt),
            cases=tuple(case for case, _ in projected),
        )
        result: R003EvidenceInputs | R003VerifiedEvidence = inputs
        if args.head_index:
            head_index = _read_canonical(args.head_index, R003HeadIndex, limit=_MIB)
            result = verify_head_inputs(projected, inputs, head_index, args.head_root)
        atomic_create_text(_canonical_path(args.output), canonical_json_bytes(result).decode())
    except ValidationError:
        print("R-003 evidence preparation refused an invalid record.", file=sys.stderr)
        return 2
    except (OSError, ValueError, R002SourceError) as error:
        print(f"R-003 evidence preparation refused the input. {error}", file=sys.stderr)
        return 2
    ready = sum(case.blocked_reason is None for case in result.cases)
    if isinstance(result, R003VerifiedEvidence):
        lines = sum(len(case.lines) for case in result.cases)
        print(f"Verified {ready}/{len(result.cases)} R-003 cases with {lines} static lines.")
    else:
        print(f"Projected {ready}/{len(result.cases)} R-003 cases for immutable head verification.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
