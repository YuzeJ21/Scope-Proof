"""No hand-written manifests in the two-attempt review workflow."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from scopeproof_core.importers.ci_attempt import parse_ci_attempt
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
from scopeproof_core.reviews.ci_preparation import SuppliedAttempt, prepare_ci_inputs
from scopeproof_core.reviews.ci_status import CIStatusRunReference, load_ci_status_manifest
from tests.ci_comparison_fixture import ci_comparison_inputs

INPUTS = Path("docs/examples/ci-handoff/reader/inputs")
INITIAL = SuppliedAttempt(payload=(INPUTS / "B-ci.json").read_bytes())
TARGETED = SuppliedAttempt(payload=(INPUTS / "B-targeted-ci.json").read_bytes())


@pytest.fixture
def review():
    return ci_comparison_inputs()[0].bundle


def test_combine_separate_raw_records_without_editing_json(review):
    original = review.model_dump_json()
    mappings = parse_ci_attempt(INITIAL.payload).suggested_mappings
    selection = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mappings)
    assert selection == prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mappings)
    comparison = compare_ci_status(review, selection.initial, selection.combined)
    changes = comparison.test_changes()
    assert {r.test_id: (r.current.status, r.current.run_ids) for r in changes} == {
        "category_filter": ("failed", ("B",)),
        "csv_header": ("passed", ("B",)),
        "row_entitlement": ("failed", ("B-targeted",)),
    }
    assert [r.test_id for r in comparison.test_changes() if r.change == "changed"] == [
        "row_entitlement"
    ]
    assert not review.review.final_acceptance
    assert review.model_dump_json() == original
    assert load_ci_continuation(review, export_ci_continuation(comparison).encode()) == comparison


def test_mismatched_head_duplicate_attempt_override_and_mapping_omissions_rejected(review):
    mappings = parse_ci_attempt(INITIAL.payload).suggested_mappings
    older = SuppliedAttempt(payload=(INPUTS / "A-ci.json").read_bytes())
    with pytest.raises(ValueError, match="tested commit"):
        prepare_ci_inputs(review, INITIAL, older, expected_tests=mappings)
    with pytest.raises(ValueError, match="distinct"):
        prepare_ci_inputs(review, INITIAL, INITIAL, expected_tests=mappings)
    with pytest.raises(ValueError, match="Map every"):
        prepare_ci_inputs(review, INITIAL, None, expected_tests={"AC-01": ["csv_header"]})
    with pytest.raises(ValueError, match="already recorded"):
        prepare_ci_inputs(review, INITIAL.model_copy(update={"attempt_number": 1}), None,
                          expected_tests=mappings)
    with pytest.raises(ValueError, match="confirmed review"):
        prepare_ci_inputs(review, INITIAL, None, expected_tests={
            "AC-99": ["category_filter", "row_entitlement", "csv_header"],
        })


@pytest.mark.parametrize("field,value", [
    ("pr_number", 2), ("repository", "unrelated/project"), ("criteria_sha256", "0" * 64),
])
def test_wrong_identity_never_becomes_preview(review, field, value):
    doc = json.loads(ci_comparison_inputs()[3])
    doc["runs"] = doc["runs"][-1:]
    doc[field] = value
    with pytest.raises(ValueError, match="pull request and confirmed criteria"):
        prepare_ci_inputs(review, SuppliedAttempt(payload=json.dumps(doc).encode()), None,
                          expected_tests=doc["expected_tests"])


def test_junit_conflicting_and_missing_results_have_distinct_attempt_sources(review):
    def upload(number, tests):
        return SuppliedAttempt(
            payload=f'<testsuite name="access">{tests}</testsuite>'.encode(),
            reference=CIStatusRunReference(
                run_id="785", head_sha=review.review.head_sha,
                source_url=f"https://example.org/run/785/attempts/{number}",
            ),
            attempt_number=number,
        )

    initial = upload(1, '<testcase name="x"/><testcase name="y"><skipped/></testcase>')
    retry = upload(3, '<testcase name="x"><failure/></testcase>')
    tests = sorted(parse_ci_attempt(initial.payload).outcomes)
    mapping = {"AC-01": tests}
    preview = prepare_ci_inputs(review, initial, retry, expected_tests=mapping)
    assert any("missing earlier" in warning for warning in preview.warnings)
    assert any("omits" in warning for warning in preview.warnings)
    rows = compare_ci_status(review, preview.initial, preview.combined).test_changes()
    assert rows[0].current.status == "unknown"
    assert rows[0].current.run_ids == ("785/attempts/1", "785/attempts/3")
    assert rows[1].current.status == "skipped"
    assert len(load_ci_status_manifest(preview.combined).runs) == 2
    with pytest.raises(ValueError, match="earlier attempt first"):
        prepare_ci_inputs(review, retry, initial, expected_tests=mapping)
    with pytest.raises(ValueError, match="Supply the run ID"):
        prepare_ci_inputs(review, SuppliedAttempt(payload=initial.payload), None,
                          expected_tests=mapping)
    with pytest.raises(ValidationError):
        SuppliedAttempt(payload=retry.payload, reference=retry.reference, attempt_number=0)


def test_remapping_does_not_disguise_invalid_source_criteria(review):
    doc = json.loads(ci_comparison_inputs()[3])
    doc["runs"] = doc["runs"][-1:]
    doc["expected_tests"]["AC-99"] = doc["expected_tests"].pop("AC-01")
    attempt = SuppliedAttempt(payload=json.dumps(doc).encode())
    with pytest.raises(ValueError, match="confirmed criteria"):
        prepare_ci_inputs(
            review, attempt, None, expected_tests=ci_comparison_inputs()[1].expected_tests,
        )


def test_reused_mappings_reconfirm_and_never_import_earlier_outcomes(review):
    _, manifest, _, original, _ = ci_comparison_inputs()
    args = {"expected_tests": manifest.expected_tests}
    direct = prepare_ci_inputs(review, TARGETED, None, **args)
    reused = prepare_ci_inputs(review, TARGETED, None, mapping_source=original, **args)
    assert reused.combined == direct.combined
    assert reused.fingerprint != direct.fingerprint
    assert load_ci_status_manifest(reused.combined).runs[0].outcomes["category_filter"] == "skipped"
    assert len(load_ci_status_manifest(reused.combined).runs) == 1
    template = json.loads(original)
    template["expected_tests"]["AC-03"].append("additional_expected_test")
    pending = json.dumps(template).encode()
    with pytest.raises(ValueError, match="Map every"):
        prepare_ci_inputs(review, TARGETED, None, mapping_source=pending, **args)
    preview = prepare_ci_inputs(
        review, TARGETED, None, expected_tests=template["expected_tests"], mapping_source=pending,
    )
    assert any("omits" in warning for warning in preview.warnings)
    combined = load_ci_status_manifest(preview.combined)
    assert "additional_expected_test" not in combined.runs[0].outcomes


@pytest.mark.parametrize("path", [
    "elsewhere/repo/actions/runs/785/attempts/2",
    "constructed/export/actions/runs/786/attempts/2",
    "constructed/export/actions/runs/785/attempts/1",
    "constructed/export/actions/runs/785",
    "constructed/export/actions/runs/785/attempts/2",
])
def test_github_source_link_identifies_same_repository_run_and_attempt(review, path):
    attempt = SuppliedAttempt(
        payload=b'<testsuite name="s"><testcase name="one"/></testsuite>',
        reference=CIStatusRunReference(
            run_id="785", head_sha=review.review.head_sha, source_url="https://github.com/" + path,
        ), attempt_number=2,
    )
    if path == "constructed/export/actions/runs/785/attempts/2":
        assert attempt.bind(review)[1].run_id == "785/attempts/2"
    else:
        with pytest.raises(ValueError, match="exact GitHub Actions attempt URL"):
            attempt.bind(review)
