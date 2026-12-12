"""Prepare the proposed R-003 cohort before criteria review, annotation, and scoring."""

from __future__ import annotations

import argparse
import os
import stat
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Sequence
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator

from scopeproof_core.cli import _read_bounded_regular_file
from scopeproof_core.evals.r002_models import (
    GitSha,
    R002SourceError,
    R002StrictModel,
    Sha256,
    SWEbenchSourcePin,
    canonical_json_bytes,
    canonical_sha256,
    load_source_manifest,
)
from scopeproof_core.evals.r002_source import _validate_parquet_container
from scopeproof_core.schemas.models import GITHUB_REPOSITORY_PATTERN
from scopeproof_core.storage.atomic_files import (
    atomic_create_text,
    atomic_create_text_with_receipt,
    rollback_created_file,
)

_REPOSITORY = Path(__file__).resolve().parents[1]
_R002_MANIFEST = _REPOSITORY / "evals/r002/source_manifest.json"
_METADATA_COLUMNS = ("repo", "instance_id", "base_commit", "difficulty")
_STATEMENT_LIMIT = 128 * 1024
_PINNED_EXHAUSTED_REPOSITORIES = ("pallets/flask",)
_CASE_IDS = tuple(f"R003-{number:03d}" for number in range(1, 21))
_CaseId = Annotated[str, Field(pattern=r"^R003-(00[1-9]|01\d|020)$")]
_Repository = Annotated[str, Field(pattern=GITHUB_REPOSITORY_PATTERN, max_length=140)]
_Instance = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+-[1-9]\d*$")]


class _SelectionRow(R002StrictModel):
    repo: _Repository
    instance_id: _Instance
    base_commit: GitSha
    difficulty: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def bind_identity(self) -> Self:
        repository, _, _ = self.instance_id.rpartition("-")
        if repository != self.repo.replace("/", "__"):
            raise ValueError("source repository differs from the instance ID")
        return self


class R003CohortCase(R002StrictModel):
    case_id: _CaseId
    instance_id: _Instance
    repository: _Repository
    pr_number: int = Field(gt=0)
    pr_url: str
    dataset_base_commit: GitSha
    row_index: int = Field(ge=0, lt=500)
    difficulty: str = Field(min_length=1, max_length=64)
    problem_statement_sha256: Sha256

    @model_validator(mode="after")
    def bind_identity(self) -> Self:
        if (
            self.instance_id != self.repository.replace("/", "__") + f"-{self.pr_number}"
            or self.pr_url != f"https://github.com/{self.repository}/pull/{self.pr_number}"
        ):
            raise ValueError("cohort case identity differs from its source")
        return self


class R003CohortManifest(R002StrictModel):
    pack_id: Literal["R-003"] = "R-003"
    classification: Literal["public_engineering_research"] = "public_engineering_research"
    stage: Literal["criteria_proposal_pending"] = "criteria_proposal_pending"
    benchmark_owner_confirmed_criteria: Literal[False] = False
    benchmark_owner_confirmed_labels: Literal[False] = False
    target_repository_code_executed: Literal[False] = False
    eligible_for_stage_1: Literal[False] = False
    selection_policy: Literal["eligible-repository-quota-v1"] = "eligible-repository-quota-v1"
    source: SWEbenchSourcePin
    excluded_r002_manifest_sha256: Sha256
    exhausted_repositories: tuple[_Repository, ...] = Field(max_length=12)
    cases: tuple[R003CohortCase, ...] = Field(min_length=20, max_length=20)

    @model_validator(mode="after")
    def check_cohort(self) -> Self:
        if tuple(case.case_id for case in self.cases) != _CASE_IDS:
            raise ValueError("cohort must contain 20 consecutive case IDs")
        keys = tuple((case.repository, case.instance_id) for case in self.cases)
        indexes = {case.row_index for case in self.cases}
        counts = Counter(case.repository for case in self.cases)
        exhausted = set(self.exhausted_repositories)
        if (
            keys != tuple(sorted(keys))
            or len(set(keys)) != len(keys)
            or len(indexes) != len(keys)
            or tuple(sorted(exhausted)) != self.exhausted_repositories
            or not exhausted.isdisjoint(counts)
            or len(counts) + len(exhausted) != self.source.repository_count
            or max(counts.values()) > 2
        ):
            raise ValueError("cohort order, uniqueness, or repository quotas are invalid")
        return self


class _PrivateStatement(R002StrictModel):
    case_id: _CaseId
    problem_statement: str = Field(min_length=1, max_length=_STATEMENT_LIMIT)

    @model_validator(mode="after")
    def check_byte_limit(self) -> Self:
        if len(self.problem_statement.encode("utf-8")) > _STATEMENT_LIMIT:
            raise ValueError("problem statement exceeds its byte limit")
        return self


class R003PrivateCriteriaSources(R002StrictModel):
    source_manifest_sha256: Sha256
    cases: tuple[_PrivateStatement, ...] = Field(min_length=20, max_length=20)

    @model_validator(mode="after")
    def check_cohort_ids(self) -> Self:
        if tuple(case.case_id for case in self.cases) != _CASE_IDS:
            raise ValueError("problem statement case IDs differ from the expected order")
        return self


def _select_rows(
    rows: Sequence[_SelectionRow],
    pin: SWEbenchSourcePin,
    excluded_ids: frozenset[str],
) -> tuple[list[int], tuple[str, ...]]:
    all_ids = {row.instance_id for row in rows}
    repositories = {row.repo for row in rows}
    if (
        len(rows) != pin.row_count
        or len(all_ids) != len(rows)
        or len(all_ids) != pin.unique_instance_count
        or len(repositories) != pin.repository_count
        or len(repositories) != 12
        or len(excluded_ids) != 20
        or not excluded_ids <= all_ids
    ):
        raise ValueError("source collection or frozen R-002 exclusion does not match the pin")
    grouped: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(rows):
        if row.instance_id not in excluded_ids:
            grouped[row.repo].append(index)
    extra_count = len(_CASE_IDS) - len(grouped)
    if not 0 <= extra_count <= len(grouped):
        raise ValueError("eligible repositories cannot satisfy the 20-case R-003 quota")
    ranking = sorted(
        (repository for repository in grouped if len(grouped[repository]) >= 2),
        key=lambda repository: (-len(grouped[repository]), repository),
    )
    extra = set(ranking[:extra_count])
    if len(extra) != extra_count:
        raise ValueError("remaining repository rows cannot satisfy the frozen R-003 quota")
    chosen = []
    for repository in sorted(grouped):
        quota = 1 + int(repository in extra)
        ranked = sorted(
            grouped[repository],
            key=lambda index: (
                sha256(
                    f"ScopeProof:R-003:{pin.sha256}:{rows[index].instance_id}".encode()
                ).digest(),
                rows[index].instance_id,
            ),
        )
        chosen.extend(ranked[:quota])
    chosen.sort(key=lambda index: (rows[index].repo, rows[index].instance_id))
    return chosen, tuple(sorted(repositories - grouped.keys()))


def prepare_cohort(
    source: BytesIO,
    *,
    pin: SWEbenchSourcePin,
    excluded_ids: frozenset[str],
    excluded_manifest_sha256: str,
) -> tuple[R003CohortManifest, R003PrivateCriteriaSources]:
    """Verify the container, select on metadata, then read only problem statements."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    parquet = _validate_parquet_container(source, pin, pa=pa, pq=pq)
    try:
        metadata = parquet.read(columns=list(_METADATA_COLUMNS)).to_pylist()
    except Exception:
        raise R002SourceError("parquet_schema_mismatch") from None
    rows = [_SelectionRow.model_validate(item) for item in metadata]
    chosen, exhausted = _select_rows(rows, pin, excluded_ids)
    try:
        statements = parquet.read(columns=["problem_statement"]).take(chosen).to_pylist()
    except Exception:
        raise R002SourceError("parquet_schema_mismatch") from None
    cases = []
    private_statements = []
    for case_id, index, item in zip(_CASE_IDS, chosen, statements, strict=True):
        row = rows[index]
        statement = _PrivateStatement(case_id=case_id, **item)
        pr_number = int(row.instance_id.rsplit("-", maxsplit=1)[1])
        cases.append(
            R003CohortCase(
                case_id=case_id,
                instance_id=row.instance_id,
                repository=row.repo,
                pr_number=pr_number,
                pr_url=f"https://github.com/{row.repo}/pull/{pr_number}",
                dataset_base_commit=row.base_commit,
                row_index=index,
                difficulty=row.difficulty,
                problem_statement_sha256=sha256(statement.problem_statement.encode()).hexdigest(),
            )
        )
        private_statements.append(statement)
    manifest = R003CohortManifest(
        source=pin,
        excluded_r002_manifest_sha256=excluded_manifest_sha256,
        exhausted_repositories=exhausted,
        cases=tuple(cases),
    )
    return manifest, R003PrivateCriteriaSources(
        source_manifest_sha256=canonical_sha256(manifest),
        cases=tuple(private_statements),
    )


def _canonical_path(path: Path) -> Path:
    return path.parent.resolve(strict=True) / path.name


def _private_output(path: Path) -> Path:
    path = _canonical_path(path)
    temp_roots = {Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()}
    parent_stat = path.parent.stat()
    if (
        path.is_relative_to(_REPOSITORY)
        or not any(path.parent.is_relative_to(root) for root in temp_roots)
        or any((parent / ".git").exists() for parent in path.parents)
        or not stat.S_ISDIR(parent_stat.st_mode)
        or stat.S_IMODE(parent_stat.st_mode) & 0o077
        or (hasattr(os, "getuid") and parent_stat.st_uid != os.getuid())
    ):
        raise ValueError("private statements require an owner-only scratch directory")
    return path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parquet", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--private-statements", type=Path)
    args = parser.parse_args(argv)
    try:
        frozen = load_source_manifest(_R002_MANIFEST)
        source_path = _canonical_path(args.parquet)
        target = _canonical_path(args.manifest)
        private_target = (
            _private_output(args.private_statements) if args.private_statements else None
        )
        if target in {source_path, private_target, _R002_MANIFEST} or private_target == source_path:
            raise ValueError("source, redacted manifest and private statement paths must differ")
        raw = _read_bounded_regular_file(
            source_path,
            max_bytes=frozen.source.byte_length,
            label="pinned Parquet",
        )
        manifest, statements = prepare_cohort(
            BytesIO(raw),
            pin=frozen.source,
            excluded_ids=frozenset(case.instance_id for case in frozen.cases),
            excluded_manifest_sha256=canonical_sha256(frozen),
        )
        if manifest.exhausted_repositories != _PINNED_EXHAUSTED_REPOSITORIES:
            raise ValueError("exhausted repositories differ from the verified pinned metadata")
        receipt = atomic_create_text_with_receipt(target, canonical_json_bytes(manifest).decode())
        if private_target:
            try:
                atomic_create_text(private_target, canonical_json_bytes(statements).decode())
            except BaseException:
                rollback_created_file(receipt)
                raise
    except R002SourceError as error:
        print(f"R-003 preparation refused the input ({error.reason_code}).", file=sys.stderr)
        return 2
    except ValidationError:
        print("R-003 source rows did not match the preparation schema.", file=sys.stderr)
        return 2
    except (OSError, ValueError, ModuleNotFoundError):
        print(
            "R-003 preparation requires valid inputs, new output paths, and research dependencies.",
            file=sys.stderr,
        )
        return 2
    print(f"Prepared {len(manifest.cases)} R-003 cases for proposed criteria.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
