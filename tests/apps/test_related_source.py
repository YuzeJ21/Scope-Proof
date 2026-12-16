"""Navigation through hints remains separate from choosing or saving a reference."""

from tests.apps.test_reference_search import app_for
from tests.reviews.test_related_source import changed, review


def test_opening_suggested_page_does_not_choose_a_line_or_record_evidence():
    state, snapshot = review(
        "Record checkout_declined after rejection",
        changed("src/pay.py", *(["other()"] * 101), "    emit(checkoutDeclined)"),
        changed("tests/test_fee.py", "def testCheckoutDeclined():"),
    )
    app = app_for(state, snapshot).run()
    assert not app.exception
    assert not app.toggle(key="related_source_AC-01").value
    assert not any("checkoutDeclined" in item.value for item in app.code)
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value is None
    assert app.selectbox(key="selected_reference_line").value is None
    assert any("Shared identifier" in item.value for item in app.text)
    assert any("test intent" in item.value for item in app.caption)
    assert any("src/pay.py" in item.value and "102" in item.value for item in app.text)
    app.button(key="inspect_related_implementation").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == "changed_file:src/pay.py"
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").options == ["101", "102"]
    assert app.selectbox(key="selected_reference_line").value is None
    app.selectbox(key="selected_reference_line").set_value(102).run()
    app.button(key="inspect_related_test").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == "changed_file:tests/test_fee.py"
    assert app.selectbox(key="selected_reference_page").value == 0
    assert app.selectbox(key="selected_reference_line").value is None


def test_weak_match_explains_abstention_without_disabling_manual_search():
    state, snapshot = review("Record checkout_declined", changed("src/pay.py", "declined()"))
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("No related lines" in item.value for item in app.caption)
    assert any("1 weak" in item.value for item in app.caption)
    assert not app.selectbox(key="selected_reference_source").disabled


def test_existing_candidates_use_automatic_path_only():
    state, snapshot = review(
        "Record checkout_declined", changed("src/pay.py", "checkout_declined()"),
    )
    app = app_for(state, snapshot).run()
    assert not app.exception
    assert not app.toggle


def test_related_source_in_the_workbench_keeps_decision_and_selection_unchanged():
    from tests.apps.test_selected_references import reference_app

    app = reference_app("    displayExportError()")
    app.selectbox(key="selected_criterion").set_value("AC-03").run()
    before = app.session_state["review_state"].model_dump_json()
    app.toggle(key="related_source_AC-03").set_value(True).run()
    assert not app.exception
    app.button(key="inspect_related_implementation").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == (
        "changed_file:src/reference_only.py"
    )
    assert app.selectbox(key="selected_reference_line").value is None
    assert app.button(key="save_selected_reference").disabled
    assert app.session_state["review_state"].model_dump_json() == before
