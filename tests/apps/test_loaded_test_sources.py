"""Uploaded case titles can lead to uncited static lines without changing evidence."""

from hashlib import sha256

import pytest
from streamlit.testing.v1 import AppTest

from tests.reviews.test_related_source import changed, review


def _sources():
    return review(
        "Display a friendly receipt",
        changed("tests/test_one.py", "def test_hidden():", "    assert f(42) == 'a'"),
        changed("tests/test_two.py", "def test_hidden():", "    assert f(3) == 'b'"),
        changed("src/ignored.py", "def test_hidden():"),
        changed("tests/title.test.ts", "test.skip('test_hidden[x]', () => {})"),
        changed("tests/inside.test.ts", "/*", "test('test_hidden[x]', () => {})", "*/"),
    )


def test_literal_title_precedes_parameter_fallback_without_collapsing_names():
    from scopeproof_core.reviews.related_source import find_loaded_tests

    state, snapshot = _sources()
    before = state.model_dump_json()
    function = sha256(b"test_hidden").hexdigest()
    title = sha256(b"test_hidden[x]").hexdigest()
    exact = find_loaded_tests(state, snapshot, title, python_function=function)
    assert exact.count == 1 and not exact.function_only
    assert exact.locations[0].file_path == "tests/title.test.ts"
    alternate = sha256(b"test_hidden[y]").hexdigest()
    partial = find_loaded_tests(state, snapshot, alternate, python_function=function)
    assert partial.count == 2 and partial.function_only
    assert [r.file_path for r in partial.locations] == ["tests/test_one.py", "tests/test_two.py"]
    assert not find_loaded_tests(state, snapshot, alternate).count
    assert not find_loaded_tests(state, snapshot, sha256(b"TEST_HIDDEN").hexdigest()).count
    with pytest.raises(ValueError):
        find_loaded_tests(state, snapshot.model_copy(update={"head_sha": "a" * 40}), title)
    assert state.model_dump_json() == before


def _dispute(state_json, snapshot_json):
    import streamlit as st

    from apps.web.ci_source import inspect_test_source, match_uploaded_cases
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.schemas.models import PullRequestSnapshot, ReviewState

    state = ReviewState.model_validate_json(state_json)
    st.session_state["review_state"] = state
    st.session_state["snapshot"] = PullRequestSnapshot.model_validate_json(snapshot_json)
    st.session_state["review_save_conflict"] = st.checkbox("Source conflict")
    st.text_area("Decision draft", key="draft")
    report = parse_ci_attempt(
        b'<testsuite name="suite"><testcase name="test_hidden"><failure/></testcase></testsuite>'
    )
    cases = match_uploaded_cases(state.bundle, report.junit_name_sha256, report.junit_variants)
    inspect_test_source(
        state.bundle, list(report.outcomes), uploaded=cases,
        trace_key="attempt2" if st.checkbox("Change input") else "attempt1",
    )


def test_follow_selected_failure_to_a_possible_definition():
    state, snapshot = review(
        "Display a friendly receipt",
        changed("tests/test_one.py", "def test_hidden():", "    # decoy()",
                "    label = 'decoy()'", "    assert cap_rows(11) == 10",
                "def test_other():", "    decoy()"),
        changed("src/a.py", "def cap_rows(n):", "    return min(n, 10)"),
        changed("src/b.py", "def cap_rows(n):", "    return min(n, 20)"),
        changed("src/c.py", "def decoy():", "    return None", "'''", "def cap_rows(n):", "'''"),
        changed("tests/test_copy.py", "def cap_rows(n):", "    return 0"),
    )
    assert not state.bundle.evidence
    before = state.model_dump_json()
    app = AppTest.from_function(_dispute, args=(before, snapshot.model_dump_json())).run()
    assert not app.exception and not app.code and not app.selectbox
    app.text_area[0].set_value("Check this boundary").run()

    def open_test():
        next(t for t in app.toggle if t.label == "Inspect loaded source for this case").set_value(
            True,
        ).run()
        assert any("cap_rows(11)" in c.value for c in app.code)
        next(t for t in app.toggle if t.label == "Find possible implementations").set_value(
            True,
        ).run()

    open_test()
    picker, = app.selectbox
    assert picker.value is None and len(picker.options) == 2
    assert all("cap_rows" in o and "line 4" in o for o in picker.options)
    assert not any("return min" in c.value for c in app.code)
    picker.select(picker.options[1]).run()
    assert any("return min(n, 20)" in c.value for c in app.code)
    assert not any("return min(n, 10)" in c.value for c in app.code)
    assert any("cannot establish" in c.value for c in app.caption)
    app.checkbox[1].check().run()
    assert not app.exception and not app.code and not app.selectbox
    open_test()
    app.checkbox[0].check().run()
    assert not app.code and not app.toggle
    assert app.session_state["draft"] == "Check this boundary"
    assert app.session_state["review_state"].model_dump_json() == before


@pytest.mark.parametrize(("path", "lines", "production", "definition"), [
    ("tests/report.test.ts", ["test('sample', () => {", "  // decoy()",
                              "  expect(capRows(11)).toBe(10)", "})"],
     "src/report.ts", "export const capRows = (n: number) => Math.min(n, 10)"),
    ("report_test.go", ["func TestSample(t *testing.T) {", "  /* decoy() */",
                        "  if CapRows(11) != 10 { t.Fail() }", "}"],
     "report.go", "func CapRows(n int) int {"),
])
def test_nearby_declarations_are_same_language_body_matches(path, lines, production, definition):
    from scopeproof_core.reviews.related_source import find_loaded_tests, nearby_declarations

    state, snapshot = review(
        "Display a friendly receipt", changed(path, *lines), changed(production, definition),
        changed("src/declarations.d.ts", "declare function capRows(n: number): number"),
        changed("src/copy.py", "def capRows(n):", "def CapRows(n):"),
        changed("src/decoy.ts", "export function decoy() {"),
        changed("src/decoy.go", "func decoy() {"),
    )
    title = b"TestSample" if path.endswith(".go") else b"sample"
    test, = find_loaded_tests(state, snapshot, sha256(title).hexdigest()).locations
    targets = nearby_declarations(state, snapshot, test)
    assert targets.count == 1
    lead, = targets.matches
    assert lead.lines == (3,) and lead.declaration.file_path == production
    with pytest.raises(ValueError):
        nearby_declarations(state, snapshot.model_copy(update={"head_sha": "0" * 40}), test)


def _panel(state_json, snapshot_json):
    import streamlit as st

    from apps.web.ci_source import inspect_test_source, match_uploaded_cases
    from scopeproof_core.importers.ci_attempt import parse_ci_attempt
    from scopeproof_core.schemas.models import PullRequestSnapshot, ReviewState

    state = ReviewState.model_validate_json(state_json)
    st.session_state["review_state"] = state
    st.session_state["snapshot"] = PullRequestSnapshot.model_validate_json(snapshot_json)
    st.session_state["review_save_conflict"] = st.checkbox("Source conflict")
    raw = (
        b'<testsuite name="suite"><testcase name="test_hidden[y]"><failure/></testcase>'
        b'<testcase name="test_hidden[x]"/></testsuite>'
    )
    report = parse_ci_attempt(raw)
    cases = match_uploaded_cases(state.bundle, report.junit_name_sha256, report.junit_variants)
    inspect_test_source(
        state.bundle, list(report.outcomes), key="report",
        uploaded=cases if not st.checkbox("Saved labels only") else (),
    )


def test_inspect_failure_without_citations_and_drop_on_conflict_or_detach():
    state, snapshot = _sources()
    assert not state.bundle.evidence
    before = state.model_dump_json()
    app = AppTest.from_function(_panel, args=(before, snapshot.model_dump_json())).run()

    def available():
        assert not app.exception
        return [s for s in app.selectbox if s.label == "Look for a reported test in loaded source"]

    choice, = available()
    assert choice.value is None and not app.code
    choice.select(choice.options[0]).run()
    assert any("Python function only" in c.value for c in app.caption)
    assert any("2 locations" in w.value for w in app.warning)
    picker = next(s for s in app.selectbox if s.label == "Possible declaration")
    assert picker.value is None and not app.code
    picker.select(picker.options[1]).run()
    assert any("assert f(3)" in c.value for c in app.code)
    choice, = available()
    choice.select(choice.options[1]).run()
    assert any("test.skip" in c.value for c in app.code)
    assert not any("assert f(3)" in c.value for c in app.code)
    assert app.session_state["review_state"].model_dump_json() == before
    app.checkbox[0].check().run()
    assert not available() and not app.code
    app.checkbox[0].uncheck().run()
    assert available()[0].value is None
    app.checkbox[1].check().run()
    assert not available() and not app.code
