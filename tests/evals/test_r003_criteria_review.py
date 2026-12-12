from __future__ import annotations

from hashlib import sha256

import pytest

from scopeproof_core.evals.r002_models import (
    canonical_json_bytes,
    canonical_sha256,
    load_source_manifest,
)
from scopeproof_core.schemas.models import CriterionType
from scripts import review_r003_criteria as review
from scripts.prepare_r003_cohort import (
    R003CohortCase,
    R003CohortManifest,
    R003PrivateCriteriaSources,
)


@pytest.fixture
def review_inputs(tmp_path):
    frozen = load_source_manifest(review._R002_MANIFEST)
    cohort = []
    criteria = []
    statements = []
    for index in range(20):
        case = f"R003-{index + 1:03d}"
        repository_index = index // 2 if index < 18 else index - 9
        repository = f"synthetic/repo{repository_index:02d}"
        pr_number = 100 + index
        statement = f"Constructed requirement {case}.\nSecond source line."
        statement_sha = sha256(statement.encode()).hexdigest()
        cohort.append(
            R003CohortCase(
                case_id=case,
                instance_id=repository.replace("/", "__") + f"-{pr_number}",
                repository=repository,
                pr_number=pr_number,
                pr_url=f"https://github.com/{repository}/pull/{pr_number}",
                dataset_base_commit="a" * 40,
                row_index=index,
                difficulty="constructed",
                problem_statement_sha256=statement_sha,
            )
        )
        criteria.append(
            review.R003DraftCriterion(
                case_id=case,
                text=f"Verify the declared output for fixture {index + 1}.",
                source_span="problem_statement:L1-L2",
                problem_statement_sha256=statement_sha,
                criterion_type=CriterionType.BEHAVIOR,
                priority="must_have",
                required_evidence_level="E1",
            )
        )
        statements.append({"case_id": case, "problem_statement": statement})
    manifest = R003CohortManifest(
        source=frozen.source,
        excluded_r002_manifest_sha256=canonical_sha256(frozen),
        exhausted_repositories=("pallets/flask",),
        cases=tuple(cohort),
    )
    manifest_sha = canonical_sha256(manifest)
    proposal = review.R003CriteriaProposal(
        source_manifest_sha256=manifest_sha, cases=tuple(criteria),
    )
    projection = R003PrivateCriteriaSources.model_validate(
        {"source_manifest_sha256": manifest_sha, "cases": tuple(statements)},
    )
    paths = [tmp_path / f"{label}.json" for label in ("manifest", "proposal", "statements")]
    for path, value in zip(paths, (manifest, proposal, projection), strict=True):
        path.write_bytes(canonical_json_bytes(value))
    manifest_path, proposal_path, statements_path = paths
    argv = [
        "--manifest", str(manifest_path),
        "--proposal", str(proposal_path),
        "--private-statements", str(statements_path),
    ]
    return argv, paths, proposal


def test_audit_and_criteria_only_confirmation_round_trip(review_inputs, tmp_path, capsys):
    argv, paths, proposal = review_inputs
    receipt = tmp_path / "owner-criteria.json"
    digest = canonical_sha256(proposal)
    before = [path.read_bytes() for path in paths]
    assert review.main([*argv, "audit"]) == 0
    assert "Verified 20" in capsys.readouterr().out
    assert not receipt.exists()
    assert review.main([*argv, "check-receipt", "--receipt", str(receipt)]) == 2

    record = [
        *argv, "record", "--receipt", str(receipt),
        "--confirmed-proposal-sha256", digest, "--confirmed-by", "Constructed owner",
    ]
    assert review.main(record) == 0
    raw = receipt.read_bytes()
    result = review.R003CriteriaConfirmation.model_validate_json(raw)
    assert result.confirmed_by == "Constructed owner"
    assert result.benchmark_owner_confirmed and not result.benchmark_owner_confirmed_labels
    assert not result.source_owner_confirmed and result.scope == "criteria_only"
    assert result.criteria_proposal_sha256 == digest
    assert review.main([*argv, "check-receipt", "--receipt", str(receipt)]) == 0
    assert review.main(record) == 2
    assert raw == receipt.read_bytes()
    assert before == [path.read_bytes() for path in paths]


def test_stale_digest_refuses_confirmation_and_existing_receipt(review_inputs, tmp_path):
    argv, (_, proposal_path, _), proposal = review_inputs
    receipt = tmp_path / "owner-criteria.json"
    digest = canonical_sha256(proposal)
    record = [
        *argv, "record", "--receipt", str(receipt),
        "--confirmed-proposal-sha256", digest, "--confirmed-by", "Constructed owner",
    ]
    assert review.main(record) == 0
    changed_item = proposal.cases[0].model_copy(update={"text": "Changed criterion."})
    changed = proposal.model_copy(update={"cases": (changed_item, *proposal.cases[1:])})
    proposal_path.write_bytes(canonical_json_bytes(changed))
    assert review.main([*argv, "check-receipt", "--receipt", str(receipt)]) == 2
    new_path = tmp_path / "stale-owner-criteria.json"
    record[record.index(str(receipt))] = str(new_path)
    assert review.main(record) == 2
    assert not new_path.exists()


@pytest.mark.parametrize("change", ["statement", "span", "source", "noncanonical"])
def test_audit_rejects_drift_before_recording_approval(review_inputs, tmp_path, change):
    argv, (_, proposal_path, statements_path), proposal = review_inputs
    if change == "statement":
        old = statements_path.read_bytes()
        updated = old.replace(b"Constructed requirement", b"Altered requirement", 1)
        statements_path.write_bytes(updated)
    elif change == "span":
        old = proposal_path.read_bytes()
        updated = old.replace(b"problem_statement:L1-L2", b"problem_statement:L1-L3", 1)
        proposal_path.write_bytes(updated)
    elif change == "source":
        value = proposal.model_copy(update={"source_manifest_sha256": "0" * 64})
        proposal_path.write_bytes(canonical_json_bytes(value))
    else:
        proposal_path.write_bytes(proposal_path.read_bytes() + b"\n")
    receipt = tmp_path / "must-not-exist.json"
    assert review.main([*argv, "audit"]) == 2
    assert review.main([
        *argv, "record", "--receipt", str(receipt),
        "--confirmed-proposal-sha256", sha256(proposal_path.read_bytes()).hexdigest(),
        "--confirmed-by", "Constructed owner",
    ]) == 2
    assert not receipt.exists()
