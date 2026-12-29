"""Read-only comparison across requirements, including a reused ID."""

import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from scopeproof_core.reviews.requirement_links import compare_test_links
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_saved_discovery import load_details
from tests.apps.test_streamlit_app import new_app
from tests.reviews.test_ci_requirement_links import report, rewritten_pair
from tests.saved_comparison_fixture import saved_requirements_states


def _choose(app, label, value):
    next(s for s in app.selectbox if s.label == label).set_value(value).run()


def _upload(app, side, raw):
    uploader = next(f for f in app.file_uploader if f.label == f"CI manifest {side}")
    uploader.set_value((f"{side}.json", raw, "application/json")).run()


def _open(app):
    next(t for t in app.toggle if t.label == "Compare test links").set_value(True).run()


def test_reuse_both_reports_across_explicit_pairs_and_expire_on_change(monkeypatch):
    store = JsonReviewStore(default_local_review_directory())
    a, b, left, right = rewritten_pair(store)
    before = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    downloads = _capture_downloads(monkeypatch, "Download test link comparison")
    app = new_app()
    app.selectbox(key="saved_reopen_review_id").set_value("changed").run()
    app.button(key="reopen_review").click().run()
    app.selectbox(key="saved_comparison_baseline").set_value("saved:baseline").run()
    app.button(key="compare_saved_requirements").click().run()
    assert not app.exception
    _open(app)
    _choose(app, "Requirement A", "AC-01")
    _choose(app, "Requirement B", "AC-02")
    _upload(app, "A", left)
    assert not downloads
    _upload(app, "B", right)
    assert not app.exception
    assert any("Opposing results" in w.value for w in app.warning)
    assert any("Linked elsewhere" in t.value and "AC-01" in t.value for t in app.text)
    assert any("Conflict" in t.value and "Failed" in t.value for t in app.text)
    assert all("tax_private" not in t.value for t in app.text)
    first = downloads[-1]
    assert first() == compare_test_links(a.bundle, "AC-01", left, b.bundle, "AC-02", right).export()
    _choose(app, "Requirement B", "AC-01")
    with pytest.raises(DeferredExportUnavailable):
        first()
    assert downloads[-1]() == compare_test_links(
        a.bundle, "AC-01", left, b.bundle, "AC-01", right,
    ).export()
    assert before == {p: p.read_bytes() for p in store.directory.glob("*.json")}
    current = downloads[-1]
    _upload(app, "B", left)
    assert not app.exception and any("Check B" in w.value for w in app.warning)
    with pytest.raises(DeferredExportUnavailable):
        current()


def test_inbox_pair_preserves_redaction_and_rechecks_both_saves(monkeypatch):
    store = JsonReviewStore(default_local_review_directory())
    current, previous = saved_requirements_states()
    path = store.save(previous)
    store.save(current)
    a, b = previous.review.review_id, current.review.review_id
    mapping = {"AC-01": ["private_case"]}
    left = report(previous, mapping, {"private_case": "passed"})
    right = report(current, mapping, {"private_case": "skipped"})
    downloads = _capture_downloads(monkeypatch, "Download test link comparison")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([a, b]).run()
    app.toggle(key="trace_selected").set_value(True).run()
    app.selectbox(key="trace_anchor").set_value(a).run()
    _choose(app, "Requirement to follow", "AC-01")
    _choose(app, "Other build to inspect", b)
    _choose(app, "Compare evidence with this requirement", "AC-01")
    _open(app)
    _upload(app, "A", left)
    _upload(app, "B", right)
    assert not app.exception
    show = next(t for t in app.toggle if t.label == "Show local test IDs")
    show.set_value(True).run()
    assert any("private_case" in t.value and "Skipped" in t.value for t in app.text)
    saved = downloads[-1]
    assert "private_case" not in saved()
    path.unlink()
    with pytest.raises(DeferredExportUnavailable):
        saved()
