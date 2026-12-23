"""The workbench overview reflects the active record and only links to rendered controls."""

from time import perf_counter

import pytest

from apps.web import deferred_exports
from apps.web.ci_comparison import CIStatusView
from apps.web.dashboard import _reported_ci
from scopeproof_core.reporting.exporters import export_html
from scopeproof_core.reviews.ci_history import AttemptHistory
from scopeproof_core.reviews.ci_status import CITestStatus, CriterionCIStatus
from tests.apps.test_streamlit_app import analyzed_demo, new_app


def test_demo_to_inspectable_html_and_refresh_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    downloads = []
    original = deferred_exports.deferred_review_export

    def capture(source, renderer, **kwargs):
        download = original(source, renderer, **kwargs)
        if renderer is export_html:
            downloads.append(download)
        return download

    monkeypatch.setattr(deferred_exports, "deferred_review_export", capture)
    start = perf_counter()
    app = new_app()
    nav, = [m.value for m in app.markdown if m.value.startswith("<nav")]
    assert nav.count("href=") == 1 and 'href="#1-start-review"' in nav
    app = app.button(key="load_demo").click().run()
    assert "Review each draft" in " ".join(m.value for m in app.markdown)
    assert app.button(key="run_analysis").disabled
    app = app.text_input(key="criteria_source_confirmer").set_value("Local reviewer").run()
    app = app.button(key="confirm_criteria").click().run()
    assert "[Run analysis]" in " ".join(m.value for m in app.markdown)
    app = app.button(key="run_analysis").click().run()
    assert not app.exception
    assert not app.download_button(key="download_html").disabled
    html = downloads[-1]()
    assert "ScopeProof Acceptance Review" in html and "Action required" in html
    assert all(f"AC-0{i}" in html for i in range(1, 5))
    print(f"Constructed Streamlit AppTest through HTML inspection: {perf_counter()-start:.2f}s")
    nav, = [m.value for m in app.markdown if m.value.startswith("<nav")]
    for anchor in (
        "1-start-review", "5-evidence-matrix", "verification",
        "4-criterion-review", "6-summary-and-export",
    ):
        assert f'href="#{anchor}"' in nav
    summary, = [m.value for m in app.markdown if m.value.startswith("<dl")]
    assert "<dt>Confirmed criteria</dt><dd>4</dd>" in summary
    assert "<dt>With candidates</dt><dd>2</dd>" in summary
    assert "<dt>With evidence gaps</dt><dd>3</dd>" in summary
    assert "<dt>Awaiting decision</dt><dd>4</dd>" in summary
    assert "Inspect AC-02" in " ".join(m.value for m in app.markdown)
    app.session_state["source_authority_guard"].block(app.session_state["review_state"])
    app = app.run()
    assert not app.exception
    assert not any(m.value.startswith("<dl") for m in app.markdown)
    assert "Resolve the review conflict" in " ".join(m.value for m in app.markdown)


def test_matrix_search_and_order_change_only_the_view() -> None:
    app = analyzed_demo(new_app())
    original = app.session_state["review_state"].model_copy(deep=True)

    def displayed_ids():
        assert not app.exception
        return [
            b.key.removeprefix("inspect_matrix_") for b in app.button
            if b.key and b.key.startswith("inspect_matrix_")
        ]

    assert displayed_ids() == ["AC-01", "AC-02", "AC-03", "AC-04"]
    app = app.selectbox(key="matrix_order").select("Blocking first").run()
    assert displayed_ids() == ["AC-02", "AC-03", "AC-01", "AC-04"]
    app = app.selectbox(key="matrix_order").select("Fewest candidates").run()
    assert displayed_ids() == ["AC-03", "AC-04", "AC-01", "AC-02"]
    app = app.text_input(key="matrix_search").set_value(" FILTERS ").run()
    assert displayed_ids() == ["AC-02"]
    app = app.text_input(key="matrix_search").set_value("ac-01").run()
    assert displayed_ids() == ["AC-01"]
    app = app.checkbox(key="blocking_only").check().run()
    assert displayed_ids() == []
    app = app.button(key="reset_matrix").click().run()
    assert displayed_ids() == ["AC-01", "AC-02", "AC-03", "AC-04"]
    assert not app.text_input(key="matrix_search").value
    assert not app.checkbox(key="blocking_only").value
    assert app.session_state["review_state"] == original


def test_ci_summary_counts_shared_tests_once_and_never_treats_gaps_as_passed() -> None:
    failed = CITestStatus(test_id="shared", status="failed", reason="Failed")
    other = CITestStatus(test_id="conflict", status="unknown", reason="Conflict")
    statuses = [
        CriterionCIStatus(criterion_id="AC-01", status="failed", tests=(failed,)),
        CriterionCIStatus(criterion_id="AC-02", status="failed", tests=(failed, other)),
        CriterionCIStatus(criterion_id="AC-03", status="unknown"),
    ]
    assert _reported_ci(statuses) == (
        "1 failed · 0 skipped · 1 unknown · 0 stale · 1 unmapped criterion."
    )
    assert "No matching CI history supplied" in _reported_ci(None)


def test_ci_advice_distinguishes_conflicting_runs_from_missing_results_and_past_gaps():
    disputed = CITestStatus(
        test_id="shared", status="unknown", run_ids=("first", "retry"), reason="Conflict",
    )
    rows = [
        CriterionCIStatus(criterion_id=cid, status="unknown", tests=(disputed,))
        for cid in ("AC-02", "AC-01")
    ]
    assert CIStatusView(rows).review_advisory == "Disputed results affect AC-01, AC-02."
    missing = [CriterionCIStatus(criterion_id="AC-03", status="unknown")]
    assert CIStatusView(missing).review_advisory == (
        "Check test mappings and incomplete results for AC-03."
    )
    passing = [CriterionCIStatus(criterion_id="AC-01", status="passed")]
    assert "awaiting confirmation" in CIStatusView(passing, pending_rerun=True).review_advisory
    incomplete = AttemptHistory(gaps=("gap",))
    assert "missing" in CIStatusView(passing, history=incomplete).review_advisory
    filled = AttemptHistory(gaps=("gap",), recovery="filled")
    assert not CIStatusView(passing, history=filled).review_advisory


def test_switching_saved_reviews_resets_inspection_and_filters_only_on_switch():
    from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
    from tests.apps.test_streamlit_app import saved_demo_review, select_saved_review

    _, target = saved_demo_review(new_app())
    app, initial = saved_demo_review(new_app())
    assert initial != target
    store = JsonReviewStore(default_local_review_directory())
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = app.selectbox(key="selected_criterion").select("AC-01").run()
    app = app.text_input(key="matrix_search").set_value("unknown-name").run()
    app = app.checkbox(key="blocking_only").check().run()
    app = app.selectbox(key="matrix_order").select("Fewest candidates").run()
    app = select_saved_review(app, target)
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.text_input(key="matrix_search").value == "unknown-name"
    assert not any(b.key and b.key.startswith("inspect_matrix_") for b in app.button)
    app = app.button(key="reopen_review").click().run()
    assert not app.exception
    assert app.session_state["review_state"].review.review_id == target
    assert app.selectbox(key="selected_criterion").value == "AC-02"
    assert app.text_input(key="matrix_search").value == ""
    assert not app.checkbox(key="blocking_only").value
    assert app.selectbox(key="matrix_order").value == "Confirmed order"
    assert [b.key for b in app.button if b.key and b.key.startswith("inspect_matrix_")] == [
        f"inspect_matrix_AC-0{i}" for i in range(1, 5)
    ]
    assert before == {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
