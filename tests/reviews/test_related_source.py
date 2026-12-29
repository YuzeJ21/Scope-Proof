"""Constructed retrieval exercises. None supply labels to automatic retrieval or the gate."""

import pytest

from scopeproof_core.demo import build_review, load_demo_snapshot
from scopeproof_core.reviews.lifecycle import new_review_state
from scopeproof_core.reviews.related_source import find_related_source
from scopeproof_core.schemas.models import ChangedFile, ChangedLine, RetrievedFile


def changed(path, *lines):
    return ChangedFile(
        path=path, status="modified",
        lines=[ChangedLine(change_type="added", line_number=number, content=content)
               for number, content in enumerate(lines, 1)],
    )


def review(text, *files):
    snapshot = load_demo_snapshot()
    snapshot.files = list(files)
    bundle = build_review(snapshot, {
        "source_text": text,
        "criteria": [{"criterion_id": "AC-01", "text": text}],
    })
    return new_review_state(bundle), snapshot


@pytest.mark.parametrize(("text", "path", "lines", "reason"), [
    ("Record checkout_declined after rejection", "src/pay.py",
     ["    emit(checkoutDeclined)"], "checkout_declined"),
    ("Apply locale to customer invoices before calculating taxes and currency rounding",
     "src/invoices.py", ["    return selectLocale()"], "file name"),
    ("Recover cancelled invoice totals after a missing client response",
     "src/ledger.py", ["def restoreInvoice():", "    process()", "    return readTotals()"],
     "declaration on line 1"),
    ("Recover cancelled invoice totals after a missing client response",
     "src/ledger.py", ["def restoreInvoice():", "    # pending", "    return readTotals()"],
     "declaration on line 1"),
    ("Require permission checks for team downloads before starting any background work",
     "src/tasks.py", ["class TeamController:", "    checks = validatePermission()"],
     "declaration on line 1"),
    ("Failed export shows an error message", "tests/test_download.py",
     ["    assert displaysExportError()"], "error"),
])
def test_constructed_static_gaps(text, path, lines, reason):
    state, snapshot = review(text, changed(path, *lines))
    assert not state.bundle.evidence
    before = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01")
    assert result == find_related_source(state, snapshot, "AC-01")
    assert len(result.suggestions) == 1
    hint = result.suggestions[0]
    assert (hint.line.file_path, hint.line.line_number, hint.line.excerpt) == (
        path, len(lines), lines[-1],
    )
    assert reason in hint.explanation
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize(("text", "path", "lines"), [
    ("Record checkout_declined after rejection", "src/pay.py", ["declinedCheckout()"]),
    ("Record checkout_declined after rejection", "src/pay.py", ["checkoutDeclinedTomorrow()"]),
    ("Failed export shows an error message", "src/exportError.py", ["return ignored()"]),
    ("Failed export shows an error message", "src/pay.py",
     ["def handleExport():", "def unrelated():", "    logError()"]),
    ("Failed export shows an error message", "src/pay.py",
     ["def handleExport():", "", "    logError()"]),
    ("Failed export shows an error message", "src/pay.py", ["# reportExportError()"]),
    ("Failed export shows an error message", "src/pay.py", ["pass  # reportExportError()"]),
    ("Failed export shows an error message", "docs/readme.md", ["reportExportError()"]),
])
def test_weak_or_ambiguous_match_abstains(text, path, lines):
    state, snapshot = review(text, changed(path, *lines))
    assert not state.bundle.evidence
    assert not find_related_source(state, snapshot, "AC-01").suggestions


def partial_prose_review(*cited):
    text = "Failed export shows an error message"
    return review(
        text,
        *(changed(path, f'check("{text}")') for path in cited),
        changed("src/download.py", "printExportError()"),
        changed("tests/test_download.py", *(["other()"] * 101), "assert displaysExportError()"),
    )


@pytest.mark.parametrize(("paths", "expected"), [
    (["src/export.py"], ["tests/test_download.py"]),
    (["tests/test_export.py"], ["src/download.py"]),
    (["docs/export.md"], ["src/download.py", "tests/test_download.py"]),
    (["src/export.py", "tests/test_export.py"], []),
])
def test_partial_prose_lookup_only_searches_the_missing_source_types(paths, expected):
    state, snapshot = partial_prose_review(*paths)
    assert {e.file_path for e in state.bundle.evidence} == set(paths)
    original = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01")
    assert [hint.line.file_path for hint in result.suggestions] == expected
    assert all(hint.explanation == "Line matches error, export" for hint in result.suggestions)
    assert original == (state.model_dump_json(), snapshot.model_dump_json())
    state.bundle.retrieval_diagnostics = []
    assert not find_related_source(state, snapshot, "AC-01").suggestions


def test_partial_prose_lookup_needs_a_searchable_missing_type_and_two_terms():
    text = "Failed export shows an error message"
    cited = changed("src/export.py", f'check("{text}")')
    state, snapshot = review(text, cited, changed("src/other.py", "printExportError()"))
    assert not find_related_source(state, snapshot, "AC-01").examined
    state, snapshot = review(
        text, cited, changed("tests/test_pay.py", "assert displaysError()", "# printExportError()"),
    )
    assert [e.file_path for e in state.bundle.evidence] == ["src/export.py"]
    result = find_related_source(state, snapshot, "AC-01")
    assert not result.suggestions and result.weak_matches == 1


@pytest.mark.parametrize(("path", "comment", "kind"), [
    ("tests/test_pay.py", "# export error", "Test"),
    ("tests/test_pay.py", "setup() # export error", "Test"),
    ("web/pay.test.ts", "setup(); /* export error */ other();", "Test"),
    ("src/pay.py", "setup() # export error", "Implementation"),
    ("src/pay.js", "// export error", "Implementation"),
])
def test_prose_comment_matches_warn_and_leave_real_source_searchable(path, comment, kind):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = review(
        "Failed export shows an error message", changed(path, comment, "displaysExportError()"),
    )
    assert [item.excerpt for item in state.bundle.evidence] == [comment]
    original = state.model_dump_json()
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert (hint.line.file_path, hint.line.line_number) == (path, 2)
    for render in (export_html, export_markdown):
        assert f"{kind} matches only in comments · <code>error</code>, <code>export</code>" in (
            render(state)
        )
    assert state.model_dump_json() == original


@pytest.mark.parametrize("line", [
    'assert message == "export error"', 'check("# export error")',
    'assert export()  # error', 'assert export()  # export error',
])
def test_prose_comment_warning_requires_all_keyword_hits_to_be_in_comments(line):
    from scopeproof_core.reporting.exporters import export_markdown

    state, snapshot = review(
        "Failed export shows an error message",
        changed("tests/test_pay.py", "# export error", line, "displaysExportError()"),
    )
    assert len(state.bundle.evidence) == 2
    assert not find_related_source(state, snapshot, "AC-01").suggestions
    assert "matches only in comments" not in export_markdown(state)


@pytest.mark.parametrize("line", [
    'test.skip("export error", handler);',
    'it("export error", () => {',
    'describe("export error", setup); // export error',
    'test(label("export error", locale), handler);',
])
def test_prose_title_does_not_close_lookup_or_become_an_identifier_target(line):
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    state, snapshot = review(
        "Failed export shows an error message",
        changed("web/download.test.ts", line, "expect(displaysExportError())"),
    )
    assert [e.excerpt for e in state.bundle.evidence] == [line]
    assert not automatic_test_gaps(state.bundle, "AC-01").targets
    before = state.model_dump_json()
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.line_number == 2
    for render in (export_markdown, export_html):
        report = render(state)
        assert "Check test titles or disabled declarations · <code>error</code>, " in report
        assert "Test matches only in comments" not in report
    assert state.model_dump_json() == before


def test_prose_title_with_live_keyword_assertion_does_not_claim_title_only_match():
    from scopeproof_core.reporting.exporters import export_markdown

    state, snapshot = review(
        "Failed export shows an error message",
        changed("web/download.test.js", 'test("export error", () => expect("export error"));'),
    )
    assert state.bundle.evidence
    assert not find_related_source(state, snapshot, "AC-01").suggestions
    assert "Check test titles" not in export_markdown(state)


def test_explicit_identifier_bridges_implementation_and_test_definition_only():
    implementation = changed("src/pay.py", "    emit(checkoutDeclined)")
    tests = changed("tests/test_fee.py", "def testCheckoutDeclined():")
    state, snapshot = review("Record checkout_declined after rejection", tests, implementation)
    assert not state.bundle.evidence
    result = find_related_source(state, snapshot, "AC-01")
    assert [(hint.line.evidence_type.value, hint.line.evidence_level.value)
            for hint in result.suggestions] == [("implementation", "E1"), ("test", "E2")]
    assert result.shared_names == ("checkout_declined",)
    snapshot.files.reverse()
    assert find_related_source(state, snapshot, "AC-01") == result


def test_advisory_lookup_requires_an_active_matching_review_and_known_criterion():
    state, snapshot = review("Record checkout_declined", changed("a.py", "checkoutDeclined()"))
    with pytest.raises(ValueError):
        find_related_source(state, snapshot, "AC-07")
    with pytest.raises(ValueError):
        find_related_source(state, snapshot.model_copy(update={"head_sha": "b" * 40}), "AC-01")
    state.criteria_revision.confirmed = False
    with pytest.raises(ValueError):
        find_related_source(state, snapshot, "AC-01")


def test_reuses_source_exclusions_and_never_resurfaces_ambiguous_coordinates():
    duplicate = changed("dup.py", "checkoutDeclined()")
    duplicate.lines *= 2
    truncated = changed("truncated.py", "checkoutDeclined()")
    truncated.truncated = True
    removed = changed("r.py", "checkoutDeclined()")
    removed.status = "removed"
    state, snapshot = review("Record checkout_declined", duplicate, truncated, removed)
    stale = RetrievedFile(path="other.py", content="checkoutDeclined()", commit_sha="c" * 40,
                          retrieval_reason="Constructed")
    assert not find_related_source(state, snapshot, "AC-01", [stale]).suggestions
    fresh = stale.model_copy(update={"commit_sha": snapshot.head_sha})
    assert not find_related_source(state, snapshot, "AC-01", [fresh, fresh]).suggestions
    hint, = find_related_source(state, snapshot, "AC-01", [fresh]).suggestions
    assert hint.line.file_path == "other.py"


def test_never_replaces_automatic_candidates():
    state, snapshot = review("Record checkout_declined", changed(
        "a.py", "checkout_declined()", "checkoutDeclined()",
    ))
    assert state.bundle.evidence
    assert not find_related_source(state, snapshot, "AC-01").suggestions


def test_discover_omitted_identifier_without_promoting_context_or_similar_names():
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/pay.py", *(["order_created()"] * 8), "order_cancelled()"),
        changed("src/other.py", "_order_cancelled()", "orderCancelled()"),
    )
    before = state.model_dump_json()
    assert len(state.bundle.evidence) == 8
    assert all(item.excerpt == "order_created()" for item in state.bundle.evidence)
    assert "order_cancelled" in state.bundle.evidence[-1].context_excerpt
    result = find_related_source(state, snapshot, "AC-01")
    hint, = result.suggestions
    assert (hint.line.file_path, hint.line.line_number) == ("src/pay.py", 9)
    assert "order_cancelled" in hint.explanation
    gap = "Uncited in automatic candidate lines: <code>order_cancelled</code>"
    assert gap in export_markdown(state)
    assert gap in export_html(state)
    with pytest.raises(ValueError, match="uncited identifier"):
        find_related_source(state, snapshot, "AC-01", identifier="order_created")
    assert before == state.model_dump_json()


def omitted_implementation(path="tests/test_pay.py"):
    return review(
        "Record order_created and order_cancelled",
        changed("src/pay.py", *(["order_created()"] * 8), "order_cancelled()"),
        changed("src/other.py", "_order_cancelled()", "orderCancelled()"),
        changed(path, "assert order_cancelled()"),
    )


@pytest.mark.parametrize(("text", "support", "hit", "source", "name"), [
    ("Record order_cancelled", "pkg/__mocks__/orders.test.ts", "order_cancelled()",
     "orderCancelled()", "order_cancelled"),
    ("Failed export shows an error message", "Fixtures/example.ts", "export_error()",
     "displaysExportError()", "error"),
])
def test_support_hits_leave_application_lookup_open(text, support, hit, source, name):
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.related_source import automatic_implementation_gaps

    state, snapshot = review(text, changed(support, hit), changed("src/orders.ts", source))
    before = state.model_dump_json(), snapshot.model_dump_json()
    assert [item.file_path for item in state.bundle.evidence] == [support]
    identifier = name if "_" in name else None
    hint, = find_related_source(state, snapshot, "AC-01", identifier=identifier).suggestions
    assert hint.line.file_path == "src/orders.ts"
    gaps = automatic_implementation_gaps(state.bundle, "AC-01")
    assert gaps.targets == ((name,) if identifier else ())
    assert not gaps.absent
    for report in (export_html(state), export_markdown(state)):
        assert f"Check implementation outside support files · <code>{name}</code>" in report
    assert (state.model_dump_json(), snapshot.model_dump_json()) == before


def test_support_paths_cannot_displace_source_hints_or_hide_a_real_match():
    from scopeproof_core.reviews.related_source import automatic_implementation_gaps

    text = "Record order_cancelled"
    example = changed("vendor/other.py", "orderCancelled()")
    state, snapshot = review(text, example)
    assert not find_related_source(state, snapshot, "AC-01").suggestions
    state, snapshot = review(text, example, changed("vendor_payments/pay.py", "orderCancelled()"))
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.file_path == "vendor_payments/pay.py"
    covered, _ = review(
        text, changed("testdata/pay.py", "order_cancelled()"),
        changed("src/pay.py", "order_cancelled()"),
    )
    assert not automatic_implementation_gaps(covered.bundle, "AC-01").support_matches


def comment_only_implementation(*extra):
    return review(
        "Record order_created and order_cancelled",
        changed("src/other.py", "    # TODO order_cancelled", *extra),
        changed("src/pay.py", *(["order_created()"] * 8), "order_cancelled()"),
        changed("tests/test_pay.py", "assert order_cancelled()"),
    )


@pytest.mark.parametrize("kind", ["implementation", "test"])
def test_inline_comment_cannot_hide_code_or_supply_a_test_reference(kind):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    mixed = 'matches("#pending", order_created())  # TODO order_cancelled'
    if kind == "implementation":
        files = [
            changed("src/a.py", mixed),
            changed("src/pay.py", *(["order_created()"] * 8), "order_cancelled()"),
            changed("tests/test_pay.py", "assert order_created()"),
        ]
        expected = ("src/pay.py", 9)
    else:
        files = [
            changed("src/pay.py", "order_created()", "order_cancelled()"),
            changed("tests/test_pay.py", "assert " + mixed, "def test_order_cancelled():"),
        ]
        expected = ("tests/test_pay.py", 2)
    state, snapshot = review("Record order_created and order_cancelled", *files)
    before = state.model_dump_json(), snapshot.model_dump_json()
    assert any(mixed in item.excerpt for item in state.bundle.evidence)
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert (hint.line.file_path, hint.line.line_number) == expected
    label = f"{kind.title()} matches only in comments · "
    for report in (export_html(state), export_markdown(state)):
        assert label + "<code>order_cancelled</code>" in report
        assert label + "<code>order_created</code>" not in report
    assert (state.model_dump_json(), snapshot.model_dump_json()) == before


@pytest.mark.parametrize(("line", "warning", "searchable"), [
    ("it.skip('order_cancelled', handler);", "Check test titles or disabled declarations", True),
    ("test('order_cancelled', handler);", "Check test titles or disabled declarations", True),
    ("// order_cancelled", "Test matches only in comments", False),
    ("it('order_cancelled', () => expect(order_cancelled()))", None, False),
])
@pytest.mark.parametrize("path", ["web/orders.spec.ts", "cypress/e2e/orders.cy.ts"])
def test_test_only_candidate_explains_weak_identifier_without_promoting_it(
    line, warning, searchable, path,
):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = review(
        "Record order_cancelled",
        changed(path, line, "expect(orderCancelled());"),
    )
    assert [e.excerpt for e in state.bundle.evidence] == [line]
    before = state.model_dump_json()
    for report in (export_html(state), export_markdown(state)):
        if warning:
            assert f"{warning} · <code>order_cancelled</code>" in report
        else:
            assert "Check test titles or disabled declarations" not in report
            assert "Test matches only in comments" not in report
        assert "Exact names absent from automatic test lines" not in report
    result = find_related_source(state, snapshot, "AC-01")
    assert [s.line.line_number for s in result.suggestions] == ([2] if searchable else [])
    assert state.model_dump_json() == before


def title_without_implementation():
    return review(
        "Record order_cancelled and order_created",
        changed("src/orders.ts", "orderCancelled()", "order_created()"),
        changed("web/orders.spec.ts", "test.skip('order_cancelled', handler);",
                "expect(orderCancelled());"),
    )


def test_title_match_allows_lookup_on_both_sides_of_a_requirement():
    state, snapshot = title_without_implementation()
    before = state.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    assert [hint.line.excerpt for hint in result.suggestions] == [
        "orderCancelled()", "expect(orderCancelled());",
    ]
    assert not find_related_source(
        state, snapshot, "AC-01", identifier="order_created",
    ).suggestions
    assert state.model_dump_json() == before


def test_comment_cannot_hide_implementation_or_count_as_a_test_lookup_anchor():
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.related_source import test_definition_identifiers

    state, snapshot = comment_only_implementation()
    before = state.model_dump_json(), snapshot.model_dump_json()
    assert len(state.bundle.evidence) == 8
    assert [e.excerpt for e in state.bundle.evidence if e.evidence_type.value == "implementation"
            and "order_cancelled" in e.excerpt] == ["# TODO order_cancelled"]
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    hint, = result.suggestions
    assert (hint.line.file_path, hint.line.line_number) == ("src/pay.py", 9)
    assert hint.line.excerpt == "order_cancelled()"
    label = "Implementation matches only in comments · "
    for report in (export_html(state), export_markdown(state)):
        assert label + "<code>order_cancelled</code>" in report
        assert "Exact names absent from automatic implementation lines" not in report
    assert (state.model_dump_json(), snapshot.model_dump_json()) == before

    covered, _ = comment_only_implementation("order_cancelled()")
    assert label not in export_markdown(covered)
    both, live = review(
        "Record order_cancelled",
        changed("src/other.py", "# order_cancelled"),
        changed("tests/test_pay.py", "# order_cancelled", "def test_order_cancelled():"),
    )
    assert not test_definition_identifiers(both.bundle, "AC-01")
    assert not find_related_source(both, live, "AC-01").suggestions


@pytest.mark.parametrize("path", ["docs/pay.md", "api/schema.ts"])
@pytest.mark.parametrize("implementation", [False, True])
def test_documented_identifier_keeps_test_lookup_open(path, implementation):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    code = [changed("src/pay.ts", "orderCancelled();")] if implementation else []
    state, snapshot = review(
        "Record order_cancelled", changed(path, "order_cancelled"), *code,
        changed("ui/pay.spec.ts", "expect(cancelledOrder());", "expect(orderCancelled());"),
    )
    assert [e.file_path for e in state.bundle.evidence] == [path]
    before = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    expected = [("src/pay.ts", 1)] if implementation else []
    assert [(s.line.file_path, s.line.line_number) for s in result.suggestions] == [
        *expected, ("ui/pay.spec.ts", 2),
    ]
    for render in (export_html, export_markdown):
        assert "Exact names absent from automatic test lines · <code>order_cancelled</code>" in (
            render(state)
        )
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize("extra", [
    [], [changed("tests/pay.go", "orderCancelled()")],
    [changed("ui/pay.spec.ts", "expect(order_cancelled());", "expect(orderCancelled());")],
])
def test_documented_name_cannot_displace_a_cited_test_or_infer_a_search(extra):
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    state, snapshot = review(
        "Record order_cancelled", changed("docs/pay.md", "order_cancelled"), *extra,
    )
    assert not automatic_test_gaps(state.bundle, "AC-01").targets
    assert not find_related_source(state, snapshot, "AC-01").suggestions


@pytest.mark.parametrize("path", ["tests/test_pay.py", "docs/pay.md"])
def test_non_implementation_citation_does_not_hide_an_omitted_implementation(path):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = omitted_implementation(path)
    before = state.model_dump_json(), snapshot.model_dump_json()
    assert len(state.bundle.evidence) == 8
    assert [item.file_path for item in state.bundle.evidence
            if "order_cancelled" in item.excerpt] == [path]
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    hint, = result.suggestions
    assert (hint.line.file_path, hint.line.line_number) == ("src/pay.py", 9)
    assert hint.line.excerpt == "order_cancelled()"
    gap = "Exact names absent from automatic implementation lines · <code>order_cancelled</code>"
    assert gap in export_markdown(state)
    assert gap in export_html(state)
    assert (state.model_dump_json(), snapshot.model_dump_json()) == before
    state.bundle.retrieval_diagnostics = []
    assert not find_related_source(state, snapshot, "AC-01").suggestions
    assert gap not in export_html(state)


@pytest.mark.parametrize("direct", [False, True])
def test_omitted_identifier_finds_exact_python_test_only_as_a_fallback(direct):
    declaration = "async def test_ORDER_CANCELLED():"
    later = "    assert order_cancelled()"
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", *(["order_created()"] * 8), "order_cancelled()"),
        changed("tests/test_a.py", *(["assert order_created()"] * 8),
                "# def test_order_cancelled():", "def test_order_cancelled_later():",
                "test_order_cancelled()"),
        changed("tests/test_b.py", declaration, later if direct else "    pass"),
    )
    before = state.model_dump_json(), snapshot.model_dump_json()
    assert all("order_cancelled" not in item.excerpt for item in state.bundle.evidence)
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    code, test = result.suggestions
    assert (code.line.file_path, code.line.line_number) == ("src/orders.py", 9)
    assert test.line.file_path == "tests/test_b.py"
    assert test.line.excerpt.strip() == (later.strip() if direct else declaration)
    assert ("Python test name" in test.explanation) is not direct
    assert result.shared_names == ("order_cancelled",)
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


def test_mixed_identifier_gaps_allow_a_separate_explicit_test_lookup():
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", *(["order_created()"] * 8), "order_cancelled()"),
        changed("tests/test_orders.py", "def test_order_created_later():",
                "async def test_order_created():"),
    )
    before = state.model_dump_json()
    default, = find_related_source(state, snapshot, "AC-01").suggestions
    assert default.line.excerpt == "order_cancelled()"
    result = find_related_source(state, snapshot, "AC-01", identifier="order_created")
    test, = result.suggestions
    assert test.line.file_path == "tests/test_orders.py"
    assert test.line.excerpt == "async def test_order_created():"
    assert result.examined == 2
    with pytest.raises(ValueError):
        find_related_source(state, snapshot, "AC-01", identifier="order_created_later")
    assert state.model_dump_json() == before


def test_identifier_gap_requires_recorded_diagnostics_and_an_unmatched_whole_token():
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/pay.py", "order_created()", "ORDER_CANCELLED()"),
    )
    for historical in (False, True):
        if historical:
            state.bundle.retrieval_diagnostics = []
        assert not find_related_source(state, snapshot, "AC-01").suggestions
        assert "Uncited in automatic candidate lines" not in export_html(state)
        assert "Uncited in automatic candidate lines" not in export_markdown(state)


@pytest.mark.parametrize("declaration", [
    "def test_order_created():", "    async def test_order_created(self):",
])
def test_missing_test_definition_can_be_inspected_beside_an_implementation_match(declaration):
    state, snapshot = review(
        "Emit order_created after saving",
        changed("src/orders.py", "emit(order_created)"),
        changed("tests/test_orders.py", "# def test_order_created():", "test_order_created()",
                "def test_order_created_later():", "def test_created_order():", declaration),
    )
    assert [e.evidence_type.value for e in state.bundle.evidence] == ["implementation"]
    original = state.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01")
    test, = result.suggestions
    assert (test.line.line_number, test.line.excerpt) == (5, declaration)
    assert "test_order_created" in test.explanation
    assert state.model_dump_json() == original


def comment_only_test(*extra, comment="    # TODO test order_cancelled"):
    return review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", "order_created()", "order_cancelled()"),
        changed("tests/test_orders.py", comment, "assert order_created()",
                "def test_order_cancelled_later():", "async def test_order_cancelled():", *extra),
    )


def test_python_comment_cannot_hide_an_unseen_test_declaration():
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = comment_only_test()
    before = state.model_dump_json()
    assert [e.excerpt for e in state.bundle.evidence if e.evidence_type.value == "test"
            and "order_cancelled" in e.excerpt] == ["# TODO test order_cancelled"]
    suggestion, = find_related_source(state, snapshot, "AC-01").suggestions
    assert suggestion.line.line_number == 4
    assert suggestion.line.excerpt == "async def test_order_cancelled():"
    label = "Test matches only in comments · "
    for report in (export_html(state), export_markdown(state)):
        assert label + "<code>order_cancelled</code>" in report
        assert label + "<code>order_created</code>" not in report
        assert "Exact names absent from automatic test lines" not in report
    assert state.model_dump_json() == before
    state.bundle.retrieval_diagnostics = []
    assert not find_related_source(state, snapshot, "AC-01").suggestions
    assert label not in export_html(state)

    covered, live = comment_only_test("assert order_cancelled()")
    assert not find_related_source(covered, live, "AC-01").suggestions
    assert label not in export_markdown(covered)


def omitted_test_reference(*lines):
    return review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", "order_cancelled()"),
        changed("tests/test_orders.py", *(["assert order_created()"] * 100), *lines),
    )


@pytest.mark.parametrize("marker", [
    "@pytest.mark.skip(reason='order_cancelled')",
    "@pytest.mark.skipif(not configured, reason='order_cancelled')",
    "pytest.skip('order_cancelled')",
    "pytest.xfail(order_cancelled())",
    "@pytest.mark.xfail(reason='order_cancelled')  # check failure",
    "@unittest.skip('order_cancelled')",
    "@unittest.skipUnless(enabled, 'order_cancelled')",
])
def test_python_skip_reasons_keep_assertion_lookup_open(marker):
    from scopeproof_core.reviews.related_source import automatic_test_gaps, saved_test_cautions

    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", "order_cancelled()"),
        changed("tests/test_orders.py", marker, "def test_old(): pass",
                *(["assert order_created()"] * 99), "assert order_cancelled()"),
    )
    before = state.model_dump_json(), snapshot.model_dump_json()
    cited, = [item for item in state.bundle.evidence if item.excerpt == marker]
    assert saved_test_cautions(cited)
    assert automatic_test_gaps(state.bundle, "AC-01").declaration_identifiers == (
        "order_cancelled",
    )
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 102 and hint.line.excerpt == "assert order_cancelled()"
    assert hint.line.evidence_level.value == "E2"
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize("marker", [
    "@pytest.mark.skip(reason='order_cancelled')",
    "@pytest.mark.skipif(orderCancelled(), reason='pending')",
    "pytest.skip('order_cancelled')",
    "pytest.xfail(order_cancelled())",
    "@unittest.skipIf(order_cancelled(), 'pending')",
])
def test_python_marker_arguments_cannot_hide_or_supply_an_omitted_test_match(marker):
    for extra in ([], ["assert order_cancelled()"]):
        state, snapshot = omitted_test_reference(marker, *extra)
        hints = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [h.line.excerpt for h in hints.suggestions] == extra


@pytest.mark.parametrize("marker", [
    't.Skip("order_cancelled")', 'if testing.Short() { t.Skipf("order_cancelled %s", env) }',
    'func Test_order_cancelled(t *testing.T) { t.Skip("order_cancelled") }',
    '/* temporarily disabled */ t.Skip("order_cancelled")',
])
def test_go_skip_reasons_cannot_hide_real_test_references(marker):
    from scopeproof_core.reviews.related_source import automatic_test_gaps, test_source_suffixes

    check = "require.True(t, order_cancelled())"
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("pkg/orders.go", "order_cancelled()"),
        changed("pkg/orders_test.go", marker, *(["order_created()"] * 100), check),
    )
    before = state.model_dump_json()
    assert len(state.bundle.evidence) == 8
    gaps = automatic_test_gaps(state.bundle, "AC-01")
    assert gaps.declaration_identifiers == ("order_cancelled",)
    assert test_source_suffixes(state.bundle, "AC-01") == {".go"}
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 102 and hint.line.excerpt == check
    assert hint.line.evidence_level.value == "E2" and state.model_dump_json() == before


@pytest.mark.parametrize("extra", [[], ["require.True(t, orderCancelled())"]])
def test_go_test_lookup_ignores_skip_arguments_comments_and_raw_string_bodies(extra):
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("pkg/orders.go", "order_cancelled()"),
        changed("pkg/orders_test.go", *(["order_created()"] * 100),
                "t.Skipf(orderCancelled())", "// orderCancelled()",
                "ok() /* orderCancelled() */", "msg := `line", "orderCancelled()", "`", *extra),
    )
    hints = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    assert [hint.line.excerpt for hint in hints.suggestions] == extra


def test_go_skip_reason_uses_only_a_visible_adjacent_test_parameter():
    from scopeproof_core.reviews.related_source import automatic_test_gaps, saved_test_cautions

    header = "func TestPending(localCase *testing.T) { // pending"
    reason = '    localCase.Skip("order_cancelled")'
    check = "require.True(t, order_cancelled())"
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("pkg/orders.go", "order_cancelled()"),
        changed("pkg/orders_test.go", header, reason, "}", *(["order_created()"] * 100), check),
    )
    original = state.model_dump_json()
    item, = [item for item in state.bundle.evidence if item.excerpt == reason.strip()]
    warning, = saved_test_cautions(item)
    assert "testing.T.Skip" in warning and "localCase" not in warning
    for context in (
        None, reason, reason + "\n" + header, header + "\n}\n" + reason,
        header + "\n" + reason + "\n" + reason, header.replace("localCase", "x") + "\n" + reason,
    ):
        assert not saved_test_cautions(item.model_copy(update={"context_excerpt": context}))
    gaps = automatic_test_gaps(state.bundle, "AC-01")
    assert gaps.declaration_identifiers == ("order_cancelled",)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == check and hint.line.line_number == 104
    assert state.model_dump_json() == original


def test_go_skip_receiver_expires_at_a_gap_before_a_candidate_call():
    call = "check.Skipf(orders.OrderCancelled())"
    actual = "require.True(t, orders.OrderCancelled())"
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("pkg/orders.go", "order_cancelled()"),
        changed("pkg/orders_test.go", *(["order_created()"] * 100),
                "func TestPending(check *testing.T) {", call, actual),
    )

    def lookup():
        hint, = find_related_source(
            state, snapshot, "AC-01", identifier="order_cancelled",
        ).suggestions
        return hint.line.excerpt

    assert lookup() == actual
    for line in snapshot.files[-1].lines[-2:]:
        line.line_number += 10
    assert lookup() == call


@pytest.mark.parametrize("start", [[], ["func TestCheck(check *testing.T) {"]])
def test_go_skip_prose_leaves_keyword_lookup_open(start):
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    marker = 'check.Skip("export error")' if start else 't.Skip("export error")'
    state, snapshot = review(
        "Failed export shows an error message",
        changed("pkg/pay_test.go", *start, marker, "require.True(t, displaysExportError())"),
    )
    gaps = automatic_test_gaps(state.bundle, "AC-01")
    assert set(gaps.declaration_terms) == {"error", "export"}
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.line_number == len(start) + 2
    live, source = review(
        "Failed export shows an error message",
        changed("pkg/pay_test.go", *start, marker, 'require.Equal(t, "export error", got)'),
    )
    assert not automatic_test_gaps(live.bundle, "AC-01").test_declarations
    assert not find_related_source(live, source, "AC-01").suggestions


def test_python_marker_prose_does_not_replace_a_keyword_assertion():
    from scopeproof_core.reporting.exporters import export_markdown
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    marker = '@pytest.mark.xfail(reason="export error")'
    state, snapshot = review(
        "Failed export shows an error message",
        changed(
            "tests/test_pay.py", marker, "def test_old(): pass", "assert displaysExportError()",
        ),
    )
    gaps = automatic_test_gaps(state.bundle, "AC-01")
    assert not gaps.targets and set(gaps.declaration_terms) == {"export", "error"}
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.line_number == 3
    assert "Check test titles or disabled declarations" in export_markdown(state)
    live, source = review(
        "Failed export shows an error message",
        changed("tests/test_pay.py", marker, 'assert response == "export error"'),
    )
    assert not automatic_test_gaps(live.bundle, "AC-01").test_declarations
    assert not find_related_source(live, source, "AC-01").suggestions


@pytest.mark.parametrize("fallback", ["pass", "def test_order_cancelled():"])
def test_omitted_test_reference_outside_candidate_limit(fallback):
    state, snapshot = omitted_test_reference(
        "assert ok  # order_cancelled", "assert order_cancelled_later()",
        fallback, "    assert ORDER_CANCELLED()",
    )
    before = state.model_dump_json(), snapshot.model_dump_json()
    assert len(state.bundle.evidence) == 8
    assert [e.excerpt for e in state.bundle.evidence if "order_cancelled" in e.excerpt] == [
        "order_cancelled()",
    ]
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.file_path == "tests/test_orders.py"
    assert (hint.line.line_number, hint.page_index) == (104, 1)
    assert hint.explanation == "Matching identifier order_cancelled"
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize(("path", "declaration"), [
    ("src/orders.ts", "export function orderCancelled() {}"),
    ("src/orders.ts", "export function orderCancelled<T>(order: T) {}"),
    ("src/orders.ts", "export function orderCancelled<T extends Models.Order>(order: T) {}"),
    ("src/orders.cts", "const orderCancelled = function<T extends Order>(order: T) {"),
    ("src/orders.mts", "const orderCancelled = async function notify<T extends Order>(id: T) {"),
    ("src/orders.ts", "function send(cb: () => void) { orderCancelled(); }"),
    ("src/orders.tsx", "events.orderCancelled<Models.Order[]>(orders)"),
    ("src/orders.mts", "return orderCancelled?.<Order, CancelReason>(order)"),
    ("src/orders.ts", "export const orderCancelled = <T>(id: T) => emit(id);"),
    ("src/orders.mts", "const orderCancelled = async <T, U>(id: T): Promise<U> => emit(id);"),
    ("src/orders.ts", "export const orderCancelled = async (id: string) => emit(id);"),
    ("src/orders.js", "let orderCancelled = id => emit(id)"),
    ("src/orders.ts", "const orderCancelled: EventHandler = async (id: string) => emit(id);"),
    ("src/orders.mts", "const orderCancelled: Actions.Cancel = id => emit(id);"),
    ("src/orders.mts", "const orderCancelled: Handler<Models.Order[], Reason> = id => emit(id);"),
    ("src/orders.ts", "let orderCancelled: Handlers.Cancel<Order> = function (order) {"),
    ("src/orders.js", "export const orderCancelled = function (order) { return emit(order); };"),
    ("src/orders.ts", "const orderCancelled: EventHandler = async function (id: string) {"),
    ("src/orders.mjs", "let orderCancelled = function handler(order) { return emit(order); };"),
    ("src/orders.ts", "const orderCancelled = async function (id: string): Promise<void> {"),
    ("src/orders.cjs", "events.orderCancelled?.(id);"),
    ("src/orders.tsx", "const orderCancelled = (): Promise<void> => send();"),
    ("src/orders.py", "def orderCancelled():"),
    ("pkg/orders.go", "func orderCancelled() bool { return true }"),
])
def test_exact_test_citation_preserves_a_related_implementation_hint(path, declaration):
    criterion = "Record order_cancelled"
    code = changed(path, declaration)
    state, snapshot = review(criterion, code)
    assert not state.bundle.evidence
    original, = find_related_source(state, snapshot, "AC-01").suggestions

    state, snapshot = review(
        criterion, code,
        changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
    )
    assert [e.evidence_type.value for e in state.bundle.evidence] == ["test"]
    before = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    hint, = result.suggestions
    assert hint.line == original.line and hint.line.evidence_level.value == "E1"
    assert hint.explanation == "Possible spelling of order_cancelled · orderCancelled"
    assert result == find_related_source(state, snapshot, "AC-01")
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize("binding", [
    "export const orderCancelled = () => emit();",
    "export const orderCancelled = function () { emit(); };",
    "export const orderCancelled = function<T extends Models.Order>(o: T) { emit(o); };",
])
def test_script_binding_lookup_stays_below_exact_matches_and_ignores_non_declarations(binding):
    exact = "emit(order_cancelled);"
    distractors = (
        "const orderCancelled = fallback;", "const orderCancelled = map(value => value);",
        "const orderCancelled: Handler = fallback;", "let orderCancelled: Handler;",
        "const orderCancelled: (id: string) => void = fallback;",
        "const orderCancelled: Handler<Order> = fallback;",
        "const orderCancelled: Handler<Order = id => emit(id);",
        "const orderCancelled: Handler<> = id => emit(id);",
        "const orderCancelled: Handler<List<Order>> = id => emit(id);",
        "const orderCancelled: Handler<A,B,C,D,E,F,G,H,I> = id => emit(id);",
        "const cancelledOrder = () => 1;", "const orderCancelledLater = id => id;",
        "const _orderCancelled = async () => 1;", "const $orderCancelled = () => 1;",
        "const orderCancelled = functionFactory(id);", "let orderCancelled = function(id);",
        "orderCancelled = function () { emit(); };", "const orderCancelled = wrap(function() {});",
        "// " + binding, "/*", binding, "*/", 'const text = "' + binding + '";',
        "const template = `", binding, "`;", "const orderCancelled = (id);",
    )
    for lines, expected in (([], []), ([binding], [binding]), ([binding, exact], [exact])):
        state, snapshot = review(
            "Record order_created and order_cancelled",
            changed("src/a.ts", *(["emit(order_created);"] * 100), *distractors, *lines),
            changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
        )
        before = state.model_dump_json(), snapshot.model_dump_json()
        hints = find_related_source(
            state, snapshot, "AC-01", identifier="order_cancelled",
        ).suggestions
        assert [hint.line.excerpt for hint in hints] == expected
        assert all(hint.page_index == 1 for hint in hints)
        assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize(("suffix", "binding"), [
    ("ts", "const orderCancelled: (id: string) => void = id => emit(id);"),
    ("cts", "let orderCancelled: () => boolean = function () { return active; };"),
    ("mts", "const orderCancelled: (id: number, reason?: M.Reason) => Promise<void> "
            "= async (id, reason) => notify(id, reason);"),
    ("tsx", "export const OrderCancelled: (props: Props) => JSX.Element = p => <View />;"),
])
def test_explicit_function_types_need_a_visible_implementation(suffix, binding):
    check = changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");')
    noise = (
        "declare const orderCancelled: (id: string) => void;",
        "const orderCancelled: (id: string) => void = fallback;",
        "const orderCancelled: (id: string) => void = memoize(id => emit(id));",
        "const orderCancelled: (id) => void = id => emit(id);",
        "const orderCancelled: () => = () => 1;",
        "const orderCancelled: () => void = function ();",
        "// " + binding, "const text = '" + binding + "';",
    )
    exact = "emit(order_cancelled);"
    for extra, expected in [([], []), ([binding], [binding]), ([binding, exact], [exact])]:
        state, snapshot = review(
            "Record order_created and order_cancelled",
            changed("src/orders." + suffix, *(["emit(order_created);"] * 100), *noise, *extra),
            changed("src/other.js", binding), changed("src/types.d.ts", binding), check,
        )
        before = state.model_dump_json(), snapshot.model_dump_json()
        hints = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [h.line.excerpt for h in hints.suggestions] == expected
        assert all(h.line.evidence_level.value == "E1" for h in hints.suggestions)
        assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize("binding", [
    "const orderCancelled = () => 1",
    "const orderCancelled = function () { return 1; };",
])
def test_function_bindings_only_offer_script_implementations(binding):
    state, snapshot = review(
        "Record order_cancelled", changed("src/orders.py", binding),
        changed("src/orders.js", binding.replace(" =", ": Handler ="),
                binding.replace(" =", ": Handler<Props> ="),
                "const orderCancelled = function (): boolean { return true; };"),
        changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
    )
    for check, source in ((state, snapshot), alternative_test_spelling(binding)):
        result = find_related_source(check, source, "AC-01", identifier="order_cancelled")
        assert not result.suggestions


@pytest.mark.parametrize("declaration", [
    "class OrderCancelled:", "class OrderCancelled(Event):",
    "class OrderCancelled(events.Event, Audit):",
])
def test_python_class_lookup_preserves_only_implementation_declarations(declaration):
    criterion = "Record order_cancelled"
    code = changed("src/orders.py", declaration, "    pass")
    check = changed("tests/test_orders.py", 'assert emitted.type == "order_cancelled"')
    state, snapshot = review(criterion, code)
    original, = find_related_source(state, snapshot, "AC-01").suggestions
    state, snapshot = review(criterion, code, check)
    assert [e.evidence_type.value for e in state.bundle.evidence] == ["test"]
    before = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    hint, = result.suggestions
    assert hint.line == original.line and hint.line.evidence_level.value == "E1"
    assert hint.explanation == "Possible spelling of order_cancelled · OrderCancelled"
    assert result == find_related_source(state, snapshot, "AC-01")
    assert before == (state.model_dump_json(), snapshot.model_dump_json())

    distractors = (
        "# " + declaration, '"""Example', declaration, '"""', f'example = "{declaration}"',
        "class OrderCancelledLater:", "class CancelledOrder:", "class OrderCancelled",
        "value = OrderCancelled()", "class OrderCancelled(other()):",
    )
    exact = "emit(order_cancelled)"
    for lines, expected in (([], []), ([declaration, exact], [exact])):
        state, snapshot = review(
            "Record order_created and order_cancelled",
            changed("src/orders.py", *(["emit(order_created)"] * 100), *distractors, *lines),
            check,
        )
        hints = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [hint.line.excerpt for hint in hints.suggestions] == expected

    state, snapshot = review(
        "Record order_created and order_cancelled", changed("src/orders.py", exact),
        changed("tests/test_orders.py", *(["check(order_created)"] * 100), declaration),
    )
    assert not find_related_source(
        state, snapshot, "AC-01", identifier="order_cancelled",
    ).suggestions


@pytest.mark.parametrize(("path", "line"), [
    ("src/event.js", "class OrderCancelled {"),
    ("src/event.mjs", "export default class OrderCancelled extends events.Base {"),
    ("src/event.ts", "export class OrderCancelled implements DomainEvent, audit.Entry {"),
    ("src/event.tsx", "class OrderCancelled extends Base implements DomainEvent {"),
    ("src/event.jsx", "export default function OrderCancelled({ id }) {"),
    ("src/event.js", "async function OrderCancelled(props) {"),
    ("src/event.tsx", "export function OrderCancelled(props: Props): JSX.Element {"),
    ("src/event.tsx", "export function OrderCancelled<T>(props: Props<T>): JSX.Element {"),
    ("src/event.tsx", "export function OrderCancelled<T extends Models.Event>(p:T): JSX.Element {"),
    ("src/event.mts", "export default function OrderCancelled<T extends Order, U>(x: T, y: U) {"),
    ("src/event.mts", "export default async function OrderCancelled<T, U>(x: T, y: U) {"),
    ("src/event.ts", "export default async function OrderCancelled(): Promise<void> {"),
    ("src/event.tsx", "export const OrderCancelled = <T,>(props: Props<T>) => <span />;"),
    ("src/event.tsx", "const OrderCancelled = <T, U>(x: T, y: U): JSX.Element => <View />;"),
    ("src/event.tsx", "let OrderCancelled = <T extends Models.Event>(props: T) => <View />;"),
    ("src/event.tsx", "export const OrderCancelled = (props: Props) => <span />;"),
    ("src/event.tsx", "export const OrderCancelled: React.FC<Props> = (props) => <span />;"),
    ("src/event.jsx", "const OrderCancelled = function (props) {"),
])
def test_pascal_case_hints_are_implementation_only_and_defer_to_exact_citations(path, line):
    check = changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");')
    state, snapshot = review("Record order_cancelled", changed(path, line), check)
    assert [e.evidence_type.value for e in state.bundle.evidence] == ["test"]
    before = state.model_dump_json(), snapshot.model_dump_json()
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.excerpt == line and hint.line.evidence_level.value == "E1"
    assert hint.explanation == "Possible spelling of order_cancelled · OrderCancelled"
    assert before == (state.model_dump_json(), snapshot.model_dump_json())

    exact = "emit(order_cancelled);"
    decoys = (
        "export abstract class OrderCancelled {", "export declare class OrderCancelled {",
        "class OrderCancelled extends mixin(Base) {", "class CancelledOrder {",
        "class OrderCancelledLater {", "class OrderCancelled", "new OrderCancelled()",
        "declare function OrderCancelled(): void;", "function OrderCancelled(props: Props);",
        "function OrderCancelled<T>(props: T): void;", "function OrderCancelled<>(x) {",
        "function OrderCancelled<Models.Order>() {", "function OrderCancelled<T[]>() {",
        "function OrderCancelled<A,B,C,D,E,F,G,H,I>() {",
        "function OrderCancelledLater(props) {", "function CancelledOrder() {",
        "const OrderCancelled = render;", "OrderCancelled(props)", "<OrderCancelled />",
        "const other = function OrderCancelled() {", "export const OrderCancelled: Handler;",
        "const example = '" + line + "';", "// " + line, "/*", line, "*/",
        "const text = `", line, "`;",
    )
    for extra in ([], [line, exact]):
        state, snapshot = review(
            "Record order_created and order_cancelled",
            changed(path, *(["emit(order_created);"] * 100), *decoys, *extra),
            changed("src/types.d.ts", "export class OrderCancelled {", line),
            changed("src/types.d.mts", line), changed("src/types.d.cts", line),
            changed("src/other.js", "class OrderCancelled implements Event {",
                    "function OrderCancelled(): JSX.Element {", "function OrderCancelled<T>() {"),
            changed("src/other.py", "function OrderCancelled(props) {"),
            check,
        )
        hints = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [row.line.excerpt for row in hints.suggestions] == ([exact] if extra else [])
    state, snapshot = alternative_test_spelling(line)
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    assert not result.suggestions


@pytest.mark.parametrize("declaration", [
    "func OrderCancelled() bool { return true }",
    "func (o *Order) OrderCancelled(ctx context.Context) (bool, error) {",
    "func (Order) OrderCancelled() {",
])
def test_go_implementation_lookup_requires_a_visible_function_and_keeps_exact_priority(declaration):
    check = changed("pkg/orders_test.go", 'require.Equal(t, "order_cancelled", got)')
    decoys = (
        "// order_cancelled", "// " + declaration, "/*", declaration, "*/",
        "var example = `", declaration, "`", 'var example = "' + declaration + '"',
        "func orderCancelled() bool", "func OrderCancelled() bool", "OrderCancelled()",
        "func OrderCancelledLater() {", "func CancelledOrder() {", "type OrderCancelled struct {",
    )
    exact = 'emit("order_cancelled")'
    for extra, target in (([], None), ([declaration], declaration)):
        state, snapshot = review(
            "Record order_cancelled", changed("pkg/orders.go", *decoys, *extra), check,
            changed("pkg/mock_test.go", declaration), changed("vendor/provider.go", declaration),
        )
        before = state.model_dump_json(), snapshot.model_dump_json()
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        if not target:
            assert not result.suggestions
        else:
            hint, = result.suggestions
            assert hint.line.file_path == "pkg/orders.go"
            assert hint.line.line_number == len(decoys) + 1 and hint.line.excerpt == declaration
            assert hint.line.evidence_level.value == "E1"
            assert hint.explanation == "Possible spelling of order_cancelled · OrderCancelled"
        assert before == (state.model_dump_json(), snapshot.model_dump_json())

    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("pkg/orders.go", *(["emit(order_created)"] * 100), declaration, exact), check,
    )
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == exact and hint.explanation == "Matching identifier order_cancelled"


@pytest.mark.parametrize(("path", "signature"), [
    ("src/a.d.ts", "export declare function orderCancelled<T>(value: T): void;"),
    ("src/a.d.mts", "export function orderCancelled(value: Order): void;"),
    ("src/a.d.cts", "  orderCancelled(value: Order): void;"),
    ("src/a.ts", "export declare function orderCancelled(value: Order): void;"),
    ("src/a.tsx", "export function orderCancelled<T>(props: T): JSX.Element;"),
    ("src/a.ts", "function orderCancelled<T extends Models.Order>(x: T): T;"),
    ("src/a.ts", "function orderCancelled<T extends >(x: T) {"),
    ("src/a.ts", "function orderCancelled<A,B,C,D,E,F,G,H,I extends Order>(x: A) {"),
    ("src/a.ts", "const orderCancelled = function<T extends Order>(o: T);"),
    ("src/a.js", "function orderCancelled<T extends Order>(o) {"),
    ("src/a.jsx", "const orderCancelled = function<T extends Order>(o) {"),
    ("src/a.d.ts", "function OrderCancelled<T extends Models.Order>(x: T) {"),
    ("src/a.mts", "// function OrderCancelled<T extends Models.Order>(x: T) {"),
    ("src/a.ts", "function orderCancelled(value: Order): void;"),
    ("src/a.ts", "  orderCancelled(value: Order): void;"),
    ("src/a.tsx", "abstract orderCancelled(value: Order): JSX.Element | null;"),
    ("src/a.ts", "abstract override orderCancelled(): Promise<Event>[];"),
    ("src/a.cts", "orderCancelled(): Result<Event, Error>[];"),
    ("src/a.cts", "orderCancelled<T>(value: T): Promise<void>"),
    ("src/a.mts", "interface Events { orderCancelled(): void }"),
    ("src/a.ts", "interface Events { orderCancelled(handler: () => void): void; }"),
    ("src/a.ts", "interface Events { orderCancelled(): Promise<Result<Order, Error>>; }"),
    ("src/a.mts", "orderCancelled<T>(f: (x: T) => void): Result<T, Error> | null;"),
    ("src/a.cts", "abstract orderCancelled<T extends Models.Order>(o: T): Promise<T>;"),
    ("src/a.ts", "orderCancelled<T extends Models.Order>(o: T)"),
    ("src/a.ts", "orderCancelled<T extends >(o: T): T {"),
    ("src/a.js", "orderCancelled<T extends Models.Order>(o) {"),
    ("src/a.ts", "type Events = { id(): number; orderCancelled(): void; };"),
])
def test_ambient_signatures_never_displace_a_generic_component_body(path, signature):
    body = "export function OrderCancelled<T>(props: Props<T>): JSX.Element {"
    for extra in ([], [body]):
        state, snapshot = review(
            "Record order_cancelled", changed(path, signature), changed("src/z.tsx", *extra),
            changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
        )
        before = state.model_dump_json(), snapshot.model_dump_json()
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [hint.line.excerpt for hint in result.suggestions] == extra
        assert all(hint.line.evidence_level.value == "E1" for hint in result.suggestions)
        assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize("line", [
    "orderCancelled(value: Order): void { emit(value); }",
    "orderCancelled<T>(value: T): Promise<void> { return save(value); }",
    "orderCancelled(handler: () => void): void { handler(); }",
    "orderCancelled(): Promise<Result<Order, Error>> { return save(); }",
    "public async orderCancelled<T extends Models.Order>(o: T): Promise<T> {",
    "class A { orderCancelled<T extends Event>(fn: (x: T) => void): Result<T, Error> {",
    "protected orderCancelled<T extends Order, U>(o: T, u: U) {",
    "interface E { notify(f: () => void): void; } orderCancelled();",
    "orderCancelled(value);",
    "return ready ? orderCancelled() : fallback();",
    "interface Other { other(): void; } orderCancelled();",
])
def test_typed_method_filter_preserves_bodies_and_real_calls(line):
    state, snapshot = review(
        "Record order_cancelled", changed("src/events.ts", line),
        changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
    )
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.excerpt == line and hint.line.evidence_level.value == "E1"


def test_generic_arrows_require_a_typescript_implementation_and_a_visible_arrow():
    generic = "const OrderCancelled = <T,>(value: T) => value;"
    state, snapshot = review(
        "Record order_cancelled",
        changed("src/other.js", generic), changed("src/component.jsx", generic),
        changed("src/events.d.ts", generic),
        changed("src/events.tsx", "const OrderCancelled = <T>(value: T) => value;",
                "const OrderCancelled = <T,>(value: T);",
                "const OrderCancelled = <T,>value => value;",
                "const OrderCancelled = <T,,>(value: T) => value;",
                "const OrderCancelled = <A,B,C,D,E,F,G,H,I>(v: A) => v;",
                "const OrderCancelled = <Models.Event>(v: T) => v;",
                "const OrderCancelled = <T,>(value: T) >= value;",
                "const OrderCancelled = <Component />;", "// " + generic, "/*", generic, "*/"),
        changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
    )
    before = state.model_dump_json()
    assert not find_related_source(state, snapshot, "AC-01").suggestions
    assert state.model_dump_json() == before


def test_implementation_spelling_ignores_comments_partial_and_reversed_calls():
    state, snapshot = review(
        "Record order_cancelled",
        changed("src/orders.ts", "ok(); // orderCancelled()", "/* orderCancelled() */",
                "cancelledOrder()", "orderCancelledLater()", "$orderCancelled()",
                "_orderCancelled()", "ordercancelled()"),
        changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
    )
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    assert not result.suggestions


@pytest.mark.parametrize(("path", "examples"), [
    ("src/orders.ts", ['log("orderCancelled()");', "ok(); /* orderCancelled() */ next();"]),
    ("src/orders.js", ["const example = `Try", "orderCancelled()", "`;",
                       "/* Example", "orderCancelled()", "*/"]),
    ("src/orders.py", ['print("orderCancelled()")', '"""Example', "orderCancelled()", '"""']),
])
def test_spelling_hint_skips_quoted_calls_and_comments(path, examples):
    test = changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");')
    for extra in ([], ['log("example", orderCancelled())']):
        state, snapshot = review("Record order_cancelled", changed(path, *examples, *extra), test)
        before = state.model_dump_json(), snapshot.model_dump_json()
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [hint.line.excerpt for hint in result.suggestions] == extra
        assert before == (state.model_dump_json(), snapshot.model_dump_json())


def alternative_test_spelling(*extra):
    return review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", "order_cancelled()"),
        changed("web/orders.spec.ts", *(["check(order_created);"] * 100),
                "// expect(orderCancelled())", "expect(cancelledOrder())",
                "expect(orderCancelledLater())", "expect($orderCancelled())",
                "expect(_orderCancelled())", "expect(ordercancelled())", *extra),
    )


@pytest.mark.parametrize(("fixture", "example", "real"), [
    (omitted_test_reference, ['"""Example', "def test_order_cancelled():", '"""'],
     "async def test_order_cancelled():"),
    (omitted_test_reference, ['"""Example', "assert order_cancelled()", '"""'],
     'assert event == "order_cancelled"'),
    (alternative_test_spelling, ["/* Example", "expect(order_cancelled())", "*/"],
     'expect(event).toBe("order_cancelled")'),
    (alternative_test_spelling, ["const example = `Try", "expect(order_cancelled())", "`;"],
     "expect(event).toBe(`order_cancelled`)"),
])
def test_example_lines_never_displace_real_test_references(fixture, example, real):
    for extra in ([], [real]):
        state, snapshot = fixture(*example, *extra)
        before = state.model_dump_json(), snapshot.model_dump_json()
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [hint.line.excerpt for hint in result.suggestions] == extra
        assert before == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize("title", [
    'it.skip("order_cancelled", () => {});',
    "test.todo('order_cancelled');",
    "test.skip('order_cancelled' + suffix, handler);",
    "it.fails(prefix + 'order_cancelled', callback);",
    "xit(makeTitle('order_cancelled'), handler);",
    "test.describe.skip(suiteName, () => expect(order_cancelled()));",
    "test . only . failing(dynamicName, () => expect(order_cancelled()));",
    "test.fixme('order_cancelled', handler);",
    'xit("order_cancelled", handler);',
    'describe.skip("order_cancelled", setup);',
    'test.describe.skip("order_cancelled", setup);',
    'test . describe . skip("disabled", () => expect(order_cancelled()));',
    "test.skip('disabled', () => expect(order_cancelled()));",
    "test.concurrent.skip('order_cancelled', handler);",
    "test.skip.each([1, 2])('order_cancelled', handler);",
    "it.skip.for<Case>(rows)('disabled', () => expect(order_cancelled()));",
    "test.skip.each<Case>(rows)('order_cancelled', handler);",
    "it.failing.each<[number, string]>(rows)('disabled', () => expect(order_cancelled()));",
    "test.skip.each<{value: string}>`cases`('order_cancelled', handler);",
    "it . skip . each([1])('disabled', () => expect(order_cancelled()));",
    "xit.each(values)('order_cancelled', handler);",
    "test.concurrent.skip.each(values)('order_cancelled', handler);",
    "test.skip.each`order_cancelled`('example', handler);",
    "test.failing('order_cancelled', handler);",
    "test . only . failing('order_cancelled', handler);",
    "test.fail.only('order_cancelled', handler);",
    "it.fails('expected failure', () => expect(order_cancelled()));",
])
def test_disabled_script_title_cannot_be_a_lookup_result_or_hide_an_assertion(title):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = alternative_test_spelling(title)
    assert not find_related_source(
        state, snapshot, "AC-01", identifier="order_cancelled",
    ).suggestions
    actual = 'expect(event.type).toBe("order_cancelled");'
    state, snapshot = alternative_test_spelling(title, actual)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == actual
    state, snapshot = script_test_reference(first=title)
    before = state.model_dump_json()
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 103
    for render in (export_markdown, export_html):
        assert "Check test titles or disabled declarations · <code>order_cancelled</code>" in (
            render(state)
        )
    assert state.model_dump_json() == before


@pytest.mark.parametrize("declaration", [
    "test.skipIf(isDev)('order_cancelled', handler);",
    "it . runIf (isReady())('order_cancelled', handler);",
    "describe.skipIf(isDev)('order_cancelled', setup);",
    "describe.runIf(isDev)('order_cancelled', setup);",
    "test.skipIf(false)('order_cancelled', () => expect(order_cancelled()));",
])
def test_conditional_script_declaration_does_not_hide_an_unconditional_test(declaration):
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    state, snapshot = script_test_reference(first=declaration)
    before = state.model_dump_json()
    assert automatic_test_gaps(state.bundle, "AC-01").test_declarations == ("order_cancelled",)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 103
    assert hint.line.excerpt == "expect(order_cancelled()).toBe(true);"
    assert state.model_dump_json() == before


@pytest.mark.parametrize("title", [
    'it("order_cancelled", handler);',
    "test.only('emits order_cancelled', () => {",
    "test.concurrent('emits order_cancelled', async () => {",
    '/* setup */ test("order_cancelled", callback);',
    "test.each(rows)('order_cancelled %s', callback);",
    "test.for(rows)('order_cancelled %s', callback);",
    "test.each<Case>(rows)('order_cancelled %s', callback);",
    "describe.each<Orders.Case>(rows)('order_cancelled', suite);",
    "it.concurrent.each([[1, 2]])('order_cancelled %i', handler);",
    "test.only.each`values`('order_cancelled', handler);",
    "test.describe.only('order_cancelled', setup);",
    "fit('order_cancelled', handler);",
    "fdescribe('order_cancelled', suite);",
])
def test_active_script_title_is_only_a_labeled_fallback(title):
    state, snapshot = alternative_test_spelling(title)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    label = "Suite title only" if "describe" in title else "Test title only"
    assert label in hint.explanation
    real = 'expect(event.type).toBe("order_cancelled");'
    state, snapshot = alternative_test_spelling(title, real)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == real


@pytest.mark.parametrize("extra", [[], ["expect(orderCancelled())"]])
def test_script_title_without_automatic_candidates_prefers_a_matching_body(extra):
    title = "test('orderCancelled', handler)"
    state, snapshot = review(
        "Record order_cancelled",
        changed("web/orders.spec.ts", "test.skip('orderCancelled', handler)", title, *extra),
    )
    assert not state.bundle.evidence
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.excerpt == (extra[0] if extra else title)
    assert ("Test title only" in hint.explanation) is (not extra)


@pytest.mark.parametrize("title", [
    "it.only('order_cancelled' + suffix, handler);",
    "test.only(makeTitle('other, case', 'order_cancelled'), handler);",
    "describe(names[order_cancelled], setup);",
    "test(format({name: 'order_cancelled', args: [1, 2]}), handler);",
    "test.each(rows)(prefix + 'order_cancelled', callback);",
    "test.for(rows)(prefix + 'order_cancelled', callback);",
    "it(`order_cancelled ${role}`, handler);",
])
def test_dynamic_registration_titles_leave_lookup_open_for_later_assertions(title):
    from scopeproof_core.reviews.related_source import automatic_test_gaps, script_test_registration

    state, snapshot = script_test_reference(first=title)
    before = state.model_dump_json()
    item, = [e for e in state.bundle.evidence if e.excerpt == title]
    assert script_test_registration(item) is None
    gaps = automatic_test_gaps(state.bundle, "AC-01")
    assert gaps.declaration_identifiers == ("order_cancelled",)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 103
    assert state.model_dump_json() == before
    other, snapshot = alternative_test_spelling(title)
    assert not find_related_source(
        other, snapshot, "AC-01", identifier="order_cancelled",
    ).suggestions


def test_dynamic_title_helpers_never_supply_spelling_matches():
    state, snapshot = alternative_test_spelling("it(title(orderCancelled()), handler);")
    assert not find_related_source(
        state, snapshot, "AC-01", identifier="order_cancelled",
    ).suggestions


@pytest.mark.parametrize("call", ["order_cancelled", "orderCancelled"])
def test_dynamic_title_keeps_same_line_callback_references(call):
    line = f"test(name('x, y', label), () => expect({call}()));"
    state, snapshot = alternative_test_spelling(line)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == line and "title" not in hint.explanation


@pytest.mark.parametrize(("callee", "marker"), [
    ("fit", "fit"), ("fdescribe", "fdescribe"),
    ("fit.each(rows)", "fit.each"), ("fdescribe.each`rows`", "fdescribe.each"),
])
def test_focused_aliases_separate_titles_from_live_assertions(callee, marker):
    from scopeproof_core.reviews.related_source import (
        automatic_test_gaps,
        saved_test_cautions,
        script_test_registration,
    )

    line = f"{callee}('order_cancelled', () => {{"
    state, snapshot = script_test_reference(first=line)
    before = state.model_dump_json()
    item, = [e for e in state.bundle.evidence if e.excerpt == line]
    gaps = automatic_test_gaps(state.bundle, "AC-01")
    assert gaps.declaration_identifiers == ("order_cancelled",)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 103
    assert saved_test_cautions(item)[0].startswith(marker + " may limit which other tests")
    expected = ("order_cancelled", "fit") if callee == "fit" else None
    assert script_test_registration(item) == expected
    assert state.model_dump_json() == before


@pytest.mark.parametrize("line", [
    "fit(order_cancelled, data);", "fit('order_cancelled');",
    "fit('order_cancelled', 2);", "fit('order_cancelled', null);",
    "model.fit('order_cancelled', handler);",
    "fit.skip('order_cancelled', handler);", "ftest('order_cancelled', handler);",
])
def test_fit_calls_without_a_visible_registration_are_not_jest_markers(line):
    from scopeproof_core.reviews.related_source import saved_test_cautions, script_test_registration

    state, _ = script_test_reference(first=line)
    item, = [e for e in state.bundle.evidence if e.excerpt == line]
    assert not saved_test_cautions(item)
    assert script_test_registration(item) is None


@pytest.mark.parametrize("title", [
    "test.each(rows)('order_cancelled', handler);",
    "test.for(rows)('order_cancelled', handler);",
    "it . concurrent . each([[1], [2]])('order_cancelled %s', handler);",
    "it.for<Case>(rows)('order_cancelled', handler);",
    "describe.each(values)('order_cancelled', suite);",
    "describe.for`values`('order_cancelled', suite);",
    "test.each<{value: number; extra?: string}>`data`('order_cancelled', handler);",
])
def test_parameterized_title_never_hides_a_later_assertion(title):
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    state, snapshot = script_test_reference(first=title)
    before = state.model_dump_json()
    assert len(state.bundle.evidence) == 8
    gaps = automatic_test_gaps(state.bundle, "AC-01")
    assert gaps.declaration_identifiers == ("order_cancelled",)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 103
    assert hint.explanation == "Matching identifier order_cancelled"
    assert state.model_dump_json() == before


@pytest.mark.parametrize(("callee", "warning"), [
    ("test.skip.each<Case>", "test.skip.each can mark a disabled"),
    ("test.skip.for<Case>", "test.skip.for can mark a disabled"),
    ("it . only . for", "it.only.for may limit"),
    ("test.fails.for", "test.fails.for can mark an expected failure"),
    ("test.for", ""),
    ("test.skip.forEach", ""),
    ("test.skip.format", ""),
    ("it.only.each<[number, number]>", "it.only.each may limit"),
    ("test.failing.each<{expected: string}>", "test.failing.each can mark an expected failure"),
    ("test.each<Case>", ""),
    ("test.skip.each < limit > ", ""),
])
def test_typed_table_cautions_do_not_identify_a_case(callee, warning):
    from scopeproof_core.reviews.related_source import saved_test_cautions, script_test_registration

    line = f"{callee}(rows)('order_cancelled', handler);"
    state, _ = script_test_reference(first=line)
    item, = [e for e in state.bundle.evidence if e.excerpt == line]
    assert script_test_registration(item) is None
    cautions = saved_test_cautions(item)
    assert bool(cautions) == bool(warning)
    if warning:
        assert cautions[0].startswith(warning)


@pytest.mark.parametrize("method", ["each", "for"])
def test_table_type_field_is_not_a_test_reference(method):
    state, snapshot = alternative_test_spelling(
        f"test.{method}<{{order_cancelled: boolean}}>(rows)('event', handler);",
    )
    assert not find_related_source(
        state, snapshot, "AC-01", identifier="order_cancelled",
    ).suggestions


@pytest.mark.parametrize("callee", [
    "test", "test.each(rows)", "it.only.each([1, 2])", "test.each<Case>(rows)",
    "fit", "fit.each(rows)", "test.for<Case>(rows)",
])
def test_script_title_lookup_keeps_an_exact_assertion_on_the_same_line(callee):
    line = f'{callee}("order_cancelled", () => expect(event.type).toBe("order_cancelled"));'
    state, snapshot = alternative_test_spelling(line)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.explanation == "Matching identifier order_cancelled"


def test_comment_after_spelling_does_not_displace_it_or_hide_later_code():
    spelling = "expect(orderCancelled())"
    for end, expected in [("*/", spelling), ("*/ expect(order_cancelled())", None)]:
        state, snapshot = alternative_test_spelling(
            spelling, "/* Example", "order_cancelled()", end,
        )
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [hint.line.excerpt for hint in result.suggestions] == [expected or end]


def test_multiline_example_does_not_supply_a_related_name_without_candidates():
    state, snapshot = review(
        "Record order_cancelled",
        changed("src/orders.ts", "/* Example", "orderCancelled()", "*/", "emit(orderCancelled)"),
    )
    assert not state.bundle.evidence
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.line_number == 4


def test_fragment_gap_ends_comment_context():
    state, snapshot = alternative_test_spelling("/* Example", "expect(order_cancelled())")
    snapshot.files[-1].lines[-1].line_number += 10
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 118


@pytest.mark.parametrize("title", [
    "test('orderCancelled', handler);", "it.each(items)('fires orderCancelled %s', callback);",
    "test.describe.parallel.only('orderCancelled', setup);",
])
def test_title_spelling_is_a_last_resort_for_implementation_names(title):
    for preferred in (
        "", "test('order_cancelled', handler)", "expect(orderCancelled())",
        "expect(order_cancelled())",
    ):
        state, snapshot = alternative_test_spelling(title, preferred)
        before = state.model_dump_json()
        hint, = find_related_source(
            state, snapshot, "AC-01", identifier="order_cancelled",
        ).suggestions
        assert hint.line.excerpt == (preferred or title)
        if not preferred:
            label = "Suite" if "describe" in title else "Test"
            assert hint.explanation == (
                f"{label} title only · Possible spelling of order_cancelled · orderCancelled"
            )
            assert hint.names == ("order_cancelled",)
        assert len(state.bundle.evidence) == 8
        assert state.model_dump_json() == before


@pytest.mark.parametrize("title", [
    "test('orderCancelledLater', handler)", "test('cancelledOrder', handler)",
    "test('_orderCancelled', handler)", "test('$orderCancelled', handler)",
    "test('orderCancelled$', handler)", "test('ordercancelled', handler)",
    "test.skip('orderCancelled', handler)", "test.failing.each(data)('orderCancelled', run)",
    "it(`orderCancelled ${role}`, handler)",
])
def test_title_spelling_rejects_partial_names_and_dynamic_or_disabled_titles(title):
    state, snapshot = alternative_test_spelling(title)
    assert not find_related_source(
        state, snapshot, "AC-01", identifier="order_cancelled",
    ).suggestions


def test_spelling_skips_example_test_title_and_still_prefers_exact_event_strings():
    title = r'it("calls \"orderCancelled()\"", () => {'
    for reference in ('expect(orderCancelled())', 'expect(event).toBe("order_cancelled")'):
        state, snapshot = alternative_test_spelling(title, reference)
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert [hint.line.excerpt for hint in result.suggestions] == [reference]


@pytest.mark.parametrize("invocation", [
    "orderCancelled()", "events.orderCancelled?.(order)", "orderCancelled<Purchase>(order)",
    "events.orderCancelled?.<Order.Id, Error>(order)",
])
def test_missing_test_line_can_point_to_a_whole_camel_case_name_without_credit(invocation):
    state, snapshot = alternative_test_spelling(f"expect({invocation}).toBe(true);")
    before = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    hint, = result.suggestions
    assert (hint.line.file_path, hint.line.line_number) == ("web/orders.spec.ts", 107)
    assert hint.explanation == "Possible spelling of order_cancelled · orderCancelled"
    assert len(state.bundle.evidence) == 8
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


def test_optional_call_ignores_lookalikes_and_preserves_exact_priority():
    for builder, lines in (
        (omitted_test_reference, ["orderCancelled?.(x)"]),
        (alternative_test_spelling, [
            "orderCancelled?.handler()", "orderCancelledLater?.(x)", "$orderCancelled?.(x)",
            "/* orderCancelled?.(x) */", "const demo = 'orderCancelled?.(x)'",
            "// orderCancelled?.(x)", "const orderCancelled: Handler = id => id;",
        ]),
    ):
        state, snapshot = builder(*lines)
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert not result.suggestions
    state, snapshot = alternative_test_spelling("orderCancelled?.(x)", "order_cancelled(x)")
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == "order_cancelled(x)"
    state, snapshot = review(
        "Record order_cancelled", changed("src/a.js", "const orderCancelled: Handler = id => id;"),
        changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
    )
    assert not find_related_source(state, snapshot, "AC-01").suggestions


def test_alternative_spelling_can_find_python_test_source_but_never_a_prefixed_name():
    state, snapshot = omitted_test_reference("assert _orderCancelled()", "assert orderCancelled()")
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.line_number == 102 and hint.line.excerpt == "assert orderCancelled()"
    assert hint.explanation == "Possible spelling of order_cancelled · orderCancelled"


def test_alternative_spelling_abstains_on_partial_names_and_prefers_exact_matches():
    state, snapshot = alternative_test_spelling("ok(); // orderCancelled()")
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    assert not result.suggestions
    state, snapshot = alternative_test_spelling("orderCancelled()", "order_cancelled()")
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == "order_cancelled()"
    state, snapshot = omitted_test_reference("orderCancelled()", "def test_order_cancelled():")
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == "def test_order_cancelled():"


def script_test_reference(path="web/orders.spec.ts", first="// order_cancelled"):
    return review(
        "Record order_created and order_cancelled",
        changed("src/orders.ts", "order_cancelled();"),
        changed(path, first, *(["check(order_created);"] * 99),
                "expect(order_cancelled_later());", "ok(); // order_cancelled",
                "expect(order_cancelled()).toBe(true);"),
    )


@pytest.mark.parametrize(("path", "first", "comment"), [
    ("web/orders.spec.ts", "// order_cancelled", True),
    ("web/orders.spec.ts", "  /* order_cancelled */  ", True),
    ("web/orders.spec.ts", "/* order_cancelled */ check(order_created);", True),
    ("web/orders.test.js", "start(); /* order_cancelled */ check(order_created);", True),
    ("web/orders.spec.tsx", "/* setup */ check(order_created); /* order_cancelled */ ok();", True),
    ("web/orders.test.js", "check(order_created); /* TODO order_cancelled */", True),
    ("web/orders.test.jsx", 'get("https://example.org"); // order_cancelled', True),
    ("tests/orders.js", "check(order_created);", False),
])
def test_script_test_hint_ignores_comments_and_lookalikes(path, first, comment):
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = script_test_reference(path, first)
    original = state.model_dump_json(), snapshot.model_dump_json()
    assert len(state.bundle.evidence) == 8
    assert all(item.line_start < 101 for item in state.bundle.evidence)
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert (hint.line.file_path, hint.line.line_number, hint.page_index) == (path, 103, 1)
    assert hint.explanation == "Matching identifier order_cancelled"
    label = (
        "Test matches only in comments" if comment
        else "Exact names absent from automatic test lines"
    )
    for render in (export_markdown, export_html):
        assert label + " · <code>order_cancelled</code>" in render(state)
    assert original == (state.model_dump_json(), snapshot.model_dump_json())


@pytest.mark.parametrize("comment", [
    "ok(); // order_cancelled", "/* order_cancelled */",
    "start(); /* order_cancelled */ check(order_created);",
])
def test_script_comment_alone_cannot_hide_the_implementation_or_anchor_a_test(comment):
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/orders.ts", comment, *(["order_created();"] * 8),
                "order_cancelled();"),
        changed("web/orders.test.ts", "expect(another_event());"),
    )
    assert not automatic_test_gaps(state.bundle, "AC-01").comments_only
    assert "order_cancelled" not in automatic_test_gaps(state.bundle, "AC-01").targets
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert (hint.line.file_path, hint.line.line_number) == ("src/orders.ts", 10)


@pytest.mark.parametrize("line", [
    'expect("https://example.org").toContain(order_cancelled);',
    'expect("/*").toContain(order_cancelled); /* note */',
    "/* setup */ expect(order_cancelled()); /* end */",
    '/* setup */ expect(event).toBe("order_cancelled"); // end',
    "expect(order_cancelled()); /* note */ ok();",
    "expect(order_cancelled()); /* note */",
])
def test_comment_delimiters_do_not_hide_script_evidence(line):
    from scopeproof_core.reviews.related_source import automatic_test_gaps

    state, snapshot = review(
        "Record order_cancelled", changed("src/orders.js", "order_cancelled();"),
        changed("web/orders.test.js", line),
    )
    assert not automatic_test_gaps(state.bundle, "AC-01").targets
    assert not find_related_source(state, snapshot, "AC-01").suggestions


def partial_test_citations():
    return review(
        "Emit order_created and order_cancelled",
        changed("src/orders.py", "order_created()", "order_cancelled()"),
        changed("tests/test_orders.py", "def test_order_created():", "    assert ORDER_CREATED()",
                "def test_order_cancelled():"),
    )


def test_separate_test_lookup_for_an_identifier_missing_from_the_cited_tests():
    from scopeproof_core.reporting.exporters import export_html, export_markdown

    state, snapshot = partial_test_citations()
    original = state.model_dump_json()
    cited_tests = [e for e in state.bundle.evidence if e.evidence_type.value == "test"]
    assert [e.excerpt for e in cited_tests] == ["assert ORDER_CREATED()"]
    assert "test_order_cancelled" in cited_tests[0].context_excerpt
    hint, = find_related_source(state, snapshot, "AC-01").suggestions
    assert hint.line.excerpt == "def test_order_cancelled():"
    with pytest.raises(ValueError):
        find_related_source(state, snapshot, "AC-01", identifier="order_created")
    for export in (export_html, export_markdown):
        report = export(state)
        label = "Exact names absent from automatic test lines · "
        assert label + "<code>order_cancelled</code>" in report
        assert label + "<code>order_created</code>" not in report
    assert state.model_dump_json() == original


@pytest.mark.parametrize(("suffix", "expected"), [("", ()), ("_later", ("order_cancelled",))])
def test_per_name_check_respects_cited_python_declarations_and_legacy_limits(suffix, expected):
    from scopeproof_core.reviews.related_source import names_without_test_lines

    state, _ = review(
        "Emit order_created and order_cancelled",
        changed("src/pay.py", "emit(order_created)", "emit(order_cancelled)"),
        changed("tests/test_pay.py", f"def test_order_cancelled{suffix}(order_created):"),
    )
    assert names_without_test_lines(state.bundle, "AC-01") == expected
    state.bundle.retrieval_diagnostics = []
    assert not names_without_test_lines(state.bundle, "AC-01")


def test_missing_test_definition_ignores_lookalikes_and_existing_test_candidates():
    for lines in (
        ["def test_order_created_later():", "def test_created_order():", "test_order_created()"],
        ["def test_order_created():", "    assert order_created()"],
    ):
        state, snapshot = review(
            "Emit order_created", changed("src/orders.py", "order_created()"),
            changed("tests/test_orders.py", *lines),
            changed("src/helper.py", "def test_order_created():"),
            changed("tests/test_orders.txt", "def test_order_created():"),
        )
        assert not find_related_source(state, snapshot, "AC-01").suggestions


def test_typescript_arguments_require_a_whole_call_and_keep_exact_priority():
    call = "orderCancelled<Payment>(x)"
    state, snapshot = alternative_test_spelling(
        "orderCancelled < value > (x)", "orderCancelled<Payment>", "orderCancelled<,>(x)",
        "orderCancelled<Payment>.then(fn)", "orderCancelledLater<Payment>(x)",
        "orderCancelled<Payment(x)", "orderCancelled<Value + Tax>(x)", "$" + call,
        "test.skip('demo', () => " + call + ")", "// " + call, f'log("{call}")',
    )
    result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
    assert not result.suggestions
    state, snapshot = alternative_test_spelling(call, "order_cancelled(x)")
    hint, = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled").suggestions
    assert hint.line.excerpt == "order_cancelled(x)"
    for path in ("src/code.py", "src/code.js", "src/code.jsx"):
        state, snapshot = review(
            "Record order_cancelled", changed(path, call),
            changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
        )
        assert not find_related_source(state, snapshot, "AC-01").suggestions


@pytest.mark.parametrize("identifier, exported, usage", [
    ("order_cancelled", "OrderCancelled", "require.True(t, orders.OrderCancelled(ctx))"),
    ("order_cancelled", "OrderCancelled", "if !OrderCancelled(ctx) {"),
    ("order_cancelled", "OrderCancelled", "require.True(t, OrderCancelled(ctx))"),
    ("http_error", "HTTPError", "err := api.HTTPError(resp)"),
])
def test_go_exported_calls_are_test_reading_hints_only(identifier, exported, usage):
    decoys = [
        f"func {exported}(ctx Context) bool {{", f"type checker interface {{ {exported}() }}",
        f"var fn = pkg.{exported}", f"require.True(t, pkg.{exported}Later())",
        f"t.Skipf(pkg.{exported}())", f"// {usage}", f'msg := "{usage}"',
        "/*", usage, "*/", "msg := `example", usage, "`",
    ]

    def lookup(*extra):
        state, snapshot = review(
            f"Record order_created and {identifier}",
            changed("pkg/events.go", f"{identifier}()"),
            changed("pkg/events_test.go", *(["order_created()"] * 100), *decoys, *extra),
        )
        before = state.model_dump_json(), snapshot.model_dump_json()
        result = find_related_source(state, snapshot, "AC-01", identifier=identifier)
        assert len(state.bundle.evidence) == 8
        assert before == (state.model_dump_json(), snapshot.model_dump_json())
        return result.suggestions

    assert not lookup()
    header = f"func Test{exported}(t *testing.T) {{"
    hit, = lookup(header, usage)
    assert hit.line.excerpt == usage and hit.page_index == 1
    assert hit.line.evidence_type.value == "test" and hit.line.evidence_level.value == "E2"
    assert hit.explanation == f"Possible spelling of {identifier} · {exported}"
    exact = f'require.Equal(t, "{identifier}", got)'
    preferred, = lookup(header, usage, exact)
    assert preferred.line.excerpt == exact


@pytest.mark.parametrize("identifier,name", [
    ("order_cancelled", "TestOrderCancelled"),
    ("order_cancelled", "Test_order_cancelled"),
    ("http_error", "TestHTTPError"),
])
def test_go_test_name_hints_require_the_complete_identifier_and_prefer_assertions(identifier, name):
    header = f"func {name}(t *testing.T) {{"
    decoys = [
        "// " + header, 'raw := "' + header + '"', f"{name}(t)",
        f"func {name}Later(t *testing.T) {{", "func TestCancelledOrder(t *testing.T) {",
        f"func {name}(t *testing.M) {{", header + ' t.Skip("pending") }',
    ]

    def lookup(*extra):
        state, snapshot = review(
            f"Record order_created and {identifier}",
            changed("pkg/orders.go", f"{identifier}()"),
            changed("pkg/orders_test.go", *(["order_created()"] * 100), *decoys, *extra),
        )
        original = state.model_dump_json()
        result = find_related_source(state, snapshot, "AC-01", identifier=identifier)
        assert state.model_dump_json() == original
        return result.suggestions

    assert not lookup()
    hit, = lookup(header)
    assert hit.line.excerpt == header and hit.page_index == 1
    assert hit.explanation == f"Possible Go test name for {identifier} · {name}"
    camel = "httpError" if identifier == "http_error" else "orderCancelled"
    for stronger in (f"require.True(t, {identifier}())", f"require.True(t, {camel}())"):
        hit, = lookup(header, stronger)
        assert hit.line.excerpt == stronger


@pytest.mark.parametrize("name", ["testOrderCancelled", "test_orderCancelled"])
def test_omitted_camelcase_test_declaration_stays_below_assertions_and_exact_names(name):
    declaration = f"    async def {name}(self):"
    decoys = (
        f"# def {name}():", f'doc = "def {name}():"', f"{name}()",
        f"def {name}Later(self):", "def testCancelledOrder(self):", "def test__OrderCancelled():",
    )

    def lookup(*lines):
        state, snapshot = omitted_test_reference(*decoys, *lines)
        before = state.model_dump_json()
        result = find_related_source(state, snapshot, "AC-01", identifier="order_cancelled")
        assert state.model_dump_json() == before
        return result.suggestions

    assert not lookup()
    hit, = lookup(declaration)
    assert hit.line.excerpt == declaration and hit.page_index == 1
    assert hit.explanation == f"Possible Python test name for order_cancelled · {name}"
    for stronger in ("def test_order_cancelled():", "assert order_cancelled()", "orderCancelled()"):
        hit, = lookup(declaration, stronger)
        assert hit.line.excerpt == stronger


@pytest.mark.parametrize(("word", "code"), [
    ("totals", "total"), ("total", "totals"), ("categories", "category"),
    ("category", "categories"), ("policies", "policy"), ("entry", "entries"),
    ("cookies", "cookie"), ("movies", "movie"), ("journeys", "journey"),
])
def test_trailing_s_lookup_is_advisory_and_exact_lines_win(word, code):
    text = (
        f"Calculate invoice {word} after applying discounts to orders "
        "with multiple eligible products"
    )
    call = f"invoice_{code}()"
    impl = changed("src/math.py", f"return {call}")
    test = changed("tests/test_math.py", f"assert {call} == expected")
    state, snapshot = review(text, impl, test)
    assert not state.bundle.evidence
    before = state.model_dump_json(), snapshot.model_dump_json()
    result = find_related_source(state, snapshot, "AC-01")
    assert len(result.suggestions) == 2 and not result.weak_matches
    assert result.shared_names == (f"invoice_{code}",)
    assert all(
        hint.explanation == f"Line matches invoice · possible wording variant of {word}: {code}"
        for hint in result.suggestions
    )
    assert (state.model_dump_json(), snapshot.model_dump_json()) == before
    state, snapshot = review(text, impl, test, changed("src/z.py", f"return invoice_{word}()"))
    assert not state.bundle.evidence
    best, fallback = find_related_source(state, snapshot, "AC-01").suggestions
    assert best.line.file_path == "src/z.py"
    assert fallback == result.suggestions[1]


@pytest.mark.parametrize(("phrase", "path", "line"), [
    ("invoice_totals", "src/math.py", "return invoice_total()"),
    ("invoice_categories", "src/math.py", "return invoice_category()"),
    ("invoice categories", "src/math.py", "return invoices_category()"),
    ("invoice categories", "src/math.py", "return invoice_categorie()"),
    ("invoice categories", "src/invoice.py", "return category()"),
    ("invoice category", "src/math.py", "return invoice_categorys()"),
    ("invoice journeys", "src/math.py", "return invoice_journeies()"),
    ("invoice cookies", "src/math.py", "return invoice_cooky()"),
    ("invoice series", "src/math.py", "return invoice_sery()"),
    ("invoice category categorie", "src/math.py", "return invoice_categories()"),
    ("invoice totals", "src/math.py", "return total()"),
    ("invoice totals", "src/invoice.py", "return total()"),
    ("invoice totals", "src/math.py", "return invoices_total()"),
    ("invoice totals", "src/math.py", "return invoice()  # total"),
    ("invoice totals", "tests/math.test.ts", "test.skip('invoice total', () => {})"),
    ("invoice totals", "src/math.py", "return invoice_invoices()"),
    ("invoice status", "src/math.py", "return invoice_statu()"),
    ("invoice class", "src/math.py", "return invoice_clas()"),
    ("invoice ids", "src/math.py", "return invoice_id()"),
])
def test_trailing_s_lookup_rejects_ambiguous_matches(phrase, path, line):
    text = f"Calculate {phrase} after applying discounts to orders with multiple eligible products"
    state, snapshot = review(text, changed(path, line))
    assert not find_related_source(state, snapshot, "AC-01").suggestions
