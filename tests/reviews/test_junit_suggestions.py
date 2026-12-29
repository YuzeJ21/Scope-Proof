"""Constructed checks for local, non-evidentiary JUnit suggestions."""

import pytest

from scopeproof_core.reviews.junit_suggestions import suggest_requirements
from tests.ci_comparison_fixture import ci_comparison_inputs


def case(name):
    return f"junit.orders.{name}." + "a" * 24


def declaration_review(*, shared=False, script=None, extra_file=None):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_related_source import changed

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "b" * 40
    snapshot.files = [
        changed("tests/test_orders.py", "def test_category_filter():",
                "    assert category_filter('A') == 1"),
        changed("tests/test_admin.py", "async def test_category_filter():",
                "    assert hidden_admin_marker()"),
        changed("src/example.py", "def test_category_filter():"),
    ]
    if script:
        snapshot.files = [changed("ui/export.spec.ts", script)]
    if extra_file:
        snapshot.files.append(extra_file)
    text = "Check category filter in the export"
    criteria = [{"criterion_id": "AC-01", "text": text}]
    if shared:
        criteria.append({"criterion_id": "AC-02", "text": "Check category filter selection"})
    return new_review_state(build_review(snapshot, {
        "source_text": "\n".join(c["text"] for c in criteria), "criteria": criteria,
    }))


@pytest.mark.parametrize("marker", [
    "it", "fit", "test.only", "test.skip", "it.todo", "test.fixme", "xit",
    "test.concurrent", "it.concurrent.only", "test.concurrent.skip",
    "test.fails", "test.failing", "it.skip.failing", "test.only.failing",
    "test.fail", "test.fail.only",
])
def test_script_title_match_keeps_the_static_marker(marker):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations
    from scopeproof_core.reviews.related_source import script_test_registration

    state = declaration_review(script=f"{marker}('category filter', handler)")
    bundle = state.bundle
    original = state.model_dump_json()
    attempt = parse_ci_attempt(
        b'<testsuite><testcase name="category filter"/>'
        b'<testcase name="category_filter"/></testsuite>'
    )
    tests = list(attempt.outcomes)
    found = saved_test_declarations(bundle, tests, name_sha256=attempt.junit_name_sha256)
    assert list(found) == [tests[0]]
    item, = found[tests[0]]
    assert script_test_registration(item) == ("category filter", marker)
    # After closing the report both IDs have only the normalized label.
    assert list(saved_test_declarations(bundle, tests)) == tests
    assert state.model_dump_json() == original


@pytest.mark.parametrize("line", [
    "describe('category filter', suite);",
    "describe . skip('category filter', suite);",
    "describe.only('category filter', suite);",
    "test.describe('category filter', suite);",
    "test.describe.skip('category filter', suite);",
    "test.describe.parallel.only('category filter', suite);",
    "xdescribe('category filter', suite);",
    "test.skip(`category filter ${role}`, handler);",
    "test.fail(condition, 'category filter');",
    "test.failing.each(values)('category filter', handler);",
    "test.each(values)('category filter', handler);",
    "it.concurrent.each([[1]])('category filter', handler);",
    "test.skip.each(rows)('category filter', handler);",
    "xtest.each(rows)('category filter', handler);",
    "it.concurrent('category filter' + role, handler);",
    "test.failsIf(condition)('category filter', handler);",
    "test('category filter' + suffix, run);",
    "test.skip('category filter' + suffix, run);",
    "it.fails(prefix + 'category filter', handler);",
    "it(`category filter ${role}`, run);",
    "// it('category filter', run);",
    "const message = 'category filter';",
])
def test_noncase_script_lines_never_supply_a_declaration(line):
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations

    bundle = declaration_review(script=line).bundle
    assert bundle.evidence
    assert not saved_test_declarations(bundle, [case("category_filter")])


def test_saved_javascript_label_keeps_both_source_titles_until_report_is_supplied():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations
    from tests.reviews.test_related_source import changed

    bundle = declaration_review(
        script="test.skip('category filter', handler)",
        extra_file=changed("ui/export.test.js", "it('category_filter', handler)"),
    ).bundle
    report = parse_ci_attempt(b'<testsuite><testcase name="category_filter"/></testsuite>')
    test, = report.outcomes
    saved = saved_test_declarations(bundle, [test])
    assert {item.file_path for item in saved[test]} == {"ui/export.spec.ts", "ui/export.test.js"}
    fresh = saved_test_declarations(bundle, [test], name_sha256=report.junit_name_sha256)
    item, = fresh[test]
    assert item.file_path == "ui/export.test.js"


@pytest.mark.parametrize(("name", "expected"), [
    ("test_scenario[category_filter]", None),
    ("test_decode[csv_header]", None),
    ("batch[csv_header]", None),
    ("checkInvoice[category_filter]", None),
    ("filter[category]", None),
    ("category_filter[guest]", "AC-01"),
    ("category_filter[not_applied]", None),
    ("category_filter[csv_header]", None),
    ("test_category_filter[guest]", "AC-01"),
    ("test_not_category_filter[example.csv_header]", None),
    ("test_category_filter[not_applied]", None),
    ("test_category_filter[1.0]", "AC-01"),
    ("test_category_filter[csv_header]", None),
    ("test_csv_header[" + "a" * 125 + ".category_filter]", None),
])
def test_parameter_text_alone_cannot_suggest_a_requirement(name, expected):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    attempt = parse_ci_attempt(f'<testsuite><testcase name="{name}"/></testsuite>'.encode())
    test, = attempt.outcomes
    result = review_suggestions(bundle, [test], variants=attempt.junit_variants)[test]
    if expected:
        assert result.hint.criterion_id == expected and result.hint.words == ("category", "filter")
    else:
        assert result.hint is None
        assert "parameter" in result.reason.lower() or "negation" in result.reason.lower()


def test_case_parameters_preserve_contradictions_and_cannot_train_on_unrelated_values():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Category filter returns HTTP 200"
    attempt = parse_ci_attempt(
        b'<testsuite name="orders"><testcase name="test_category_filter[http_403]"/>'
        b'<testcase name="test_run[tenant_grant]"/>'
        b'<testcase name="test_tenant_grant[1.2]"/></testsuite>'
    )
    contradiction, parameter, function = attempt.outcomes
    saved = {"AC-02": [case("tenant_grant_guest"), case("tenant_grant_staff")]}
    result = review_suggestions(
        bundle, list(attempt.outcomes), saved=saved, variants=attempt.junit_variants,
    )
    assert not result[contradiction].hint and "HTTP status" in result[contradiction].reason
    assert not result[parameter].hint
    assert result[function].hint.criterion_id == "AC-02"
    assert result[function].hint.words == ("grant", "tenant")


@pytest.mark.parametrize(("line", "marker"), [
    ('@pytest.mark.xfail(reason="conditional")', "pytest.mark.xfail"),
    ("@pytest.mark.skip", "pytest.mark.skip"),
    ("@pytest.mark.skipif(not has_db(), reason='(offline)')", "pytest.mark.skipif"),
    ("@pytest.mark.xfail(raises=(KeyError, ValueError))", "pytest.mark.xfail"),
    ("@unittest.skipIf(os.getenv('CI'), 'later')  # temporary", "unittest.skipIf"),
    ("@unittest.skipUnless(sys.version_info >= (3, 12), 'upgrade')", "unittest.skipUnless"),
    ("@pytest.mark.skipif(enabled()) or other()", None),
    ("@pytest.mark.skipif(enabled())(other)", None),
    ("@pytest.mark.skipif(enabled()).other()", None),
    ("@pytest.mark.skipif(enabled(])", None),
    ("@pytest.mark.xfail(reason='missing)", None),
    ("@pytest.mark.skipif(not supported, reason='unsupported')", "pytest.mark.skipif"),
    ("@unittest.expectedFailure  # inspect", "unittest.expectedFailure"),
    ("@unittest.skip('later')", "unittest.skip"),
    ("@unittest.skipIf(unavailable, 'later')", "unittest.skipIf"),
    ("@unittest.skipUnless(available, 'later')", "unittest.skipUnless"),
    ("# @pytest.mark.xfail", None),
    ('example = "@pytest.mark.skip"', None),
    ("@pytest.mark.xfailure", None),
    ("@pytest.mark.skipif(", None),
    ("@custom.xfail", None),
    ("@unittest.expectedFailure or unrelated", None),
])
def test_python_test_marker_requires_an_adjacent_matching_saved_declaration(line, marker):
    from scopeproof_core.reviews.related_source import cited_test_declarations, python_test_marker
    from tests.reviews.test_related_source import changed

    header = "    async def test_category_filter():"
    test = changed("tests/test_scoped.py", "    " + line, header, "        pass")
    state = declaration_review(extra_file=test)
    before = state.model_dump_json()
    hits = cited_test_declarations(state.bundle)["test_category_filter"]
    item, = [h for h in hits if h.file_path == test.path]
    assert python_test_marker(item) == marker
    for context in (None, header, header + "\n" + line, line + "\n" + header,
                    line + "\n    def test_another():\n" + header,
                    "    " + line + "\n" + header + "\n" + header):
        assert python_test_marker(item.model_copy(update={"context_excerpt": context})) is None
    assert python_test_marker(item.model_copy(update={"line_start": 1, "line_end": 1})) is None
    assert state.model_dump_json() == before


def test_uploaded_parameter_cases_reach_only_matching_python_declarations():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations

    state = declaration_review()
    before = state.model_dump_json()
    attempt = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="test_category_filter[guest]"/>'
        b'<testcase name="test_category_filter[role.a-0]"><failure/></testcase>'
        b'<testcase name="test_category_filter[guest]" file="private-module"/>'
        b'<testcase name="test_category_filter[admin]" classname="Different"/>'
        b'<testcase name="test_category_filter(guest)"/>'
        b'<testcase name="test_category_filter[staff] tail"/>'
        b'<testcase name="test_category_filter[]"/>'
        b'<testcase name="test_category_filter[a][b]"/>'
        b'<testcase name="module.test_category_filter[guest]"/></testsuite>'
    )
    ids = list(attempt.outcomes)
    variants = attempt.junit_variants
    assert list(variants) == ids[:4]
    assert attempt.junit_uncertain_parameters == frozenset(ids[5:])
    assert "junit_uncertain_parameters" not in attempt.model_dump_json()
    assert "junit_uncertain_parameters" not in repr(attempt)
    one, two, three, four = variants.values()
    assert one.group_sha256 == two.group_sha256
    assert one.suffix_length != two.suffix_length
    assert len({group.group_sha256 for group in (one, three, four)}) == 3
    assert len({group.function_sha256 for group in variants.values()}) == 1
    for private in ("private-module", "junit_variants", one.group_sha256, one.function_sha256):
        assert private not in attempt.model_dump_json() and private not in repr(attempt)
    found = saved_test_declarations(
        state.bundle, ids, name_sha256=attempt.junit_name_sha256, variants=variants,
    )
    assert list(found) == ids[:4]
    assert all(len(hits) == 2 and hits == found[ids[0]] for hits in found.values())
    assert not saved_test_declarations(state.bundle, ids)
    assert not saved_test_declarations(state.bundle, ids, name_sha256={}, variants=variants)
    assert state.model_dump_json() == before and not attempt.suggested_mappings


def test_bracketed_labels_cannot_create_an_inferred_function_or_case_group():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.ci_preparation import parameter_case_groups
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations
    from tests.reviews.test_related_source import changed

    state = declaration_review(extra_file=changed(
        "ui/export.test.js", "it('category_filter[staff]', handler)",
        "it('category_filter', handler)",
    ))
    report = parse_ci_attempt(
        b'<testsuite><testcase name="category_filter[staff]"/>'
        b'<testcase name="category_filter[guest]"><failure/></testcase></testsuite>'
    )
    staff, guest = report.outcomes
    assert list(report.outcomes.values()) == ["passed", "failed"]
    assert not parameter_case_groups([report]) and not report.suggested_mappings
    hits = saved_test_declarations(
        state.bundle, [staff, guest], name_sha256=report.junit_name_sha256,
        variants=report.junit_variants,
    )
    assert list(hits) == [staff] and hits[staff][0].file_path == "ui/export.test.js"
    assert "junit_variants" not in report.model_dump_json()


def test_parameter_lookup_respects_exact_literal_titles_and_does_not_guess_saved_names():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations
    from tests.reviews.test_related_source import changed

    state = declaration_review(extra_file=changed(
        "ui/export.test.js", "it('test_category_filter[staff]', handler)",
        "it('test_category_filter', handler)",
    ))
    attempt = parse_ci_attempt(
        b'<testsuite><testcase name="test_category_filter[staff]"/>'
        b'<testcase name="test_category_filter[guest]"/></testsuite>'
    )
    staff, guest = attempt.outcomes
    found = saved_test_declarations(
        state.bundle, [staff, guest], name_sha256=attempt.junit_name_sha256,
        variants=attempt.junit_variants,
    )
    assert [hit.file_path for hit in found[staff]] == ["ui/export.test.js"]
    assert [hit.file_path for hit in found[guest]] == [
        "tests/test_admin.py", "tests/test_orders.py",
    ]
    state.bundle.review.criteria_confirmed = False
    assert not saved_test_declarations(
        state.bundle, [staff, guest], name_sha256=attempt.junit_name_sha256,
        variants=attempt.junit_variants,
    )


def test_fresh_junit_names_disambiguate_normalized_and_suffix_aliases():
    from hashlib import sha256

    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations

    bundle = declaration_review().bundle
    attempt = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="test category filter"/>'
        b'<testcase name="other.test_category_filter"/>'
        b'<testcase name="test_category_filter"><failure/></testcase></testsuite>'
    )
    tests = list(attempt.outcomes)
    assert len(tests) == 3
    digest = sha256(b"test_category_filter").hexdigest()
    assert attempt.junit_name_sha256[tests[2]] == digest
    assert digest not in attempt.model_dump_json() and digest not in repr(attempt)
    assert "test category filter" not in attempt.model_dump_json()
    assert "junit_name_sha256" not in attempt.model_dump()
    found = saved_test_declarations(bundle, tests, name_sha256=attempt.junit_name_sha256)
    assert list(found) == [tests[2]]
    assert not saved_test_declarations(bundle, tests, name_sha256={})
    assert not attempt.suggested_mappings


def _go_review(*files):
    from scopeproof_core.demo import build_review, load_demo_snapshot
    from scopeproof_core.reviews.lifecycle import new_review_state

    snapshot = load_demo_snapshot()
    snapshot.head_sha = "c" * 40
    snapshot.files = list(files)
    text = "Check category filter"
    return new_review_state(build_review(snapshot, {
        "source_text": text, "criteria": [{"criterion_id": "AC-01", "text": text}],
    }))


@pytest.mark.parametrize("preceding", [[], ["package orders"]])
@pytest.mark.parametrize("following,marker", [
    ('\tt.Skip("private reason")', "t.Skip"),
    ('    t.Skipf("private %s", msg)', "t.Skipf"),
    ("    if testing.Short() { t.SkipNow() }", "t.SkipNow"),
    ("    // t.SkipNow()", None), ("    logger.SkipNow()", None),
    ('    msg := "t.SkipNow()"', None), ("    t.SkipLater()", None),
    ("func TestOther(t *testing.T) { t.SkipNow() }", None),
])
def test_go_skip_must_immediately_follow_the_cited_test_header(preceding, following, marker):
    from scopeproof_core.reviews.related_source import cited_test_declarations, saved_test_cautions
    from tests.reviews.test_related_source import changed

    header = "func Test_category_filter(t *testing.T) {"
    state = _go_review(changed("pkg/orders_test.go", *preceding, header, following, "}"))
    item, = cited_test_declarations(state.bundle)["Test_category_filter"]
    warnings = saved_test_cautions(item)
    if marker:
        warning, = warnings
        assert marker in warning and "original Go test report" in warning
        assert "private" not in warning
    else:
        assert not warnings
    for context in (None, header, following + "\n" + header, header + "\n}\n" + following,
                    header + "\n" + header + "\n" + following):
        assert not saved_test_cautions(item.model_copy(update={"context_excerpt": context}))
    for other in (header + "}", header.replace("t *", "other *"), header + " unrelated()"):
        assert not saved_test_cautions(item.model_copy(update={
            "excerpt": other, "context_excerpt": other + "\n" + following,
        }))


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("body,marker", [
    ('privateCase.Skip("private reason")', "Skip"),
    ('if testing.Short() { privateCase.Skipf("%s", privateArg) }', "Skipf"),
    ("privateCase.SkipNow()", "SkipNow"),
    ("t.SkipNow()", None), ("logger.SkipNow()", None),
    ("other.privateCase.SkipNow()", None), ("privateCase.SkipLater()", None),
    ("// privateCase.SkipNow()", None), ('note := "privateCase.SkipNow()"', None),
    ("func TestOther(privateCase *testing.T) { privateCase.SkipNow() }", None),
])
def test_named_go_test_skip_requires_the_declared_receiver(inline, body, marker):
    from scopeproof_core.reviews.related_source import cited_test_declarations, saved_test_cautions
    from tests.reviews.test_related_source import changed

    header = "func Test_category_filter(privateCase *testing.T) {"
    lines = [header + " " + body + " }"] if inline else [header, "\t" + body, "}"]
    state = _go_review(changed("pkg/orders_test.go", *lines))
    before = state.model_dump_json()
    item, = cited_test_declarations(state.bundle)["Test_category_filter"]
    warnings = saved_test_cautions(item)
    if marker:
        warning, = warnings
        assert f"testing.T.{marker} can indicate" in warning and "private" not in warning
        assert "original Go test report" in warning
    else:
        assert not warnings
    if not inline:
        assert not saved_test_cautions(item.model_copy(update={"context_excerpt": None}))
    assert state.model_dump_json() == before


def test_go_junit_source_keeps_each_exact_top_level_declaration():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations
    from tests.reviews.test_related_source import changed

    state = _go_review(
        changed("pkg/orders_test.go", "func TestCategoryFilter(t *testing.T) { // category filter"),
        changed("pkg/admin_test.go", "func TestCategoryFilter(*testing.T) { // category filter"),
        changed("pkg/helper.go", "func TestCategoryFilter(t *testing.T) { // category filter"),
    )
    report = parse_ci_attempt(
        b'<testsuite><testcase name="TestCategoryFilter"/>'
        b'<testcase name="TestCategoryFilter[guest]"/>'
        b'<testcase name="testcategoryfilter"/></testsuite>'
    )
    tests = list(report.outcomes)
    before = state.model_dump_json()
    found = saved_test_declarations(
        state.bundle, tests, name_sha256=report.junit_name_sha256, variants=report.junit_variants,
    )
    assert list(found) == [tests[0]]
    assert [item.file_path for item in found[tests[0]]] == [
        "pkg/admin_test.go", "pkg/orders_test.go",
    ]
    with pytest.raises(ValueError, match="Path- or URL-like"):
        parse_ci_attempt(b'<testsuite><testcase name="TestCategoryFilter/guest"/></testsuite>')
    assert saved_test_declarations(state.bundle, tests[:1]) == found
    assert not report.suggested_mappings and state.model_dump_json() == before


@pytest.mark.parametrize("path,line,name", [
    ("pkg/x_test.go", "// func TestFilter(t *testing.T) {", "TestFilter"),
    ("pkg/x_test.go", 's := "func TestFilter(t *testing.T) {"', "TestFilter"),
    ("pkg/x_test.go", "func (s *Suite) TestFilter(t *testing.T) {", "TestFilter"),
    ("pkg/x_test.go", "func Testfilter(t *testing.T) {", "Testfilter"),
    ("pkg/x_test.go", "func TestFilter(t *testing.T) bool {", "TestFilter"),
    ("pkg/x_test.go", "func TestFilter(t testing.T) {", "TestFilter"),
    ("pkg/x_test.go", "func TestFilter(t *testing.T, n int) {", "TestFilter"),
    ("pkg/x_test.go", "func TestMain(m *testing.M) {", "TestMain"),
    ("pkg/x_test.go", 't.Run("TestFilter", fn)', "TestFilter"),
    ("tests/helper.go", "func TestFilter(t *testing.T) {", "TestFilter"),
    ("tests/_helper_test.go", "func TestFilter(t *testing.T) {", "TestFilter"),
])
def test_go_junit_lookup_rejects_non_test_signatures_and_subtest_guessing(path, line, name):
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations
    from tests.reviews.test_related_source import changed

    state = _go_review(changed(path, line + " // category filter"))
    assert state.bundle.evidence
    assert not saved_test_declarations(state.bundle, [case(name)])


def test_each_shared_declaration_retains_every_requirement_citation():
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations

    bundle = declaration_review(shared=True).bundle
    test = case("test_category_filter")
    hits = saved_test_declarations(bundle, [test])[test]
    assert [(item.file_path, item.criterion_id) for item in hits] == [
        (f"tests/test_{path}.py", cid)
        for path in ("admin", "orders") for cid in ("AC-01", "AC-02")
    ]
    bundle.evidence.reverse()
    assert saved_test_declarations(bundle, [test])[test] == hits


def test_junit_lookup_keeps_each_matching_saved_python_location_and_never_adds_credit():
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations

    state = declaration_review()
    bundle = state.bundle
    test = case("test_category_filter")
    original = state.model_dump_json()
    names = [test, case("category_filter"), case("test_category_filter_2"), "test_category_filter"]
    found = saved_test_declarations(bundle, names)
    assert list(found) == [test]
    assert [(item.file_path, item.line_start) for item in found[test]] == [
        ("tests/test_admin.py", 1), ("tests/test_orders.py", 1),
    ]
    assert all(item.commit_sha == state.review.head_sha for item in found[test])
    assert "category_filter('A')" in found[test][1].context_excerpt
    assert saved_test_declarations(bundle, names[::-1]) == found
    assert state.model_dump_json() == original


@pytest.mark.parametrize("problem", [
    "comment", "partial", "other-commit", "wrong-url", "unconfirmed", "not-cited", "context-only",
])
def test_junit_lookup_excludes_wrong_context_and_non_declarations(problem):
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations

    bundle = declaration_review().bundle
    test = case("test_category_filter")
    for item in bundle.evidence:
        if problem == "comment":
            item.excerpt = "# def test_category_filter():"
        elif problem == "partial":
            item.excerpt = "def test_category_filter_extended():"
        elif problem == "other-commit":
            item.commit_sha = "d" * 40
        elif problem == "wrong-url":
            item.permalink = "https://example.org/stale"
        elif problem == "context-only":
            item.excerpt = "assert category_filter()"
    if problem == "unconfirmed":
        bundle.review.criteria_confirmed = False
    elif problem == "not-cited":
        bundle.findings[0].evidence_ids.clear()
    assert not saved_test_declarations(bundle, [test])


def test_junit_suggestions_explain_only_the_current_confirmed_wording():
    bundle = ci_comparison_inputs()[0].bundle
    before = bundle.model_dump_json()
    tests = [case("testCategoryFilter"), case("CSVHeader"), case("analyst_access")]
    hints = suggest_requirements(bundle, tests)
    assert {test: (hint.criterion_id, hint.words) for test, hint in hints.items()} == {
        tests[0]: ("AC-01", ("category", "filter")),
        tests[1]: ("AC-03", ("csv", "header")),
        tests[2]: ("AC-02", ("access", "analyst")),
    }
    assert suggest_requirements(bundle, list(reversed(tests))) == hints
    assert bundle.model_dump_json() == before
    bundle.criteria[0].text = "Limit batch size"
    assert tests[0] not in suggest_requirements(bundle, tests)
    bundle.review.criteria_confirmed = False
    assert not suggest_requirements(bundle, tests)


@pytest.mark.parametrize("name", [
    "test_filter", "category_filter.test_smoke", "csv_csv", "check_the_current_user",
    "category_filter_csv_header", "csvHeaderless", "unrelated",
    "unrelated_preview_error_csv_header",
])
def test_junit_suggestions_abstain_on_weak_or_competing_names(name):
    bundle = ci_comparison_inputs()[0].bundle
    assert not suggest_requirements(bundle, [case(name)])


@pytest.mark.parametrize(("text", "name", "why"), [
    ("Export customer records", "import_customer_records", "opposing actions"),
    ("Keep customer records", "never_keep_customer_records", "negation"),
    ("At most 10 customer records", "customer_records_max_20", "numeric limits"),
    ("Customer records return HTTP 200", "customer_records_http_404", "HTTP status"),
])
def test_withheld_hint_explains_only_a_single_strong_wording_conflict(text, name, why):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = text
    bundle.criteria[1].text = "Check permissions"
    test = case(name)
    weak = case(name + "_profile_tenant_admin_search_account_number")
    original = bundle.model_dump_json()
    reviews = review_suggestions(bundle, [test, weak])
    result = reviews[test]
    assert not result.hint and not result.overlaps and why in result.reason
    assert result.wording_conflict.criterion_id == "AC-01"
    assert {"customer", "records"} <= set(result.wording_conflict.words)
    assert not reviews[weak].wording_conflict
    assert not suggest_requirements(bundle, [test, weak])
    assert bundle.model_dump_json() == original
    bundle.criteria[1].text = "Customer records"
    assert not review_suggestions(bundle, [test])[test].wording_conflict
    bundle.review.criteria_confirmed = False
    assert not review_suggestions(bundle, [test])


def test_competing_wording_stays_unranked_and_never_becomes_a_suggestion():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("category_filter_csv_header")
    result = review_suggestions(bundle, [test])[test]
    assert result.hint is None and test not in suggest_requirements(bundle, [test])
    assert [(row.criterion_id, row.words) for row in result.overlaps] == [
        ("AC-01", ("category", "filter")), ("AC-03", ("category", "csv", "header")),
    ]
    assert [row.distinct for row in result.overlaps] == [
        ("export", "matching", "records", "selected"), ("amount", "order"),
    ]
    bundle.criteria.reverse()
    assert review_suggestions(bundle, [test])[test] == result
    bundle.review.criteria_confirmed = False
    assert not review_suggestions(bundle, [test])


def test_competing_wording_only_highlights_distinct_unmatched_terms():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("download_csv")
    first, second, _ = bundle.criteria
    first.text = "Download CSV report of invoices including tax, date, vendor, total and currency"
    second.text = "Download CSV report of refunds"
    result = review_suggestions(bundle, [test])[test]
    assert result.hint is None
    assert [row.distinct for row in result.overlaps] == [
        ("currency", "date", "including", "invoices", "tax"), ("refunds",),
    ]
    first.text = second.text
    assert [row.distinct for row in review_suggestions(bundle, [test])[test].overlaps] == [(), ()]


def test_competing_wording_stays_bounded_and_does_not_surface_conflicting_cases():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    for conflict in ("Never return HTTP status 200", "Return HTTP status 403"):
        bundle.criteria[0].text = conflict
        bundle.criteria[1].text = "Return HTTP status 200"
        test = case("return_http_status_200")
        result = review_suggestions(bundle, [test])[test]
        assert result.hint is None and not result.overlaps
    bundle.criteria = [
        bundle.criteria[1].model_copy(update={"criterion_id": f"AC-{i:02d}"})
        for i in range(1, 8)
    ]
    result = review_suggestions(bundle, [test])[test]
    assert result.hint is None and not result.overlaps
    assert "7 requirements" in result.reason


def test_junit_suggestions_prefer_distinctive_terms_but_withhold_close_matches():
    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Export CSV header"
    bundle.criteria[1].text = "Export CSV"
    name = case("testExportCSVHeader")
    assert suggest_requirements(bundle, [name])[name].criterion_id == "AC-01"
    bundle.criteria[0].text = "Export CSV header with every row and code"
    assert not suggest_requirements(bundle, [name])


def test_junit_suggestions_abstain_when_wording_cannot_distinguish_opposite_cases():
    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Allow CSV export."
    bundle.criteria[1].text = "Do not allow CSV export for a suspended account."
    assert not suggest_requirements(bundle, [case("test_csv_export")])
    assert not suggest_requirements(bundle, ["csv_header", "junit.csv_header.wrong"])


@pytest.mark.parametrize(("criterion", "name"), [
    ("Return HTTP status 200", "test_return_http_status_403"),
    ("Return HTTP 401", "testReturnHTTP403"),
    ("Respond with status code 201", "respondWithStatusCode400"),
    ("The HTTP response code is 200", "testHTTPResponseCode403"),
    ("Return HTTP status 200", "return_http_status_200_or_http_status_403"),
])
def test_explicit_http_status_disagreement_vetoes_a_wording_match(criterion, name):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = criterion
    test = case(name)
    result = review_suggestions(bundle, [test])[test]
    assert result.hint is None and "HTTP status" in result.reason


@pytest.mark.parametrize(("criterion", "name"), [
    ("Upload at most 10 files", "test_upload_at_most_100_files"),
    ("Upload at most 10 files", "testUploadAtLeast10Files"),
    ("Bulk import under 20 records", "bulk_import_at_most_20_records"),
    ("Export at least 10 rows", "export_more_than_10_rows"),
    ("Render within 500 ms", "render_within_100_ms"),
    ("Render within 5 seconds", "render_within_5_ms"),
    ("Upload files up to 10 MB", "test_upload_files_max_10_gb"),
    ("Browse a maximum of 5 pages", "test_browse_max_50_pages"),
    ("Export latency ≤ 500 ms", "test_export_latency_over_500_ms"),
    ("Export latency<=500ms", "test_export_latency_under_500_ms"),
    ("Export latency < 500 ms", "test_export_latency_max_500_ms"),
    ("Upload files >= 10 MB", "test_upload_files_min_10_gb"),
    ("Upload files ≥ 10 MB", "test_upload_files_min_11_mb"),
    ("Upload files >10 MB", "test_upload_files_min_10_mb"),
])
def test_numeric_limit_conflicts_abstain_without_promoting_a_runner_up(criterion, name):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = criterion
    bundle.criteria[1].text = "Check access permissions"
    test = case(name)
    result = review_suggestions(bundle, [test])[test]
    assert result.hint is None and not result.overlaps
    assert "numeric limits" in result.reason


@pytest.mark.parametrize(("requirement", "title", "conflict"), [
    ("!=10 MB", "≠10 MiB", True),
    ("!=10 MB", "!==10.00 megabytes", False),
    ("!=-10", "≠10", True),
    ("!=-10", "!=\u221210", False),
    ("== 10 MB", "===20MB", True),
    ("== 10 MB", "exactly 10 megabytes", False),
    ("exactly 10 MB", "===10.00MB", False),
    ("===10 MB", "==10 MiB", True),
    ("== 10 MB", "≤ 10 MB", True),
    ("≤ 10 MB", "≤ 10 MiB", True),
    ("≤ 10 MiB", "≤ 10 MB", True),
    ("≥ 10 KiB", "≥ 10 kilobytes", True),
    ("max 10 mebibytes", "max 10 megabytes", True),
    ("≤ 10 GiB", "≤ 10 gibibytes", False),
    ("≤ 10 MiB", "≤10MiB", False),
    ("≤ 10 MiB", "max_10_mib", False),
    ("≤ -10", "≤ 10", True),
    ("≤ 10", "≤ -10", True),
    ("≤ \u221210", "≤10", True),
    ("≤ 10", "≤\u221210", True),
    ("max -10", "max_10", True),
    ("max 10", "max \u221210", True),
    ("≤ 10", "max-10", False),
    ("≤ -10.5", "&lt;=-10.50", False),
    ("≥ -10", "≥\u221210", False),
    ("≤ -10", "≥-10", True),
])
def test_unit_and_sign_conflicts_veto_only_the_affected_link(requirement, title, conflict):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = f"Export limit {requirement}"
    report = parse_ci_attempt(
        f'<testsuite><testcase name="Export limit {title}"/></testsuite>'.encode()
    )
    test, = report.outcomes
    info = dict(
        variants=report.junit_variants, title_lengths=report.junit_title_lengths,
        title_operators=report.junit_title_operators,
    )
    result = review_suggestions(bundle, [test], **info)[test]
    checks = assigned_name_cautions(
        bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
    )
    if conflict:
        reason = "numeric exclusions" if requirement.startswith("!=") else "numeric limits"
        assert result.hint is None and reason in result.reason
        check, = checks
        assert reason in check.reason
    else:
        assert result.hint.words == ("export", "limit") and not checks
    assert "junit_title_operators" not in report.model_dump_json()


@pytest.mark.parametrize(("required", "title", "conflict"), [
    ("10 or fewer files", "over_10_files", True),
    ("10 or fewer files", "under_10_files", True),
    ("10 files or fewer", "at_most_10_files", False),
    ("10 files or fewer", "10_or_more_files", True),
    ("at least 1 entry", "2_entries_or_more", True),
    ("at least 1 entry", "1_or_more_entries", False),
    ("10 or more files", "test_import[10_or_more_rows]", True),
    ("at most 5 MB", "5_mib_or_less", True),
    ("at most 5 MB", "5_or_less_megabytes", False),
    ("10 or more requests per hour", "min_10_requests_per_day", True),
    ("max 5 files", "5_or_more_than_10_files", True),
    ("10 files or more than 20 records", "over_20_records", False),
    ("less than or equal to 10 files", "under_10_files", True),
    ("greater than or equal to 10 files", "over_10_files", True),
    ("greater than or equal to 10 files", "at_least_11_files", True),
    ("less than or equal to 10 files", "max_10_rows", True),
    ("less than or equal to 10 files", "&lt;=10_files", False),
    ("greater than or equal to 10 files", "min_10_files", False),
    ("≥ 10 files", "greater_than_or_equal_to_10_files", False),
    ("< 10 files", "less_than_or_equal_to_10_files", True),
    ("under 10 rows", "test_import[less_than_or_equal_to_10_rows]", True),
    ("between 2 and 10 files", "between_3_and_10_files", True),
    ("between 2 and 10 files", "between_2_and_12_files", True),
    ("between 2 and 10 files", "between_2_and_10_rows", True),
    ("between 2 and 10 files", "max_10_files", True),
    ("between 2 and 10 files", "test_upload[between_2_and_11_files]", True),
    ("between 2 and 10 files", "between_2_files_and_10_files", False),
    ("between 2 MB and 10 MB", "between_2_mib_and_10_mb", True),
    ("between 1.5 and 2 seconds", "between_1.50_and_2_sec", False),
    ("between 2 and 5 requests per hour", "between_2_and_5_requests_per_min", True),
    ("between 2 and 5 requests per hour", "between_2_and_5_requests_per_hr", False),
    ("between 2 and 5 rows", "between_5_and_2_rows", True),
    ("between 2 and 5 rows", "between_2_and_5_rows", False),
    ("between 2 and 7 or between 4 and 9", "between_2_and_9_or_between_4_and_7", True),
    ("between 2 and 7 or between 4 and 9", "between_4_and_9_or_between_2_and_7", False),
    ("at most 10 files", "max_10_rows", True),
    ("limit to 5 files", "max_5_attachments", True),
    ("limited to 5 files", "max_6_files", True),
    ("at most 10 entries", "max_10_entry", False),
    ("at least 3 rows", "min_3_row", False),
    ("up to 10 items", "max_10_mb", True),
    ("!= 5 rows", "!=5_files", True),
    ("max 2 files", "max_2", False),
    ("≤ 10 files", "test_upload[max_10_rows]", True),
    ("max 30 requests per minute", "max_30_records_per_min", True),
    ("max 30 requests per minute", "max_30_per_min", False),
    ("within 2 days", "within_2_hours", True),
    ("within 2 weeks", "within_2_days", True),
    ("within 5 hrs", "within_5_hours", False),
    ("within 2 days", "within_2_day", False),
    ("max 30 requests per minute", "max_30_requests_per_hour", True),
    ("max 30 per minute", "max_30_per_sec", True),
    ("max 30 requests per minute", "max_30_requests_per_min", False),
    ("≤ 10 MB per hour", "&lt;=10_MB_per_day", True),
    ("≤ 10 MB per hour", "&lt;=10_MiB_per_hr", True),
    ("≤ 10 MB per hour", "&lt;=10_megabytes_per_hr", False),
    ("!= 3 weeks", "!=3_hours", True),
    ("!=\u00a03 weeks", "!=3_weeks", False),
    ("!= 3 imports per minute", "!=3_imports_per_hour", True),
    ("max 3 requests per hour", "max_3_requests_per_user", False),
    ("max 3 requests per hour", "max_3_requests", False),
    ("max 3 requests per user per minute and min 3 requests per account per hour",
     "min_3_requests_per_user_per_minute_and_max_3_requests_per_account_per_hour", True),
    ("max 3 requests per user and max 3 files per account",
     "max_3_files_per_user_and_max_3_requests_per_account", True),
    ("max 3 requests per user and min 3 requests per account",
     "3_or_more_requests_per_user_and_3_or_fewer_requests_per_account", True),
    ("max 3 requests per user per minute and min 3 requests per account per hour",
     "min_3_request_per_account_per_hr_and_max_3_requests_per_user_per_min", False),
    ("max 3 requests per user", "3_per_user", False),
])
def test_time_qualifiers_veto_only_conflicting_junit_claims(required, title, conflict):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = f"Process batch uploads {required}"
    before = bundle.model_dump_json()
    attempt = parse_ci_attempt(
        f'<testsuite><testcase name="process_batch_uploads_{title}"/></testsuite>'.encode()
    )
    test, = attempt.outcomes
    info = dict(
        variants=attempt.junit_variants, title_lengths=attempt.junit_title_lengths,
        title_operators=attempt.junit_title_operators,
    )
    result = review_suggestions(bundle, [test], **info)[test]
    checks = assigned_name_cautions(
        bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
    )
    if conflict:
        reason = "numeric exclusions" if required.startswith("!=") else "numeric limits"
        assert not result.hint and not result.overlaps and reason in result.reason
        assert len(checks) == 1 and reason in checks[0].reason
    else:
        assert result.hint.criterion_id == "AC-01" and not checks
    assert bundle.model_dump_json() == before


@pytest.mark.parametrize("required,title,reason", [
    ("30 requests per minute per user", "30_requests_per_minute_per_account", "rate scopes"),
    ("30 requests per user per minute", "30_requests_per_user_per_hour", "rate windows"),
    ("30 requests per user per minute", "30_requests_per_hour_per_user", "rate windows"),
    ("30 requests per user", "30_requests_per_tenant", "rate scopes"),
    ("30 requests per minute per user", "30_requests_per_user_per_min", ""),
    ("30 requests per hour", "30_requests_per_user", ""),
    ("30 requests per user", "30_requests", ""),
    ("30 requests per minute per account", "30_requests_per_user_per_min", "rate scopes"),
    ("30 calls per hour per project", "30_calls_per_device_per_hr", "rate scopes"),
    ("30 requests per user", "30_requests_per_user", ""),
    ("3 per user per min and 3 per key per hour",
     "3_per_key_per_min_and_3_per_user_per_hour", "rate scopes"),
    ("3 per user per min and 3 per key per hour",
     "3_per_hour_per_key_and_3_per_min_per_user", ""),
])
def test_explicit_rate_scopes_and_windows_veto_only_conflicts(required, title, reason):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = f"Process batch uploads max {required}"
    before = bundle.model_dump_json()
    for name in (f"process_batch_uploads_max_{title}", f"test_process_batch_uploads[max_{title}]"):
        attempt = parse_ci_attempt(f'<testsuite><testcase name="{name}"/></testsuite>'.encode())
        test, = attempt.outcomes
        info = dict(variants=attempt.junit_variants, title_lengths=attempt.junit_title_lengths)
        review = review_suggestions(bundle, [test], **info)[test]
        checks = assigned_name_cautions(
            bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
        )
        if reason:
            assert not review.hint and reason in review.reason
            assert len(checks) == 1 and reason in checks[0].reason
        else:
            assert review.hint.criterion_id == "AC-01" and not checks
    assert bundle.model_dump_json() == before


def test_neutral_title_cannot_hide_swapped_saved_rate_bounds():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    examples = [
        case(f"bulk_uploads_{a}_3_requests_per_user_and_{b}_3_requests_per_account")
        for a, b in (("min", "max"), ("max", "min"))
    ]
    test = case("bulk_uploads_requests_per_user_and_requests_per_account")
    for order in (examples, examples[::-1]):
        answer = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert answer.hint is None and "numeric limits" in answer.reason
        assert {name for _, name in answer.checked_examples} == set(examples)


def test_neutral_title_cannot_bridge_different_rate_scopes():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    examples = [case(f"bulk_uploads_max_30_requests_per_hour_per_{s}") for s in ("user", "key")]
    test = case("bulk_uploads_max_requests_per_hour")
    for order in (examples, examples[::-1]):
        answer = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert answer.hint is None and "rate scopes" in answer.reason
        assert {name for _, name in answer.checked_examples} == set(examples)


def test_explicit_range_inclusion_disagreement_vetoes_mapping_and_saved_examples():
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Select between 2 and 10 records inclusive"
    name = case("select_between_2_and_10_records_exclusive")
    answer = review_suggestions(bundle, [name])[name]
    assert not answer.hint and "inclusive / exclusive" in answer.reason
    caution, = assigned_name_cautions(
        bundle, {"AC-01": [name]}, named_ids=frozenset([name]), variants={},
    )
    assert "inclusive / exclusive" in caution.reason
    matching = case("select_between_2_and_10_records_inclusive")
    assert suggest_requirements(bundle, [matching])[matching].criterion_id == "AC-01"

    neutral = case("bulk_selection_rows")
    examples = [case(f"bulk_selection_rows_between_2_and_10_{word}")
                for word in ("inclusive", "exclusive")]
    for order in (examples, examples[::-1]):
        result = review_suggestions(bundle, [neutral], saved={"AC-02": order})[neutral]
        assert not result.hint and "inclusive / exclusive" in result.reason


def test_conflicting_saved_ranges_do_not_bridge_through_a_neutral_case():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    examples = [case(f"bulk_selection_{word}_between_2_and_{n}_rows")
                for word, n in (("staff", 5), ("admin", 10))]
    test = case("bulk_selection_rows")
    for order in (examples, examples[::-1]):
        answer = review_suggestions(bundle, [test], saved={"AC-02": order})[test]
        assert answer.hint is None and "numeric limits" in answer.reason
    bundle.criteria[0].text = "Choose between 2 and 5 rows"
    assert not suggest_requirements(bundle, [case("between_2_and_5")])


def test_saved_postfix_counts_cannot_bridge_through_an_unqualified_name():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    examples = [case("bulk_upload_files_10_or_more_files"), case("bulk_upload_files_max_10_files")]
    test = case("bulk_upload_files")
    for order in (examples, examples[::-1]):
        result = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert not result.hint and "numeric limits" in result.reason


@pytest.mark.parametrize(("wording", "title", "warning"), [
    ("no more than 10 files", "at_most_10_files", ""),
    ("not more than 10 files", "10_files_or_fewer", ""),
    ("no fewer than 10 files", "at_least_10_files", ""),
    ("at least 10 files", "not_less_than_10_files", ""),
    ("no less than 10 requests per hour", "min_10_requests_per_hr", ""),
    ("no more than 10 files", "at_least_10_files", "numeric limits"),
    ("no more than 10 files", "under_10_files", "numeric limits"),
    ("no more than 10 files", "at_most_10_rows", "numeric limits"),
    ("no more than 10 files", "max_10", "numeric limits"),
    ("no more than 10 files", "files", "numeric limits"),
    ("no less than 10 requests per hour", "at_least_10_requests", "numeric limits"),
    ("no more than 10 files per account", "at_most_10_files", "numeric limits"),
    ("no more than 10 files", "max_10_files_per_account", "numeric limits"),
    ("no more than 10 files", "no_attachments", "negation"),
    ("no more than 10 files", "no_permission_above_10_files", "negation"),
    ("no more than 10 files", "without_access_at_most_10_files", "negation"),
    ("without access no more than 10 files", "at_most_10_files", "negation"),
    ("no more than 10", "at_most_10", "negation"),
    ("no more than expected", "more_than_expected", "negation"),
])
def test_negated_measurements_need_matching_explicit_bounds_and_separate_action_negation(
    wording, title, warning,
):
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = f"Process batch uploads {wording}"
    original = bundle.model_dump_json()
    test = case("process_batch_uploads_" + title)
    review = review_suggestions(bundle, [test])[test]
    cautions = assigned_name_cautions(
        bundle, {"AC-01": [test]}, named_ids=frozenset([test]), variants={},
    )
    if warning:
        assert not review.hint and warning in review.reason
        assert len(cautions) == 1 and warning in cautions[0].reason
    else:
        assert review.hint.criterion_id == "AC-01" and not cautions
        assert "10" not in review.hint.words
    assert bundle.model_dump_json() == original


def test_negated_bound_in_a_parameter_cannot_supply_the_only_match():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Batch uploads at most 10 files"
    attempt = parse_ci_attempt(
        b'<testsuite><testcase name="batch[no_more_than_10_files]"/>'
        b'<testcase name="test_batch_uploads[no_more_than_11_files]"/>'
        b'<testcase name="test_batch[no_more_than_10_files]"/></testsuite>'
    )
    unknown, conflict, weak = attempt.outcomes
    items = review_suggestions(bundle, list(attempt.outcomes), variants=attempt.junit_variants)
    for test in (unknown, weak):
        assert not items[test].hint and "parameter" in items[test].reason
    assert not items[conflict].hint and "numeric limits" in items[conflict].reason


def test_negated_count_in_saved_examples_cannot_bridge_through_a_missing_limit():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Batch uploads at most 10 files"
    examples = [case("batch_uploads_files_no_more_than_10_files"), case("batch_uploads_files")]
    test = case("batch_uploads_files_at_most_10_files")
    for order in (examples, examples[::-1]):
        row = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert not row.hint and "numeric limits" in row.reason


def test_saved_count_units_cannot_teach_a_link_through_a_neutral_title():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    examples = [case("bulk_upload_limit_10_files"), case("bulk_upload_limit_10_rows")]
    test = case("bulk_upload_limit")
    for order in (examples, examples[::-1]):
        answer = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert answer.hint is None and "numeric limits" in answer.reason


def test_saved_examples_with_conflicting_rate_periods_cannot_vote():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    examples = [case(f"bulk_exports_max_requests_limit_10_per_{t}") for t in ("minute", "hour")]
    test = case("bulk_exports_max_requests_limit")
    for order in (examples, examples[::-1]):
        answer = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert answer.hint is None and "numeric limits" in answer.reason


def test_symbolic_limits_never_vote_or_infer_limits_from_arrows():
    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Upload files ≤ 10 MB"
    good = case("upload_files_at_most_10_mb")
    assert suggest_requirements(bundle, [good])[good].words == ("files", "upload")
    assert not suggest_requirements(bundle, [case("upload_at_most_10_mb")])
    bundle.criteria[0].text = "Export HTTP status < 400"
    assert not suggest_requirements(bundle, [case("export_http_status_503")])
    for arrow in ("->", "=>"):
        bundle.criteria[0].text = f"Upload files {arrow} 10 MB"
        name = case("upload_files_max_5_mb")
        assert suggest_requirements(bundle, [name])[name].criterion_id == "AC-01"


def test_numeric_limits_veto_examples_and_parameter_cases_but_never_vote():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    names = [case("bulk_upload_files_max_5"), case("bulk_upload_files_limit_10")]
    test = case("bulk_upload_files")
    for examples in (names, names[::-1]):
        result = review_suggestions(bundle, [test], saved={"AC-01": examples})[test]
        assert result.hint is None and "numeric limits" in result.reason
    bundle.criteria[0].text = "Upload at most 10 files"
    attempt = parse_ci_attempt(
        b'<testsuite name="orders"><testcase name="test_upload_files[max_99]"/></testsuite>'
    )
    variant, = attempt.outcomes
    result = review_suggestions(bundle, [variant], variants=attempt.junit_variants)[variant]
    assert result.hint is None and "numeric limits" in result.reason
    compatible = case("upload_files_max_10")
    assert suggest_requirements(bundle, [compatible])[compatible].words == ("files", "upload")
    assert not suggest_requirements(bundle, [case("upload_max_10")])
    bundle.criteria[0].text = "Render within 200 milliseconds"
    matching = case("render_within_200_ms")
    assert suggest_requirements(bundle, [matching])[matching].words == ("render", "within")
    bundle.criteria[0].text = "Upload at most 10 files"
    bundle.criteria[1].text = "Upload at most 5 files"
    tied = case("upload_at_most_10_files")
    result = review_suggestions(bundle, [tied])[tied]
    assert result.hint is None and not result.overlaps and "numeric limits" in result.reason


def test_http_codes_never_vote_or_create_independent_examples():
    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Return HTTP status 200"
    test = case("return_http_status_200")
    assert suggest_requirements(bundle, [test])[test].words == ("http", "return", "status")
    assert not suggest_requirements(bundle, [case("http_200")])
    saved = {"AC-02": [case("tenant_grant_200"), case("tenant_grant_403")]}
    assert not suggest_requirements(bundle, [case("tenant_grant_admin")], saved=saved)
    assert suggest_requirements(bundle, [case("return_http_status_200_case_403")])


@pytest.mark.parametrize("other", ["403", "200_or_403"])
def test_http_status_disagreement_with_saved_examples_blocks_fallback(other):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("tenant_grant_http_status_200")
    saved = {"AC-02": [case("tenant_grant_http_status_200_staff"),
                       case(f"tenant_grant_http_status_{other}_guest")]}
    for candidate in (test, case("tenant_grant_http_status")):
        result = review_suggestions(bundle, [candidate], saved=saved)[candidate]
        assert result.hint is None and "HTTP status" in result.reason
    bundle.criteria[1].text = "Tenant grant HTTP status 200"
    assert not suggest_requirements(bundle, [test], saved=saved)
    saved["AC-02"][1] = case("tenant_grant_http_status_200_guest")
    assert suggest_requirements(bundle, [test], saved=saved)
    bundle.criteria[1].text = "Respond with HTTP 403"
    assert not suggest_requirements(bundle, [test], saved=saved)


def test_same_display_label_with_different_identity_never_restores_a_mapping():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("category_filter")
    earlier = [test[:-24] + letter * 24 for letter in ("d", "c")]
    prior = {"AC-02": [earlier[0]], "AC-03": earlier}
    assert suggest_requirements(bundle, [test])[test].criterion_id == "AC-01"
    assert not suggest_requirements(bundle, [test], saved=prior)
    for result in (
        review_suggestions(bundle, [test], saved=prior)[test],
        review_suggestions(bundle, [test], prior_ids=frozenset(earlier))[test],
    ):
        assert result.hint is None and not result.overlaps
        assert "different ID" in result.reason
        assert result.same_name_ids == tuple(sorted(earlier))
    assert not review_suggestions(bundle, [test], saved={"AC-01": [test]})
    other = earlier[0].replace("orders.", "invoices.")
    assert review_suggestions(bundle, [test], prior_ids=frozenset({other}))[test].hint


def test_saved_examples_explain_a_new_name_without_using_outcomes_or_draft_links():
    bundle = ci_comparison_inputs()[0].bundle
    test = case("tenant_grant_admin")
    examples = [case("tenant_grant_guest"), case("tenant_grant_staff")]
    assert not suggest_requirements(bundle, [test])
    saved = {"AC-02": examples}
    hint = suggest_requirements(bundle, [test], saved=saved)[test]
    assert hint.criterion_id == "AC-02"
    assert hint.words == ("grant", "tenant")
    assert hint.examples == tuple(examples)
    assert suggest_requirements(
        bundle, [test], saved={"AC-02": examples[::-1]},
    )[test] == hint
    assert not suggest_requirements(bundle, [test])
    assert not suggest_requirements(bundle, examples, saved=saved)
    bundle.review.criteria_confirmed = False
    assert not suggest_requirements(bundle, [test], saved=saved)


@pytest.mark.parametrize("issue", [
    "lone", "different_suite", "duplicated_words", "multiple_links",
    "competing_label", "unconfirmed_id", "weak", "contradicts_criterion",
])
def test_saved_examples_abstain_without_independent_agreement(issue):
    bundle = ci_comparison_inputs()[0].bundle
    test = case("tenant_grant_admin")
    examples = [case("tenant_grant_guest"), case("tenant_grant_staff")]
    saved = {"AC-02": examples}
    if issue == "lone":
        examples.pop()
    elif issue == "different_suite":
        examples[0] = examples[0].replace("orders.", "billing.")
    elif issue == "duplicated_words":
        examples[0] = case("tenantGrantStaff2")
    elif issue == "multiple_links":
        saved["AC-03"] = [examples[0]]
    elif issue == "competing_label":
        saved["AC-03"] = [case("tenant_grant_contractor")]
    elif issue == "unconfirmed_id":
        saved = {"AC-99": examples}
    elif issue == "weak":
        test = case("tenant_grant_unrelated_activity_log")
    else:
        bundle.criteria[0].text = "Tenant grant for admin"
    assert not suggest_requirements(bundle, [test], saved=saved)


@pytest.mark.parametrize("other", ["test_tenant_grant[staff]", "test_tenant_grant_staff"])
def test_possible_parameters_cannot_supply_independent_saved_examples(other):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    preview = parse_ci_attempt((
        '<testsuite name="s"><testcase name="test_tenant_grant[guest]"/>'
        f'<testcase name="{other}"><failure/></testcase>'
        '<testcase name="test_tenant_grant[admin]"/></testsuite>'
    ).encode())
    *saved, fresh = preview.outcomes
    for order in (saved, list(reversed(saved))):
        result = review_suggestions(bundle, [fresh], saved={"AC-02": order})[fresh]
        assert result.hint is None and "parameter" in result.reason
    assert len(preview.outcomes) == 3
    # An independent wording match can still explain the assignment.
    bundle.criteria[1].text = "Record tenant grant"
    hint = suggest_requirements(bundle, [fresh], saved={"AC-02": saved})[fresh]
    assert hint.criterion_id == "AC-02" and not hint.examples


def test_unparsed_brackets_cannot_supply_a_positive_saved_example():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    preview = parse_ci_attempt(
        b'<testsuite name="s"><testcase name="tenant[grant] guest"/>'
        b'<testcase name="tenant_grant_staff"/>'
        b'<testcase name="tenant_grant_admin"/><testcase name="tenant_grant_guest"/></testsuite>'
    )
    uncertain, other, fresh, plain = preview.outcomes
    assert preview.junit_uncertain_parameters == frozenset({uncertain})
    control = review_suggestions(
        bundle, [fresh], saved={"AC-02": [plain, other]},
        uncertain_parameters=preview.junit_uncertain_parameters,
    )[fresh]
    assert control.hint and control.hint.criterion_id == "AC-02"
    for saved in ([uncertain, other], [other, uncertain]):
        result = review_suggestions(
            bundle, [fresh], saved={"AC-02": saved},
            uncertain_parameters=preview.junit_uncertain_parameters,
        )[fresh]
        assert result.hint is None and "parameter" in result.reason


def test_possible_variants_can_still_veto_but_cannot_reinforce_a_saved_example():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("tenant_grant_admin")
    first, second = case("tenant_grant_guest"), case("tenant_grant_staff")
    uncertain = case("tenant_grant_admin_")
    saved = {"AC-02": [first, second, uncertain]}
    hint = suggest_requirements(bundle, [test], saved=saved)[test]
    assert set(hint.examples) == {first, second}
    saved["AC-01"] = [uncertain]
    conflict = review_suggestions(bundle, [test], saved=saved)[test]
    assert conflict.hint is None and "different requirements" in conflict.reason
    del saved["AC-01"]
    edited = review_suggestions(
        bundle, [test], saved=saved, disputed_ids=frozenset({uncertain}),
    )[test]
    assert edited.hint is None and "edited" in edited.reason


@pytest.mark.parametrize("source", ["saved", "reported", "prior", "visible"])
def test_same_name_saved_cases_can_veto_but_never_support_another_case(source):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test, clear = case("tenant_grant_admin"), case("csv_header")
    guest, staff, owner = [case(f"tenant_grant_{role}") for role in ("guest", "staff", "owner")]
    alias = guest[:-24] + "b" * 24
    saved = {"AC-02": [guest, staff]}
    visible = [test, clear]
    prior, reported = {guest}, {guest, test}
    if source == "saved":
        saved["AC-02"].append(alias)
    elif source == "visible":
        visible.append(alias)
    elif source == "prior":
        prior.add(alias)
    else:
        reported.add(alias)

    def reviews():
        return review_suggestions(
            bundle, visible, saved=saved,
            prior_ids=frozenset(prior), reported_ids=frozenset(reported),
        )

    held = reviews()
    assert held[clear].hint.criterion_id == "AC-03"
    assert held[test].hint is None and "displayed name" in held[test].reason
    assert held[test].ambiguous_examples == (guest, alias)
    saved["AC-02"].append(owner)
    assert set(reviews()[test].hint.examples) == {staff, owner}
    saved["AC-01"] = [guest]
    conflict = reviews()[test]
    assert not conflict.hint and "different requirements" in conflict.reason
    del saved["AC-01"]
    saved["AC-02"].remove(owner)
    bundle.criteria[1].text = "Record tenant grant"
    direct = reviews()[test].hint
    assert direct.criterion_id == "AC-02" and not direct.examples


def test_saved_name_collision_details_are_complete_or_withheld():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("tenant_grant_admin")
    guest, staff = case("tenant_grant_guest"), case("tenant_grant_staff")
    saved = {"AC-02": [guest, staff]}
    ids = {guest, staff, test}
    repeated = review_suggestions(bundle, [test], saved=saved, reported_ids=frozenset(ids))
    assert repeated[test].hint.examples == (guest, staff)
    ids.update(guest[:-24] + digit * 24 for digit in "bcdef")
    result = review_suggestions(bundle, [test], saved=saved, reported_ids=frozenset(ids))[test]
    assert result.hint is None and "6" in result.reason and not result.ambiguous_examples


def test_distinct_current_ids_with_one_label_never_supply_an_automatic_hint():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    first = case("category_filter")
    other = first[:-24] + "b" * 24
    clear = case("csv_header")
    for tests in ([first, other, clear], [clear, other, first, other]):
        results = review_suggestions(bundle, tests)
        assert results[clear].hint.criterion_id == "AC-03"
        for test in (first, other):
            assert not results[test].hint
            assert "2 distinct" in results[test].reason
    # Repeating one identity across reruns does not create an ambiguity.
    assert suggest_requirements(bundle, [first, first])[first].criterion_id == "AC-01"


def test_disputed_saved_examples_veto_only_the_related_name():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test, clear = case("category_filter_admin"), case("csv_header")
    first, second = case("category_filter_guest"), case("category_filter_staff")
    saved = {"AC-01": [first, second]}
    assert review_suggestions(bundle, [test], saved=saved)[test].hint
    results = review_suggestions(
        bundle, [test, clear], saved=saved, disputed_ids=frozenset({first}),
    )
    assert results[test].hint is None and "edited" in results[test].reason
    assert results[test].edited_examples == (first,)
    assert results[clear].hint.criterion_id == "AC-03"
    assert not results[clear].edited_examples


def test_edited_examples_show_the_complete_bounded_set_in_id_order():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    before = bundle.model_dump_json()
    test = case("category_filter_admin")
    examples = [case(f"category_filter_{role}") for role in (
        "guest", "staff", "partner", "auditor", "operator", "reader",
    )]
    disputed = frozenset(examples)
    for ordered in (examples, examples[::-1]):
        result = review_suggestions(
            bundle, [test], saved={"AC-02": ordered, "AC-01": [examples[0]]},
            disputed_ids=disputed - {examples[-1]},
        )[test]
        assert result.edited_examples == tuple(sorted(examples[:-1]))
        assert not result.hint and not result.saved_conflicts
    overflow = review_suggestions(
        bundle, [test], saved={"AC-02": examples}, disputed_ids=disputed,
    )[test]
    assert not overflow.hint and not overflow.edited_examples and "6" in overflow.reason
    assert bundle.model_dump_json() == before


def test_conflicting_saved_examples_cannot_reinstate_a_disputed_wording_match():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("category_filter_admin")
    saved = {"AC-02": [case("category_filter_guest"), case("category_filter_staff")]}
    assert suggest_requirements(bundle, [test])[test].criterion_id == "AC-01"
    assert not suggest_requirements(bundle, [test], saved=saved)
    conflict = review_suggestions(bundle, [test], saved=saved)[test]
    assert conflict.saved_conflicts == tuple(("AC-02", name) for name in sorted(saved["AC-02"]))
    assert not conflict.overlaps
    saved["AC-03"] = [case("category_filter_contractor")]
    for order in (saved, dict(reversed(saved.items()))):
        assert not suggest_requirements(bundle, [test], saved=order)
        assert review_suggestions(bundle, [test], saved=order)[test].reason == (
            "Similar saved tests point to different requirements"
        )
    assert suggest_requirements(bundle, [test])[test].criterion_id == "AC-01"


@pytest.mark.parametrize(("left", "right", "reason"), [
    ("max_10", "max_20", "numeric limits"),
    ("not_guest", "staff", "negation"),
    ("accepted", "blocked", "opposing actions"),
    ("http_200", "http_403", "HTTP status"),
])
def test_saved_veto_context_is_complete_bounded_and_excludes_unrelated_cases(left, right, reason):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    test = case("tenant_grant")
    similar = [case(f"tenant_grant_{suffix}") for suffix in (left, right)]
    other = case("access_ledger")
    before = bundle.model_dump_json()
    for order in (similar, similar[::-1]):
        row = review_suggestions(bundle, [test], saved={"AC-02": [other, *order]})[test]
        assert reason in row.reason and not row.hint and not row.overlaps
        assert row.checked_examples == tuple(("AC-02", name) for name in sorted(similar))
        assert not row.saved_conflicts
    similar.extend(case(f"tenant_grant_{role}") for role in ("alpha", "beta", "gamma", "delta"))
    row = review_suggestions(bundle, [test], saved={"AC-02": similar})[test]
    assert reason in row.reason and "6 similar saved links" in row.reason
    assert not row.hint and not row.checked_examples
    assert not review_suggestions(bundle, [test])[test].checked_examples
    assert bundle.model_dump_json() == before


def test_saved_conflict_details_show_all_similar_links_or_none():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    original = bundle.model_dump_json()
    test = case("category_filter_admin")
    examples = [case(f"category_filter_{role}") for role in (
        "guest", "staff", "partner", "auditor", "operator", "reader",
    )]
    saved = {"AC-03": [examples[1]], "AC-02": [examples[0], case("tenant_grant")]}
    for order in (saved, dict(reversed(saved.items()))):
        row = review_suggestions(bundle, [test], saved=order)[test]
        assert row.saved_conflicts == (("AC-02", examples[0]), ("AC-03", examples[1]))
        assert not row.hint and not row.overlaps
    assert not review_suggestions(bundle, [test])[test].saved_conflicts
    saved["AC-02"].extend(examples[2:])
    overflow = review_suggestions(bundle, [test], saved=saved)[test]
    assert not overflow.hint and not overflow.saved_conflicts
    assert "6 similar saved links" in overflow.reason
    assert bundle.model_dump_json() == original


@pytest.mark.parametrize(("criterion", "name"), [
    ("Allow CSV export.", "test_does_not_allow_csv_export"),
    ("Allow CSV export.", "testDoesNotAllowCsvExport"),
    ("Allow CSV export.", "test_doesn_t_allow_csv_export"),
    ("Do not allow CSV export.", "allow_csv_export"),
    ("Never allow CSV export.", "allow_csv_export"),
    ("No CSV export.", "test_csv_export"),
    ("The analyst can\u2019t access the export.", "analyst_access_export"),
    ("CSV export without headers.", "test_csv_export_with_headers"),
])
def test_mismatched_negation_withholds_wording_suggestions(criterion, name):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = criterion
    bundle.criteria[1].text = "Check access permissions"
    test = case(name)
    result = review_suggestions(bundle, [test])[test]
    assert result.hint is None
    assert "negation" in result.reason


@pytest.mark.parametrize(("criterion", "name"), [
    ("Export customer records to CSV", "test_import_customer_records_csv"),
    ("Import customer records", "testExportsCustomerRecords"),
    ("Downloading customer documents", "test_uploaded_customer_documents"),
    ("Upload customer documents", "testDownloadsCustomerDocuments"),
    ("Keep customer profile private", "test_keep_customer_profile_public"),
    ("Load active subscriptions", "testLoadInactiveSubscriptions"),
    ("Account access stays unlocked", "test_account_access_stays_locked"),
    ("Phone number optional", "test_phone_number_required"),
    ("Allow CSV export.", "test_deny_csv_export"),
    ("Allow CSV export.", "test_disallows_csv_export"),
    ("CSV export returns true", "test_csv_export_returns_false"),
    ("Show valid invoice records", "test_show_invalid_invoice_records"),
    ("Load authenticated account profile", "testLoadUnauthenticatedAccountProfile"),
    ("Signed-in users can export CSV", "test_signed_out_export_csv"),
    ("Logged out users can export CSV", "testSignedInExportCsv"),
    ("Authenticated CSV export", "test_logged_out_csv_export"),
    ("Signed out CSV export", "test_authenticated_csv_export"),
    ("Authorized report download", "test_unauthorized_report_download"),
    ("Display payment success", "test_display_payment_failure"),
    ("CSV export fails", "test_csv_export_succeeds"),
    ("CSV export is denied.", "testAllowsCsvExport"),
    ("Reject invalid records", "testAcceptsInvalidRecords"),
    ("Disable alert delivery", "enables_alert_delivery"),
    ("The invoice includes tax details", "invoice_excludes_tax_details"),
    ("The report shows archived orders", "test_report_hides_archived_orders"),
    ("Hide archived orders", "testShowsArchivedOrders"),
    ("Archived orders are visible", "test_archived_orders_hidden"),
    ("Archived orders are hidden", "test_archived_orders_shown"),
])
def test_opposing_actions_veto_shared_wording(criterion, name):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = criterion
    bundle.criteria[1].text = "Confirm permissions"
    test = case(name)
    result = review_suggestions(bundle, [test])[test]
    assert result.hint is None and not result.overlaps
    assert "opposing" in result.reason


@pytest.mark.parametrize("wording,title,opposition", [
    ("Export invoices after approval", "test_export_invoices_before_approval", "before / after"),
    ("Export invoices before approval", "testExportInvoicesAfterApproval", "before / after"),
    ("Export invoices if approved", "test_export_invoices_unless_approved", "if / unless"),
    ("Export invoices unless approved", "test_export_invoices[when_approved]", "when / unless"),
    ("Export invoices except when locked", "test_export_invoices_if_locked", "if / except when"),
    ("Export invoices when locked", "test_export_invoices_except_if_locked", "when / except if"),
    ("Export invoices except when locked", "test_export_invoices_unless_locked", None),
    ("Export invoices only if approved", "test_export_invoices_when_approved", None),
    ("Export invoices after approval", "test_export_invoices_afterwards", None),
    ("Export invoices before approval", "test_export_invoices", None),
])
def test_conditions_can_veto_junit_links_without_counting_as_assertions(
    wording, title, opposition,
):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = wording
    bundle.criteria[1].text = "Check profile settings"
    bundle.criteria[2].text = "View purchase history"
    before = bundle.model_dump_json()
    for result in ("", "<failure/>"):
        body = f'<testcase name="{title}">{result}</testcase>'
        report = parse_ci_attempt(f'<testsuite name="invoices">{body}</testsuite>'.encode())
        test, = report.outcomes
        meta = dict(variants=report.junit_variants, title_lengths=report.junit_title_lengths)
        row = review_suggestions(bundle, [test], **meta)[test]
        cautions = assigned_name_cautions(
            bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **meta,
        )
        if opposition:
            assert row.hint is None and opposition in row.reason
            assert row.wording_conflict.criterion_id == "AC-01"
            caution, = cautions
            assert opposition in caution.reason
        else:
            assert row.hint.criterion_id == "AC-01" and not cautions
    assert bundle.model_dump_json() == before


def test_neutral_title_cannot_bridge_opposite_conditions_in_saved_examples():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Check permissions"
    test = case("invoice_delivery_approval")
    paths = [case(f"invoice_delivery_{word}_approval") for word in ("before", "after")]
    for examples in (paths, paths[::-1]):
        review = review_suggestions(bundle, [test], saved={"AC-01": examples})[test]
        assert review.hint is None and "before / after" in review.reason
        assert set(review.checked_examples) == {("AC-01", name) for name in examples}


@pytest.mark.parametrize(("first", "second"), [("import", "export"), ("upload", "download")])
def test_direction_conflicts_in_saved_examples_do_not_teach_a_new_mapping(first, second):
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Check the profile"
    bundle.criteria[1].text = "Check permissions"
    before = bundle.model_dump_json()
    neutral = case("customer_records")
    examples = [case(f"customer_records_{word}") for word in (first, second)]
    for order in (examples, examples[::-1]):
        result = review_suggestions(bundle, [neutral], saved={"AC-02": order})[neutral]
        assert result.hint is None and f"{first} / {second}" in result.reason
    assert before == bundle.model_dump_json()


@pytest.mark.parametrize(("format_words", "title", "conflict"), [
    ("CSV", "test_export_filtered_orders_pdf", True),
    ("TSV", "testExportFilteredOrdersCsv", True),
    ("JSON", "test_export_filtered_orders[xml]", True),
    ("PDF", "test_export_filtered_orders[docx]", True),
    ("XLSX", "test_export_filtered_orders[csv]", True),
    ("CSV or PDF", "test_export_filtered_orders[pdf]", False),
    ("CSV", "test_export_filtered_orders[csv]", False),
    ("CSV", "test_export_filtered_orders", False),
    ("", "test_export_filtered_orders_xml", False),
    ("CSV", "test_export_filtered_orders_pdfable", False),
])
def test_different_explicit_formats_veto_suggestions_and_flag_existing_links(
    format_words, title, conflict,
):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = f"Export filtered orders as {format_words}".strip()
    before = bundle.model_dump_json()
    for result in ("", "<failure/>"):
        body = f'<testcase name="{title}">{result}</testcase>'
        report = parse_ci_attempt(f'<testsuite name="XML">{body}</testsuite>'.encode())
        test, = report.outcomes
        info = dict(variants=report.junit_variants, title_lengths=report.junit_title_lengths)
        row = review_suggestions(bundle, [test], **info)[test]
        checks = assigned_name_cautions(
            bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
        )
        if conflict:
            assert row.hint is None and "different file formats" in row.reason
            assert row.wording_conflict.criterion_id == "AC-01"
            caution, = checks
            assert "different file formats" in caution.reason
        else:
            assert row.hint.criterion_id == "AC-01" and not checks
            assert row.hint.words == ("export", "filtered", "orders")
    assert bundle.model_dump_json() == before


@pytest.mark.parametrize("requirement,title,conflict", [
    ("GET /sessions returns HTTP 200", "test_post_sessions_returns_http_200", "GET / POST"),
    ("DELETE /sessions returns HTTP 200", "test_get_sessions_returns_http_200", "DELETE / GET"),
    ("GET /post returns HTTP 200", "test_post_returns_http_200", "GET / POST"),
    ("DELETE /options returns HTTP 200", "test_options_returns_http_200", "DELETE / OPTIONS"),
    ("PUT /sessions returns HTTP 200", "test_sessions_returns_http_200[PATCH]", "PATCH / PUT"),
    ("POST /sessions returns success", "test_get_sessions_endpoint_returns_success", "GET / POST"),
    ("GET or POST /sessions returns HTTP 200", "test_post_sessions_returns_http_200", ""),
    ("GET /sessions returns HTTP 200", "test_sessions_returns_http_200", ""),
    ("Show post preview", "test_show_get_post_preview", ""),
    ("Post a customer review", "test_get_customer_review", ""),
    ("Remove post review", "test_delete_post_review", ""),
    ("GET /sessions returns HTTP 200", "test_postpone_sessions_returns_http_200", ""),
])
def test_different_http_methods_cannot_share_a_mapping_by_wording_alone(
    requirement, title, conflict,
):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = requirement
    before = bundle.model_dump_json()
    for result in ("", "<skipped/>", "<failure/>"):
        body = f'<testcase name="{title}">{result}</testcase>'
        report = parse_ci_attempt(f'<testsuite name="HTTP GET">{body}</testsuite>'.encode())
        test, = report.outcomes
        info = dict(variants=report.junit_variants, title_lengths=report.junit_title_lengths)
        row = review_suggestions(bundle, [test], **info)[test]
        checks = assigned_name_cautions(
            bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
        )
        if conflict:
            assert row.hint is None and "different HTTP methods" in row.reason
            assert row.wording_conflict.criterion_id == "AC-01" and conflict in row.reason
            check, = checks
            assert conflict in check.reason and "different HTTP methods" in check.reason
        else:
            assert row.hint.criterion_id == "AC-01" and not checks
    assert bundle.model_dump_json() == before


def test_saved_examples_cannot_bridge_different_http_methods():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Review session lifecycle"
    test = case("http_customer_sessions")
    prior = [case("http_get_customer_sessions"), case("http_post_customer_sessions")]
    for order in (prior, prior[::-1]):
        row = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert row.hint is None and "GET / POST" in row.reason
        assert row.checked_examples == tuple(("AC-01", name) for name in sorted(prior))


def test_saved_examples_cannot_bridge_different_formats():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Review generated reports"
    before = bundle.model_dump_json()
    test = case("customer_records")
    prior = [case("customer_records_pdf"), case("customer_records_csv")]
    for order in (prior, prior[::-1]):
        row = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert row.hint is None and "different file formats" in row.reason
        assert row.checked_examples == tuple(("AC-01", name) for name in sorted(prior))
    assert bundle.model_dump_json() == before


def test_contradictory_profile_visibility_in_examples_never_suggests_a_mapping():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Keep customer profile private"
    bundle.criteria[1].text = "Check login permissions"
    before = bundle.model_dump_json()
    neutral = case("account_visibility")
    examples = [case("account_visibility_public"), case("account_visibility_private")]
    for order in (examples, examples[::-1]):
        result = review_suggestions(bundle, [neutral], saved={"AC-02": order})[neutral]
        assert result.hint is None and "public / private" in result.reason
    match = case("keep_customer_profile_private")
    assert suggest_requirements(bundle, [match])[match].criterion_id == "AC-01"
    assert bundle.model_dump_json() == before


def test_session_state_only_vetoes_links_and_conflicting_saved_examples():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Signed-in users can export CSV"
    bundle.criteria[1].text = "Confirm permissions"
    before = bundle.model_dump_json()
    attempt = parse_ci_attempt(
        b'<testsuite name="orders"><testcase name="test_export_csv[logged_out]"/></testsuite>'
    )
    variant, = attempt.outcomes
    review = review_suggestions(bundle, [variant], variants=attempt.junit_variants)[variant]
    assert review.hint is None and "signed in / logged out" in review.reason
    neutral = case("tenant_grant")
    examples = [case("tenant_grant_signed_in"), case("tenant_grant_signed_out")]
    for order in (examples, examples[::-1]):
        review = review_suggestions(bundle, [neutral], saved={"AC-02": order})[neutral]
        assert review.hint is None and "signed in / signed out" in review.reason
    compatible = case("logged_in_export_csv")
    assert suggest_requirements(bundle, [compatible])[compatible].words == ("csv", "export")
    assert not suggest_requirements(bundle, [case("logged_in_export")])
    assert bundle.model_dump_json() == before


def test_expected_states_only_veto_suggestions_without_using_results():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "CSV export returns true"
    bundle.criteria[1].text = "Keep an invoice"
    before = bundle.model_dump_json()
    for outcome in ("", "<failure/>", "<skipped/>"):
        attempt = parse_ci_attempt((
            '<testsuite name="false"><testcase name="test_csv_export[false]">'
            f'{outcome}</testcase><testcase name="test_csv_export[true]"/></testsuite>'
        ).encode())
        wrong, right = attempt.outcomes
        results = review_suggestions(
            bundle, list(attempt.outcomes), variants=attempt.junit_variants,
            title_lengths=attempt.junit_title_lengths,
        )
        assert results[wrong].hint is None and "true / false" in results[wrong].reason
        assert results[right].hint.words == ("csv", "export")
    test = case("load_profile")
    examples = [case("load_profile_authorized"), case("load_profile_unauthorized")]
    for order in (examples, examples[::-1]):
        check = review_suggestions(bundle, [test], saved={"AC-01": order})[test]
        assert check.hint is None and "authorized / unauthorized" in check.reason
    assert bundle.model_dump_json() == before


def test_opposite_actions_veto_saved_examples_in_either_order_and_in_parameters():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    examples = [case("bulk_upload_allowed"), case("bulk_upload_denied")]
    test = case("bulk_upload")
    for ids in (examples, examples[::-1]):
        suggestion = review_suggestions(bundle, [test], saved={"AC-01": ids})[test]
        assert suggestion.hint is None and "opposing" in suggestion.reason
    bundle.criteria[0].text = "Allow CSV export"
    bundle.criteria[1].text = "Keep a receipt"
    saved = {"AC-01": [case("bulk_upload_denied"), case("bulk_upload_rejected")]}
    assert not suggest_requirements(bundle, [test], saved=saved)
    attempt = parse_ci_attempt(
        b'<testsuite name="orders"><testcase name="test_csv_export[denied]"/></testsuite>'
    )
    variant, = attempt.outcomes
    result = review_suggestions(bundle, [variant], variants=attempt.junit_variants)[variant]
    assert result.hint is None and "opposing" in result.reason


def test_compatible_action_does_not_add_similarity_or_hide_unrelated_saved_cases():
    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Allow CSV export"
    bundle.criteria[1].text = "Reject invoice updates"
    test = case("csv_export_allowed")
    saved = {"AC-02": [case("invoice_update_denied"), case("invoice_update_rejected")]}
    hint = suggest_requirements(bundle, [test], saved=saved)[test]
    assert hint.criterion_id == "AC-01" and hint.words == ("csv", "export")
    assert not suggest_requirements(bundle, [case("csv_allowed")])


def test_matching_negation_is_a_caution_not_an_extra_shared_word():
    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Do not allow CSV export."
    test = case("does_not_allow_csv_export")
    assert suggest_requirements(bundle, [test])[test].words == ("allow", "csv", "export")
    assert not suggest_requirements(bundle, [case("not_export")])


def test_mismatched_negation_blocks_saved_example_and_requirement_disagreements():
    bundle = ci_comparison_inputs()[0].bundle
    test = case("tenant_grant_admin")
    saved = {"AC-02": [case("tenant_grant_guest"), case("tenant_grant_staff")]}
    assert not suggest_requirements(bundle, [case("no_tenant_grant_admin")], saved=saved)
    saved["AC-02"][0] = case("no_tenant_grant_guest")
    assert not suggest_requirements(bundle, [test], saved=saved)
    saved["AC-02"][0] = case("tenant_grant_guest")
    bundle.criteria[1].text = "Do not disclose private records"
    assert not suggest_requirements(bundle, [test], saved=saved)


def test_opaque_identifiers_cannot_supply_test_names_or_train_suggestions():
    from scopeproof_core.reviews.junit_suggestions import (
        review_suggestions,
        saved_test_declarations,
    )

    name = "scopeproof_opaque_" + "a" * 64
    test = f"junit.{name}." + "b" * 24
    state = declaration_review(script=f'test("{name}", () => {{}});')
    bundle = state.bundle
    review = review_suggestions(bundle, [test])[test]
    assert review.hint is None and "opaque" in review.reason.lower()
    assert saved_test_declarations(bundle, [test]) == {}


def test_visibility_disagreement_vetoes_parameter_and_saved_examples_without_scoring_shows():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "The report shows archived orders"
    bundle.criteria[1].text = "Confirm permissions"
    attempt = parse_ci_attempt(
        b'<testsuite name="orders"><testcase name="test_archived_orders[hidden]"/></testsuite>'
    )
    test, = attempt.outcomes
    review = review_suggestions(bundle, [test], variants=attempt.junit_variants)[test]
    assert review.hint is None and "opposing" in review.reason
    neutral = case("archive_summary")
    visible, hidden = case("shows_archive_summary"), case("hides_archive_summary")
    for order in ([visible, hidden], [hidden, visible]):
        review = review_suggestions(bundle, [neutral], saved={"AC-02": order})[neutral]
        assert review.hint is None and "opposing" in review.reason
    assert not suggest_requirements(bundle, [case("shows_orders")])
    compatible = case("shows_archived_orders")
    assert suggest_requirements(bundle, [compatible])[compatible].words == ("archived", "orders")


@pytest.mark.parametrize("text,name,reason", [
    ("Export customer records", "test_customer_records[import]", "import / export"),
    ("Export customer records", "test_customer_records[export]", None),
    ("Upload customer documents", "test_customer_documents[download]", "upload / download"),
    ("Upload customer documents", "test_customer_documents[upload]", None),
    ("Import customer records", "test_customer_records_exported", "import / exported"),
    ("Export customer records", "test_customer_records_important", None),
    ("Keep customer profile public", "test_customer_profile[private]", "public / private"),
    ("Keep customer profile private", "test_customer_profile[private]", None),
    ("List inactive accounts", "testListActiveAccounts", "active / inactive"),
    ("Keep account locked", "test_keep_account_unlocked", "locked / unlocked"),
    ("Phone number required", "test_phone_number_optional", "required / optional"),
    ("Keep account locked", "test_keep_account_locked", None),
    ("Show archived orders", "test_hides_archived_orders", "opposing actions"),
    ("CSV export returns true", "test_csv_export[false]", "true / false"),
    ("CSV export returns true", "test_csv_export[true]", None),
    ("Authorized report download", "test_unauthorized_report_download", "unauthorized"),
    ("Signed-in users export CSV", "test_export_csv[logged_out]", "signed in / logged out"),
    ("Logged out users export CSV", "testSignedInExportCsv", "signed in / logged out"),
    ("Signed in users export CSV", "test_export_csv[logged_in]", None),
    ("Signed in users export CSV", "test_export_csv_out_of_order", None),
    ("Validate invoice records", "test_invalidate_invoice_records", None),
    ("Display archived orders", "test_without_archived_orders", "negation"),
    ("Display archived orders", "test_archived_orders[without_filter]", "negation"),
    ("Upload at most 10 files", "test_upload_at_most_100_files", "numeric limits"),
    ("Export latency ≤ 500 ms", "test_export_latency_over_500_ms", "numeric limits"),
    ("Export latency <= 500 ms", "test_export_latency_max_500_ms", None),
    ("Return HTTP status 200", "return_http_status_403", "HTTP status"),
    ("Show archived orders", "test_shows_archived_orders", None),
    ("Show archived orders", "test_hides_archived_customers", None),
    ("Show archived orders", "test_unrelated[hides_archived_orders]", None),
])
def test_assigned_junit_wording_checks_only_the_current_link(text, name, reason):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = text
    source = f'<testsuite><testcase name="{name}"/></testsuite>'.encode()
    attempt = parse_ci_attempt(source)
    test, = attempt.outcomes
    mapping = {"AC-03": [test], "AC-01": [test]}
    before = bundle.model_dump_json()
    checks = assigned_name_cautions(
        bundle, mapping, named_ids=frozenset(attempt.junit_name_sha256),
        variants=attempt.junit_variants,
    )
    if reason:
        row, = checks
        assert row.test_id == test and row.criterion_id == "AC-01"
        assert reason in row.reason and len(row.words) >= 2
    else:
        assert not checks
    assert bundle.model_dump_json() == before and mapping == {"AC-03": [test], "AC-01": [test]}


def test_mapped_name_collision_keeps_wording_conflicts_and_distinct_ids():
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions

    bundle = ci_comparison_inputs()[0].bundle
    first = case("without_category_filter")
    other = first[:-24] + "b" * 24
    clear = case("csv_header")
    mapping = {"AC-01": [first], "AC-02": [other], "AC-03": [clear]}
    before = bundle.model_dump_json()
    checks = assigned_name_cautions(
        bundle, mapping, named_ids=frozenset([first, other, clear]), variants={},
    )
    assert [(item.criterion_id, item.test_id) for item in checks] == [
        ("AC-01", first), ("AC-02", other),
    ]
    assert "negation" in checks[0].reason and other in checks[0].reason
    assert first in checks[1].reason and "negation" not in checks[1].reason
    assert all("displayed name" in item.reason for item in checks)
    # A saved assignment can disambiguate the warning, never supply an uploaded title.
    assert assigned_name_cautions(
        bundle, mapping, named_ids=frozenset([other, clear]), variants={},
    ) == (checks[1],)
    assert bundle.model_dump_json() == before


def test_assigned_name_check_ignores_outcomes_opaque_names_and_unconfirmed_criteria():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions

    bundle = ci_comparison_inputs()[0].bundle
    results = []
    for outcome in ("", "<failure/>", "<skipped/>"):
        attempt = parse_ci_attempt((
            f'<testsuite><testcase name="without_category_filter">{outcome}</testcase></testsuite>'
        ).encode())
        test, = attempt.outcomes
        mapping = {"AC-01": [test, case("other_without_category_filter")]}
        results.append(assigned_name_cautions(
            bundle, mapping, named_ids=frozenset(attempt.junit_name_sha256), variants={},
        ))
    assert results[0] == results[1] == results[2] and len(results[0]) == 1
    opaque = case("scopeproof_opaque_" + "a" * 64)
    bundle.criteria[0].text = "Do not use scopeproof opaque cases"
    assert not assigned_name_cautions(
        bundle, {"AC-01": [opaque]}, named_ids=frozenset([opaque]), variants={},
    )
    bundle.criteria[0].text = "Apply the category filter"
    bundle.review.criteria_confirmed = False
    assert not assigned_name_cautions(bundle, mapping, named_ids=frozenset([test]), variants={})


@pytest.mark.parametrize(("suite", "title", "problem"), [
    ("s", "Import. CSV export", "opposing actions"),
    ("s.Import", "CSV export", None),
    ("s", "Denied. CSV export", "opposing actions"),
    ("s", "Without. CSV export", "negation"),
    ("s.Denied", "CSV export", None),
    ("s", "Denied " + "x" * 112 + " CSV export", "incomplete"),
    ("s" * 118 + ".Denied", "CSV export", None),
    ("s", "Details. CSV export", None),
])
def test_title_boundaries_only_veto_unreliable_matches(suite, title, problem):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Allow CSV export"
    bundle.criteria[2].text = "Check header fields"
    report = parse_ci_attempt(
        f'<testsuite name="{suite}"><testcase name="{title}"/></testsuite>'.encode()
    )
    test, = report.outcomes
    info = {"title_lengths": report.junit_title_lengths, "variants": report.junit_variants}
    result = review_suggestions(bundle, [test], **info)[test]
    cautions = assigned_name_cautions(
        bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
    )
    if problem:
        assert result.hint is None and problem in result.reason
        check, = cautions
        assert problem in check.reason
    else:
        assert not cautions and result.hint.words == ("csv", "export")
    assert "junit_title_lengths" not in report.model_dump_json()
    assert "junit_title_lengths" not in repr(report)


def test_camelcase_python_title_keeps_exact_identity_and_marker():
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import saved_test_declarations
    from scopeproof_core.reviews.related_source import saved_test_cautions
    from tests.reviews.test_related_source import changed

    method = changed(
        "tests/test_class.py", "    @unittest.expectedFailure",
        "    def testCategoryFilter(self):  # category filter", "        pass",
    )
    state = declaration_review(extra_file=method)
    original = state.model_dump_json()
    report = parse_ci_attempt(
        b'<testsuite><testcase name="testCategoryFilter"/>'
        b'<testcase name="testCategoryFilter[admin]"/>'
        b'<testcase name="testcategoryfilter"/><testcase name="testCategoryFilterExtra"/>'
        b'</testsuite>'
    )
    hits = saved_test_declarations(
        state.bundle, list(report.outcomes), name_sha256=report.junit_name_sha256,
        variants=report.junit_variants,
    )
    plain, parameter, *_ = report.outcomes
    assert list(hits) == [plain, parameter] and hits[plain] == hits[parameter]
    item, = hits[plain]
    assert item.file_path == method.path
    assert "unittest.expectedFailure" in saved_test_cautions(item)[0]
    assert state.model_dump_json() == original


@pytest.mark.parametrize(("title", "conflict"), [
    ("Upload files &gt; 10 MB", True),
    ("Upload files ≥10MB", True),
    ("Upload files &lt;10 MB", True),
    ("Upload files ≤ 10 GB", True),
    ("Upload files &lt;= 9 MB", True),
    ("test_upload_files[&gt;=10MB]", True),
    ("Upload files ≤10MB and &gt;1MB", True),
    ("Upload files &lt;= 10 MB", False),
    ("test_upload_files[≤10MB]", False),
    ("Upload files == 20 MB", True),
    ("test_upload_files[===20MB]", True),
    ("Upload files ==10MB", True),
    ("Upload files =&gt; 20 MB", False),
    ("Upload files -&gt; 20 MB", False),
    ("Upload files 20 MB", False),
])
def test_discarded_junit_operators_only_veto_links(title, conflict):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Upload files ≤ 10 MB"
    report = parse_ci_attempt(
        f'<testsuite name="run &gt;2"><testcase name="{title}"/></testsuite>'.encode()
    )
    test, = report.outcomes
    info = dict(
        variants=report.junit_variants, title_lengths=report.junit_title_lengths,
        title_operators=report.junit_title_operators,
    )
    suggestion = review_suggestions(bundle, [test], **info)[test]
    checks = assigned_name_cautions(
        bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
    )
    if conflict:
        assert suggestion.hint is None and "numeric limits" in suggestion.reason
        check, = checks
        assert "numeric limits" in check.reason
    else:
        assert not checks and suggestion.hint.words == ("files", "upload")
    assert "junit_title_operators" not in report.model_dump_json()
    assert "junit_title_operators" not in repr(report)


@pytest.mark.parametrize(("requirement", "title", "conflict"), [
    ("200", "Return HTTP status &gt; 200", True),
    ("200", "test_return_http_status[&lt;200]", True),
    (">200", "Return HTTP status 200", True),
    ("at least 200", "Return HTTP status 200", True),
    ("200", "Return HTTP status below 200", True),
    ("<400", "Return HTTP status &lt;=400", True),
    ("<400", "Return HTTP status &lt;400", False),
    ("less than or equal to 400", "Return HTTP status &lt;400", True),
    ("greater than or equal to 200", "Return HTTP status 200", True),
    ("less than or equal to 400", "Return HTTP status ≤400", False),
    ("at least 200", "Return HTTP status ≥200", False),
    ("exactly 200", "Return HTTP status ==200", False),
    ("200", "Return HTTP status 200 within 300 ms", False),
    ("200 ≤ 300 ms", "Return HTTP status ==200 within 300 ms", False),
    ("===200", "Return HTTP status 200 within 300 ms", False),
])
def test_http_thresholds_are_distinct_from_exact_statuses(requirement, title, conflict):
    _check_status_link(requirement, title, "HTTP status" if conflict else None)


@pytest.mark.parametrize(("requirement", "title", "conflict"), [
    ("200", "Return HTTP status != 200", True),
    ("==200", "Return HTTP status !==200", True),
    ("200", "Return HTTP status ≠200", True),
    ("200", "Return HTTP status &lt;&gt;200", True),
    ("!=200", "Return HTTP status 200", True),
    ("200", "test_return_http_status[!=200]", True),
    ("!=200", "Return HTTP status ≠200", False),
    ("200", "Return HTTP status ==200", False),
    ("200", "Return HTTP status 200!", False),
])
def test_numeric_exclusions_only_veto_junit_links(requirement, title, conflict):
    _check_status_link(requirement, title, "numeric exclusions" if conflict else None)


@pytest.mark.parametrize(("requirement", "title", "conflict"), [
    ("200", "return_http_status_200_or_403", True),
    ("200 or 403", "Return HTTP status 200", True),
    ("200 or 403", "Return HTTP status 200 or 403 or 404", True),
    ("200", "test_return_http_status[200_or_403]", True),
    ("200", "Return HTTP status ==200 or 403", True),
    ("200 or 403", "Return HTTP status 403 or 200", False),
    ("200 or 403", "Return HTTP status 200 or HTTP status 403", False),
    ("200", "Return HTTP status 200 or 300 ms", False),
    ("200", "Return HTTP status 200 case 403", False),
])
def test_alternative_http_codes_veto_both_suggested_and_selected_links(
    requirement, title, conflict,
):
    _check_status_link(requirement, title, "HTTP status" if conflict else None)


def _check_status_link(requirement, title, reason):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = f"Return HTTP status {requirement}"
    before = bundle.model_dump_json()
    report = parse_ci_attempt(
        f'<testsuite name="!=500 HTTP &gt;500"><testcase name="{title}"/></testsuite>'.encode()
    )
    test, = report.outcomes
    info = dict(
        variants=report.junit_variants, title_lengths=report.junit_title_lengths,
        title_operators=report.junit_title_operators,
    )
    suggestion = review_suggestions(bundle, [test], **info)[test]
    checks = assigned_name_cautions(
        bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
    )
    if reason:
        assert suggestion.hint is None and reason in suggestion.reason
        check, = checks
        assert reason in check.reason
    else:
        assert not checks and suggestion.hint.words == ("http", "return", "status")
    assert "junit_title_operators" not in report.model_dump_json()
    assert bundle.model_dump_json() == before


@pytest.mark.parametrize(("prefix", "suffix", "reason"), [
    ("", " &gt;10 MB", "numeric limits"),
    ("", "[!=10MB]", "numeric exclusions"),
    ("", " ==20 MB", "numeric limits"),
    ("", " &lt;=10 GB", "numeric limits"),
    ("", "[&gt;10MB]", "numeric limits"),
    ("no.", "", "negation"),
    ("", " &lt;=10 MB", None),
    ("", "", None),
])
def test_observed_saved_examples_use_full_title_only_for_vetoes(prefix, suffix, reason):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[1].text = "Upload files ≤ 10 MB"
    before = bundle.model_dump_json()
    source = (
        '<testsuite name="orders &gt;1 MB">'
        f'<testcase name="{prefix}test_bulk_import_guest{suffix}"/>'
        f'<testcase name="{prefix}test_bulk_import_staff{suffix}"/>'
        f'<testcase classname="{prefix.rstrip(".")}" name="test_bulk_import_admin">'
        '%s</testcase></testsuite>'
    )
    for outcome in ("", "<failure/>", "<skipped/>"):
        report = parse_ci_attempt((source % outcome).encode())
        *saved, test = report.outcomes
        for order in (saved, list(reversed(saved))):
            review = review_suggestions(
                bundle, [test], saved={"AC-02": order}, variants=report.junit_variants,
                title_lengths=report.junit_title_lengths,
                title_operators=report.junit_title_operators,
            )[test]
            if reason:
                assert review.hint is None and reason in review.reason
            else:
                assert review.hint.criterion_id == "AC-02"
                assert review.hint.words == ("bulk", "import")
                assert sorted(review.hint.examples) == sorted(saved)
    assert bundle.model_dump_json() == before


def test_truncated_observed_example_cannot_support_a_new_link():
    from scopeproof_core.reviews.junit_suggestions import review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    first, second = case("tenant_grant_guest"), case("tenant_grant_staff")
    test = case("tenant_grant_admin")
    review = review_suggestions(
        bundle, [test], saved={"AC-02": [first, second]}, title_lengths={first: 150},
    )[test]
    assert review.hint is None and "incomplete" in review.reason


@pytest.mark.parametrize(("title", "expected"), [
    ("Upload files &lt;= 1.5 MB", "match"),
    ("Upload files &lt;= 1.50 MB", "match"),
    ("Upload files &gt; 1.5 MB", "numeric limits"),
    ("Upload files ≤1.05 MB", "numeric limits"),
    ("Upload files ≤1.5 GB", "numeric limits"),
    ("Upload files max 1.6 MB", "numeric limits"),
    ("Details. Upload files ≤1.5 MB", "match"),
    ("Denied. Upload files ≤1.5 MB", "opposing actions"),
    ("5 MB", "weak"),
    ("Upload. Files ≤1.5 MB", "weak"),
])
def test_decimal_points_inside_known_titles_do_not_hide_the_checked_words(title, expected):
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions, review_suggestions

    bundle = ci_comparison_inputs()[0].bundle
    bundle.criteria[0].text = "Allow upload files ≤1.5 MB"
    attempt = parse_ci_attempt(
        f'<testsuite name="Upload.files"><testcase classname="DeniedUploadFiles1" '
        f'name="{title}"/></testsuite>'.encode()
    )
    test, = attempt.outcomes
    info = dict(
        variants=attempt.junit_variants, title_lengths=attempt.junit_title_lengths,
        title_operators=attempt.junit_title_operators,
    )
    result = review_suggestions(bundle, [test], **info)[test]
    cautions = assigned_name_cautions(
        bundle, {"AC-01": [test]}, named_ids=frozenset([test]), **info,
    )
    if expected == "match":
        assert not cautions and result.hint.words == ("files", "upload")
    elif expected == "weak":
        assert not cautions and result.hint is None
    else:
        assert result.hint is None and expected in result.reason
        check, = cautions
        assert expected in check.reason and check.words == ("files", "upload")
    # Without the title boundary, adjacent digits may belong to a suite or class.
    assert not suggest_requirements(bundle, [test])
