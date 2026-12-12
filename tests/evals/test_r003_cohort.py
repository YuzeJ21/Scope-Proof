from __future__ import annotations

import os
from collections import Counter
from hashlib import sha256
from io import BytesIO

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scopeproof_core.evals.r002_models import (
    R002_SCHEMA,
    R002CaseManifest,
    R002SourceError,
    R002SourceManifest,
    SWEbenchSourcePin,
    canonical_json_bytes,
    canonical_sha256,
)
from scripts import prepare_r003_cohort as cohort


@pytest.fixture
def holdout_inputs():
    rows = []
    excluded = set()
    for index in range(12):
        repo = f"owner/repo{index:02d}"
        for pr in range(1, 5):
            instance = f"owner__repo{index:02d}-{pr}"
            row = dict.fromkeys(R002_SCHEMA, "")
            row.update(
                repo=repo,
                instance_id=instance,
                base_commit="d" * 40,
                difficulty="fixture difficulty",
                problem_statement=f"Constructed statement for {instance}.",
                patch="IMPLEMENTATION_CANARY",
                test_patch="TEST_PATCH_CANARY",
                FAIL_TO_PASS="UNOPENED_TEST_NAME_CANARY",
            )
            rows.append(row)
            if pr <= (2 if index < 8 else 1):
                excluded.add(instance)
    source = BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), source, row_group_size=5)
    raw = source.getvalue()
    pin = SWEbenchSourcePin(
        dataset_id="fixture/dataset",
        config="fixture",
        split="test",
        revision="a" * 40,
        source_url="https://huggingface.co/fixture/test.parquet",
        parquet_path="data/test.parquet",
        byte_length=len(raw),
        sha256=sha256(raw).hexdigest(),
        row_count=len(rows),
        unique_instance_count=len(rows),
        repository_count=12,
        schema=R002_SCHEMA,
    )
    return raw, pin, frozenset(excluded), rows


@pytest.mark.parametrize("exhausted", [False, True])
def test_selection_order_is_outcome_blind_and_outputs_are_separate(
    holdout_inputs,
    monkeypatch,
    exhausted,
):
    raw, pin, excluded, rows = holdout_inputs
    if exhausted:
        excluded = excluded - {f"owner__repo{index:02d}-2" for index in range(3)} | {
            f"owner__repo11-{pr}" for pr in (2, 3, 4)
        }
    calls = []
    parquet_file = pq.ParquetFile

    class ObservedParquet:
        def __init__(self, source):
            self.file = parquet_file(source)
            self.metadata = self.file.metadata
            self.schema_arrow = self.file.schema_arrow

        def read(self, *, columns):
            calls.append(columns)
            return self.file.read(columns=columns)

    monkeypatch.setattr(pq, "ParquetFile", ObservedParquet)
    manifest, private = cohort.prepare_cohort(
        BytesIO(raw),
        pin=pin,
        excluded_ids=excluded,
        excluded_manifest_sha256="f" * 64,
    )
    assert calls == [["repo", "instance_id", "base_commit", "difficulty"], ["problem_statement"]]
    assert len(manifest.cases) == 20
    assert not excluded.intersection(case.instance_id for case in manifest.cases)
    assert manifest.excluded_r002_manifest_sha256 == "f" * 64
    assert manifest.selection_policy == "eligible-repository-quota-v1"
    assert manifest.exhausted_repositories == (("owner/repo11",) if exhausted else ())
    assert private.source_manifest_sha256 == canonical_sha256(manifest)
    assert not manifest.benchmark_owner_confirmed_criteria
    assert not manifest.benchmark_owner_confirmed_labels
    assert not manifest.eligible_for_stage_1

    repository_counts = Counter(case.repository for case in manifest.cases)
    extras = {0, 1, 2, 3, 4, 5, 8, 9, 10} if exhausted else {0, 1, 2, 3, 8, 9, 10, 11}
    expected = []
    for index in range(12):
        repo = f"owner/repo{index:02d}"
        base_quota = 0 if exhausted and index == 11 else 1
        assert repository_counts[repo] == base_quota + (index in extras)
        eligible = [
            row["instance_id"]
            for row in rows
            if row["repo"] == repo and row["instance_id"] not in excluded
        ]
        ranked = sorted(
            eligible,
            key=lambda instance: sha256(
                f"ScopeProof:R-003:{pin.sha256}:{instance}".encode()
            ).hexdigest(),
        )
        expected.extend(sorted(ranked[: repository_counts[repo]]))
    assert [case.instance_id for case in manifest.cases] == expected
    for public_case, private_case in zip(manifest.cases, private.cases, strict=True):
        assert private_case.case_id == public_case.case_id
        expected_statement = rows[public_case.row_index]["problem_statement"]
        assert private_case.problem_statement == expected_statement
        assert (
            sha256(expected_statement.encode()).hexdigest() == public_case.problem_statement_sha256
        )

    public_bytes = canonical_json_bytes(manifest)
    private_bytes = canonical_json_bytes(private)
    assert b"Constructed statement" not in public_bytes
    assert b"CANARY" not in public_bytes + private_bytes
    assert cohort.R003CohortManifest.model_validate_json(public_bytes) == manifest
    assert cohort.R003PrivateCriteriaSources.model_validate_json(private_bytes) == private
    rerun, rerun_private = cohort.prepare_cohort(
        BytesIO(raw),
        pin=pin,
        excluded_ids=excluded,
        excluded_manifest_sha256="f" * 64,
    )
    assert canonical_json_bytes(rerun) == public_bytes
    assert canonical_json_bytes(rerun_private) == private_bytes


def test_refuses_pin_or_exclusion_mismatch_before_reading_statements(holdout_inputs, monkeypatch):
    raw, pin, excluded, _ = holdout_inputs
    parquet_file = pq.ParquetFile

    class ObservedParquet:
        def __init__(self, source):
            self.file = parquet_file(source)
            self.metadata = self.file.metadata
            self.schema_arrow = self.file.schema_arrow

        def read(self, *, columns):
            assert "problem_statement" not in columns
            return self.file.read(columns=columns)

    monkeypatch.setattr(pq, "ParquetFile", ObservedParquet)
    with pytest.raises(R002SourceError, match="parquet_bytes_mismatch"):
        cohort.prepare_cohort(
            BytesIO(raw[:-1]),
            pin=pin,
            excluded_ids=excluded,
            excluded_manifest_sha256="f" * 64,
        )
    mismatched = (excluded - {next(iter(excluded))}) | {"owner__unknown-123"}
    with pytest.raises(ValueError, match="R-002 exclusion"):
        cohort.prepare_cohort(
            BytesIO(raw),
            pin=pin,
            excluded_ids=mismatched,
            excluded_manifest_sha256="f" * 64,
        )


def test_cli_rejects_an_unpinned_parquet_without_emitting_output(tmp_path, capsys):
    source = tmp_path / "source.parquet"
    source.write_bytes(b"not the pinned dataset")
    output = tmp_path / "manifest.json"
    assert cohort.main(["--parquet", str(source), "--manifest", str(output)]) == 2
    assert "parquet_bytes_mismatch" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX directory permissions")
def test_private_statement_path_requires_a_private_scratch_parent(tmp_path, monkeypatch):
    private_dir = tmp_path / "shared"
    private_dir.mkdir()
    private_dir.chmod(0o755)
    monkeypatch.setattr(cohort.tempfile, "gettempdir", lambda: str(tmp_path))
    with pytest.raises(ValueError, match="owner-only scratch"):
        cohort._private_output(private_dir / "statements.json")
    private_dir.chmod(0o700)
    assert cohort._private_output(private_dir / "statements.json") == (
        private_dir.resolve() / "statements.json"
    )
    (private_dir / ".git").mkdir()
    with pytest.raises(ValueError, match="owner-only scratch"):
        cohort._private_output(private_dir / "statements.json")


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX directory permissions")
def test_refusal_to_replace_private_statements_leaves_no_partial_manifest(
    tmp_path,
    holdout_inputs,
    monkeypatch,
):
    raw, pin, excluded, rows = holdout_inputs
    indexes = [index for index, row in enumerate(rows) if row["instance_id"] in excluded]
    cases = []
    for number, index in enumerate(indexes, start=1):
        row = rows[index]
        pr = int(row["instance_id"].split("-")[-1])
        cases.append(
            R002CaseManifest(
                case_id=f"R002-{number:03d}",
                instance_id=row["instance_id"],
                repository=row["repo"],
                pr_number=pr,
                pr_url=f"https://github.com/{row['repo']}/pull/{pr}",
                dataset_base_commit=row["base_commit"],
                verified_pr_head_sha="c" * 40,
                row_index=index,
                difficulty=row["difficulty"],
                row_sha256="a" * 64,
                problem_statement_sha256="b" * 64,
                patch_sha256="c" * 64,
                test_patch_sha256="d" * 64,
            )
        )
    frozen = R002SourceManifest(source=pin, cases=tuple(cases))
    monkeypatch.setattr(cohort, "load_source_manifest", lambda _: frozen)
    monkeypatch.setattr(cohort, "_PINNED_EXHAUSTED_REPOSITORIES", ())
    monkeypatch.setattr(cohort.tempfile, "gettempdir", lambda: str(tmp_path))
    private_dir = tmp_path / "private"
    private_dir.mkdir(mode=0o700)
    source = tmp_path / "source.parquet"
    output = tmp_path / "manifest.json"
    private = private_dir / "statements.json"
    source.write_bytes(raw)
    private.write_bytes(b"previous private file")
    assert (
        cohort.main(
            [
                "--parquet",
                str(source),
                "--manifest",
                str(output),
                "--private-statements",
                str(private),
            ]
        )
        == 2
    )
    assert not output.exists()
    assert private.read_bytes() == b"previous private file"
