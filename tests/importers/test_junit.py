from datetime import UTC, datetime
from hashlib import sha256

import pytest
from pydantic import ValidationError

import scopeproof_core.importers.junit as junit_module
from scopeproof_core.demo import build_demo_review
from scopeproof_core.importers.junit import (
    JUnitImportError,
    JUnitMappingDocument,
    JUnitMappingSelection,
    build_junit_evidence_import,
    parse_junit_artifact,
)
from scopeproof_core.reviews.lifecycle import new_review_state
from scopeproof_core.schemas.models import JUnitCaseStatus, ReviewBundle, ReviewState

HEAD_SHA = "a" * 40
SIMPLE_XML = b'<testsuite name="unit"><testcase name="test_export"/></testsuite>'
TWO_CASE_XML = (
    b'<testsuites tests="2" failures="1" errors="0" skipped="0">'
    b'<testsuite name="unit" tests="2" failures="1">'
    b'<testcase classname="tests.Widget" name="test_export"/>'
    b'<testcase name="test_error"><failure message="boom">secret body</failure></testcase>'
    b"</testsuite></testsuites>"
)


def exact_head_state() -> ReviewState:
    bundle = build_demo_review().model_copy(deep=True)
    old_head = bundle.review.head_sha
    bundle.review.head_sha = HEAD_SHA
    bundle.review.changed_file_inventory.head_sha = HEAD_SHA
    for candidate in bundle.evidence:
        candidate.commit_sha = HEAD_SHA
        candidate.permalink = candidate.permalink.replace(old_head, HEAD_SHA)
    bundle = ReviewBundle.model_validate(bundle.model_dump(mode="python"))
    return new_review_state(bundle)


def first_criterion_id(state: ReviewState) -> str:
    assert state.bundle is not None
    return state.bundle.criteria[0].criterion_id


def test_explicit_zero_is_a_validated_pass_caution_without_changing_older_records():
    from scopeproof_core.reviews.junit_audit import locate_junit_cases
    from tests.reporting.test_junit_correction import CASE1, CASE2, correction_state

    state = correction_state(
        b'<testsuite><testcase name="one" assertions="00"/>'
        b'<testcase name="two" assertions="0"><failure/></testcase></testsuite>'
    )
    payload = state.model_dump(mode="json")
    report, = payload["bundle"]["junit_evidence_imports"]
    first, failed, missing = report["test_cases"]
    assert first["zero_assertions_reported"] is True
    assert "zero_assertions_reported" not in failed and "zero_assertions_reported" not in missing
    failed["zero_assertions_reported"] = True
    with pytest.raises(ValidationError, match="passing case"):
        ReviewState.model_validate(payload)
    failed.pop("zero_assertions_reported")
    first["zero_assertions_reported"] = "true"
    with pytest.raises(ValidationError):
        ReviewState.model_validate(payload)
    first["zero_assertions_reported"] = True
    warnings = report.pop("parser_warnings")
    with pytest.raises(ValidationError, match="assertion warning"):
        ReviewState.model_validate(payload)
    report["parser_warnings"] = warnings
    first.pop("zero_assertions_reported")
    legacy = ReviewState.model_validate(payload)
    assert legacy.model_dump(mode="json") == payload
    cases = locate_junit_cases(legacy.bundle, (CASE1, CASE2))
    assert cases[CASE1][0].report_check == "Report includes a zero-assertion pass · Case unknown"
    assert not cases[CASE2][0].report_check


def test_parser_returns_sanitized_cases_and_computed_totals() -> None:
    parsed = parse_junit_artifact(TWO_CASE_XML)

    assert parsed.artifact_sha256 == sha256(TWO_CASE_XML).hexdigest()
    assert parsed.totals.model_dump() == {
        "total": 2,
        "passed": 1,
        "failures": 1,
        "errors": 0,
        "skipped": 0,
    }
    assert [suite.suite_id for suite in parsed.suites] == ["suite-0001"]
    assert [item.test_case_id for item in parsed.suites[0].test_cases] == [
        "suite-0001-case-0001",
        "suite-0001-case-0002",
    ]
    assert parsed.suites[0].test_cases[1].status is JUnitCaseStatus.FAILURE
    serialized = parsed.model_dump_json()
    assert "secret body" not in serialized
    assert "boom" not in serialized


@pytest.mark.parametrize(
    ("namespace", "attribute"),
    [
        (b"", b'status="failed"'),
        (b"", b'result="failure"'),
        (b"", b'success="false"'),
        (b"", b'verdict="failed"'),
        (b' xmlns:x="urn:test"', b'x:status="failed"'),
    ],
)
def test_parser_rejects_unsupported_outcome_attributes(namespace: bytes, attribute: bytes) -> None:
    xml = (
        b'<testsuite name="unit"'
        + namespace
        + b'><testcase name="case" '
        + attribute
        + b"/></testsuite>"
    )
    with pytest.raises(
        JUnitImportError, match=r"unsupported outcome attribute|namespaces are unsupported"
    ):
        parse_junit_artifact(xml)


@pytest.mark.parametrize("xml", [
    b'<testsuite><testcase name="x">FAILED private</testcase></testsuite>',
    b'<testsuite><testcase name="x"><![CDATA[<skipped/> private]]></testcase></testsuite>',
    b'<testsuite><testcase name="x"><system-out/>ERROR private</testcase></testsuite>',
    b'<testsuite><testcase name="x"><properties>FAILED private</properties></testcase></testsuite>',
    b'<testsuite><testcase name="x"><properties><property name="build" value="1"/>'
    b'ERROR private</properties></testcase></testsuite>',
    b'<testsuite>private<testcase name="x"/></testsuite>',
    b'<testsuite><testcase name="x"/>private</testsuite>',
    b'<testsuites><testsuite><testcase name="x"/></testsuite>private</testsuites>',
])
def test_unstructured_outcome_text_never_defaults_to_passed(xml):
    from functools import partial

    from scopeproof_core.importers.ci_attempt import parse_ci_attempt, prepare_junit_report

    for parse in (
        parse_junit_artifact, parse_ci_attempt, prepare_junit_report,
        partial(prepare_junit_report, opaque_ids=True),
    ):
        with pytest.raises(JUnitImportError, match="unexpected text") as error:
            parse(xml)
        assert "private" not in str(error.value)


def test_pretty_printed_results_keep_marker_outcomes_and_discard_diagnostics():
    parsed = parse_junit_artifact(
        b'<testsuites>\n  <testsuite>\r\n'
        b'  <testcase name="ok">\n    <properties>\n'
        b'      <property name="build">private</property>\n    </properties>\n'
        b'    <system-out>private</system-out>\n</testcase>\n'
        b'  <testcase name="no">\n<failure>private</failure>\n</testcase>\n'
        b'  <testcase name="later"><skipped>private</skipped></testcase>\n'
        b'  <testcase name="broken"><error>private</error></testcase>\n'
        b'  </testsuite>\n</testsuites>'
    )
    assert parsed.totals.model_dump() == {
        "total": 4, "passed": 1, "failures": 1, "errors": 1, "skipped": 1,
    }
    assert "private" not in parsed.model_dump_json()


def test_parser_rejects_namespaced_suite_count_attribute() -> None:
    xml = (
        b'<testsuite xmlns:x="urn:test" name="s" x:failures="1">'
        b'<testcase name="t"/></testsuite>'
    )
    with pytest.raises(JUnitImportError, match="namespaces are unsupported"):
        parse_junit_artifact(xml)


def test_parser_rejects_unsupported_suite_outcome_attribute() -> None:
    xml = b'<testsuite name="s" success="false"><testcase name="t"/></testsuite>'
    with pytest.raises(JUnitImportError, match="unsupported attribute"):
        parse_junit_artifact(xml)


def test_parser_discards_output_and_properties_with_one_bounded_warning() -> None:
    secret = "SENTINEL-OUTPUT-DO-NOT-PERSIST"
    xml = (
        '<testsuite name="unit"><properties><property name="token" value="hidden"/>'
        f'</properties><testcase name="safe"/><system-out>{secret}</system-out>'
        "<system-err>also hidden</system-err></testsuite>"
    ).encode()

    parsed = parse_junit_artifact(xml)

    assert parsed.parser_warnings == [
        "JUnit properties and output content were discarded during import."
    ]
    assert secret not in parsed.model_dump_json()
    assert "hidden" not in parsed.model_dump_json()


@pytest.mark.parametrize(
    "xml",
    [
        (
            b'<testsuites><properties><testcase name="hidden"><failure/></testcase>'
            b'</properties><testsuite name="visible"><testcase name="pass"/>'
            b"</testsuite></testsuites>"
        ),
        (
            b'<testsuite name="visible"><properties><testsuite name="hidden">'
            b'<testcase name="failure"><failure/></testcase></testsuite></properties>'
            b'<testcase name="pass"/></testsuite>'
        ),
        (
            b'<testsuite name="visible"><testcase name="pass"><system-out>'
            b'<testcase name="hidden"><failure/></testcase></system-out></testcase>'
            b"</testsuite>"
        ),
    ],
)
def test_parser_rejects_structural_results_hidden_inside_discarded_wrappers(
    xml: bytes,
) -> None:
    with pytest.raises(JUnitImportError, match="unsupported structure"):
        parse_junit_artifact(xml)


def test_parser_redacts_path_and_url_like_names_before_persistence() -> None:
    xml = (
        b'<testsuite name="https://ci.example.test/jobs/42">'
        b'<testcase classname="/workspace/tests/test_export.py" '
        b'name="C:\\agent\\tests\\test_export.py"/></testsuite>'
    )

    parsed = parse_junit_artifact(xml)

    suite = parsed.suites[0]
    case = suite.test_cases[0]
    assert suite.suite_name == "Redacted suite name 0001"
    assert case.suite_name == "Redacted suite name 0001"
    assert case.class_name == "Redacted class name"
    assert case.test_name == "Redacted test name 0001"
    assert parsed.parser_warnings == ["Path- or URL-like JUnit names were redacted during import."]
    serialized = parsed.model_dump_json()
    assert "ci.example.test" not in serialized
    assert "workspace" not in serialized
    assert "agent" not in serialized


@pytest.mark.parametrize(
    "unsafe_name",
    [
        "mailto:secret@example.test",
        "data:,TOP-SECRET",
        "urn:example:private",
        "C:relative-secret.xml",
        "case for mailto:secret@example.test",
        "artifact C:relative-secret.xml",
    ],
)
def test_parser_redacts_scheme_like_names(unsafe_name: str) -> None:
    parsed = parse_junit_artifact(
        f'<testsuite name="unit"><testcase name="{unsafe_name}"/></testsuite>'.encode()
    )

    assert parsed.suites[0].test_cases[0].test_name == "Redacted test name 0001"
    assert unsafe_name not in parsed.model_dump_json()


@pytest.mark.parametrize("opaque", [False, True])
def test_assertion_totals_match_individual_cases_without_changing_outcomes(opaque):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt, prepare_junit_report

    xml = (
        b'<testsuites assertions="5"><testsuite name="one" assertions="2">'
        b'<testcase name="a" assertions="2"/><testcase name="b" assertions="0"/>'
        b'</testsuite><testsuite name="two" assertions="3">'
        b'<testcase name="c" assertions="3"><failure/></testcase>'
        b'<testcase name="d" assertions="0"><skipped/></testcase>'
        b'</testsuite></testsuites>'
    )
    parsed = parse_junit_artifact(xml)
    assert (parsed.totals.passed, parsed.totals.failures, parsed.totals.skipped) == (2, 1, 1)
    report = prepare_junit_report(xml, opaque_ids=opaque)
    assert report.count('assertions="0"') == 1 and report.count("assertions=") == 1
    preview = parse_ci_attempt(report.encode())
    assert list(preview.outcomes.values()) == ["passed", "passed", "failed", "skipped"]
    assert any("zero assertions" in w for w in preview.warnings)


@pytest.mark.parametrize(("root", "suite", "case"), [
    ("0", "1", "1"), ("1", "0", "1"), (None, "2", "1"), ("1", None, "0"),
    ("0", "0", None), ("0", None, None), ("1", "1", "-1"), ("1.0", "1", "1"),
    ("1", "1", "1_0"), ("1", "one", "1"), ("1", "1", "0" * 5000),
])
def test_unreconciled_assertion_totals_cannot_be_stripped_during_preparation(root, suite, case):
    from scopeproof_core.importers.ci_attempt import prepare_junit_report

    def attribute(value):
        return f' assertions="{value}"' if value is not None else ""

    xml = (
        f'<testsuites{attribute(root)}><testsuite{attribute(suite)}>'
        f'<testcase name="privateCase"{attribute(case)}/></testsuite></testsuites>'
    ).encode()
    for operation in (parse_junit_artifact, prepare_junit_report):
        with pytest.raises(JUnitImportError, match="assertion") as exc:
            operation(xml)
        assert "privateCase" not in str(exc.value)


def test_parser_reports_declared_count_mismatches_without_trusting_them() -> None:
    parsed = parse_junit_artifact(
        b'<testsuite name="unit" tests="99" failures="4" errors="0" skipped="0">'
        b'<testcase name="safe"/></testsuite>'
    )

    assert parsed.totals.total == 1
    assert parsed.totals.passed == 1
    assert parsed.parser_warnings == [
        "Declared JUnit counts differed from the sanitized observed results."
    ]


@pytest.mark.parametrize("declared_suite_count", [1, 2])
def test_parser_rejects_invalid_root_counts_regardless_of_suite_mismatch(
    declared_suite_count: int,
) -> None:
    artifact = (
        '<testsuites tests="-1">'
        f'<testsuite name="unit" tests="{declared_suite_count}">'
        '<testcase name="safe"/></testsuite></testsuites>'
    ).encode()

    with pytest.raises(JUnitImportError, match="declared counts must be non-negative integers"):
        parse_junit_artifact(artifact)


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        (b'<?xml version="1.0" encoding="ISO-8859-1"?><testsuite name="x"/>', "UTF-8"),
        (b'<!DOCTYPE testsuite><testsuite name="x"/>', "forbidden XML construct"),
        (
            b'<!DOCTYPE testsuite [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b'<testsuite name="x"><testcase name="&xxe;"/></testsuite>',
            "forbidden XML construct",
        ),
        (b'<?xml-stylesheet href="https://example.test/x"?><testsuite name="x"/>', "processing"),
        (
            b'<testsuite xmlns:xi="http://www.w3.org/2001/XInclude" name="x">'
            b'<xi:include href="file:///etc/passwd"/></testsuite>',
            "XInclude",
        ),
        (b"<root/>", "root"),
        (b'<testsuites><testcase name="outside"/></testsuites>', "direct testsuite"),
        (
            b'<testsuite name="outer"><testsuite name="nested">'
            b'<testcase name="x"/></testsuite></testsuite>',
            "(?i)nested",
        ),
        (b'<testsuite name="x"><testcase/></testsuite>', "test name"),
        (
            b'<testsuite name="x"><testcase name="ambiguous"><failure/><error/>'
            b"</testcase></testsuite>",
            "multiple result",
        ),
        (b'<testsuite name="x">', "malformed"),
    ],
)
def test_parser_rejects_unsafe_or_ambiguous_xml_without_leaking_input(
    xml: bytes, message: str
) -> None:
    with pytest.raises(JUnitImportError, match=message) as exc_info:
        parse_junit_artifact(xml)

    assert "file:///etc/passwd" not in str(exc_info.value)
    assert "example.test" not in str(exc_info.value)


def test_parser_rejects_non_bytes_invalid_utf8_and_blank_input() -> None:
    with pytest.raises(TypeError, match="bytes"):
        parse_junit_artifact("<testsuite/>")  # type: ignore[arg-type]
    with pytest.raises(JUnitImportError, match="UTF-8"):
        parse_junit_artifact(b"\xff\xfe")
    with pytest.raises(JUnitImportError, match="empty"):
        parse_junit_artifact(b"")


def test_parser_enforces_byte_suite_case_and_element_budgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(junit_module, "MAX_JUNIT_BYTES", len(SIMPLE_XML) - 1)
    with pytest.raises(JUnitImportError, match="byte limit"):
        parse_junit_artifact(SIMPLE_XML)

    monkeypatch.setattr(junit_module, "MAX_JUNIT_BYTES", 1_048_576)
    monkeypatch.setattr(junit_module, "MAX_JUNIT_SUITES", 1)
    with pytest.raises(JUnitImportError, match="suite limit"):
        parse_junit_artifact(b'<testsuites><testsuite name="a"/><testsuite name="b"/></testsuites>')

    monkeypatch.setattr(junit_module, "MAX_JUNIT_CASES", 1)
    with pytest.raises(JUnitImportError, match="test-case limit"):
        parse_junit_artifact(
            b'<testsuite name="a"><testcase name="one"/><testcase name="two"/></testsuite>'
        )

    monkeypatch.setattr(junit_module, "MAX_JUNIT_CASES", 5_000)
    monkeypatch.setattr(junit_module, "MAX_JUNIT_ELEMENTS", 2)
    with pytest.raises(JUnitImportError, match="element limit"):
        parse_junit_artifact(
            b'<testsuite name="a"><testcase name="one"><skipped/></testcase></testsuite>'
        )


def test_mapping_selection_is_strict_and_non_blank() -> None:
    selection = JUnitMappingSelection(scope_id="suite-0001", criterion_id="AC-01")
    assert selection.scope_id == "suite-0001"
    with pytest.raises(ValidationError):
        JUnitMappingSelection.model_validate(
            {"scope_id": "suite-0001", "criterion_id": "AC-01", "extra": True}
        )
    with pytest.raises(ValidationError, match="non-whitespace"):
        JUnitMappingSelection(scope_id="suite-0001", criterion_id=" ")


def test_mapping_document_requires_exact_artifact_digest() -> None:
    payload = {
        "schema_version": "junit-mapping-v1",
        "selections": [{"scope_id": "suite-0001", "criterion_id": "AC-01"}],
    }

    with pytest.raises(ValidationError, match="artifact_sha256"):
        JUnitMappingDocument.model_validate(payload)

    document = JUnitMappingDocument.model_validate({**payload, "artifact_sha256": "a" * 64})
    assert document.artifact_sha256 == "a" * 64


def test_mapping_document_requires_explicit_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        JUnitMappingDocument.model_validate(
            {
                "artifact_sha256": "a" * 64,
                "selections": [{"scope_id": "suite-0001", "criterion_id": "AC-01"}],
            }
        )


def test_builder_expands_explicit_suite_mapping_and_binds_review() -> None:
    state = exact_head_state()
    criterion_id = first_criterion_id(state)

    record = build_junit_evidence_import(
        state,
        TWO_CASE_XML,
        [JUnitMappingSelection(scope_id="suite-0001", criterion_id=criterion_id)],
        importer=" QA owner ",
        limitations=[" Browser lane not supplied. "],
        imported_at=datetime(2026, 8, 20, tzinfo=UTC),
        import_id="import-001",
    )

    assert record.artifact_sha256 == sha256(TWO_CASE_XML).hexdigest()
    assert record.criterion_mappings[0].test_case_ids == [
        "suite-0001-case-0001",
        "suite-0001-case-0002",
    ]
    assert record.repository == state.review.repository
    assert record.pr_number == state.review.pr_number
    assert record.head_sha == state.review.head_sha
    assert record.criteria_revision_number == state.criteria_revision.number
    assert record.imported_by == "QA owner"
    assert record.limitations[-1] == "Browser lane not supplied."
    assert all(
        "did not execute" in item or "not" in item.lower() for item in record.limitations[:3]
    )


def test_builder_expands_case_mapping_and_canonicalizes_duplicate_pairs() -> None:
    state = exact_head_state()
    criterion_id = first_criterion_id(state)
    selection = JUnitMappingSelection(scope_id="suite-0001-case-0002", criterion_id=criterion_id)

    record = build_junit_evidence_import(
        state,
        TWO_CASE_XML,
        [selection, selection],
        importer="QA",
    )

    assert record.criterion_mappings[0].test_case_ids == ["suite-0001-case-0002"]


def test_builder_rejects_one_case_mapped_to_multiple_criteria() -> None:
    state = exact_head_state()
    assert state.bundle is not None
    first, second = state.bundle.criteria[:2]

    with pytest.raises(JUnitImportError, match="multiple criteria"):
        build_junit_evidence_import(
            state,
            SIMPLE_XML,
            [
                JUnitMappingSelection(scope_id="suite-0001", criterion_id=first.criterion_id),
                JUnitMappingSelection(
                    scope_id="suite-0001-case-0001",
                    criterion_id=second.criterion_id,
                ),
            ],
            importer="QA",
        )


def test_builder_bounds_envelope_validation_errors_without_echoing_input() -> None:
    state = exact_head_state()
    secret = "SECRET-CREDENTIAL-" + "x" * 280

    with pytest.raises(JUnitImportError, match="metadata is invalid") as exc_info:
        build_junit_evidence_import(
            state,
            SIMPLE_XML,
            [
                JUnitMappingSelection(
                    scope_id="suite-0001",
                    criterion_id=first_criterion_id(state),
                )
            ],
            importer=secret,
        )

    assert secret not in str(exc_info.value)
    assert "SECRET-CREDENTIAL" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("selections", "importer", "message"),
    [
        ([], "QA", "explicit mapping"),
        (
            [JUnitMappingSelection(scope_id="suite-9999", criterion_id="AC-01")],
            "QA",
            "unknown mapping scope",
        ),
        (
            [JUnitMappingSelection(scope_id="suite-0001", criterion_id="AC-UNKNOWN")],
            "QA",
            "unknown criterion",
        ),
        ([JUnitMappingSelection(scope_id="suite-0001", criterion_id="AC-01")], " ", "importer"),
    ],
)
def test_builder_rejects_missing_or_invalid_human_mapping(
    selections: list[JUnitMappingSelection], importer: str, message: str
) -> None:
    state = exact_head_state()
    if selections and selections[0].criterion_id == "AC-01":
        selections = [
            selection.model_copy(update={"criterion_id": first_criterion_id(state)})
            for selection in selections
        ]

    with pytest.raises((JUnitImportError, ValueError), match=message):
        build_junit_evidence_import(
            state,
            SIMPLE_XML,
            selections,
            importer=importer,
        )


def test_builder_requires_active_confirmed_exact_head_review() -> None:
    state = exact_head_state()
    criterion_id = first_criterion_id(state)
    mapping = [JUnitMappingSelection(scope_id="suite-0001", criterion_id=criterion_id)]

    no_bundle = state.model_copy(update={"bundle": None})
    with pytest.raises(ValueError, match="active analysis"):
        build_junit_evidence_import(no_bundle, SIMPLE_XML, mapping, importer="QA")

    non_exact = state.model_copy(deep=True)
    old_head = non_exact.review.head_sha
    non_exact.review.head_sha = "constructed-head"
    non_exact.review.changed_file_inventory.head_sha = "constructed-head"
    assert non_exact.bundle is not None
    non_exact.bundle.review.head_sha = "constructed-head"
    non_exact.bundle.review.changed_file_inventory.head_sha = "constructed-head"
    for candidate in non_exact.bundle.evidence:
        candidate.commit_sha = "constructed-head"
        candidate.permalink = candidate.permalink.replace(old_head, "constructed-head")
    with pytest.raises(ValueError, match="exact 40-character"):
        build_junit_evidence_import(non_exact, SIMPLE_XML, mapping, importer="QA")


def test_builder_rejects_blank_limitations_without_exposing_artifact() -> None:
    state = exact_head_state()
    mapping = [JUnitMappingSelection(scope_id="suite-0001", criterion_id=first_criterion_id(state))]
    with pytest.raises(ValueError, match="limitations"):
        build_junit_evidence_import(
            state,
            SIMPLE_XML,
            mapping,
            importer="QA",
            limitations=[""],
        )


def test_builder_rejects_overlong_limitations_without_exposing_artifact() -> None:
    state = exact_head_state()
    mapping = [JUnitMappingSelection(scope_id="suite-0001", criterion_id=first_criterion_id(state))]

    with pytest.raises(JUnitImportError, match="metadata is invalid"):
        build_junit_evidence_import(
            state,
            SIMPLE_XML,
            mapping,
            importer="QA",
            limitations=["x" * 1_001],
        )

    assert state.bundle is not None
    assert state.bundle.junit_evidence_imports == []


def test_builder_rejects_review_at_aggregate_import_cap() -> None:
    state = exact_head_state()
    mapping = [JUnitMappingSelection(scope_id="suite-0001", criterion_id=first_criterion_id(state))]
    record = build_junit_evidence_import(
        state,
        SIMPLE_XML,
        mapping,
        importer="QA",
        imported_at=datetime(2026, 8, 20, tzinfo=UTC),
        import_id="import-template",
    )
    assert state.bundle is not None
    state.bundle.junit_evidence_imports = [
        record.model_copy(
            update={
                "import_id": f"import-{index + 1:03d}",
                "artifact_sha256": f"{index + 1:064x}",
            }
        )
        for index in range(20)
    ]
    capped = ReviewState.model_validate(state.model_dump(mode="python"))

    with pytest.raises(JUnitImportError, match="maximum number"):
        build_junit_evidence_import(
            capped,
            SIMPLE_XML,
            mapping,
            importer="QA",
        )

    assert capped.bundle is not None
    assert len(capped.bundle.junit_evidence_imports) == 20
