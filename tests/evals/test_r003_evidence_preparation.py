from __future__ import annotations

from hashlib import sha1, sha256

import pytest
from pydantic import ValidationError

from scripts import prepare_r003_evidence as evidence
from scripts import prepare_r003_labels as labels
from scripts.prepare_r003_cohort import R003CohortCase


def _fixture_case(*, support: bool = False) -> R003CohortCase:
    repository = "sphinx-doc/sphinx" if support else "constructed/example"
    return R003CohortCase(
        case_id="R003-017" if support else "R003-001",
        instance_id=f"{repository.replace('/', '__')}-201",
        repository=repository,
        pr_number=201,
        pr_url=f"https://github.com/{repository}/pull/201",
        dataset_base_commit="a" * 40,
        row_index=0,
        difficulty="constructed",
        problem_statement_sha256=sha256(b"Constructed requirement.").hexdigest(),
    )


def _fixture_row(
    case: R003CohortCase, *, patch: str = "", test_patch: str = "",
) -> dict[str, str]:
    return {
        "repo": case.repository,
        "instance_id": case.instance_id,
        "base_commit": case.dataset_base_commit,
        "problem_statement": "Constructed requirement.",
        "patch": patch,
        "test_patch": test_patch,
    }


def _head_files(tmp_path, case, path, raw):
    directory = tmp_path / case.case_id
    target = directory / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    blob = sha1(f"blob {len(raw)}\x00".encode() + raw, usedforsecurity=False).hexdigest()
    head = evidence.R003HeadCase(
        case_id=case.case_id,
        repository=case.repository,
        pr_number=case.pr_number,
        base_sha=case.dataset_base_commit,
        head_sha="b" * 40,
        state="closed",
        merged=True,
        files=(evidence.R003HeadFile(path=path, git_blob_sha=blob),),
    )
    return target, head


def _changed(path: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        "@@ -1,2 +1,2 @@\n context\n-old\n+new\n"
    )


def _verified_test_lines(tmp_path, path, *, support=False):
    case = _fixture_case(support=support)
    projection, files = evidence._project_case(
        case, _fixture_row(case, test_patch=_changed(path)),
    )
    _, head = _head_files(tmp_path, case, path, b"context\nnew\n")
    verified = evidence._verify_case(projection, files, head, tmp_path, evidence._HeadBudget())
    return evidence.R003VerifiedCase(projection=projection, head_sha=head.head_sha, lines=verified)


def test_blind_ranges_label_the_complete_verified_universe(tmp_path):
    path = "tests/test_example.py"
    verified = _verified_test_lines(tmp_path, path)
    selected = labels.R003AnnotationRange(path=path, start=2, end=2, reason="test_intent_candidate")
    review = labels.R003BlindCaseReview(
        case_id="R003-001",
        reviewed_all_lines=True,
        ranges=(selected,),
    )
    annotation = labels.label_case(verified, review)
    assert tuple(item.line for item in annotation) == verified.lines
    assert [item.reason for item in annotation] == ["unrelated_candidate", "test_intent_candidate"]


def test_implementation_patch_with_a_test_file_blocks_the_entire_projection():
    case = _fixture_case()
    patch = _changed("src/example.py") + _changed("tests/test_example.py")
    projection, parsed = evidence._project_case(case, _fixture_row(case, patch=patch))
    assert projection.blocked_reason == "implementation patch contains a test path"
    assert not projection.required_files and not parsed


def test_verified_test_line_cannot_be_rebound_to_an_implementation_patch(tmp_path):
    path = "tests/test_example.py"
    verified = _verified_test_lines(tmp_path, path)
    projection = verified.projection.model_dump()
    projection["required_files"][0]["stream"] = evidence.R002DiffStream.PATCH
    with pytest.raises(ValidationError, match="implementation patch contains a test path"):
        evidence.R003EvidenceProjection.model_validate(projection)
    line = verified.lines[-1].model_dump()
    line.update(stream=evidence.R002DiffStream.PATCH, hunk_id=f"patch:{path}:H1")
    with pytest.raises(ValidationError, match="implementation patch contains a test path"):
        evidence.R003VerifiedLine.model_validate(line)


@pytest.mark.parametrize("reason", ["direct_static_candidate", "unrelated_candidate"])
def test_standalone_label_refuses_test_paths_in_the_implementation_stream(tmp_path, reason):
    path = "tests/test_example.py"
    verified = _verified_test_lines(tmp_path, path)
    line = verified.lines[-1].model_copy(update={
        "stream": evidence.R002DiffStream.PATCH, "hunk_id": f"patch:{path}:H1",
    })
    with pytest.raises(ValidationError, match="implementation patch contains a test path"):
        labels.R003CandidateLabel(
            case_id="R003-001", line=line, relevant=reason == "direct_static_candidate",
            reason=reason, evidence_type=evidence.EvidenceType.TEST,
        )


@pytest.mark.parametrize("wrong_range", ["overlap", "outside", "wrong_stream", "support"])
def test_blind_ranges_refuse_invalid_or_promoted_lines(tmp_path, wrong_range):
    path = "sphinx/testing/util.py" if wrong_range == "support" else "tests/test_example.py"
    verified = _verified_test_lines(tmp_path, path, support=wrong_range == "support")
    reason = "direct_static_candidate" if wrong_range == "wrong_stream" else "test_intent_candidate"
    span = labels.R003AnnotationRange(
        path=path, start=2, end=3 if wrong_range == "outside" else 2, reason=reason,
    )
    review = labels.R003BlindCaseReview(
        case_id=verified.projection.case.case_id, reviewed_all_lines=True,
        ranges=(span, span) if wrong_range == "overlap" else (span,),
    )
    with pytest.raises(ValueError):
        labels.label_case(verified, review)
    if wrong_range == "support":
        context = labels.label_case(verified, review.model_copy(update={"ranges": ()}))
        assert all(not item.relevant and item.evidence_type is None for item in context)


@pytest.mark.parametrize("reason", ["test_intent_candidate", "unrelated_candidate"])
def test_standalone_label_cannot_promote_support_to_static_evidence(tmp_path, reason):
    verified = _verified_test_lines(tmp_path, "sphinx/testing/util.py", support=True)
    line = verified.lines[0].model_copy(update={"role": "candidate"})
    with pytest.raises(ValidationError, match="verified line differs"):
        labels.R003CandidateLabel(
            case_id="R003-017", line=line, relevant=reason == "test_intent_candidate",
            reason=reason, evidence_type=evidence.classify_changed_path_evidence_type(line.path),
        )


@pytest.mark.parametrize("swap", ["repository", "case", "path", "stream"])
def test_standalone_support_label_requires_the_pinned_exception(tmp_path, swap):
    verified = _verified_test_lines(tmp_path, "sphinx/testing/util.py", support=True)
    line = verified.lines[0]
    path = "sphinx/testing/elsewhere.py" if swap == "path" else line.path
    stream = evidence.R002DiffStream.PATCH if swap == "stream" else line.stream
    repo = "other/project" if swap == "repository" else "sphinx-doc/sphinx"
    changed = line.model_copy(update={
        "stream": stream, "path": path, "hunk_id": f"{stream}:{path}:H1",
        "permalink": evidence._permalink(repo, line.head_sha, path, line.new_line_number),
    })
    with pytest.raises(ValidationError, match=r"verified line differs|test support"):
        labels.R003CandidateLabel(
            case_id="R003-001" if swap == "case" else "R003-017",
            line=changed, relevant=False, reason="test_support_context", evidence_type=None,
        )


def test_pinned_test_support_is_verified_but_not_a_candidate(tmp_path):
    path = "sphinx/testing/util.py"
    case = _fixture_case(support=True)
    projected, files = evidence._project_case(case, _fixture_row(case, test_patch=_changed(path)))
    assert projected.blocked_reason is None
    assert projected.required_files[0].role == "test_support_context"
    _, head = _head_files(tmp_path, case, path, b"context\nnew\n")
    verified = evidence._verify_case(projected, files, head, tmp_path, evidence._HeadBudget())
    assert [line.new_line_number for line in verified] == [1, 2]
    assert all(line.role == "test_support_context" for line in verified)
    assert all(line.stream is evidence.R002DiffStream.TEST_PATCH for line in verified)
    assert verified[-1].permalink.endswith(f"/{path}#L2-L2")
    persisted = evidence.R003VerifiedCase(
        projection=projected, head_sha=head.head_sha, lines=verified,
    ).model_dump()
    persisted["lines"][0]["role"] = "candidate"
    with pytest.raises(ValidationError, match="verified line differs"):
        evidence.R003VerifiedCase.model_validate(persisted)
    persisted["projection"]["required_files"][0]["role"] = "candidate"
    with pytest.raises(ValidationError, match="projected role differs"):
        evidence.R003VerifiedCase.model_validate(persisted)
    other = _fixture_case()
    blocked, parsed = evidence._project_case(other, _fixture_row(other, test_patch=_changed(path)))
    assert blocked.blocked_reason == "projected test stream contains an unrecognized non-test path"
    assert not parsed and not blocked.required_files


def test_head_verification_refuses_drift_before_exposing_any_lines(tmp_path):
    path = "src/example.py"
    case = _fixture_case()
    projected, files = evidence._project_case(case, _fixture_row(case, patch=_changed(path)))
    target, head = _head_files(tmp_path, case, path, b"context\nnew\n")
    wrong_base = head.model_copy(update={"base_sha": "c" * 40})
    with pytest.raises(ValueError, match="pinned_pr_identity_or_base_mismatch"):
        evidence._verify_case(projected, files, wrong_base, tmp_path, evidence._HeadBudget())
    target.write_bytes(b"context\naltered\n")
    budget = evidence._HeadBudget()
    with pytest.raises(ValueError, match="head_file_git_blob_mismatch"):
        evidence._verify_case(projected, files, head, tmp_path, budget)
    assert budget.pack_remaining == evidence._HEAD_LIMITS.bytes_per_pack - target.stat().st_size
    _, changed_head = _head_files(tmp_path, case, path, b"context\naltered\n")
    with pytest.raises(ValueError, match="head_line_mismatch"):
        evidence._verify_case(projected, files, changed_head, tmp_path, evidence._HeadBudget())


def test_regular_addition_verifies_the_entire_positive_side(tmp_path):
    path = "src/example.py"
    case = _fixture_case()
    patch = (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+new\n"
    )
    projected, files = evidence._project_case(case, _fixture_row(case, patch=patch))
    assert projected.blocked_reason is None
    _, good_head = _head_files(tmp_path, case, path, b"new\n")
    assert len(evidence._verify_case(
        projected, files, good_head, tmp_path, evidence._HeadBudget(),
    )) == 1
    _, extra_line_head = _head_files(tmp_path, case, path, b"new\nunreviewed\n")
    with pytest.raises(ValueError, match="whole_file_addition_line_count_mismatch"):
        evidence._verify_case(
            projected, files, extra_line_head, tmp_path, evidence._HeadBudget(),
        )


def test_missing_receipt_stops_before_projection(tmp_path, monkeypatch):
    def unexpected_projection(*args):
        pytest.fail("patch projection ran without a criteria receipt")

    monkeypatch.setattr(evidence, "_project_evidence", unexpected_projection)
    output = tmp_path / "must-not-exist.json"
    assert evidence.main([
        "--receipt", str(tmp_path / "absent-receipt.json"),
        "--private-statements", str(tmp_path / "absent-statements.json"),
        "--parquet", str(tmp_path / "absent-source.parquet"),
        "--output", str(output),
    ]) == 2
    assert not output.exists()
