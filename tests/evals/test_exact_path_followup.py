from __future__ import annotations

from collections import Counter
from hashlib import sha256
from io import BytesIO

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scopeproof_core.evals.r002_models import (
    R002CaseManifest,
    R002SourceManifest,
    canonical_json_bytes,
    canonical_sha256,
)
from scripts import prepare_exact_path_followup as followup
from scripts import prepare_r003_cohort as cohort
from scripts.prepare_exact_path_followup import declared_path
from tests.evals.test_r003_cohort import holdout_inputs as holdout_inputs


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("Read the example in `src/format.py`.", ("src/format.py", 1)),
        ("Intro\nSee `config/lint.toml`. Use `config/lint.toml`.", ("config/lint.toml", 2)),
        ("Likely `src/first.py` or `src/second.py`.", None),
        ("See `https://example.test/src/main.py`, `../src/main.py`, and `/a/b.py`.", None),
        ("    Paste `src/main.py`", None),
        ("\n~~~python\n`src/not-prose.py`\n~~~\nSee `src/main.py`.", ("src/main.py", 5)),
        ("See ``src/not-a-single-span.py`` and the file src/not-marked.py.", None),
        ("<!--\n`src/comment.py`\n-->\nSee `src/main.py`.", ("src/main.py", 4)),
        ("Escaped \\`src/not-an-inline-span.py`.", None),
        ("See ``inline `src/main.py` code``.", None),
        ("See ``inline `src/no.py` code`` or `src/yes.py`.", ("src/yes.py", 1)),
        ("See `src/<!--comment-->main.py`.", None),
        ("See `<!--` and `src/main.py`.", ("src/main.py", 1)),
        ("~~~\n<!--\n~~~\nSee `src/main.py`.", ("src/main.py", 4)),
        ("    <!--\nSee `src/main.py`.", ("src/main.py", 2)),
        ("<!--\n```\n--> See `src/main.py`.", ("src/main.py", 3)),
        (r"Escaped \`src/not-prose.py\` and `src/main.py`.", ("src/main.py", 1)),
    ],
)
def test_declared_path_uses_one_unambiguous_literal(statement, expected):
    assert declared_path(statement) == expected


@pytest.mark.parametrize(
    ("start", "end"),
    [("<!--", "-->"), ("~~~", "~~~"), ("See ``example", "ends here``.")],
)
def test_source_range_retains_markup_context_and_original_line_numbers(start, end):
    statement = f"{start}\r\n`src/hidden.py`\r\n{end}\r\nCheck `src/main.py`."
    assert declared_path(statement, line_range=(2, 2)) is None
    assert declared_path(statement, line_range=(2, 4)) == ("src/main.py", 4)


@pytest.fixture
def statement_inputs(tmp_path, monkeypatch, holdout_inputs):
    _, pin, excluded, rows = holdout_inputs
    for repo, end in ((0, 6), (1, 5), (2, 5), (11, 452)):
        for pr in range(5, end + 1):
            rows.append({
                **rows[4 * repo], "instance_id": f"owner__repo{repo:02d}-{pr}",
            })
    for row in rows:
        statement = f"Constructed statement for {row['instance_id']}.\r\n"
        if row["repo"] in {"owner/repo00", "owner/repo01", "owner/repo02"}:
            statement += "See `src/example.py`.\r\n"
        row["problem_statement"] = statement
    parquet = tmp_path / "fixture.parquet"
    pq.write_table(pa.Table.from_pylist(rows), parquet)
    data = parquet.read_bytes()
    pin = pin.model_copy(update={
        "byte_length": len(data), "sha256": sha256(data).hexdigest(),
        "row_count": len(rows), "unique_instance_count": len(rows),
    })
    cases = []
    for index, row in enumerate(rows):
        if row["instance_id"] not in excluded:
            continue
        pr = int(row["instance_id"].rsplit("-", 1)[1])
        cases.append(R002CaseManifest(
            case_id=f"R002-{len(cases) + 1:03d}", repository=row["repo"],
            instance_id=row["instance_id"], dataset_base_commit=row["base_commit"],
            pr_number=pr, pr_url=f"https://github.com/{row['repo']}/pull/{pr}",
            row_index=index, difficulty=row["difficulty"], verified_pr_head_sha="c" * 40,
            problem_statement_sha256=sha256(row["problem_statement"].encode()).hexdigest(),
            row_sha256="a" * 64, patch_sha256="b" * 64, test_patch_sha256="c" * 64,
        ))
    r002 = R002SourceManifest(source=pin, cases=tuple(cases))
    monkeypatch.setattr(followup, "load_source_manifest", lambda _: r002)
    r003, _ = cohort.prepare_cohort(
        BytesIO(data), pin=pin, excluded_ids=excluded,
        excluded_manifest_sha256=canonical_sha256(r002),
    )
    manifest = tmp_path / "cohort.json"
    manifest.write_bytes(canonical_json_bytes(r003))
    return parquet, manifest, rows


def test_selector_loads_only_statement_columns_and_exports_no_statement_text(
    statement_inputs, monkeypatch, tmp_path,
):
    parquet, manifest, rows = statement_inputs
    reads = []
    original = pq.ParquetFile.read

    def observe(self, *, columns):
        reads.append(columns)
        return original(self, columns=columns)

    monkeypatch.setattr(pq.ParquetFile, "read", observe)
    selection, statements = followup.select_statements(parquet, manifest=manifest)
    assert reads == [["repo", "instance_id", "base_commit", "problem_statement"]]
    assert selection.eligible_rows == len(selection.selected) == 4
    assert Counter(case.repository for case in selection.selected) == {
        "owner/repo00": 2, "owner/repo01": 1, "owner/repo02": 1,
    }
    assert list(statements) == [case.instance_id for case in selection.selected]
    source = {row["instance_id"]: row["problem_statement"] for row in rows}
    for case in selection.selected:
        assert statements[case.instance_id] == source[case.instance_id]
        digest = sha256(source[case.instance_id].encode()).hexdigest()
        assert case.problem_statement_sha256 == digest
        assert case.declared_path_span == "problem_statement:L2-L2"
    output = tmp_path / "out.json"
    assert followup.main([
        "--parquet", str(parquet), "--manifest", str(manifest), "--output", str(output),
    ]) == 0
    assert output.read_bytes() == canonical_json_bytes(selection)
    assert b"Constructed statement" not in output.read_bytes()
    assert b"CANARY" not in output.read_bytes()
    monkeypatch.setattr(followup, "_R003", tmp_path)
    manifest.rename(tmp_path / "source-manifest.json")
    assert followup._select(parquet) == selection


def test_selected_instance_must_belong_to_declared_repository(statement_inputs):
    parquet, manifest, _ = statement_inputs
    selection, _ = followup.select_statements(parquet, manifest=manifest)
    case = selection.selected[0].model_dump()
    with pytest.raises(ValueError, match="repository differs"):
        followup.ExactPathCase.model_validate({**case, "repository": "other/project"})


def test_refused_argument_does_not_disclose_private_values(capsys):
    with pytest.raises(SystemExit) as error:
        followup.main(["--parquet", "in", "--output", "out", "--unknown", "private-value"])
    assert error.value.code == 2
    assert "private-value" not in capsys.readouterr().err


@pytest.mark.parametrize("change", ["overlap", "base", "statement", "parquet", "noncanonical"])
def test_selector_rejects_changed_inputs_without_publishing(
    statement_inputs, tmp_path, capsys, change,
):
    parquet, manifest, _ = statement_inputs
    record = cohort.R003CohortManifest.model_validate_json(manifest.read_bytes())
    if change == "parquet":
        raw = parquet.read_bytes()
        parquet.write_bytes(b"?" + raw[1:])
    elif change == "noncanonical":
        manifest.write_bytes(manifest.read_bytes() + b" ")
    else:
        original = record.cases[0]
        if change == "overlap":
            excluded = followup.load_source_manifest(followup._R002_MANIFEST).cases[0]
            original = cohort.R003CohortCase(
                case_id=original.case_id, **excluded.model_dump(exclude={
                    "case_id", "verified_pr_head_sha", "row_sha256", "patch_sha256",
                    "test_patch_sha256",
                }),
            )
        elif change == "base":
            original = original.model_copy(update={"dataset_base_commit": "f" * 40})
        else:
            original = original.model_copy(update={"problem_statement_sha256": "e" * 64})
        changed = record.model_copy(update={"cases": (original, *record.cases[1:])})
        manifest.write_bytes(canonical_json_bytes(changed))
    output = tmp_path / "out.json"
    assert followup.main([
        "--parquet", str(parquet), "--manifest", str(manifest), "--output", str(output),
    ]) == 2
    assert not output.exists()
    message = capsys.readouterr().err
    assert message and "Constructed statement" not in message and str(tmp_path) not in message
