"""No hand-written manifests in the two-attempt review workflow."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from scopeproof_core.importers.ci_attempt import parse_ci_attempt
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
from scopeproof_core.reviews.ci_preparation import (
    SuppliedAttempt,
    append_blocker,
    append_ci_attempt,
    prepare_ci_inputs,
    review_mapping_reuse,
)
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


def test_skipped_browser_does_not_inherit_a_pass_from_another_junit_report(review):
    def upload(browser, result, number):
        return SuppliedAttempt(
            payload=(
                f'<testsuites name="{browser}"><testsuite name="checkout">'
                f'<testcase classname="Auth" name="view">{result}</testcase>'
                '</testsuite></testsuites>'
            ).encode(),
            reference=CIStatusRunReference(
                run_id="77", head_sha=review.review.head_sha,
                source_url=f"https://ci.example.com/77/attempts/{number}",
            ),
            attempt_number=number,
        )

    initial = upload("Chrome", "", 1)
    rerun = upload("Firefox", "<skipped/>", 2)
    tests = sorted({t for a in (initial, rerun) for t in parse_ci_attempt(a.payload).outcomes})
    prepared = prepare_ci_inputs(review, initial, rerun, expected_tests={"AC-01": tests})
    snapshot = compare_ci_status(review, prepared.initial, prepared.combined).current_snapshot
    item = snapshot.criteria[0]
    assert item.status == "skipped"
    assert {(test.status, test.run_ids) for test in item.tests} == {
        ("passed", ("77/attempts/1",)), ("skipped", ("77/attempts/2",)),
    }


def _junit_attempt(review, number, cases, *, run="77"):
    return SuppliedAttempt(
        payload=f'<testsuite name="auth">{cases}</testsuite>'.encode(),
        reference=CIStatusRunReference(
            run_id=run, head_sha=review.review.head_sha,
            source_url=f"https://ci.example.com/run/{run}/attempts/{number}",
        ),
        attempt_number=number,
    )


def _all_mappings(*attempts):
    tests = {test for item in attempts for test in parse_ci_attempt(item.payload).outcomes}
    return {"AC-01": sorted(tests)}


def test_five_attempts_keep_all_sources_and_conflicts_across_interleaved_runs(review):
    original = review.model_dump_json()
    attempts = (
        _junit_attempt(review, 1, '<testcase name="a"/><testcase name="b"><failure/></testcase>'),
        _junit_attempt(review, 1, '<testcase name="c"><skipped/></testcase>', run="88"),
        _junit_attempt(review, 2, '<testcase name="a"><failure/></testcase>'),
        _junit_attempt(review, 2, '<testcase name="c"/>', run="88"),
        _junit_attempt(review, 3, '<testcase name="b"><skipped/></testcase>'),
    )
    preview = prepare_ci_inputs(
        review, *attempts[:2], additional_reruns=attempts[2:],
        expected_tests=_all_mappings(*attempts),
    )
    assert len(load_ci_status_manifest(preview.initial).runs) == 1
    assert [run.run_id for run in load_ci_status_manifest(preview.combined).runs] == [
        "77/attempts/1", "88/attempts/1", "77/attempts/2", "88/attempts/2", "77/attempts/3",
    ]
    assert len(preview.artifact_hashes) == 5
    assert not any("missing earlier" in warning for warning in preview.warnings)
    assert sum("omits" in warning for warning in preview.warnings) == 5
    comparison = compare_ci_status(review, preview.initial, preview.combined)
    assert {(row.current.status, row.current.run_ids) for row in comparison.test_changes()} == {
        ("unknown", ("77/attempts/1", "77/attempts/2")),
        ("failed", ("77/attempts/1",)),
        ("passed", ("88/attempts/2",)),
    }
    assert load_ci_continuation(review, export_ci_continuation(comparison).encode()) == comparison
    assert review.model_dump_json() == original


@pytest.mark.parametrize("number,message", [(2, "distinct"), (1, "earlier attempt first")])
def test_nonadjacent_duplicate_or_reversed_attempt_is_rejected(review, number, message):
    first = _junit_attempt(review, 2, '<testcase name="x"/>')
    other = _junit_attempt(review, 1, '<testcase name="x"/>', run="88")
    later = _junit_attempt(review, number, '<testcase name="x"><failure/></testcase>')
    with pytest.raises(ValueError, match=message):
        prepare_ci_inputs(
            review, first, other, additional_reruns=(later,), expected_tests=_all_mappings(first),
        )


def test_missing_attempts_are_reported_for_the_correct_run_only(review):
    first = _junit_attempt(review, 1, '<testcase name="x"/>')
    other = _junit_attempt(review, 1, '<testcase name="x"><skipped/></testcase>', run="88")
    last = _junit_attempt(review, 3, '<testcase name="x"/>')
    preview = prepare_ci_inputs(
        review, first, other, additional_reruns=(last,), expected_tests=_all_mappings(first),
    )
    assert any("77/attempts/3 has missing earlier" in warning for warning in preview.warnings)
    assert any("identical bytes" in warning for warning in preview.warnings)
    assert not any("88/attempts/1 has missing" in warning for warning in preview.warnings)


def test_incomplete_oversized_or_mismatched_late_inputs_abort_the_whole_selection(review):
    first = _junit_attempt(review, 1, '<testcase name="x"/>')
    second = _junit_attempt(review, 2, '<testcase name="x"/>')
    last = _junit_attempt(review, 3, '<testcase name="y"/>')
    stale = last.model_copy(update={
        "reference": last.reference.model_copy(update={"head_sha": "a" * 40}),
    })
    for rerun, extra, error in [
        (None, (last,), "first rerun"),
        (second, (None,), "supplied attempt"),
        (second, (last.model_copy(update={"attempt_number": 1_000_000}),), "attempt_number"),
        (second, (last,) * 4, "up to 5"),
        (second, (last,), "Map every"),
        (second, (stale,), "tested commit"),
        (second, (TARGETED,), "same result format"),
    ]:
        with pytest.raises(ValueError, match=error):
            prepare_ci_inputs(
                review, first, rerun, additional_reruns=extra, expected_tests=_all_mappings(first),
            )


def _saved_junit(review):
    first = _junit_attempt(review, 1, '<testcase name="row"/><testcase name="header"/>')
    second = _junit_attempt(review, 2, '<testcase name="row"><skipped/></testcase>')
    mapping = _all_mappings(first)
    return prepare_ci_inputs(review, first, second, expected_tests=mapping).combined, mapping


def test_append_uses_exact_saved_bytes_and_preserves_unresolved_history(review):
    baseline, mapping = _saved_junit(review)
    baseline = b"  " + baseline.rstrip() + b"\r\n"
    prior = load_ci_status_manifest(baseline)
    original = review.model_dump_json()
    retry = _junit_attempt(
        review, 4, '<testcase name="row"><failure/></testcase><testcase name="new"/>',
    )
    new_test, = parse_ci_attempt(retry.payload).outcomes.keys() - set(mapping["AC-01"])
    prepared = append_ci_attempt(
        review, baseline, retry, expected_tests={**mapping, "AC-02": [new_test]},
    )
    assert prepared.initial == baseline
    assert load_ci_status_manifest(prepared.combined).runs[:-1] == prior.runs
    assert any("missing attempt 3" in note for note in prepared.warnings)
    assert any("omits" in note for note in prepared.warnings)
    comparison = compare_ci_status(review, prepared.initial, prepared.combined)
    assert {(t.current.status, t.current.run_ids) for t in comparison.test_changes()} == {
        ("unknown", ("77/attempts/1", "77/attempts/4")),
        ("passed", ("77/attempts/1",)),
        ("passed", ("77/attempts/4",)),
    }
    assert load_ci_continuation(review, export_ci_continuation(comparison).encode()) == comparison
    assert original == review.model_dump_json()


def test_append_rejects_mixed_heads_missing_runs_wrong_context_and_oversized_history(review):
    baseline, mapping = _saved_junit(review)
    doc = json.loads(baseline)
    retry = _junit_attempt(review, 3, '<testcase name="row"/>')
    for change in (
        {"pr_number": 12}, {"repository": "elsewhere/repo"}, {"criteria_sha256": "0"*64},
        {"runs": []}, {"runs": [dict(doc["runs"][0], outcomes={})]},
        {"runs": [dict(doc["runs"][0], head_sha="c"*40), doc["runs"][1]]},
    ):
        with pytest.raises(ValueError):
            append_ci_attempt(
                review, json.dumps({**doc, **change}).encode(), retry, expected_tests=mapping,
            )
    for number in (3, 4, 5):
        attempt = _junit_attempt(review, number, '<testcase name="row"/>')
        baseline = append_ci_attempt(review, baseline, attempt, expected_tests=mapping).combined
    with pytest.raises(ValueError, match="5"):
        append_ci_attempt(review, baseline, retry, expected_tests=mapping)


def test_append_rejects_retroactive_mappings_and_missing_or_invented_tests(review):
    baseline, mapping = _saved_junit(review)
    retry = _junit_attempt(review, 3, '<testcase name="row"/>')
    for selection in (
        {"AC-02": mapping["AC-01"]}, {**mapping, "AC-02": mapping["AC-01"]},
        {**mapping, "AC-03": ["not-supplied"]}, {"AC-01": mapping["AC-01"][:1]},
    ):
        with pytest.raises(ValueError):
            append_ci_attempt(review, baseline, retry, expected_tests=selection)
    fresh = _junit_attempt(review, 3, '<testcase name="new"/>')
    with pytest.raises(ValueError, match="Map every"):
        append_ci_attempt(review, baseline, fresh, expected_tests=mapping)


def test_append_cannot_repeat_or_reverse_an_explicit_attempt(review):
    baseline, mapping = _saved_junit(review)
    doc = json.loads(baseline)
    for number in (1, 2):
        with pytest.raises(ValueError, match="distinct"):
            append_ci_attempt(
                review, baseline, _junit_attempt(review, number, '<testcase name="row"/>'),
                expected_tests=mapping,
            )
    doc["runs"] = doc["runs"][1:]
    with pytest.raises(ValueError, match="earlier attempt first"):
        append_ci_attempt(
            review, json.dumps(doc).encode(), _junit_attempt(review, 1, '<testcase name="row"/>'),
            expected_tests=mapping,
        )


def test_append_manifest_rejects_moved_test_and_conflicting_actions_link(review):
    mappings = parse_ci_attempt(INITIAL.payload).suggested_mappings
    one = prepare_ci_inputs(review, INITIAL, None, expected_tests=mappings)
    doc = json.loads(one.combined)
    doc["runs"][0]["source_url"] = "https://github.com/constructed/export/actions/runs/7/attempts/3"
    before = json.dumps(doc).encode()
    doc["runs"][0]["run_id"] = "opaque"
    for number in (2, 3):
        doc["runs"][0]["source_url"] = (
            f"https://github.com/constructed/export/actions/runs/7/attempts/{number}"
        )
        with pytest.raises(ValueError):
            append_ci_attempt(
                review, before, SuppliedAttempt(payload=json.dumps(doc).encode()),
                expected_tests=mappings,
            )
    doc["runs"][0]["source_url"] = "https://github.com/constructed/export/actions/runs/7/attempts/4"
    doc["expected_tests"]["AC-02"].extend(doc["expected_tests"].pop("AC-01"))
    with pytest.raises(ValueError, match="saved mapping"):
        append_ci_attempt(
            review, before, SuppliedAttempt(payload=json.dumps(doc).encode()),
            expected_tests=mappings,
        )


def test_append_new_manifest_suggestions_require_mapping_and_preserve_reviewer_choice(review):
    saved = parse_ci_attempt(INITIAL.payload).suggested_mappings
    baseline = prepare_ci_inputs(review, INITIAL, None, expected_tests=saved).combined
    doc = json.loads(baseline)
    doc["runs"][0].update(run_id="retry", outcomes={"download": "failed"})
    doc["expected_tests"] = {"AC-01": ["download"]}
    chosen = {**saved, "AC-03": [*saved["AC-03"], "download"]}

    def append():
        retry = SuppliedAttempt(payload=json.dumps(doc).encode())
        return append_ci_attempt(review, baseline, retry, expected_tests=chosen)

    with pytest.raises(ValueError, match="distinct source"):
        append()
    doc["runs"][0]["source_url"] = "https://ci.example.org/second"
    prepared = append()
    assert load_ci_status_manifest(prepared.combined).expected_tests == chosen
    assert any("differ from the supplied suggestions" in note for note in prepared.warnings)


def test_append_requires_cumulative_unchanged_current_commit_results(review):
    mapping = parse_ci_attempt(INITIAL.payload).suggested_mappings
    prepared = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mapping)
    assert append_blocker(compare_ci_status(review, prepared.initial, prepared.combined)) is None
    for change in ("missing", "rewritten"):
        doc = json.loads(prepared.combined)
        if change == "missing":
            doc["runs"].pop(0)
        else:
            doc["runs"][0]["outcomes"]["category_filter"] = "passed"
        pair = compare_ci_status(review, prepared.initial, json.dumps(doc).encode())
        assert "retain all previous" in append_blocker(pair)


def test_append_preserves_all_prior_assignments_but_allows_new_tests(review):
    mapping = parse_ci_attempt(INITIAL.payload).suggested_mappings
    pair = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mapping)
    first = json.loads(pair.initial)
    last = json.loads(pair.combined)

    def blocker():
        comparison = compare_ci_status(
            review, json.dumps(first).encode(), json.dumps(last).encode(),
        )
        saved = export_ci_continuation(comparison).encode()
        return append_blocker(load_ci_continuation(review, saved))

    last["expected_tests"]["AC-03"].append("new_test")
    assert blocker() is None
    first["expected_tests"]["AC-03"].append("category_filter")
    assert "assignments changed" in blocker()
    last["expected_tests"]["AC-03"].insert(0, "category_filter")
    assert blocker() is None
    last["expected_tests"]["AC-02"].append("category_filter")
    assert "assignments changed" in blocker()


def test_mapping_differences_use_all_attempts_without_carrying_outcomes_forward():
    original = ci_comparison_inputs()[1]
    first = parse_ci_attempt(INITIAL.payload)
    second = parse_ci_attempt(TARGETED.payload)
    assert not review_mapping_reuse(original, [first, second])
    partial = second.model_copy(update={
        "suggested_mappings": {"AC-02": ["new_id"]},
        "outcomes": {"new_id": "failed"},
    })
    changes = {item.test_id: item for item in review_mapping_reuse(original, [first, partial])}
    assert set(changes) == {"new_id", "row_entitlement"}
    assert changes["new_id"].previous == ()
    assert changes["row_entitlement"].observation == "skipped"
    assert not changes["row_entitlement"].changed
    assert changes["row_entitlement"].assignments == (("AC-02",), ())


@pytest.mark.parametrize("suffix", ["", "/job/42"])
def test_guided_manifest_attempts_follow_explicit_actions_numbers(review, suffix):
    manifest = ci_comparison_inputs()[1]
    manifest.runs = manifest.runs[-1:]

    def attempt(number, workflow="91"):
        run = manifest.runs[0]
        run.run_id = f"opaque-{workflow}-{number}"
        run.source_url = (
            f"https://github.com/{manifest.repository}/actions/runs/{workflow}/attempts/{number}"
            f"{suffix}"
        )
        return SuppliedAttempt(payload=manifest.model_dump_json().encode())

    args = {"expected_tests": manifest.expected_tests}
    preview = prepare_ci_inputs(review, attempt(1), attempt(3), **args)
    assert "Run 91 is missing attempt 2 for this commit." in preview.warnings
    with pytest.raises(ValueError, match="earlier attempt first"):
        prepare_ci_inputs(review, attempt(3), attempt(1), **args)
    independent = prepare_ci_inputs(review, attempt(3), attempt(1, "92"), **args)
    assert "Run 91 is missing attempts 1 through 2 for this commit." in independent.warnings
    assert not any("Run 92 is missing" in note for note in independent.warnings)


def test_append_requires_every_saved_link_for_a_redeclared_shared_test(review):
    source = ci_comparison_inputs()[1]
    source.runs = source.runs[-1:]
    source.expected_tests["AC-03"].append("category_filter")
    baseline = source.model_dump_json().encode()
    retry = source.runs[0].model_copy(update={
        "run_id": "retry", "source_url": "https://ci.example.org/retry",
        "outcomes": {"category_filter": "passed"},
    })

    def extend(mapping):
        doc = source.model_copy(update={"runs": [retry], "expected_tests": mapping})
        return append_ci_attempt(
            review, baseline, SuppliedAttempt(payload=doc.model_dump_json().encode()),
            expected_tests=source.expected_tests,
        )

    with pytest.raises(ValueError, match="saved mapping"):
        extend({"AC-01": ["category_filter"]})
    partial = extend({"AC-03": ["category_filter"], "AC-01": ["category_filter"]})
    assert load_ci_status_manifest(partial.combined).expected_tests == source.expected_tests
    retry.outcomes = {"csv_header": "passed"}
    independent = extend({"AC-03": ["csv_header"]})
    assert independent.initial == baseline


@pytest.mark.parametrize("host", ["ci.example.com", "CI.EXAMPLE.COM", "ci.example.com:443"])
def test_guided_junit_rejects_reused_link_even_for_nonadjacent_attempts(review, host):
    first = _junit_attempt(review, 1, '<testcase name="x"><failure/></testcase>')
    other = _junit_attempt(review, 1, '<testcase name="x"/>', run="88")
    retry = _junit_attempt(review, 2, '<testcase name="x"/>')
    retry.reference.source_url = first.reference.source_url.replace("ci.example.com", host)
    with pytest.raises(ValueError, match="distinct source"):
        prepare_ci_inputs(
            review, first, other, additional_reruns=(retry,), expected_tests=_all_mappings(first),
        )


@pytest.mark.parametrize("other", [
    "ci.example.com:8443/report", "ci.example.com/Report", "ci.example.com/report?attempt=2",
])
def test_distinct_report_sources_keep_their_original_citations(review, other):
    first = _junit_attempt(review, 1, '<testcase name="x"/>')
    retry = _junit_attempt(review, 2, '<testcase name="x"/>')
    first.reference.source_url = "https://CI.EXAMPLE.COM:443/report"
    retry.reference.source_url = f"https://{other}"
    saved = prepare_ci_inputs(review, first, retry, expected_tests=_all_mappings(first)).combined
    assert first.reference.source_url.encode() in saved
    assert retry.reference.source_url.encode() in saved


def test_fill_only_a_missing_number_preserves_interleaved_runs_and_conflicts(review):
    one = _junit_attempt(review, 1, '<testcase name="x"/>')
    other = _junit_attempt(review, 1, '<testcase name="x"/>', run="88")
    three = _junit_attempt(review, 3, '<testcase name="x"/>')
    mapping = _all_mappings(one)
    baseline = prepare_ci_inputs(
        review, one, other, additional_reruns=(three,), expected_tests=mapping,
    ).combined
    original = review.model_dump_json()
    two = _junit_attempt(review, 2, '<testcase name="x"><failure/></testcase>')

    def fill(attempt):
        return append_ci_attempt(
            review, baseline, attempt, expected_tests=mapping, fill_gap=True,
        )

    with pytest.raises(ValueError, match="earlier attempt first"):
        append_ci_attempt(review, baseline, two, expected_tests=mapping)
    for invalid in (one, three, _junit_attempt(review, 4, '<testcase name="x"/>'),
                    _junit_attempt(review, 2, '<testcase name="x"/>', run="88"), INITIAL):
        with pytest.raises(ValueError):
            fill(invalid)
    foreign = two.model_copy(deep=True)
    foreign.reference.source_url = "https://another.example.org/run/77/attempts/2"
    with pytest.raises(ValueError, match="missing"):
        fill(foreign)
    stale = two.model_copy(deep=True)
    stale.reference.head_sha = "b" * 40
    with pytest.raises(ValueError, match="tested commit"):
        fill(stale)
    prepared = fill(two)
    assert prepared.initial == baseline
    assert not any("missing" in msg for msg in prepared.warnings)
    current = load_ci_status_manifest(prepared.combined)
    assert [r.run_id for r in current.runs] == [
        "77/attempts/1", "88/attempts/1", "77/attempts/2", "77/attempts/3",
    ]
    assert current.runs[:2] + current.runs[3:] == load_ci_status_manifest(baseline).runs
    pair = compare_ci_status(review, baseline, prepared.combined)
    assert pair.test_changes()[0].current.status == "unknown"
    assert append_blocker(pair) is None
    assert review.model_dump_json() == original
