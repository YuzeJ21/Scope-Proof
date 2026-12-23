"""A supplied CI attempt is a preview. It must not fabricate evidence or mappings."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from scopeproof_core.importers.ci_attempt import parse_ci_attempt
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, load_ci_status_manifest

_INPUTS = Path("docs/examples/ci-handoff/reader/inputs")


@pytest.mark.parametrize("label", ["A", "B", "B-targeted"])
def test_original_attempt_agrees_with_independently_produced_walkthrough_manifest(label):
    raw = (_INPUTS / f"{label}-ci.json").read_bytes()
    attempt = parse_ci_attempt(raw)
    manifest = load_ci_status_manifest(
        (_INPUTS / f"{label}-scopeproof-manifest.json").read_bytes()
    )
    supplying = next(run for run in manifest.runs if run.run_id == label)
    assert attempt.format == "constructed"
    assert attempt.artifact_sha256 == sha256(raw).hexdigest()
    assert attempt.run_id == label
    assert attempt.repository == manifest.repository
    assert attempt.pr_number == manifest.pr_number
    assert attempt.head_sha == supplying.head_sha
    assert attempt.criteria_sha256 == manifest.criteria_sha256
    assert attempt.source_url == supplying.source_url
    assert attempt.suggested_mappings == manifest.expected_tests
    assert attempt.outcomes == supplying.outcomes
    assert attempt.failure_details == {
        "A": {},
        "B": {"category_filter": "Expected ['A']; observed ['A', 'B']."},
        "B-targeted": {"row_entitlement": "Expected []; observed [3]."},
    }[label]


def test_altered_fixture_cannot_get_demo_identity_or_display_arbitrary_outputs():
    raw = (_INPUTS / "B-ci.json").read_bytes()
    with pytest.raises(ValueError, match="manifest") as error:
        parse_ci_attempt(raw.replace(b"Expected", b"malicious text"))
    assert "malicious text" not in str(error.value)


def test_only_one_explicit_manifest_run_and_unobserved_tests_stay_unobserved():
    example = json.loads((_INPUTS / "B-scopeproof-manifest.json").read_bytes())
    with pytest.raises(ValueError, match="one run"):
        parse_ci_attempt(json.dumps(example).encode())
    example["runs"] = example["runs"][-1:]
    del example["runs"][0]["outcomes"]["csv_header"]
    attempt = parse_ci_attempt(json.dumps(example).encode())
    assert attempt.format == "manifest"
    assert attempt.run_id == "B"
    assert attempt.suggested_mappings["AC-03"] == ["csv_header"]
    assert "csv_header" not in attempt.outcomes
    assert attempt.failure_details == {}


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"x" * (MAX_CI_STATUS_BYTES + 1),
        b"\xff",
        b'{"private": 1, "private": 1}',
        b'<!DOCTYPE x><testsuite name="example"/>',
        b"<testsuite/>",
        b'<testsuite tests="2"><testcase name="one"/></testsuite>',
        b'<testsuite><testcase name="/private/file"/></testsuite>',
        b'<testsuite><testcase name="x"><failure/><skipped/></testcase></testsuite>',
        b'<testsuite><testcase name="x"/><testcase name="x"><failure/></testcase></testsuite>',
        b"<testsuite>" + b"".join(
            f'<testcase name="x{n}"/>'.encode() for n in range(513)
        ) + b"</testsuite>",
    ],
    ids=[
        "empty", "oversized", "encoding", "duplicate", "doctype", "no-tests", "bad-count",
        "redacted-name", "ambiguous-result", "duplicate-case", "too-many-cases",
    ],
)
def test_bad_attempt_is_rejected_without_echoing_external_details(payload):
    with pytest.raises(ValueError) as error:
        parse_ci_attempt(payload)
    assert "private" not in str(error.value)


def test_junit_identity_is_stable_after_reordering_and_subset_reruns():
    initial = parse_ci_attempt(
        b'<testsuites><testsuite name="ignore"><testcase name="extra"/></testsuite>'
        b'<testsuite name="s"><testcase name="other"/>'
        b'<testcase classname="custom" name="row"><skipped/></testcase>'
        b'</testsuite></testsuites>'
    )
    rerun = parse_ci_attempt(
        b'<testsuite name="s"><testcase classname="custom" name="row">'
        b'<failure message="private">private</failure>'
        b'<system-out>private</system-out></testcase></testsuite>'
    )
    test_id, = rerun.outcomes
    assert ".row." in test_id
    assert rerun.outcomes[test_id] == "failed"
    assert initial.outcomes[test_id] == "skipped"
    assert initial.artifact_sha256 != rerun.artifact_sha256
    assert rerun.format == "junit"
    assert rerun.run_id is rerun.repository is rerun.source_url is None
    assert rerun.head_sha is rerun.pr_number is rerun.criteria_sha256 is None
    assert not rerun.suggested_mappings
    assert "private" not in rerun.model_dump_json()
    assert rerun.warnings
    assert not rerun.failure_details


def test_distinct_junit_identities_survive_normalizing_display_text():
    raw = (
        b'<testsuite><testcase classname="X" name="do[1]"/>'
        b'<testcase classname="X" name="do(1)"><error/></testcase>'
        b'<testcase classname="Y" name="do[1]"><failure/></testcase></testsuite>'
    )
    attempt = parse_ci_attempt(raw)
    assert sorted(attempt.outcomes.values()) == ["failed", "failed", "passed"]
    assert any("error" in message for message in attempt.warnings)
    assert parse_ci_attempt(raw) == attempt


def test_duplicate_json_key_cannot_replace_a_failed_result():
    example = (_INPUTS / "A-scopeproof-manifest.json").read_bytes()
    ambiguous = example.replace(
        b'"category_filter": "passed"', b'"category_filter": "failed", "category_filter": "passed"'
    )
    with pytest.raises(ValueError, match="valid ScopeProof CI manifest"):
        parse_ci_attempt(ambiguous)


def test_empty_outcomes_are_not_imported_as_an_attempt():
    example = json.loads((_INPUTS / "A-scopeproof-manifest.json").read_bytes())
    example["runs"][0]["outcomes"].clear()
    with pytest.raises(ValueError, match="at least one reported outcome"):
        parse_ci_attempt(json.dumps(example).encode())


def test_unnamed_suite_does_not_use_document_position_as_identity():
    suite = b'<testsuite><testcase name="x"><skipped/></testcase></testsuite>'
    full = b'<testsuites><testsuite name="unrelated"/>' + suite + b"</testsuites>"
    assert parse_ci_attempt(full).outcomes == parse_ci_attempt(suite).outcomes


def test_long_parameterized_names_have_short_distinct_ids():
    end = "a" * 500
    document = (
        f'<testsuite><testcase name="x[{end}]"/><testcase name="y[{end}]"/></testsuite>'
    )
    parsed = parse_ci_attempt(document.encode())
    assert len(parsed.outcomes) == 2
    assert all(len(test_id) <= 160 for test_id in parsed.outcomes)


@pytest.mark.parametrize("source_element", ["testcase", "testsuite", "testsuites"])
def test_junit_file_identity_separates_rerun_results_without_exposing_paths(source_element):
    def report(filename, result):
        attrs = {element: "" for element in ("testsuites", "testsuite", "testcase")}
        attrs[source_element] = f' file="/private/{filename}"'
        return parse_ci_attempt((
            f'<testsuites{attrs["testsuites"]}><testsuite name="users"{attrs["testsuite"]}>'
            f'<testcase name="test_signup"{attrs["testcase"]}>{result}</testcase>'
            '</testsuite></testsuites>'
        ).encode())

    initial = report("test_alpha.py", "")
    unrelated = report("test_beta.py", "<skipped/>")
    same_source = report("test_alpha.py", "<failure/>")
    assert initial.outcomes.keys().isdisjoint(unrelated.outcomes)
    assert initial.outcomes.keys() == same_source.outcomes.keys()
    assert list(unrelated.outcomes.values()) == ["skipped"]
    for attempt in (initial, unrelated, same_source):
        serialized = attempt.model_dump_json()
        assert "private" not in serialized
        assert "test_alpha" not in serialized
        assert "test_beta" not in serialized


def test_distinct_files_in_same_junit_report_remain_stable_on_subset_rerun():
    def report(cases):
        return parse_ci_attempt(b'<testsuite name="users">' + cases + b'</testsuite>')

    a = b'<testcase name="test_signup" file="a.py"/>'
    b = b'<testcase name="test_signup" file="b.py"><failure/></testcase>'
    assert report(a + b).outcomes == report(b + a).outcomes == {
        **report(a).outcomes, **report(b).outcomes
    }
    with pytest.raises(ValueError, match="Duplicate JUnit"):
        report(a + a)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (b"<testsuite>", b'<testsuite name="Unnamed suite 0001">'),
        (b'<testsuite name="abc">', b'<testsuite name=" abc">'),
        (b'<testsuite name="abc">', b'<testsuite name="abc" file="users.py">'),
    ],
)
def test_distinct_raw_suites_do_not_collapse_to_one_sanitized_identity(first, second):
    one = parse_ci_attempt(first + b'<testcase name="login"/></testsuite>')
    two = parse_ci_attempt(second + b'<testcase name="login"><skipped/></testcase></testsuite>')
    assert one.outcomes.keys().isdisjoint(two.outcomes)


@pytest.mark.parametrize("field", ["name", "classname"])
def test_distinct_raw_case_names_remain_distinct_after_trimming(field):
    def attempt(space):
        attrs = {"name": "login", "classname": "users"}
        attrs[field] += space
        return parse_ci_attempt((
            f'<testsuite><testcase name="{attrs["name"]}" classname="{attrs["classname"]}"/>'
            '</testsuite>'
        ).encode())

    assert attempt("").outcomes.keys().isdisjoint(attempt(" ").outcomes)


def test_existing_unambiguous_fileless_case_retains_its_stable_id():
    report = b'<testsuite name="users"><testcase name="test_signup"/></testsuite>'
    assert parse_ci_attempt(report).outcomes == {
        "junit.users.test_signup.47947a21a0cac4af04d0042f": "passed"
    }


def test_oversized_padded_suite_names_cannot_amplify_id_generation_cost():
    padded = b" " * 512 + b"users"
    raw = b'<testsuite name="' + padded + b'"><testcase name="example"/></testsuite>'
    with pytest.raises(ValueError, match="suite names exceed"):
        parse_ci_attempt(raw)


@pytest.mark.parametrize("attribute", ["name", "package"])
def test_junit_report_scope_is_private_and_stable_across_partial_reruns(attribute):
    def attempt(scope, cases):
        return parse_ci_attempt((
            f'<testsuites {attribute}="{scope}" file="same.xml">'
            f'<testsuite name="checkout">{cases}</testsuite></testsuites>'
        ).encode())

    initial = attempt("private-chrome", '<testcase name="other"/><testcase name="view"/>')
    rerun = attempt("private-chrome", '<testcase name="view"><failure/></testcase>')
    unrelated = attempt("private-firefox", '<testcase name="view"><skipped/></testcase>')
    test_id, = rerun.outcomes
    assert initial.outcomes[test_id] == "passed"
    assert rerun.outcomes[test_id] == "failed"
    assert initial.outcomes.keys().isdisjoint(unrelated.outcomes)
    for parsed in (initial, rerun, unrelated):
        assert "private-" not in parsed.model_dump_json()


def test_junit_report_with_file_only_keeps_existing_mapping_identity():
    report = (
        b'<testsuites file="a.xml"><testsuite name="s">'
        b'<testcase name="x"/></testsuite></testsuites>'
    )
    assert parse_ci_attempt(report).outcomes == {"junit.s.x.2533e4496405357c734340b5": "passed"}
