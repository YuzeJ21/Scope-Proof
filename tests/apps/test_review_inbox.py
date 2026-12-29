"""A reviewer can enter the flagged criterion directly from a bounded local preview."""

from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_saved_discovery import load_details
from tests.apps.test_streamlit_app import new_app
from tests.saved_comparison_fixture import saved_requirements_states
from tests.storage.test_review_inbox import accepted_report


def open_buttons(app):
    return [b for b in app.button if b.key and b.key.startswith("inbox_open_")]


def test_local_inbox_focus_opens_the_actual_disputed_criterion_without_changing_acceptance():
    store = JsonReviewStore(default_local_review_directory())
    store.save(saved_requirements_states()[0])
    state = accepted_report()
    path = store.save(state)
    before = path.read_bytes()
    app = new_app()
    assert not open_buttons(app)
    load_details(app)
    assert not app.exception and len(open_buttons(app)) == 2
    assert any("Saved JUnit failure" in t.value for t in app.text)
    app.selectbox(key="inbox_focus").set_value("Revisit acceptance").run()
    button, = open_buttons(app)
    assert "AC-02" in button.label
    button.click().run()
    assert not app.exception
    assert app.session_state["review_state"].review.review_id == state.review.review_id
    assert app.selectbox(key="selected_criterion").value == "AC-02"
    assert app.session_state["review_state"].review.final_acceptance
    assert path.read_bytes() == before


def test_local_inbox_honors_draft_and_stale_snapshot_guards():
    store = JsonReviewStore(default_local_review_directory())
    state = accepted_report()
    store.save(state)
    app = load_details(new_app())
    app.text_area(key="requirements_input").set_value("Keep my draft").run()
    assert open_buttons(app)[0].disabled
    assert not app.session_state["review_state"]
    app.text_area(key="requirements_input").set_value("").run()
    state.review.tool_version = state.bundle.review.tool_version = "0.0.changed"
    store.save(state)
    open_buttons(app)[0].click().run()
    assert not app.exception and not app.session_state["review_state"]
    assert any("saved review could not be opened" in error.value for error in app.error)
