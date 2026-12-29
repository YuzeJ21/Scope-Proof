"""Literal file search preserves source policy, text and physical Git coordinates."""

import pytest

from scopeproof_core.reviews import selected_references as references
from scopeproof_core.schemas.models import (
    ChangedFile,
    ChangedLine,
    EvidenceSourceScope,
    LineChangeType,
)
from tests.reviews.test_selected_references import source_state


def search_fixture():
    return source_state([ChangedFile(
        path="src/search.py", status="modified", lines=[
            ChangedLine(change_type=LineChangeType.ADDED, line_number=number, content=text)
            for number, text in [
                (10, "  Match.*[x]  "), (200, "match plain"),
                (1002, "Straße = 'Kept'\t"),
                (1005, "<img src=x onerror=bad> **Match**"),
                (1006, ""), (1007, "x" * 4097),
            ]
        ],
    )])


def search(state, snapshot, **kwargs):
    return references.search_reference_page(
        state, snapshot, source_scope=EvidenceSourceScope.CHANGED_FILE,
        file_path="src/search.py", **kwargs,
    )


@pytest.mark.parametrize("query,numbers", [
    ("", [10, 200, 1002, 1005]), ("MATCH", [10, 200, 1005]),
    (".*[x]", [10]), ("STRASSE", [1002]), ("  ", [10]), ("^match$", []),
])
def test_search_is_literal_casefolded_and_preserves_exact_source(tmp_path, query, numbers):
    state, snapshot = search_fixture()
    before = state.model_dump_json(), snapshot.model_dump_json()
    page = search(state, snapshot, query=query)
    assert [line.line_number for line in page.lines] == numbers
    assert page.source.eligible_line_count == 4
    assert page.matching_line_count == len(numbers)
    assert page.page_count == (1 if numbers else 0)
    assert page.query == query
    if numbers == [10]:
        assert page.lines[0].excerpt == "  Match.*[x]  "
    if numbers == [1002]:
        assert page.lines[0].excerpt == "Straße = 'Kept'\t"
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


def alternate_name_sources():
    from tests.reviews.test_related_source import changed, review

    return review(
        "Prevent duplicate charges on retry. Deny expired cards.",
        changed("src/check.py", "PRIVATE_SOURCE = 1", "lookup(idempotencyKey)"),
        changed("tests/test_check.py", "def test_idempotency_key():", "    assert stub()"),
        changed("docs/usage.md", "idempotency-key"),
    )


def test_alternate_names_require_original_wording_and_explicit_searchable_terms():
    import json

    from scopeproof_core.reviews.reference_terms import NameRequest, compare_spellings
    from scopeproof_core.reviews.related_source import find_related_source

    state, snapshot = alternate_name_sources()
    before = state.model_dump_json(), snapshot.model_dump_json()
    assert not find_related_source(state, snapshot, "AC-01").suggestions
    request = NameRequest.for_review(state, "AC-01", "Private reviewer", "sources")
    prompt = request.prompt()
    assert "Prevent duplicate charges" in prompt
    for word in ("PRIVATE_SOURCE", "Private reviewer", "src/check", state.review.head_sha):
        assert word not in prompt
    idea = {"quote": "Prevent duplicate charges on retry.", "term": "idempotency_key"}
    answer = json.dumps({"context": request.context, "names": [idea]})
    for invalid in (
        answer.replace("duplicate charges", "unseen words"),
        answer.replace("Prevent duplicate charges on retry.", "duplicate charges"),
        answer.replace("idempotency_key", "../idempotency_key"),
        answer.replace("idempotency_key", "x.*"), answer.replace("idempotency_key", "abc()"),
        answer.replace('"term":', '"term":"one", "term":'),
        json.dumps({"context": request.context, "names": [idea, idea]}),
        json.dumps({"context": request.context, "names": [dict(idea, decision="pass")]}),
        answer + " " * 8192,
    ):
        with pytest.raises(ValueError):
            request.read(invalid)
    for who, context in (("Other", "sources"), ("Private reviewer", "changed")):
        with pytest.raises(ValueError):
            NameRequest.for_review(state, "AC-01", who, context).read(answer)
    name, = request.read(answer)
    counts = compare_spellings(state, snapshot, name.term)
    assert [(r.spelling, r.implementation, r.tests, r.other) for r in counts] == [
        ("idempotency_key", 0, 1, 0), ("idempotencyKey", 1, 0, 0),
        ("idempotency-key", 0, 0, 1), ("idempotency key", 0, 0, 0),
    ]
    with pytest.raises(ValueError):
        compare_spellings(state, snapshot.model_copy(update={"head_sha": "wrong"}), name.term)
    assert before == (state.model_dump_json(), snapshot.model_dump_json())


def test_across_files_only_counts_eligible_lines_at_the_current_head():
    from scopeproof_core.schemas.models import RetrievedFile
    from tests.reviews.test_related_source import changed

    state, snapshot = source_state([
        changed("tests/test_ci.py", "assert parse('[a].*')"),
        changed("src/hidden.py", "parse('[a].*')").model_copy(update={"truncated": True}),
        changed("src/other.py", "parse('abc')"),
    ])
    unchanged = [
        RetrievedFile(path="src/helpers.py", commit_sha=snapshot.head_sha,
                      retrieval_reason="Fixture", content="\nfound = '[A].*'\n"),
        RetrievedFile(path="src/stale.py", commit_sha="b" * 40,
                      retrieval_reason="Fixture", content="stale = '[a].*'"),
    ]
    search = references.search_loaded_references
    results = search(state, snapshot, "AC-01", "[a].*", unchanged_files=unchanged)
    assert [(m.source.file_path, m.match_count) for m in results if m.match_count] == [
        ("tests/test_ci.py", 1), ("src/helpers.py", 1),
    ]
    assert results[-1].first_uncited_line == 2
    assert all("found =" not in m.model_dump_json() for m in results)
    for bad in ("", "x" * 201, True):
        with pytest.raises(ValueError):
            search(state, snapshot, "AC-01", bad)
    with pytest.raises(ValueError):
        search(state, snapshot, "AC-99", "match")
    with pytest.raises(ValueError):
        search(state, snapshot.model_copy(update={"head_sha": "a" * 40}), "AC-01", "match")


def citation_fixture():
    from tests.reviews.test_related_source import changed, review

    return review(
        "Call charge_invoice for each payment",
        changed("src/charge.py", *["charge_invoice(payment)"] * 8, *["padding()"] * 99,
                "return charge_invoice(customer)"),
        changed("tests/test_payment.py", "assert charge_invoice(payment)"),
    )


def test_across_files_separates_automatic_citations_and_unseen_context():
    state, snapshot = citation_fixture()
    before = state.model_dump_json()
    code, test = references.search_loaded_references(state, snapshot, "AC-01", "CHARGE_INVOICE")
    assert code.match_count == 9 and test.match_count == 1
    assert test.kind.value == "test" and code.kind.value == "implementation"
    ids = state.bundle.findings[0].evidence_ids
    cited = {e.line_start for e in state.bundle.evidence
             if e.file_path == "src/charge.py" and e.evidence_id in ids}
    expected = sorted({*range(1, 9), 108} - cited)
    assert code.uncited_count == len(expected) and code.first_uncited_line == expected[0]
    assert code.uncited_page == (expected[0] - 1) // 100
    assert before == state.model_dump_json()


def test_search_reaches_later_source_without_global_cutoff_and_pages_matches():
    state, snapshot = source_state([ChangedFile(
        path="src/search.py", status="modified", lines=[
            ChangedLine(change_type=LineChangeType.ADDED, line_number=index * 2,
                        content=f"CONSTRUCTED needle line {index}")
            for index in range(1, 1204)
        ],
    )])
    first = search(state, snapshot, query="needle", page_index=0)
    last = search(state, snapshot, query="needle", page_index=12)
    assert (first.source.eligible_line_count, first.matching_line_count) == (1203, 1203)
    assert first.page_count == 13 and len(first.lines) == 100
    assert [line.line_number for line in last.lines] == [2402, 2404, 2406]
    exact = search(state, snapshot, query="needle line 1203")
    assert [line.line_number for line in exact.lines] == [2406]
    with pytest.raises(ValueError):
        search(state, snapshot, query="needle", page_index=13)


@pytest.mark.parametrize("query", [None, 1, True, "x" * 201, "界" * 201])
def test_query_limits_and_types_are_validated_before_search(query):
    state, snapshot = search_fixture()
    with pytest.raises(ValueError):
        search(state, snapshot, query=query)


def test_exact_query_bound_is_accepted_without_truncation():
    state, snapshot = search_fixture()
    page = search(state, snapshot, query="界" * 200)
    assert page.query == "界" * 200 and page.lines == ()


@pytest.mark.parametrize("page_index", [-1, True, 0.0, "0", 1])
def test_no_match_and_invalid_pages_never_default_to_another_page(page_index):
    state, snapshot = search_fixture()
    with pytest.raises(ValueError):
        search(state, snapshot, query="missing", page_index=page_index)


def test_unavailable_file_does_not_fall_back_to_available_source():
    state, snapshot = search_fixture()
    with pytest.raises(ValueError):
        references.search_reference_page(
            state, snapshot, source_scope=EvidenceSourceScope.CHANGED_FILE,
            file_path="src/absent.py", query="Match",
        )


def test_result_schema_rejects_forged_membership_counts_or_coordinates():
    state, snapshot = search_fixture()
    page = search(state, snapshot, query="match")
    for field, value in [("query", "absent"), ("matching_line_count", 5),
                         ("matching_line_count", 0), ("page_index", 1)]:
        payload = page.model_dump(mode="python")
        payload[field] = value
        with pytest.raises(ValueError):
            references.SelectableReferenceSearchPage.model_validate(payload)
    payload = page.model_dump(mode="python")
    payload["lines"] = tuple(reversed(payload["lines"]))
    with pytest.raises(ValueError):
        references.SelectableReferenceSearchPage.model_validate(payload)
