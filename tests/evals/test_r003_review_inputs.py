"""Exercise the read-only handoff on a constructed dataset and immutable head files."""

from hashlib import sha1, sha256

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scopeproof_core.evals.r002_models import R002_SCHEMA, canonical_json_bytes, canonical_sha256
from scripts import prepare_r003_evidence as evidence
from scripts import prepare_r003_labels as annotation
from scripts import r003_review_inputs as inputs
from scripts.prepare_r003_cohort import R003CohortManifest, R003PrivateCriteriaSources
from scripts.review_r003_criteria import R003CriteriaConfirmation
from tests.evals.test_r003_criteria_review import review_inputs as review_inputs

_PATH = "src/example.py"


@pytest.fixture
def pending(tmp_path, monkeypatch, review_inputs):
    _, (manifest_path, _, statements_path), criteria = review_inputs
    cohort = R003CohortManifest.model_validate_json(manifest_path.read_bytes())
    statements = R003PrivateCriteriaSources.model_validate_json(statements_path.read_bytes())
    rows, heads, reviews = [], [], []
    root = tmp_path / "heads"
    for case, source in zip(cohort.cases, statements.cases, strict=True):
        text = f"  <fixture> & {case.case_id}  "
        patch = (
            f"diff --git a/{_PATH} b/{_PATH}\n--- a/{_PATH}\n+++ b/{_PATH}\n"
            f"@@ -1,2 +1,2 @@\n context\n-old\n+{text}\n"
        )
        rows.append(dict(
            dict.fromkeys(R002_SCHEMA, ""),
            repo=case.repository, instance_id=case.instance_id,
            base_commit=case.dataset_base_commit, problem_statement=source.problem_statement,
            patch=patch,
        ))
        file = root / case.case_id / _PATH
        file.parent.mkdir(parents=True)
        raw = f"context\r\n{text}\r\n".encode()
        file.write_bytes(raw)
        blob = sha1(f"blob {len(raw)}\x00".encode() + raw, usedforsecurity=False).hexdigest()
        heads.append(evidence.R003HeadCase(
            case_id=case.case_id, repository=case.repository, pr_number=case.pr_number,
            base_sha=case.dataset_base_commit, head_sha="b" * 40, state="closed", merged=True,
            files=(evidence.R003HeadFile(path=_PATH, git_blob_sha=blob),),
        ))
        reviews.append(annotation.R003BlindCaseReview(
            case_id=case.case_id, reviewed_all_lines=True, ranges=(),
        ))
    parquet = tmp_path / "constructed.parquet"
    pq.write_table(pa.Table.from_pylist(rows), parquet)
    data = parquet.read_bytes()
    # Substitute only the source pin. Keep the criteria, projection and head checks live.
    pin = cohort.source.model_copy(update={
        "byte_length": len(data), "sha256": sha256(data).hexdigest(),
        "row_count": len(rows), "unique_instance_count": len(rows),
    })
    original = evidence.load_source_manifest(evidence._R002_MANIFEST)
    frozen = original.model_copy(update={"source": pin})
    monkeypatch.setattr(evidence, "load_source_manifest", lambda _: frozen)
    cohort = cohort.model_copy(update={
        "source": pin, "excluded_r002_manifest_sha256": canonical_sha256(frozen),
    })
    binding = {"source_manifest_sha256": canonical_sha256(cohort)}
    statements = statements.model_copy(update=binding)
    proposal = criteria.model_copy(update=binding)
    receipt = R003CriteriaConfirmation(
        benchmark_owner_confirmed=True, confirmed_by="Constructed fixture",
        criteria_proposal_sha256=canonical_sha256(proposal), **binding,
    )
    parsed = evidence._project_evidence(cohort, parquet)
    projection = evidence.R003EvidenceInputs(
        manifest_sha256=canonical_sha256(cohort),
        criteria_proposal_sha256=canonical_sha256(proposal),
        criteria_confirmation_sha256=canonical_sha256(receipt),
        cases=tuple(item for item, _ in parsed),
    )
    index = evidence.R003HeadIndex(cases=tuple(heads))
    verified = evidence.verify_head_inputs(parsed, projection, index, root)
    labels = annotation.assemble_labels(proposal, receipt, projection, index, verified, reviews)
    paths = {"parquet": parquet, "head_root": root}
    for name, record in {
        "manifest": cohort, "private_statements": statements, "proposal": proposal,
        "criteria_receipt": receipt, "projection": projection, "head_index": index,
        "verified_evidence": verified, "labels": labels,
    }.items():
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_bytes(canonical_json_bytes(record))
    return paths


def test_review_returns_only_verified_lines_without_recording_a_label_decision(pending, tmp_path):
    def contents():
        return {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    before = contents()
    review = inputs.load_review_inputs(**pending)
    criteria, labels, lines = review.criteria, review.proposal, review.sources
    assert contents() == before
    assert canonical_json_bytes(criteria) == pending["proposal"].read_bytes()
    assert canonical_json_bytes(labels) == pending["labels"].read_bytes()
    assert not labels.benchmark_owner_confirmed_labels
    assert len(lines) == len(labels.labels) == 40
    for label, text in zip(labels.labels, lines, strict=True):
        line = label.line
        assert sha256(text.encode()).hexdigest() == line.normalized_line_sha256
        expected = "context" if line.new_line_number == 1 else f"  <fixture> & {label.case_id}  "
        assert text == expected


def test_review_refuses_mismatched_criteria_before_opening_evidence(pending):
    receipt = pending["criteria_receipt"]
    record = R003CriteriaConfirmation.model_validate_json(receipt.read_bytes())
    receipt.write_bytes(canonical_json_bytes(record.model_copy(update={
        "criteria_proposal_sha256": "0" * 64,
    })))
    pending["projection"].unlink()
    with pytest.raises(ValueError, match="owner confirmation differs"):
        inputs.load_review_inputs(**pending)


@pytest.mark.parametrize("change", ["parquet", "head", "label", "noncanonical"])
def test_review_rejects_drift_before_returning_source_text(pending, change):
    if change == "parquet":
        raw = pending["parquet"].read_bytes()
        pending["parquet"].write_bytes(b"?" + raw[1:])
    elif change == "head":
        (pending["head_root"] / "R003-020" / _PATH).write_bytes(b"altered\n")
    elif change == "label":
        labels = annotation.R003LabelProposal.model_validate_json(pending["labels"].read_bytes())
        first = labels.labels[0]
        line = first.line.model_copy(update={"normalized_line_sha256": "0" * 64})
        changed = first.model_copy(update={"line": line})
        pending["labels"].write_bytes(canonical_json_bytes(labels.model_copy(update={
            "labels": (changed, *labels.labels[1:]),
        })))
    else:
        pending["labels"].write_bytes(pending["labels"].read_bytes() + b" ")
    with pytest.raises(ValueError):
        inputs.load_review_inputs(**pending)


def test_review_rechecks_the_source_even_after_consistent_projection_rehash(pending):
    projection = evidence.R003EvidenceInputs.model_validate_json(pending["projection"].read_bytes())
    verified = evidence.R003VerifiedEvidence.model_validate_json(
        pending["verified_evidence"].read_bytes(),
    )
    labels = annotation.R003LabelProposal.model_validate_json(pending["labels"].read_bytes())
    first = projection.cases[0].model_copy(update={"patch_sha256": "0" * 64})
    projection = projection.model_copy(update={"cases": (first, *projection.cases[1:])})
    case = verified.cases[0].model_copy(update={"projection": first})
    verified = verified.model_copy(update={
        "projection_sha256": canonical_sha256(projection), "cases": (case, *verified.cases[1:]),
    })
    labels = labels.model_copy(update={"verified_evidence_sha256": canonical_sha256(verified)})
    pending["projection"].write_bytes(canonical_json_bytes(projection))
    pending["verified_evidence"].write_bytes(canonical_json_bytes(verified))
    pending["labels"].write_bytes(canonical_json_bytes(labels))
    with pytest.raises(ValueError, match="pinned dataset does not reproduce"):
        inputs.load_review_inputs(**pending)
