import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import WORKBENCH_STORAGE_ENV
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_resolution_history import _history_filter
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app
from tests.cli.test_requirement_timeline import timeline_state


def test_final_brief_matches_cli_and_expires_with_filter_or_save(tmp_path, monkeypatch):
    from scopeproof_core.cli import main

    storage = tmp_path / "saved"
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    store = JsonReviewStore(storage)
    state = timeline_state()
    path = store.save(state)
    original = path.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download final decision brief")
    app = _reopen(new_app(), state.review.review_id)
    assert not downloads
    _history_filter(app).select("Event 7 · revision 2 · Final acceptance").run()
    assert not app.exception and any("AC-01 · Event 3 · accepted" in t.value for t in app.text)
    plain = downloads[-1]
    output = tmp_path / "acceptance.html"
    assert main([
        "decision-history", state.review.review_id, "--storage-dir", str(storage),
        "--expected-state-fingerprint", store.state_fingerprint(state),
        "--decision-event", "7", "--output", str(output),
    ]) == 0
    assert plain().encode() == output.read_bytes()
    next(c for c in app.checkbox if c.label == "Include the note for event 7").check().run()
    private = downloads[-1]
    assert "Constructed final flag true" in private()
    with pytest.raises(DeferredExportUnavailable):
        plain()
    _history_filter(app).select("Event 8 · revision 2 · Final acceptance").run()
    with pytest.raises(DeferredExportUnavailable):
        private()
    revoked = downloads[-1]
    assert "Event 8 · revocation" in revoked() and "Constructed final flag" not in revoked()
    assert path.read_bytes() == original
    path.unlink()
    with pytest.raises(DeferredExportUnavailable):
        revoked()


def test_saved_history_download_is_bound_to_filter_note_and_save(tmp_path, monkeypatch):
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(tmp_path))
    store = JsonReviewStore(tmp_path)
    state = timeline_state()
    path = store.save(state)
    before = path.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download requirement timeline")
    app = _reopen(new_app(), state.review.review_id)
    assert not downloads
    _history_filter(app).select("Criterion AC-01").run()
    assert not app.exception
    plain = downloads[-1]
    assert "PRIVATE" not in plain() and "Wording changed" in plain()
    selector = next(box for box in app.selectbox if box.label == "Include one saved note")
    selector.select("Event 2").run()
    included = downloads[-1]
    assert "PRIVATE" in included()
    with pytest.raises(DeferredExportUnavailable):
        plain()
    _history_filter(app).select("Event 3 · revision 2 · AC-01").run()
    assert "PRIVATE" not in downloads[-1]()
    _history_filter(app).select("Criterion AC-02").run()
    with pytest.raises(DeferredExportUnavailable):
        included()
    removed = downloads[-1]
    assert "AC-02 is absent" in removed() and "PRIVATE" not in removed()
    assert path.read_bytes() == before
    path.unlink()
    with pytest.raises(DeferredExportUnavailable):
        removed()
    path.write_bytes(before)
    with pytest.raises(DeferredExportUnavailable):
        removed()


def test_offline_comparison_surfaces_revocation_and_retires_invalid_replacement(
    tmp_path, monkeypatch, capsys,
):
    from scopeproof_core.cli import main
    from tests.storage.test_decision_history_files import histories

    storage = tmp_path / "empty"
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    left, right = histories()
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(left)
    b.write_bytes(right)
    downloads = _capture_downloads(monkeypatch, "Download history comparison")
    app = new_app()
    app.toggle(key="compare_history_files").set_value(True).run()
    upload = app.file_uploader(key="decision_history_a")
    upload.set_value(("a.json", left, "application/json")).run()
    assert not downloads
    upload = app.file_uploader(key="decision_history_b")
    upload.set_value(("b.json", right, "application/json")).run()
    assert not app.exception and not app.session_state["review_state"]
    assert any("revocation" in row.value and "superseded" in row.value for row in app.text)
    assert main(["compare-decision-histories", str(a), str(b)]) == 0
    saved = downloads[-1]
    assert saved() == capsys.readouterr().out
    upload = app.file_uploader(key="decision_history_b")
    upload.set_value(("b.json", b"PRIVATE", "application/json")).run()
    assert not app.exception and len(downloads) == 1
    assert all("PRIVATE" not in w.value for w in app.warning)
    with pytest.raises(DeferredExportUnavailable):
        saved()
    assert not list(storage.glob("*.json"))


def test_complete_history_download_matches_cli_and_expires_with_filter_and_disk_change(
    tmp_path, monkeypatch, capsys,
):
    from scopeproof_core.cli import main

    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(tmp_path))
    store = JsonReviewStore(tmp_path)
    state = timeline_state()
    path = store.save(state)
    before = path.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download decision history JSON")
    app = _reopen(new_app(), state.review.review_id)
    assert not app.exception
    complete = downloads[-1]
    assert main(["decision-history", state.review.review_id, "--storage-dir", str(tmp_path)]) == 0
    assert complete() == capsys.readouterr().out
    assert "PRIVATE" not in complete()
    _history_filter(app).select("Criterion AC-01").run()
    with pytest.raises(DeferredExportUnavailable):
        complete()
    assert len(downloads) == 1
    _history_filter(app).select("All events").run()
    current = downloads[-1]
    assert current() and path.read_bytes() == before
    path.unlink()
    with pytest.raises(DeferredExportUnavailable):
        current()


def test_one_batch_locates_retained_ci_without_reusing_a_revoked_decision(
    tmp_path, monkeypatch, capsys,
):
    from scopeproof_core.cli import main
    from tests.reviews.test_decision_inputs import retained_files

    record, state, a, b, _ = retained_files(tmp_path)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(record.parent))
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download decision file index")
    app = _reopen(new_app(), state.review.review_id)
    find = next(t for t in app.toggle if t.label == "Locate files cited by final decisions")
    find.set_value(True).run()

    def attach(*files):
        uploader = next(w for w in app.file_uploader if w.label == "Decision CI files")
        uploader.set_value([
            (f"private-{n}.json", body, "application/json") for n, body in enumerate(files)
        ]).run()
        assert not app.exception

    attach(b, a)
    assert any("Event 3 · revocation" in t.value for t in app.text)
    assert any("Previous · File 2" in t.value and "Current · File 1" in t.value for t in app.text)
    assert any("Conflicting pass" in w.value for w in app.warning)
    assert main([
        "locate-decision-ci", record.stem, str(tmp_path / "current.json"),
        str(tmp_path / "previous.json"), "--storage-dir", str(record.parent),
    ]) == 0
    original = downloads[-1]
    assert original() == capsys.readouterr().out
    attach(a)
    assert any("Current · Missing" in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        original()
    assert record.read_bytes() == before
    partial = downloads[-1]
    assert partial() and "private" not in partial().lower()
    record.unlink()
    with pytest.raises(DeferredExportUnavailable):
        partial()


def test_trace_switches_from_file_index_to_decision_positions_without_reupload(
    tmp_path, monkeypatch, capsys,
):
    from scopeproof_core.cli import main
    from tests.reviews.test_decision_inputs import retained_files

    record, state, _, _, saved = retained_files(tmp_path)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(record.parent))
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download decision file index")
    app = _reopen(new_app(), state.review.review_id)
    next(t for t in app.toggle if t.label == "Locate files cited by final decisions").set_value(
        True,
    ).run()
    upload = next(w for w in app.file_uploader if w.label == "Decision CI files")
    upload.set_value([("pair.json", saved, "application/json")]).run()
    original = downloads[-1]
    pick = next(s for s in app.selectbox if s.label == "Trace a requirement across decisions")
    pick.set_value("AC-01").run()
    assert not app.exception
    assert any("Event 1 · accepted exception" in t.value for t in app.text)
    assert any("Current #1 · Conflict" in t.value for t in app.text)
    assert any("Changed fields · text" in t.value for t in app.text)
    assert all("private_test" not in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        original()
    pair = tmp_path / "pair.json"
    pair.write_bytes(saved)
    assert main([
        "locate-decision-ci", record.stem, str(pair), "--criterion", "AC-01",
        "--storage-dir", str(record.parent),
    ]) == 0
    assert downloads[-1]() == capsys.readouterr().out
    assert record.read_bytes() == before


def test_compare_retained_id_without_replacing_the_active_decision(tmp_path, monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.reviews.test_decision_inputs import moved_decision

    record, state, _, _, saved = moved_decision(tmp_path)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(record.parent))
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download decision file index")
    app = _reopen(new_app(), state.review.review_id)
    next(t for t in app.toggle if t.label == "Locate files cited by final decisions").set_value(
        True,
    ).run()
    upload = next(w for w in app.file_uploader if w.label == "Decision CI files")
    upload.set_value([("pair.json", saved, "application/json")]).run()
    pick = next(s for s in app.selectbox if s.label == "Trace a requirement across decisions")
    pick.set_value("AC-03").run()
    assert not app.exception
    original = downloads[-1]
    compare = next(m for m in app.multiselect if m.label == "Compare earlier requirement IDs")
    assert not compare.value and "Same wording" in compare.options[0]
    compare.select(compare.options[0]).run()
    assert not app.exception
    assert any("Event 1 · accepted exception" in t.value for t in app.text)
    assert any("Current #1 · Conflict" in t.value for t in app.text)
    assert any("Event 4 · change required" in t.value for t in app.text)
    assert any("AC-01" in t.value and "Export CSV" in t.value for t in app.text)
    assert not any("private_test" in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        original()
    pair = tmp_path / "pair.json"
    pair.write_bytes(saved)
    assert main([
        "locate-decision-ci", record.stem, str(pair), "--criterion", "AC-03",
        "--revision-check", "1", "AC-01", "--storage-dir", str(record.parent),
    ]) == 0
    compared = downloads[-1]
    assert compared() == capsys.readouterr().out
    pick = next(s for s in app.selectbox if s.label == "Trace a requirement across decisions")
    pick.set_value("AC-01").run()
    with pytest.raises(DeferredExportUnavailable):
        compared()
    assert "previous_checks" not in downloads[-1]()
    assert record.read_bytes() == before


def test_find_rewrite_locally_then_supply_original_ci_without_losing_the_selection(
    tmp_path, monkeypatch, capsys,
):
    import json

    from scopeproof_core.cli import main
    from tests.reviews.test_decision_inputs import moved_decision

    record, state, _, _, saved = moved_decision(tmp_path, wording="Download a spreadsheet")
    original = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(record.parent))
    downloads = _capture_downloads(monkeypatch, "Download decision file index")
    app = _reopen(new_app(), state.review.review_id)
    app.text_input(key="decision_reviewer").set_value("QA").run()
    next(t for t in app.toggle if t.label == "Locate files cited by final decisions").set_value(
        True,
    ).run()
    pick = next(s for s in app.selectbox if s.label == "Trace a requirement across decisions")
    pick.set_value("AC-03").run()
    assert not app.exception and "missing_inputs" in downloads[-1]()
    next(t for t in app.toggle if t.label == "Search earlier wording").set_value(True).run()
    assert any("No sentence leads" in c.value for c in app.caption)
    request = next(t for t in app.toggle if t.label == "Prepare a local rewrite request")
    request.set_value(True).run()
    args = ["locate-decision-ci", record.stem, "--storage-dir", str(record.parent),
            "--criterion", "AC-03"]
    assert main([*args, "--find-earlier", "1", "--reviewer", "QA", "--rule-request"]) == 0
    prompt = capsys.readouterr().out.strip()
    assert any(c.value == prompt for c in app.code)
    reply = {
        "context": json.loads(prompt.splitlines()[-1])["context"],
        "matches": [{"anchor": 1, "requirement": 1, "other": 1}],
    }
    next(a for a in app.text_area if a.label == "Earlier wording reply").set_value(
        json.dumps(reply),
    ).run()
    assert "accepted_exception" not in downloads[-1]()
    assert any("Local suggestion" in t.value and "Export CSV" in t.value for t in app.text)
    next(b for b in app.button if b.label == "Compare revision 1 · AC-01").click().run()
    missing = downloads[-1]
    assert main([*args, "--revision-check", "1", "AC-01"]) == 0
    assert missing() == capsys.readouterr().out
    assert any("Event 1 · accepted exception" in t.value for t in app.text)
    assert not any("Current #1 · Conflict" in t.value for t in app.text)
    upload = next(w for w in app.file_uploader if w.label == "Decision CI files")
    upload.set_value([("pair.json", saved, "application/json")]).run()
    assert not app.exception and any("Current #1 · Conflict" in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        missing()
    app.text_input(key="decision_reviewer").set_value("Different reviewer").run()
    assert not any("Local suggestion" in t.value for t in app.text)
    assert record.read_bytes() == original
