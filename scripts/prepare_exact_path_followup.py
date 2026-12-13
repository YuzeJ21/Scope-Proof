"""Preselect a disjoint exact-path cohort from pinned issue statements."""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Literal, Self

from pydantic import Field, ValidationError, model_validator

from scopeproof_core.cli import _read_bounded_regular_file
from scopeproof_core.evals.r002_models import (
    GitSha,
    R002LogicalPath,
    R002SourceError,
    R002SourceSpan,
    R002StrictModel,
    Sha256,
    canonical_json_bytes,
    canonical_sha256,
    load_source_manifest,
    validate_r002_logical_path,
)
from scopeproof_core.evals.r002_source import _validate_parquet_container
from scopeproof_core.schemas.models import GITHUB_REPOSITORY_PATTERN
from scopeproof_core.storage.atomic_files import atomic_create_text
from scripts.prepare_r003_cohort import _R002_MANIFEST, R003CohortManifest, _canonical_path
from scripts.review_r003_criteria import _MIB, _R003, _read_canonical

_EXTENSIONS = frozenset({
    ".py", ".pyi", ".rst", ".md", ".txt", ".toml", ".yaml", ".yml", ".json", ".cfg", ".ini",
})
_MARKUP = re.compile(r"<!--|-->|`+")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INDENTED = re.compile(r"^(?: {4}| {0,3}\t)")
_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
_LIMIT = 12
_PER_REPOSITORY = 2
_COLUMNS = ("repo", "instance_id", "base_commit", "problem_statement")


class ExactPathCase(R002StrictModel):
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN, max_length=140)
    instance_id: str = Field(min_length=4, max_length=150)
    dataset_base_commit: GitSha
    declared_path: R002LogicalPath
    declared_path_span: R002SourceSpan
    problem_statement_sha256: Sha256


class ExactPathPreselection(R002StrictModel):
    classification: Literal["public_engineering_research"] = "public_engineering_research"
    scope: Literal["exact_path_source_preselection"] = "exact_path_source_preselection"
    target_size: Literal[12] = 12
    per_repository: Literal[2] = 2
    evidence_reviewed: Literal[False] = False
    criteria_confirmed: Literal[False] = False
    source_sha256: Sha256
    excluded_r002_sha256: Sha256
    excluded_r003_sha256: Sha256
    eligible_rows: int = Field(ge=0, le=460)
    selected: tuple[ExactPathCase, ...] = Field(max_length=_LIMIT)

    @model_validator(mode="after")
    def verify_selected_counts(self) -> Self:
        instances = {case.instance_id for case in self.selected}
        counts = Counter(case.repository for case in self.selected)
        if (
            len(instances) != len(self.selected)
            or len(instances) > self.eligible_rows
            or any(count > _PER_REPOSITORY for count in counts.values())
        ):
            raise ValueError("selected rows differ from the declared cohort bounds")
        return self


def _prose_literals(statement: str) -> Iterator[tuple[int, str]]:
    """Yield intact single-backtick spans, preserving source lines and markup boundaries."""
    fence = ""
    comment = False
    delimiter = ""
    opening_line = content_start = 0
    for number, line in enumerate(statement.splitlines(), start=1):
        match = None if comment else _FENCE.match(line)
        if match:
            marker = match.group(1)
            if not fence:
                fence = marker
                delimiter = ""
            elif (
                marker[0] == fence[0]
                and len(marker) >= len(fence)
                and not line[match.end():].strip()
            ):
                fence = ""
            continue
        if fence or (not comment and _INDENTED.match(line)):
            continue
        if not line.strip():
            delimiter = ""
        for token in _MARKUP.finditer(line):
            marker = token.group()
            if comment:
                comment = marker != "-->"
            elif delimiter:
                # Inside code, comment markers and other backtick lengths are literal.
                if marker == delimiter:
                    if delimiter == "`" and opening_line == number:
                        yield number, line[content_start:token.start()]
                    delimiter = ""
            elif token.start() and line[token.start() - 1] == "\\":
                continue
            elif marker == "<!--":
                comment = True
            elif marker.startswith("`"):
                delimiter = marker
                opening_line, content_start = number, token.end()


def declared_path(
    statement: str, *, line_range: tuple[int, int] | None = None,
) -> tuple[str, int] | None:
    """Find a unique prose path, with an optional inclusive source-line range."""
    paths: dict[str, int] = {}
    for number, candidate in _prose_literals(statement):
        if line_range is not None and not line_range[0] <= number <= line_range[1]:
            continue
        if not _PATH.fullmatch(candidate) or PurePosixPath(candidate).suffix not in _EXTENSIONS:
            continue
        try:
            validate_r002_logical_path(candidate)
        except ValueError:
            continue
        paths.setdefault(candidate, number)
    if len(paths) != 1:
        return None
    return next(iter(paths.items()))


def _select(parquet_path: Path) -> ExactPathPreselection:
    import pyarrow as pa
    import pyarrow.parquet as pq

    r002 = load_source_manifest(_R002_MANIFEST)
    r003 = _read_canonical(_R003 / "source-manifest.json", R003CohortManifest, limit=_MIB)
    excluded = {item.instance_id for pack in (r002, r003) for item in pack.cases}
    r002_digest = canonical_sha256(r002)
    if r003.source != r002.source or r003.excluded_r002_manifest_sha256 != r002_digest:
        raise ValueError("the frozen cohorts differ from the shared source pin")
    raw = _read_bounded_regular_file(
        _canonical_path(parquet_path), max_bytes=r002.source.byte_length, label="pinned dataset",
    )
    parquet = _validate_parquet_container(BytesIO(raw), r002.source, pa=pa, pq=pq)
    rows = parquet.read(columns=list(_COLUMNS)).to_pylist()
    instances = {row["instance_id"] for row in rows}
    if len(instances) != 500 or len(excluded) != 40 or not excluded <= instances:
        raise ValueError("the pinned population or its exclusions differ")
    eligible = []
    for row in rows:
        instance = row["instance_id"]
        if instance in excluded:
            continue
        statement = row["problem_statement"]
        declared = declared_path(statement)
        if declared is None:
            continue
        path, number = declared
        eligible.append(ExactPathCase(
            repository=row["repo"],
            instance_id=instance,
            dataset_base_commit=row["base_commit"],
            declared_path=path,
            declared_path_span=f"problem_statement:L{number}-L{number}",
            problem_statement_sha256=sha256(statement.encode()).hexdigest(),
        ))
    seed = f"ScopeProof:EXACT-PATH-FOLLOWUP:{r002.source.sha256}:"
    ordered = sorted(eligible, key=lambda case: sha256((seed + case.instance_id).encode()).digest())
    counts: Counter[str] = Counter()
    selected = []
    for case in ordered:
        if counts[case.repository] >= _PER_REPOSITORY:
            continue
        counts[case.repository] += 1
        selected.append(case)
        if len(selected) == _LIMIT:
            break
    return ExactPathPreselection(
        source_sha256=r002.source.sha256,
        excluded_r002_sha256=r002_digest,
        excluded_r003_sha256=canonical_sha256(r003),
        eligible_rows=len(eligible),
        selected=tuple(selected),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parquet", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        selection = _select(args.parquet)
        atomic_create_text(_canonical_path(args.output), canonical_json_bytes(selection).decode())
    except ValidationError:
        print("Exact-path preselection refused invalid source records.", file=sys.stderr)
        return 2
    except (OSError, ValueError, R002SourceError) as error:
        print(f"Exact-path preselection refused the input. {error}", file=sys.stderr)
        return 2
    print(
        f"Found {selection.eligible_rows} eligible rows and selected "
        f"{len(selection.selected)} cases across "
        f"{len({case.repository for case in selection.selected})} repositories.",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
