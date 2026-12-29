"""Navigation through hints remains separate from choosing or saving a reference."""

import pytest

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


def test_partial_prose_inspection_opens_only_the_missing_test_page():
    from tests.reviews.test_related_source import partial_prose_review

    state, snapshot = partial_prose_review("src/export.py")
    before = state.model_dump_json()
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("No automatic test line" in item.value for item in app.caption)
    assert not any(b.key == "inspect_related_implementation" for b in app.button)
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_source").value == (
        "changed_file:tests/test_download.py"
    )
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None
    assert state.model_dump_json() == before


def test_support_warning_and_source_navigation_keep_the_saved_review_intact():
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app

    state, snapshot = review(
        "Failed export shows an error message",
        changed("fixtures/pay.py", "export_error()"),
        changed("src/pay.py", "displaysExportError()"),
    )
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    saved = _reopen(new_app(), state.review.review_id)
    assert "Check implementation outside support files · error, export" in [
        item.value for item in saved.text
    ]
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert any("support files" in item.value for item in app.caption)
    assert not any("only in comments" in item.value for item in app.caption)
    app.button(key="inspect_related_implementation").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == "changed_file:src/pay.py"
    assert app.selectbox(key="selected_reference_line").value is None
    assert any("fixtures/pay.py" in option for option in app.selectbox(
        key="selected_reference_source"
    ).options)
    assert record.read_bytes() == before


def test_prose_comment_warning_survives_reopening_and_live_inspection():
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app

    state, snapshot = review(
        "Failed export shows an error message",
        changed("tests/test_pay.py", "# export error", "assert displaysExportError()"),
    )
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    saved = _reopen(new_app(), state.review.review_id)
    assert "Test matches only in comments · error, export" in [t.value for t in saved.text]
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("only in comments" in item.value for item in app.caption)
    assert not any("No automatic test line" in item.value for item in app.caption)
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_line").value is None
    assert record.read_bytes() == before


def test_prose_title_warning_explains_the_lookup_without_claiming_comment_or_execution():
    state, snapshot = review(
        "Failed export shows an error message",
        changed("web/download.test.ts", 'test.todo("export error")',
                "expect(displaysExportError())"),
    )
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("test titles or disabled declarations" in c.value for c in app.caption)
    assert not any("only in comments" in c.value for c in app.caption)
    assert any("displaysExportError" in item.value for item in app.code)
    assert app.selectbox(key="selected_reference_line").value is None


def test_existing_candidates_use_automatic_path_only():
    state, snapshot = review(
        "Record checkout_declined", changed("src/pay.py", "checkout_declined()"),
    )
    app = app_for(state, snapshot).run()
    assert not app.exception
    assert not app.toggle


def source_review(*, accepted=True):
    from scopeproof_core.reviews.lifecycle import append_file_scope_decision, append_resolution
    from scopeproof_core.schemas.models import FileScopeDecision, HumanDecision, ResolutionEvent
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_source_attachment import load_matching, reopen

    state, snapshot = review(
        "Failed export shows an error message",
        changed("src/reference_only.py", *(["other()"] * 101), "    displayExportError()"),
    )
    state = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED, comment="Fixture review",
    ))
    state = append_file_scope_decision(state, FileScopeDecision(
        review_id=state.review.review_id, path=snapshot.files[0].path,
        head_sha=state.review.head_sha, criteria_revision_number=state.criteria_revision.number,
        normalized_criteria_sha256=(
            state.review.criteria_source_provenance.normalized_criteria_sha256
        ),
        disposition="outside_confirmed_criteria", reviewer="Fixture reviewer",
        note="Revisit this initial file disposition for the constructed review.",
    ))
    if accepted:
        state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = load_matching(reopen(state.review.review_id), snapshot)
    assert not app.exception and app.session_state["review_state"] == state
    return app, state, path, before


def test_accepted_inspection_resets_for_reviewer_and_hides_on_conflict():
    app, state, path, before = source_review()
    source = next(w for w in app.selectbox if w.label == "Reference source")
    source.set_value("changed_file:src/reference_only.py").run()
    assert any("1: other()" in c.value for c in app.code)
    assert not app.button(key="revoke_final_acceptance").disabled
    app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    source = next(w for w in app.selectbox if w.label == "Reference source")
    assert source.value is None
    assert not any("1: other()" in c.value for c in app.code)
    app.session_state["source_authority_guard"].block(state)
    app.run()
    assert not app.exception
    assert not any(w.label == "Reference source" for w in app.selectbox)
    assert any("Resolve the review or source conflict" in c.value for c in app.caption)
    assert app.session_state["review_state"] == state and path.read_bytes() == before


@pytest.mark.parametrize("accepted", [False, True])
def test_source_search_during_a_decision_draft_is_read_only(accepted):
    app, state, path, before = source_review(accepted=accepted)
    action = "revoke_final_acceptance" if accepted else "record_final_acceptance"
    app.button(key="add_final_acceptance_note").click().run()
    note = "Rechecked the error message before deciding."
    app.text_area(key="final_acceptance_note").set_value(note)
    next(t for t in app.toggle if t.label.startswith("Find related code")).set_value(True).run()
    next(b for b in app.button if b.label == "Inspect implementation page").click().run()
    assert not app.exception
    assert any("102:     displayExportError()" in c.value for c in app.code)
    search = next(t for t in app.text_input if t.label.startswith("Find text in this file"))
    search.set_value("EXPORTERROR").run()
    assert any("1 matching of 102" in c.value for c in app.caption)
    assert not any(w.key == "selected_reference_line" for w in app.selectbox)
    assert not any(w.key == "save_selected_reference" for w in app.button)
    assert app.text_area(key="final_acceptance_note").value == note
    assert not app.button(key=action).disabled
    assert not any(item.key == "selected_reference_action" for item in app.selectbox)
    assert all(button.disabled for button in app.download_button)
    assert app.session_state["review_state"] == state and path.read_bytes() == before
    app.button(key=action).click().run()
    after = app.session_state["review_state"]
    assert not app.exception and after.review.final_acceptance is not accepted
    assert after.resolution_events[-1].comment == note
    assert after.resolution_events[:-1] == state.resolution_events
    if accepted:
        assert app.selectbox(key="selected_reference_source").value is None
        assert app.text_input(key="selected_reference_query").value == ""


def test_queued_note_open_preserves_a_new_source_draft():
    app, state, path, before = source_review(accepted=False)
    source = "changed_file:src/reference_only.py"
    app.selectbox(key="selected_reference_source").set_value(source)
    app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == source
    assert not any(w.key == "final_acceptance_note" for w in app.text_area)
    assert app.button(key="add_final_acceptance_note").disabled
    assert app.session_state["review_state"] == state and path.read_bytes() == before


def test_clearing_acceptance_note_drops_inspection_without_starting_a_reference():
    app, state, path, before = source_review(accepted=False)
    app.button(key="add_final_acceptance_note").click().run()
    source = next(w for w in app.selectbox if w.label == "Reference source")
    source.set_value("changed_file:src/reference_only.py").run()
    search = next(w for w in app.text_input if w.label.startswith("Find text in this file"))
    search.set_value("displayExportError").run()
    app.button(key="clear_final_acceptance_note").click().run()
    assert not app.exception and not app.button(key="record_final_acceptance").disabled
    assert app.session_state["review_state"] == state and path.read_bytes() == before
    assert app.selectbox(key="selected_reference_source").value is None
    assert app.text_input(key="selected_reference_query").value == ""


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


def test_partial_coverage_can_navigate_to_each_missing_name_without_selecting_it():
    state, snapshot = review(
        "Record order_created, order_cancelled and order_paid",
        changed("src/pay.py", *(["order_created()"] * 8), "order_cancelled()", "order_paid()"),
    )
    app = app_for(state, snapshot).run()
    assert not app.exception
    app.toggle(key="related_source_AC-01").set_value(True).run()
    selector = app.selectbox(key="related_identifier_AC-01")
    assert selector.options == ["order_cancelled", "order_paid"]
    selector.set_value("order_paid").run()
    assert any("line 10" in text.value for text in app.text)
    app.button(key="inspect_related_implementation").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == "changed_file:src/pay.py"
    assert app.selectbox(key="selected_reference_line").value is None


def test_mixed_identifier_search_switches_from_an_omission_to_a_test_without_selection():
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", *(["order_created()"] * 8), "order_cancelled()"),
        changed("tests/test_orders.py", "def test_order_created():"),
    )
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("line 9" in item.value for item in app.text)
    target = app.selectbox(key="related_identifier_AC-01")
    assert target.options == ["Uncited identifier · order_cancelled", "Python test · order_created"]
    target.set_value("order_created").run()
    assert not app.exception
    assert any("test_order_created" in item.value for item in app.text)
    assert not any(b.key == "inspect_related_implementation" for b in app.button)
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_source").value == (
        "changed_file:tests/test_orders.py"
    )
    assert app.selectbox(key="selected_reference_line").value is None
    assert not any("Explicitly chosen" in t.value for t in app.text)
    app.selectbox(key="related_identifier_AC-01").set_value("order_cancelled").run()
    assert not app.exception
    assert any("line 9" in item.value for item in app.text)
    assert not any(b.key == "inspect_related_test" for b in app.button)


@pytest.mark.parametrize(("declaration", "reason"), [
    ("async def test_order_cancelled():", "Matching Python test name test_order_cancelled"),
    ("    def testOrderCancelled(self):",
     "Possible Python test name for order_cancelled · testOrderCancelled"),
])
def test_omitted_name_opens_its_matching_test_page_without_auto_selection(declaration, reason):
    state, snapshot = review(
        "Record order_created and order_cancelled",
        changed("src/orders.py", *(["order_created()"] * 8), "order_cancelled()"),
        changed("tests/test_orders.py", *(["pass"] * 100), declaration),
    )
    before = state.model_dump_json()
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any(reason in t.value for t in app.text)
    assert any("line 9" in t.value for t in app.text)
    assert any("test intent" in t.value for t in app.caption)
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_source").value == (
        "changed_file:tests/test_orders.py"
    )
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None
    assert state.model_dump_json() == before


@pytest.mark.parametrize("comment", [False, True])
def test_test_citation_does_not_hide_the_implementation_lookup(comment):
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.reviews.test_related_source import (
        comment_only_implementation,
        omitted_implementation,
    )

    state, snapshot = comment_only_implementation() if comment else omitted_implementation()
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    saved = _reopen(new_app(), state.review.review_id)
    label = (
        "Implementation matches only in comments" if comment
        else "Exact names absent from automatic implementation lines"
    )
    assert f"{label} · order_cancelled" in [item.value for item in saved.text]
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    target = app.selectbox(key="related_identifier_AC-01")
    assert set(target.options) == {
        "Implementation · order_cancelled", "Python test · order_created",
    }
    target.set_value("order_cancelled").run()
    assert not app.exception
    assert any("line 9" in item.value for item in app.text)
    assert not any(b.key == "inspect_related_test" for b in app.button)
    app.button(key="inspect_related_implementation").click().run()
    assert app.selectbox(key="selected_reference_source").value == "changed_file:src/pay.py"
    assert app.selectbox(key="selected_reference_line").value is None
    assert saved.session_state["review_state"] == state
    assert record.read_bytes() == before


def test_comment_only_test_candidate_points_to_the_declaration_without_credit():
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.reviews.test_related_source import comment_only_test

    state, snapshot = comment_only_test(comment="assert order_created()  # TODO order_cancelled")
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    saved = _reopen(new_app(), state.review.review_id)
    assert "Test matches only in comments · order_cancelled" in [
        item.value for item in saved.text
    ]
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("Matching Python test name test_order_cancelled" in t.value for t in app.text)
    assert app.selectbox(key="selected_reference_line").value is None
    assert record.read_bytes() == before


def test_exported_go_call_opens_the_test_page_without_selecting_evidence():
    check = "require.True(t, orders.OrderCancelled(ctx))"
    state, snapshot = review(
        "Record order_cancelled", changed("pkg/events.go", "order_cancelled()"),
        changed("pkg/events_test.go", *(["other()"] * 100), check),
    )
    before = state.model_dump_json()
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("Possible spelling of order_cancelled · OrderCancelled" in t.value for t in app.text)
    assert any(check in c.value for c in app.code)
    assert any("test intent" in c.value for c in app.caption)
    assert any("exported Go calls" in c.value for c in app.caption)
    app.button(key="inspect_related_test").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == "changed_file:pkg/events_test.go"
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None
    assert state.model_dump_json() == before


def test_per_name_test_gap_is_visible_in_saved_diagnostics_and_live_source():
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.reviews.test_related_source import partial_test_citations

    state, snapshot = partial_test_citations()
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    assert "Exact names absent from automatic test lines · order_cancelled" in [
        item.value for item in app.text
    ]
    assert app.session_state["review_state"] == state
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert any("test_order_cancelled" in t.value for t in app.text)
    assert not any("test_order_created" in t.value for t in app.text)
    assert not app.selectbox(key="selected_reference_line").value
    assert record.read_bytes() == before


def test_title_spelling_opens_only_the_test_page():
    from tests.reviews.test_related_source import alternative_test_spelling

    state, snapshot = alternative_test_spelling("test.each(rows)('orderCancelled', handler)")
    before = state.model_dump_json()
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    app.selectbox(key="related_identifier_AC-01").set_value("order_cancelled").run()
    assert "Test title only · Possible spelling of order_cancelled · orderCancelled" in [
        item.value for item in app.text
    ]
    app.button(key="inspect_related_test").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == "changed_file:web/orders.spec.ts"
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None
    assert state.model_dump_json() == before


def test_inspect_omitted_assertion_opens_the_right_page_without_selecting():
    from tests.reviews.test_related_source import omitted_test_reference

    state, snapshot = omitted_test_reference("assert order_cancelled()")
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    app.selectbox(key="related_identifier_AC-01").set_value("order_cancelled").run()
    assert not app.exception
    assert any("assert order_cancelled()" in code.value for code in app.code)
    assert any("test intent" in c.value for c in app.caption)
    app.button(key="inspect_related_test").click().run()
    assert not app.exception
    source = app.selectbox(key="selected_reference_source")
    assert source.value == "changed_file:tests/test_orders.py"
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None
    assert app.selectbox(key="selected_reference_line").options == ["101"]


@pytest.mark.parametrize("first", [
    "// order_cancelled", "/* order_cancelled */", "/* order_cancelled */ start();",
])
def test_script_test_inspection_opens_the_assertion_without_selecting_it(first):
    from tests.reviews.test_related_source import script_test_reference

    state, snapshot = script_test_reference(first=first)
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    target = app.selectbox(key="related_identifier_AC-01")
    assert "Test · order_cancelled" in target.options
    target.set_value("order_cancelled").run()
    assert not app.exception
    assert any("expect(order_cancelled())" in code.value for code in app.code)
    assert not any("Python" in text.value for text in app.text)
    assert any("test intent" in caption.value for caption in app.caption)
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_source").value == "changed_file:web/orders.spec.ts"
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None


@pytest.mark.parametrize("declaration", [
    "export class OrderCancelled extends Event {}",
    "export default function OrderCancelled(props: Props) {}",
    "export function OrderCancelled<T extends Models.Event>(props: T) {}",
    "export function orderCancelled() {}",
    "export const orderCancelled = async (id: string) => emit(id);",
    "export const orderCancelled: EventHandler = async (id: string) => emit(id);",
    "export const OrderCancelled: React.FC<Props> = props => render(props);",
    "func (o *Order) OrderCancelled() bool { return true }",
])
def test_implementation_spelling_opens_only_the_matching_page_without_evidence_credit(declaration):
    path = "pkg/orders.go" if declaration.startswith("func ") else "src/orders.ts"
    state, snapshot = review(
        "Record order_cancelled",
        changed(path, *(["other();"] * 100), declaration),
        changed("web/orders.spec.ts", 'expect(event.type).toBe("order_cancelled");'),
    )
    before = state.model_dump_json()
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    name = "OrderCancelled" if "OrderCancelled" in declaration else "orderCancelled"
    assert any(t.value == f"Possible spelling of order_cancelled · {name}" for t in app.text)
    assert any("camelCase" in c.value and "implementation" in c.value for c in app.caption)
    assert not any(b.key == "inspect_related_test" for b in app.button)
    app.button(key="inspect_related_implementation").click().run()
    assert app.selectbox(key="selected_reference_source").value == f"changed_file:{path}"
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None
    assert state.model_dump_json() == before


def test_test_title_without_implementation_opens_either_missing_source():
    from tests.reviews.test_related_source import title_without_implementation

    state, snapshot = title_without_implementation()
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    choices = app.selectbox(key="related_identifier_AC-01")
    assert choices.options.count("Implementation and test · order_cancelled") == 1
    assert len(choices.options) == 2
    choices.set_value("order_cancelled").run()
    assert not app.exception
    assert any("in implementation and test files" in t.value for t in app.text)
    for kind, path in (("implementation", "src/orders.ts"), ("test", "web/orders.spec.ts")):
        app.button(key=f"inspect_related_{kind}").click().run()
        assert app.selectbox(key="selected_reference_source").value == f"changed_file:{path}"
        assert app.selectbox(key="selected_reference_line").value is None
        assert not any("Explicitly chosen physical line" in t.value for t in app.text)


def test_disabled_script_title_warns_in_history_and_opens_only_the_later_assertion():
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_simulated_ci_manifest_workbench import _reopen
    from tests.apps.test_streamlit_app import new_app
    from tests.reviews.test_related_source import script_test_reference

    state, snapshot = script_test_reference(first='test.skip("order_cancelled", handler);')
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    saved = _reopen(new_app(), state.review.review_id)
    assert "Check test titles or disabled declarations · order_cancelled" in [
        t.value for t in saved.text
    ]
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    app.selectbox(key="related_identifier_AC-01").set_value("order_cancelled").run()
    assert not app.exception
    assert any("expect(order_cancelled())" in code.value for code in app.code)
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None
    assert record.read_bytes() == before


@pytest.mark.parametrize("invocation", ["orderCancelled()", "events.orderCancelled?.(order)"])
def test_test_spelling_suggestion_opens_the_correct_page_without_selection(invocation):
    from tests.reviews.test_related_source import alternative_test_spelling

    state, snapshot = alternative_test_spelling(f"expect({invocation}).toBe(true);")
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    app.selectbox(key="related_identifier_AC-01").set_value("order_cancelled").run()
    assert not app.exception
    assert any(t.value == "Possible spelling of order_cancelled · orderCancelled" for t in app.text)
    assert any("test intent" in c.value for c in app.caption)
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_source").value == "changed_file:web/orders.spec.ts"
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None


def test_documented_name_opens_a_test_without_selecting_it():
    state, snapshot = review(
        "Record order_cancelled", changed("docs/pay.md", "order_cancelled"),
        changed("tests/test_pay.py", "def test_order_cancelled():"),
    )
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    assert not any(b.key == "inspect_related_implementation" for b in app.button)
    app.button(key="inspect_related_test").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == "changed_file:tests/test_pay.py"
    assert app.selectbox(key="selected_reference_line").value is None


def test_matching_test_definition_is_an_optional_reading_hint_only():
    state, snapshot = review(
        "Emit order_created",
        changed("src/orders.py", "emit(order_created)"),
        changed("tests/test_orders.py", *(["pass"] * 100), "def test_order_created():"),
    )
    app = app_for(state, snapshot).run()
    assert not app.exception and not app.toggle(key="related_source_AC-01").value
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert any("test_order_created" in item.value for item in app.text)
    assert any("test intent" in item.value for item in app.caption)
    app.button(key="inspect_related_test").click().run()
    assert not app.exception
    assert app.selectbox(key="selected_reference_source").value == (
        "changed_file:tests/test_orders.py"
    )
    assert app.selectbox(key="selected_reference_page").value == 1
    assert app.selectbox(key="selected_reference_line").value is None


@pytest.mark.parametrize(("word", "code"), [("totals", "total"), ("categories", "category")])
def test_word_variant_points_to_both_pages_without_selecting_evidence(word, code):
    state, snapshot = review(
        f"Calculate invoice {word} after applying discounts to orders "
        "with multiple eligible products",
        changed("src/math.py", f"return invoice_{code}()"),
        changed("tests/test_math.py", f"assert invoice_{code}() == expected"),
    )
    before = state.model_dump_json()
    app = app_for(state, snapshot).run()
    app.toggle(key="related_source_AC-01").set_value(True).run()
    assert not app.exception
    explanation = f"possible wording variant of {word}: {code}"
    assert sum(explanation in t.value for t in app.text) == 2
    app.button(key="inspect_related_test").click().run()
    assert app.selectbox(key="selected_reference_source").value == "changed_file:tests/test_math.py"
    assert app.selectbox(key="selected_reference_line").value is None
    assert state.model_dump_json() == before
