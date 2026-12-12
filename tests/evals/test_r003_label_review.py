from __future__ import annotations

from hashlib import sha256

import pytest

from scopeproof_core.evals.r002_models import R002DiffStream, canonical_json_bytes, canonical_sha256
from scopeproof_core.schemas.models import CriterionType
from scripts import prepare_r003_evidence as evidence
from scripts import prepare_r003_labels as annotation
from scripts import review_r003_criteria as criteria_review
from scripts import review_r003_labels as label_review
from scripts.prepare_r003_cohort import R003CohortCase


@pytest.fixture
def label_inputs(tmp_path):
    manifest_hash = "a" * 64
    head = "b" * 40
    base = "c" * 40
    path = "src/constructed.py"
    criteria_cases = []
    projections = []
    heads = []
    verified_cases = []
    reviews = []
    for number in range(1, 21):
        case_id = f"R003-{number:03d}"
        repository = f"constructed/repo{number:02d}"
        statement = sha256(f"Constructed requirement {number}".encode()).hexdigest()
        criteria_cases.append(
            criteria_review.R003DraftCriterion(
                case_id=case_id,
                text=f"Record the declared output in fixture {number}.",
                source_span="problem_statement:L1-L1",
                problem_statement_sha256=statement,
                criterion_type=CriterionType.BEHAVIOR,
                priority="must_have",
                required_evidence_level="E1",
            ),
        )
        case = R003CohortCase(
            case_id=case_id,
            instance_id=f"constructed__repo{number:02d}-{number}",
            repository=repository,
            pr_number=number,
            pr_url=f"https://github.com/{repository}/pull/{number}",
            dataset_base_commit=base,
            row_index=number - 1,
            difficulty="constructed",
            problem_statement_sha256=statement,
        )
        projection = evidence.R003EvidenceProjection(
            case=case,
            patch_sha256="d" * 64,
            test_patch_sha256="e" * 64,
            required_files=(
                evidence.R003RequiredFile(stream=R002DiffStream.PATCH, path=path, role="candidate"),
            ),
        )
        projections.append(projection)
        heads.append(
            evidence.R003HeadCase(
                case_id=case_id,
                repository=repository,
                pr_number=number,
                base_sha=base,
                head_sha=head,
                state="closed",
                merged=True,
                files=(evidence.R003HeadFile(path=path, git_blob_sha="f" * 40),),
            ),
        )
        lines = tuple(
            evidence.R003VerifiedLine(
                stream=R002DiffStream.PATCH,
                path=path,
                hunk_id=f"patch:{path}:H1",
                new_line_number=line,
                normalized_line_sha256=sha256(f"line {line}".encode()).hexdigest(),
                head_file_sha256="f" * 64,
                head_sha=head,
                permalink=f"https://github.com/{repository}/blob/{head}/{path}#L{line}-L{line}",
                role="candidate",
            )
            for line in (1, 2)
        )
        verified_cases.append(
            evidence.R003VerifiedCase(projection=projection, head_sha=head, lines=lines),
        )
        reviews.append(
            annotation.R003BlindCaseReview(case_id=case_id, reviewed_all_lines=True, ranges=()),
        )
    criteria = criteria_review.R003CriteriaProposal(
        source_manifest_sha256=manifest_hash, cases=tuple(criteria_cases),
    )
    receipt = criteria_review.R003CriteriaConfirmation(
        benchmark_owner_confirmed=True,
        confirmed_by="Constructed criteria owner",
        source_manifest_sha256=manifest_hash,
        criteria_proposal_sha256=canonical_sha256(criteria),
    )
    projection = evidence.R003EvidenceInputs(
        manifest_sha256=manifest_hash,
        criteria_proposal_sha256=canonical_sha256(criteria),
        criteria_confirmation_sha256=canonical_sha256(receipt),
        cases=tuple(projections),
    )
    head_index = evidence.R003HeadIndex(cases=tuple(heads))
    verified = evidence.R003VerifiedEvidence(
        projection_sha256=canonical_sha256(projection),
        head_index_sha256=canonical_sha256(head_index),
        cases=tuple(verified_cases),
    )
    labels = annotation.assemble_labels(
        criteria, receipt, projection, head_index, verified, reviews,
    )
    models = (criteria, receipt, projection, head_index, verified, labels)
    argv = []
    paths = {}
    names = (
        "proposal", "criteria-receipt", "projection", "head-index", "verified-evidence", "labels",
    )
    for name, model in zip(names, models, strict=True):
        destination = tmp_path / f"{name}.json"
        destination.write_bytes(canonical_json_bytes(model))
        paths[name] = destination
        argv.extend((f"--{name}", str(destination)))
    return models, paths, argv


def test_audit_does_not_confirm_and_explicit_record_is_atomic(label_inputs, tmp_path, capsys):
    models, paths, argv = label_inputs
    labels = models[-1]
    receipt = tmp_path / "label-confirmation.json"
    assert label_review.main([*argv, "audit"]) == 0
    assert "Verified 40" in capsys.readouterr().out
    assert not receipt.exists()
    assert label_review.main([
        *argv, "check-receipt", "--receipt", str(paths["criteria-receipt"]),
    ]) == 2

    record = [
        *argv, "record", "--confirmed-labels-sha256", canonical_sha256(labels),
        "--confirmed-by", "Constructed label owner", "--receipt", str(receipt),
    ]
    incorrect = [*record]
    incorrect[incorrect.index("--confirmed-labels-sha256") + 1] = "0" * 64
    assert label_review.main(incorrect) == 2
    assert not receipt.exists()
    before = {name: path.read_bytes() for name, path in paths.items()}
    assert label_review.main(record) == 0
    approved = receipt.read_bytes()
    confirmation = label_review.R003LabelConfirmation.model_validate_json(approved)
    assert confirmation.benchmark_owner_confirmed_labels
    assert confirmation.scope == "labels_only"
    assert confirmation.confirmed_by == "Constructed label owner"
    assert label_review.main([*argv, "check-receipt", "--receipt", str(receipt)]) == 0
    assert label_review.main(record) == 2
    assert receipt.read_bytes() == approved
    assert before == {name: path.read_bytes() for name, path in paths.items()}


def test_even_semantically_valid_label_edit_requires_new_owner_receipt(label_inputs, tmp_path):
    models, paths, argv = label_inputs
    labels = models[-1]
    receipt = tmp_path / "label-confirmation.json"
    assert label_review.main([
        *argv, "record", "--confirmed-labels-sha256", canonical_sha256(labels),
        "--confirmed-by", "Constructed label owner", "--receipt", str(receipt),
    ]) == 0
    changed = labels.labels[0].model_copy(update={"reason": "insufficient_context"})
    updated = labels.model_copy(update={"labels": (changed, *labels.labels[1:])})
    paths["labels"].write_bytes(canonical_json_bytes(updated))
    assert label_review.main([*argv, "audit"]) == 0
    assert label_review.main([*argv, "check-receipt", "--receipt", str(receipt)]) == 2


@pytest.mark.parametrize("change", ["omitted", "line_hash", "order"])
def test_label_identity_and_coverage_are_bound_to_all_verified_lines(label_inputs, change):
    models, _, _ = label_inputs
    labels = models[-1]
    if change == "omitted":
        altered = labels.labels[1:]
    elif change == "line_hash":
        first = labels.labels[0]
        line = first.line.model_copy(update={"normalized_line_sha256": "0" * 64})
        altered = (first.model_copy(update={"line": line}), *labels.labels[1:])
    else:
        altered = (labels.labels[1], labels.labels[0], *labels.labels[2:])
    revised = labels.model_copy(update={"labels": altered})
    with pytest.raises(ValueError, match=r"cover every verified line|immutable line identity"):
        label_review.verify_label_proposal(*models[:-1], revised)


def test_rehashed_but_changed_pr_base_does_not_pass_label_review(label_inputs):
    models, _, _ = label_inputs
    criteria, receipt, projection, heads, verified, labels = models
    changed_head = heads.cases[0].model_copy(update={"base_sha": "1" * 40})
    changed_heads = heads.model_copy(update={"cases": (changed_head, *heads.cases[1:])})
    changed_verified = verified.model_copy(
        update={"head_index_sha256": canonical_sha256(changed_heads)},
    )
    changed_labels = labels.model_copy(
        update={"verified_evidence_sha256": canonical_sha256(changed_verified)},
    )
    with pytest.raises(ValueError, match="differs from its criteria or immutable head"):
        label_review.verify_label_proposal(
            criteria, receipt, projection, changed_heads, changed_verified, changed_labels,
        )
