"""Real workbench inputs and deferred CI comparison downloads stay bound together."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import CI_MANIFEST_DIR_ENV, WORKBENCH_STORAGE_ENV
from scopeproof_core.reviews.ci_handoff import ci_manifest_filename
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_decision_overview import _final_acceptance_panel_text
from tests.apps.test_simulated_ci_manifest_workbench import _panel, _reopen
from tests.apps.test_streamlit_app import APP_PATH
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.saved_comparison_fixture import saved_comparison_states

_MODE = "Compare with a previous CI manifest"
_DOWNLOAD = "Download CI comparison"
_RESUME_FILE_DOWNLOAD = "Download CI comparison file"
_RESUME = "Resume from a saved CI comparison file"
_RESUME_FILE_UPLOAD = "Saved CI comparison file"


def _capture_downloads(monkeypatch, button_label):
    captured = []
    original = st.download_button

    def capture(label, data, *args, **kwargs):
        if label == button_label and not kwargs.get("disabled"):
            assert callable(data)
            captured.append(data)
        return original(label, data, *args, **kwargs)

    monkeypatch.setattr(st, "download_button", capture)
    return captured


@pytest.fixture
def downloads(monkeypatch):
    return _capture_downloads(monkeypatch, _DOWNLOAD)


@pytest.fixture
def live_uploads(monkeypatch):
    """Capture the real objects held by callbacks; AppTest.value deserializes a copy."""
    values = {}
    original = st.file_uploader

    def capture(label, *args, **kwargs):
        uploaded = original(label, *args, **kwargs)
        if uploaded is not None:
            values[label] = uploaded
        return uploaded

    monkeypatch.setattr(st, "file_uploader", capture)
    return values


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    state, _, _, previous, current = ci_comparison_inputs()
    storage = tmp_path / "reviews"
    JsonReviewStore(storage).save(state)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    return app, storage, state, previous, current


def _upload(app, payload, *, previous=False):
    label = "Previous CI status manifest" if previous else "CI status manifest"
    uploader, = (u for u in _panel(app).get("file_uploader") if u.label == label)
    app = uploader.set_value(("ci.json", payload, "application/json") if payload else None).run()
    assert not app.exception
    return app


def _enable(app):
    mode, = (c for c in _panel(app).get("checkbox") if c.label == _MODE)
    app = mode.check().run()
    assert not app.exception
    return app


def _ready(workbench):
    app, storage, state, previous, current = workbench
    app = _enable(_upload(app, current))
    return _upload(app, previous, previous=True), storage, state, previous, current


def _has_download(app, label=_DOWNLOAD):
    return any(b.label == label and not b.disabled for b in app.get("download_button"))


def _resume(app):
    mode, = (toggle for toggle in _panel(app).get("toggle") if toggle.label == _RESUME)
    app = mode.set_value(True).run()
    assert not app.exception
    return app


def _upload_resume_file(app, payload):
    uploader, = (u for u in _panel(app).get("file_uploader") if u.label == _RESUME_FILE_UPLOAD)
    app = uploader.set_value(("comparison.json", payload, "application/json")).run()
    assert not app.exception
    return app


def _expired(callback):
    with pytest.raises(DeferredExportUnavailable):
        callback()


def test_comparison_is_explicit_and_needs_both_inputs(workbench, downloads):
    app, _, _, previous, current = workbench
    assert not any(c.label == _MODE for c in _panel(app).get("checkbox"))
    app = _upload(app, current)
    assert len(_panel(app).get("file_uploader")) == 1
    assert not downloads
    app = _enable(app)
    assert len(_panel(app).get("file_uploader")) == 2
    assert not _has_download(app)
    app = _upload(app, previous, previous=True)
    assert _has_download(app)
    assert "ScopeProof CI Context Comparison" in downloads[-1]()


def test_stale_current_manifest_preserves_citations_and_requires_matching_upload(
    workbench, downloads, monkeypatch,
):
    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    app, storage, state, previous, current = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    old_comparison, old_snapshot = downloads[-1], snapshots[-1]
    assert "ScopeProof CI Context Comparison" in old_comparison()
    assert state.review.head_sha in old_snapshot()

    stale = json.loads(current)
    stale["runs"] = [run for run in stale["runs"] if run["head_sha"] != state.review.head_sha]
    older_run, = stale["runs"]
    app = _upload(app, json.dumps(stale).encode())
    panel = _panel(app)
    assert panel.get("table")[0].value["CI status"].tolist() == ["Stale"] * 3
    detail, = panel.get("dataframe")
    assert detail.value["CI status"].tolist() == ["Stale"]
    assert detail.value["CI runs"].tolist() == [older_run["run_id"]]
    assert any(older_run["source_url"] in node.value for node in panel.get("markdown"))
    assert not any(c.label == _MODE for c in panel.get("checkbox"))
    assert [u.label for u in panel.get("file_uploader")] == ["CI status manifest"]
    assert not any(
        b.label in {_DOWNLOAD, "Download CI snapshot"} for b in panel.get("download_button")
    )
    assert any(
        "no run for the exact reviewed commit" in c.value for c in panel.get("caption")
    )
    _expired(old_comparison)
    _expired(old_snapshot)

    app = _upload(app, current)
    assert not _has_download(app)
    app = _upload(_enable(app), previous, previous=True)
    assert _has_download(app)
    assert sha256(current).hexdigest() in downloads[-1]()
    assert state.review.head_sha in snapshots[-1]()
    _expired(old_comparison)
    _expired(old_snapshot)
    assert record.read_bytes() == before


def test_comparison_displays_effective_changes_with_original_run_citations(workbench, downloads):
    app, storage, state, previous, current = _ready(workbench)
    assert not _panel(app).get("warning")
    table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
    rows = table.value.to_dict(orient="records")
    assert [(r["Expected test"], r["Previous result"], r["Current result"],
             r["Previous runs"], r["Current runs"]) for r in rows] == [
        ("`category_filter`", "Failed", "Failed", "`B`", "`B`"),
        ("`csv_header`", "Passed", "Passed", "`B`", "`B`"),
        ("`row_entitlement`", "Explicitly skipped", "Failed", "`B`", "`B-targeted`"),
    ]
    assert rows[-1]["Previous criteria"] == rows[-1]["Current criteria"] == "AC-02"
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    html = downloads[-1]()
    assert sha256(previous).hexdigest() in html
    assert sha256(current).hexdigest() in html
    assert "https://ci.example.invalid/builds/B-targeted" in html
    assert "not verified chronology" in html
    assert record.read_bytes() == before
    assert JsonReviewStore(storage).load(state.review.review_id) == state
    assert app.session_state["review_state"] == state


@pytest.mark.parametrize("both_partial", [True, False])
def test_passing_comparison_shows_unmapped_criteria_before_and_after_reopening(
    workbench, downloads, monkeypatch, both_partial,
):
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()

    def header_only(payload):
        manifest = json.loads(payload)
        manifest["expected_tests"] = {"AC-03": ["csv_header"]}
        for run in manifest["runs"]:
            run["outcomes"] = {"csv_header": run["outcomes"]["csv_header"]}
        return json.dumps(manifest).encode()

    if both_partial:
        previous = header_only(previous)
    app = _upload(_enable(_upload(app, header_only(current))), previous, previous=True)
    expected = (
        "Neither manifest maps a CI test to AC-01, AC-02." if both_partial else
        "The current manifest has no CI test mapping for AC-01, AC-02."
    )
    assert expected in [item.value for item in _panel(app).get("warning")]
    original_html = downloads[-1]()
    pair = files[-1]()
    reopened = _upload_resume_file(_resume(app), pair.encode())
    assert expected in [item.value for item in _panel(reopened).get("warning")]
    table, = _panel(reopened).get("table")
    header = table.value[table.value["Current criteria"] == "AC-03"]
    assert header["Current result"].tolist() == ["Passed"]
    assert "Current criteria without a supplied test mapping: AC-01, AC-02." in original_html
    assert original_html == downloads[-1]()
    assert files[-1]() == pair
    assert record.read_bytes() == before
    assert reopened.session_state["review_state"] == state


def test_previous_mapping_gap_is_distinct_from_a_current_missing_result(workbench):
    app, _, _, previous, current = workbench
    before = json.loads(previous)
    del before["expected_tests"]["AC-01"]
    after = json.loads(current)
    for run in before["runs"] + after["runs"]:
        run["outcomes"].pop("category_filter", None)
    app = _upload(_enable(_upload(app, json.dumps(after).encode())),
                  json.dumps(before).encode(), previous=True)
    panel = _panel(app)
    assert "The previous manifest has no CI test mapping for AC-01." in [
        item.value for item in panel.get("caption")
    ]
    assert not panel.get("warning")
    table, = (t for t in panel.get("table") if "Previous result" in t.value.columns)
    row, = [r for r in table.value.to_dict(orient="records") if r["Current criteria"] == "AC-01"]
    assert (row["Previous result"], row["Current result"]) == (
        "Not mapped", "Unknown · no result supplied",
    )


def test_comparison_distinguishes_conflicts_from_missing_results_after_reopening(
    workbench, downloads, monkeypatch,
):
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()

    def conflicting_runs(test_id):
        manifest = json.loads(previous)
        manifest["runs"] = [
            {
                "run_id": run_id, "head_sha": state.review.head_sha,
                "source_url": f"https://ci.example.invalid/runs/{run_id}",
                "outcomes": {test_id: outcome},
            }
            for run_id, outcome in (("B", "failed"), ("B-retry", "passed"))
        ]
        return json.dumps(manifest).encode()

    def check_results(app):
        panel, = (
            t.value for t in _panel(app).get("dataframe") if "Conflicting test" in t.value.columns
        )
        assert panel["Conflicting test"].tolist() == ["category_filter"] * 2 + ["csv_header"] * 2
        assert panel["Reported result"].tolist() == ["Failed", "Passed"] * 2
        assert panel["Input"].tolist() == ["Previous", "Previous", "Current", "Current"]
        assert panel["Source"].tolist() == [
            "https://ci.example.invalid/runs/B", "https://ci.example.invalid/runs/B-retry",
        ] * 2
        table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
        rows = table.value.set_index("Expected test")
        conflict = ("Unknown · conflicting results", "`B`, `B-retry`")
        missing = ("Unknown · no result supplied", "")
        for test, before, after in (
            ("`category_filter`", conflict, missing), ("`csv_header`", missing, conflict),
        ):
            row = rows.loc[test]
            assert (row["Previous result"], row["Previous runs"]) == before
            assert (row["Current result"], row["Current runs"]) == after

    app = _enable(_upload(app, conflicting_runs("csv_header")))
    app = _upload(app, conflicting_runs("category_filter"), previous=True)
    check_results(app)
    selections = {w.label: w for w in _panel(app).get("selectbox")}
    assert selections["Inspect disputed test"].value == "category_filter"
    assert selections["Affected requirement"].options == ["AC-01"]
    active = app.session_state["selected_criterion"]
    app = selections["Inspect disputed test"].select("csv_header").run()
    assert not app.exception
    assert app.session_state["selected_criterion"] == active
    affected, = [w for w in app.selectbox if w.label == "Affected requirement"]
    assert affected.options == ["AC-03"]
    assert any("Missing evidence · Evidence at required level E3" in t.value for t in app.text)
    assert any("Recorded decision · Awaiting decision" in t.value for t in app.text)
    link = "[Review AC-03 evidence and decision](#review-ac-03)"
    assert any(link in m.value for m in app.markdown)
    rows, = [d.value for d in _panel(app).get("dataframe") if "Candidate ID" in d.value]
    assert set(rows["Candidate ID"]) == set(state.bundle.findings[2].evidence_ids)
    assert set(rows["Commit"]) == {state.review.head_sha}
    html, pair = downloads[-1](), files[-1]()
    reopened = _upload_resume_file(_resume(app), pair.encode())
    check_results(reopened)
    assert downloads[-1]() == html
    assert files[-1]() == pair
    assert record.read_bytes() == original


def test_run_outcome_changes_are_visible_when_effective_test_result_is_retained(workbench):
    app, _, state, previous, _ = workbench
    before = json.loads(previous)
    extra = {
        "run_id": "extra-skip", "head_sha": state.review.head_sha,
        "source_url": "https://ci.example.invalid/runs/extra",
        "outcomes": {"csv_header": "skipped"},
    }
    before["runs"].extend([extra, {**extra, "run_id": "removed", "outcomes": {}}])
    after = json.loads(json.dumps(before))
    after["runs"][-2]["outcomes"] = {}
    after["runs"][-1] = {**extra, "run_id": "introduced"}
    app = _upload(_enable(_upload(app, json.dumps(after).encode())),
                  json.dumps(before).encode(), previous=True)

    result_table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
    header, = [row for row in result_table.value.to_dict(orient="records")
               if row["Expected test"] == "`csv_header`"]
    assert (header["Context change"], header["Previous result"], header["Current result"]) == (
        "Retained", "Passed", "Passed",
    )
    run_view, = (block for block in _panel(app).get("flex_container")
                 if block.key == "ci_comparison_runs")
    run_table, = run_view.get("dataframe")
    rows = {row["Run assertion"]: row for row in run_table.value.to_dict(orient="records")}
    assert rows["extra-skip"]["Context change"] == "Changed"
    assert rows["extra-skip"]["Previous outcomes"] == '{"csv_header": "skipped"}'
    assert rows["extra-skip"]["Current outcomes"] == "{}"
    assert rows["removed"]["Previous outcomes"] == "{}"
    assert rows["removed"]["Current outcomes"] == "No current run"
    assert rows["introduced"]["Previous outcomes"] == "No previous run"
    assert rows["introduced"]["Current outcomes"] == '{"csv_header": "skipped"}'


@pytest.mark.parametrize("bad", ["malformed", "oversize", "criteria", "head", "repository"])
def test_invalid_previous_input_removes_output_and_expires_earlier_download(
    workbench, downloads, bad,
):
    app, _, _, previous, _ = _ready(workbench)
    old = downloads[-1]
    value = json.loads(previous)
    if bad == "malformed":
        payload = b"{"
    elif bad == "oversize":
        payload = b" " * (MAX_CI_STATUS_BYTES + 1)
    else:
        if bad == "head":
            for run in value["runs"]:
                run["head_sha"] = "f" * 40
        else:
            value["criteria_sha256" if bad == "criteria" else "repository"] = (
                "f" * 64 if bad == "criteria" else "other/repository"
            )
        payload = json.dumps(value).encode()
    app = _upload(app, payload, previous=True)
    assert app.error
    assert not _has_download(app)
    _expired(old)


@pytest.mark.parametrize("change", ["previous", "current", "remove", "mode", "rerun"])
def test_input_or_mode_changes_revoke_existing_callbacks(workbench, downloads, change):
    app, _, _, previous, current = _ready(workbench)
    old = downloads[-1]
    if change == "mode":
        mode, = (c for c in _panel(app).get("checkbox") if c.label == _MODE)
        app = mode.uncheck().run()
    elif change == "rerun":
        app = app.run()
    else:
        app = _upload(
            app, None if change == "remove" else
            (previous if change == "previous" else current) + b"\n",
            previous=change != "current",
        )
    _expired(old)
    assert _has_download(app) is (change not in {"remove", "mode"})


@pytest.mark.parametrize("which", ["previous", "current"])
@pytest.mark.parametrize("during", [False, True])
def test_upload_byte_drift_is_checked_before_and_after_rendering(
    workbench, downloads, live_uploads, monkeypatch, which, during,
):
    from apps.web import ci_comparison

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    _, _, state, previous, current = _ready(workbench)
    label = "Previous CI status manifest" if which == "previous" else "CI status manifest"
    uploaded = live_uploads[label]

    def drift():
        uploaded.seek(0, 2)
        uploaded.write(b"\n")

    if during:
        export = ci_comparison.export_ci_comparison_html

        def change_after_render(comparison):
            html = export(comparison)
            drift()
            return html

        monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", change_after_render)
    else:
        drift()
    _expired(downloads[-1])
    uploaded.truncate(len(previous if which == "previous" else current))
    _expired(files[-1])
    if which == "previous":
        assert state.review.head_sha in snapshots[-1]()
    else:
        _expired(snapshots[-1])


@pytest.mark.parametrize("when", ["before", "during", "closed"])
def test_manual_snapshot_invalidates_all_downloads_using_that_current_input(
    workbench, downloads, live_uploads, monkeypatch, when,
):
    from apps.web import ci_status

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, state, _, current = _ready(workbench)
    snapshot, comparison, saved_pair = snapshots[-1], downloads[-1], files[-1]
    uploaded = live_uploads["CI status manifest"]
    assert state.review.head_sha in snapshot()

    def change():
        uploaded.seek(0, 2)
        uploaded.write(b"\n")

    with monkeypatch.context() as patch:
        if when == "during":
            export = ci_status.export_ci_status_snapshot_html

            def change_after_render(value):
                html = export(value)
                change()
                return html

            patch.setattr(ci_status, "export_ci_status_snapshot_html", change_after_render)
        elif when == "closed":
            uploaded.close()
        else:
            change()
        _expired(snapshot)
    if not uploaded.closed:
        uploaded.truncate(len(current))
    _expired(snapshot)
    _expired(comparison)
    _expired(saved_pair)
    _upload(app, current)
    assert state.review.head_sha in snapshots[-1]()
    _expired(snapshot)


@pytest.mark.parametrize("during", [False, True])
def test_configured_current_input_is_rechecked_without_changing_saved_review(
    workbench, downloads, tmp_path, monkeypatch, during,
):
    from apps.web import ci_comparison

    snapshots = _capture_downloads(monkeypatch, "Download CI snapshot")
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, previous, current = workbench
    handoff = (tmp_path / "manifests").resolve()
    handoff.mkdir()
    manifest = json.loads(current)
    path = handoff / ci_manifest_filename(
        state.review.repository, state.review.pr_number, state.review.head_sha,
        manifest["criteria_sha256"],
    )
    path.write_bytes(current)
    monkeypatch.setenv(CI_MANIFEST_DIR_ENV, str(handoff))
    get_option = st.get_option
    monkeypatch.setattr(
        st, "get_option", lambda key: "127.0.0.1" if key == "server.address" else get_option(key),
    )
    app = _upload(_enable(app.run()), previous, previous=True)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    old = downloads[-1]
    assert "ScopeProof CI Context Comparison" in old()
    if during:
        export = ci_comparison.export_ci_comparison_html

        def change_after_render(comparison):
            html = export(comparison)
            path.write_bytes(current + b"\n")
            return html

        monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", change_after_render)
    else:
        path.write_bytes(current + b"\n")
    _expired(old)
    path.write_bytes(current)
    _expired(files[-1])
    _expired(snapshots[-1])
    assert record.read_bytes() == before


def test_saved_record_change_blocks_captured_comparison(workbench, downloads, monkeypatch):
    files = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    _, storage, state, _, _ = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    JsonReviewStore(storage).mutate(
        state.review.review_id,
        lambda saved: append_resolution(saved, ResolutionEvent(
            event_id="comparison-record-change", criterion_id="AC-01",
            decision=HumanDecision.ACCEPTED, comment="Constructed later decision",
            reviewer="Constructed reviewer",
        )),
    )
    _expired(downloads[-1])
    record.write_bytes(before)
    _expired(files[-1])
    _expired(downloads[-1])


def test_saved_record_replaced_during_rendering_blocks_the_comparison(
    workbench, downloads, monkeypatch, tmp_path,
):
    from apps.web import ci_comparison

    _, storage, state, _, _ = _ready(workbench)
    changed = append_resolution(state, ResolutionEvent(
        event_id="external-replacement", criterion_id="AC-01",
        decision=HumanDecision.ACCEPTED, comment="Constructed later acceptance",
        reviewer="Constructed reviewer",
    ))
    replacement = JsonReviewStore(tmp_path / "other-writer").save(changed)
    record = storage / f"{state.review.review_id}.json"
    export = ci_comparison.export_ci_comparison_html

    def replace_after_render(comparison):
        html = export(comparison)
        replacement.replace(record)
        return html

    monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", replace_after_render)
    _expired(downloads[-1])
    assert JsonReviewStore(storage).load(state.review.review_id) == changed


def test_markdown_identifier_cells_are_supplied_as_literal_code(workbench, downloads):
    app, _, state, previous, _ = workbench
    value = json.loads(previous)
    value["expected_tests"] = {"AC-01": ["suite/_smoke_", "suite/smoke"]}
    value["runs"] = [{
        "run_id": "run/_one_", "head_sha": state.review.head_sha,
        "source_url": "https://ci.example.invalid/run/one",
        "outcomes": {"suite/_smoke_": "passed", "suite/smoke": "passed"},
    }]
    payload = json.dumps(value).encode()
    app = _upload(_enable(_upload(app, payload)), payload, previous=True)
    table, = (t for t in _panel(app).get("table") if "Previous result" in t.value.columns)
    rows = table.value.to_dict(orient="records")
    assert [row["Expected test"] for row in rows] == ["`suite/_smoke_`", "`suite/smoke`"]
    assert [row["Previous runs"] for row in rows] == ["`run/_one_`", "`run/_one_`"]
    assert [row["Current runs"] for row in rows] == ["`run/_one_`", "`run/_one_`"]


def test_review_draft_pauses_output_and_discard_does_not_revive_old_download(workbench, downloads):
    app, storage, state, _, _ = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    old = downloads[-1]
    app = app.text_input(key="criterion_text_AC-01").set_value("Unsubmitted edit").run()
    assert not app.exception
    assert not _has_download(app)
    _expired(old)
    app = app.button(key="discard_criteria_draft").click().run()
    assert _has_download(app)
    _expired(old)
    assert "ScopeProof CI Context Comparison" in downloads[-1]()
    assert record.read_bytes() == before


def test_source_conflict_blocks_existing_download_before_rerun(workbench, downloads):
    app, _, state, _, _ = _ready(workbench)
    app.session_state["source_authority_guard"].block(state)
    _expired(downloads[-1])
    app = app.run()
    assert not app.exception
    assert not _has_download(app)


def test_switching_review_requires_new_explicit_comparison_inputs(workbench, downloads):
    app, storage, _, _, _ = _ready(workbench)
    old = downloads[-1]
    path = (
        Path(__file__).resolve().parents[2]
        / "docs/examples/ci-handoff/source/inputs/A-review.json"
    )
    other = JsonReviewStore.decode_record(path.read_text(), require_recorded_facts=True)
    JsonReviewStore(storage).save(other)
    app = _reopen(app.run(), other.review.review_id)
    assert not _has_download(app)
    assert not any(c.label == _MODE for c in _panel(app).get("checkbox"))
    _expired(old)


def test_invalid_current_input_retires_the_comparison(workbench, downloads):
    app, _, _, _, _ = _ready(workbench)
    old = downloads[-1]
    app = _upload(app, b"{")
    assert not _has_download(app)
    _expired(old)


def test_manual_current_selection_does_not_keep_following_configured_input(
    workbench, downloads, tmp_path, monkeypatch,
):
    app, _, state, previous, current = workbench
    handoff = (tmp_path / "manifests").resolve()
    handoff.mkdir()
    path = handoff / ci_manifest_filename(
        state.review.repository, state.review.pr_number, state.review.head_sha,
        json.loads(current)["criteria_sha256"],
    )
    path.write_bytes(current)
    monkeypatch.setenv(CI_MANIFEST_DIR_ENV, str(handoff))
    get_option = st.get_option
    monkeypatch.setattr(
        st, "get_option", lambda key: "127.0.0.1" if key == "server.address" else get_option(key),
    )
    app = _upload(_enable(app.run()), previous, previous=True)
    configured = downloads[-1]
    app = _upload(app, current + b"\n")
    _expired(configured)
    path.unlink()
    assert sha256(current + b"\n").hexdigest() in downloads[-1]()


def test_saved_comparison_reopens_from_one_file_in_a_new_session(workbench, downloads, monkeypatch):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    _, storage, state, previous, current = _ready(workbench)
    original_comparison = downloads[-1]()
    continuation = continuation_downloads[-1]()
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    identity = json.loads(continuation)
    assert identity["review"]["review_id"] == state.review.review_id
    assert identity["previous"]["sha256"] == sha256(previous).hexdigest()
    assert identity["current"]["sha256"] == sha256(current).hexdigest()

    reopened = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    reopened = _reopen(reopened, state.review.review_id)
    assert not _has_download(reopened)
    resumed = _resume(reopened)
    assert [u.label for u in _panel(resumed).get("file_uploader")] == [_RESUME_FILE_UPLOAD]
    assert not _has_download(resumed)
    resumed = _upload_resume_file(resumed, continuation.encode())
    assert _has_download(resumed)
    assert _has_download(resumed, _RESUME_FILE_DOWNLOAD)
    assert downloads[-1]() == original_comparison
    assert continuation_downloads[-1]() == continuation
    assert record.read_bytes() == before
    assert resumed.session_state["review_state"] == state


def test_ci_comparison_file_requires_a_local_save(workbench, downloads, monkeypatch):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, _, _ = _ready(workbench)
    review_id = state.review.review_id
    store = JsonReviewStore(storage)
    original_html = downloads[-1]()
    original_download = continuation_downloads[-1]
    original_file = original_download()

    record = storage / f"{review_id}.json"
    original_record = record.read_bytes()
    retired_record = record.rename(storage.parent / "previous-review.json")
    _expired(original_download)
    app = app.run()

    assert not app.exception
    with pytest.raises(FileNotFoundError):
        store.load(review_id)
    assert retired_record.read_bytes() == original_record
    assert app.session_state["review_state"] == state
    assert _has_download(app)
    assert downloads[-1]() == original_html
    assert not _has_download(app, _RESUME_FILE_DOWNLOAD)
    assert any(
        caption.value.startswith("Save this review locally to download a CI comparison file")
        for caption in _panel(app).get("caption")
    )

    app = app.button(key="save_review").click().run()
    assert not app.exception
    assert store.load(review_id) == state
    assert _has_download(app, _RESUME_FILE_DOWNLOAD)
    saved_file = continuation_downloads[-1]()
    assert saved_file == original_file
    _expired(original_download)

    reopened = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    reopened = _reopen(reopened, review_id)
    resumed = _upload_resume_file(_resume(reopened), saved_file.encode())
    assert _has_download(resumed)
    assert downloads[-1]() == original_html
    assert store.load(review_id) == state


@pytest.mark.parametrize("invalid", ["malformed", "other-review"])
def test_resume_mode_refuses_invalid_replacement_and_expires_downloads(
    workbench, downloads, monkeypatch, invalid,
):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, _, _, _ = _ready(workbench)
    manual_html = downloads[-1]
    manual_file = continuation_downloads[-1]
    raw = manual_file().encode()
    app = _resume(app)
    _expired(manual_html)
    _expired(manual_file)
    app = _upload_resume_file(app, raw)
    resumed_html, resumed_file = downloads[-1], continuation_downloads[-1]
    if invalid == "other-review":
        value = json.loads(raw)
        value["review"]["review_id"] = "00000000-0000-4000-8000-000000000001"
        raw = json.dumps(value).encode()
    else:
        raw = b"{"
    app = _upload_resume_file(app, raw)
    assert any("saved CI comparison file is invalid" in error.value for error in app.error)
    assert not _has_download(app)
    assert not _has_download(app, _RESUME_FILE_DOWNLOAD)
    _expired(resumed_html)
    _expired(resumed_file)


def test_pending_review_draft_prevents_reattachment_and_retires_downloads(
    workbench, downloads, monkeypatch,
):
    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, storage, state, _, _ = _ready(workbench)
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    raw = continuation_downloads[-1]().encode()
    app = _upload_resume_file(_resume(app), raw)
    resumed_html, resumed_file = downloads[-1], continuation_downloads[-1]
    app = app.text_input(key="criterion_text_AC-01").set_value("Unsubmitted edit").run()
    assert not app.exception
    assert not _panel(app).get("file_uploader")
    assert not _has_download(app)
    assert not _has_download(app, _RESUME_FILE_DOWNLOAD)
    _expired(resumed_html)
    _expired(resumed_file)
    app = app.button(key="discard_criteria_draft").click().run()
    assert not _has_download(app)
    assert _has_download(_upload_resume_file(app, raw))
    _expired(resumed_html)
    _expired(resumed_file)
    assert record.read_bytes() == before


@pytest.mark.parametrize("during", [False, True])
def test_resumed_upload_byte_drift_is_checked_before_and_after_rendering(
    workbench, downloads, live_uploads, monkeypatch, during,
):
    from apps.web import ci_comparison

    continuation_downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, _, _, _ = _ready(workbench)
    raw = continuation_downloads[-1]().encode()
    _upload_resume_file(_resume(app), raw)
    uploaded = live_uploads[_RESUME_FILE_UPLOAD]

    def drift():
        uploaded.seek(0, 2)
        uploaded.write(b"\n")

    if during:
        export = ci_comparison.export_ci_comparison_html

        def change_after_render(comparison):
            html = export(comparison)
            drift()
            return html

        monkeypatch.setattr(ci_comparison, "export_ci_comparison_html", change_after_render)
    else:
        drift()
    _expired(downloads[-1])
    uploaded.truncate(len(raw))
    _expired(continuation_downloads[-1])


def test_link_only_comparison_keeps_outcomes_and_saved_decision_clear(workbench, downloads):
    app, _, _, previous, _ = workbench
    changed = json.loads(previous)
    changed["runs"][-1]["source_url"] += "?renamed"
    app = _upload(_enable(_upload(app, json.dumps(changed).encode())), previous, previous=True)
    panel = _panel(app)
    summary, = [item.value for item in panel.get("text") if "Outcome changes" in item.value]
    assert "Outcome changes 0" in summary and "Source changes 3" in summary
    assert summary in downloads[-1]()
    assert any(
        "Recorded review · Action required" in item.value and "acceptance · **No**" in item.value
        for item in panel.get("markdown")
    )
    table, = (item for item in panel.get("table") if "Previous result" in item.value.columns)
    assert table.value["Context change"].tolist() == ["Source"] * 3


def test_missing_attempt_is_visible_in_upload_and_reopened_history(workbench, monkeypatch):
    downloads = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app, _, _, previous, current = workbench
    payload = json.loads(current)
    payload["runs"][-1]["run_id"] = "77/attempts/3"
    notice = "Run 77 is missing attempts 1 through 2 for this commit."
    app = _upload(app, json.dumps(payload).encode())
    assert any(notice in w.value for w in _panel(app).get("warning"))
    app = _upload(_enable(app), previous, previous=True)
    saved = downloads[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    assert any(f"Current · {notice}" in w.value for w in _panel(app).get("warning"))
    group, = [box for box in app.checkbox if box.label.startswith("Group test results")]
    app = group.check().run()
    assert not app.exception
    rows, = [frame.value for frame in app.dataframe if "Next action" in frame.value.columns]
    affected = rows["Next action"].str.contains(notice, regex=False)
    assert rows.loc[affected, "Requirement"].tolist() == ["AC-02"]
    assert downloads[-1]().encode() == saved


@pytest.mark.parametrize("accepted", [False, True])
def test_ci_follow_up_precedes_acceptance_and_download_prompts(tmp_path, monkeypatch, accepted):
    current, previous = saved_comparison_states(final_acceptance_context=True)
    state = current if accepted else previous
    storage = tmp_path / "reviews"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)

    def manifest(result):
        return json.dumps({
            "schema_version": "criterion-ci-status-v1",
            "repository": state.review.repository,
            "pr_number": state.review.pr_number,
            "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
            "expected_tests": {"AC-01": ["export"]},
            "runs": [{
                "run_id": result, "head_sha": state.review.head_sha,
                "source_url": f"https://ci.example.org/{result}",
                "outcomes": {"export": result},
            }],
        }).encode()

    def check(reason=None):
        assert not app.exception
        markdown = [m.value for m in app.markdown]
        next_step, = [m for m in markdown if m.startswith("**Next**")]
        link = "[Review supplied CI](#verification)"
        if reason:
            assert link in next_step
            assert any(m.startswith(link) for m in markdown)
            assert any(reason in m and link in m for m in _final_acceptance_panel_text(app))
            assert not any("Record final acceptance only after" in t.value for t in app.text)
        else:
            assert link not in next_step
            assert not any(link in m for m in _final_acceptance_panel_text(app))
            assert ("Inspect or download" if accepted else "Check the acceptance") in next_step
        assert any("[Record final acceptance after" in m for m in markdown) == (
            not accepted and not reason
        )
        assert any("Save the validated review locally" in c.value for c in app.caption) == (
            accepted and not reason
        )
        assert app.button(key="record_final_acceptance").disabled == accepted
        assert not app.download_button(key="download_html").disabled
        assert app.session_state["review_state"].bundle == state.bundle
        assert record.read_bytes() == before

    check()
    app = _upload(app, manifest("failed"))
    check("Reported failures affect AC-01")
    app = _upload(app, manifest("passed"))
    check()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    app = _upload(_enable(app), manifest("failed"), previous=True)
    check("Disputed results affect AC-01")
    saved = packages[-1]().encode()
    app = _upload(app, None, previous=True)
    check()
    app = _upload_resume_file(_resume(app), saved)
    check("Disputed results affect AC-01")
    callback = packages[-1]
    app = app.button(key="add_final_acceptance_note").click().run()
    assert not app.exception and not _panel(app).get("file_uploader")
    assert not _has_download(app) and not _has_download(app, _RESUME_FILE_DOWNLOAD)
    _expired(callback)
    reminder = "CI shown when this note opened"
    assert any(
        reminder in item and "Disputed results affect AC-01" in item
        for item in _final_acceptance_panel_text(app)
    )
    assert not any("[Record final acceptance after" in m.value for m in app.markdown)
    assert not any("Record final acceptance only after" in t.value for t in app.text)
    action = "revoke_final_acceptance" if accepted else "record_final_acceptance"
    assert not app.button(key=action).disabled
    if accepted:
        app = app.text_input(key="decision_reviewer").set_value("Another reviewer").run()
    else:
        app = app.button(key="clear_final_acceptance_note").click().run()
    assert not any(reminder in item for item in _final_acceptance_panel_text(app))
    check()
    _expired(callback)


def test_dashboard_keeps_the_earlier_failure_visible_until_comparison_is_removed(
    workbench, monkeypatch,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    current = json.loads(previous)
    current["runs"] = [{
        "run_id": "B-replacement", "head_sha": state.review.head_sha,
        "source_url": "https://ci.example.org/retry",
        "outcomes": {"category_filter": "passed", "row_entitlement": "passed",
                     "csv_header": "passed"},
    }]
    payload = json.dumps(current).encode()
    app = _upload(app, payload)
    all_pass = "All mapped CI tests reported a pass for this commit."
    assert any(c.value == all_pass for c in app.caption)

    def dashboard_warnings():
        return [w.value for w in app.warning if "conflicting pass" in w.value]

    assert not dashboard_warnings()
    app = _upload(_enable(app), previous, previous=True)
    assert len(dashboard_warnings()) == 1
    assert dashboard_warnings()[0].startswith("1 test has")
    label = "[Supplied CI tests](#verification) · Current input"
    assert any(label in m.value for m in app.markdown)
    assert not any(c.value == all_pass for c in app.caption)
    assert any("Conflicting reports affect AC-01" in w.value for w in app.warning)
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    assert len(dashboard_warnings()) == 1
    assert dashboard_warnings()[0].startswith("1 test has")
    upload, = [item for item in app.file_uploader if item.label == _RESUME_FILE_UPLOAD]
    app = upload.set_value(None).run()
    assert not app.exception and not dashboard_warnings()
    assert record.read_bytes() == original


def test_dashboard_and_reopened_comparison_expose_a_removed_failing_test(workbench, monkeypatch):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    current = json.loads(previous)
    del current["expected_tests"]["AC-01"]
    current["runs"] = [current["runs"][-1]]
    current["runs"][0]["outcomes"] = {"csv_header": "passed", "row_entitlement": "passed"}
    app = _upload(_enable(_upload(app, json.dumps(current).encode())), previous, previous=True)

    def check():
        warning = "1 earlier failure has no current pass or failure"
        assert any(warning in w.value for w in app.warning)
        assert any(
            "Earlier failures for AC-01" in m for m in _final_acceptance_panel_text(app)
        )
        assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
        table, = [d.value for d in app.dataframe if "Earlier failing test" in d.value]
        assert table.iloc[0]["Earlier failing test"] == "category_filter"
        assert table.iloc[0]["Failing runs"] == "B"
        assert table.iloc[0]["Current evidence"] == "Mapping removed"
        assert table.iloc[0]["Previous requirements"] == "AC-01"

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert record.read_bytes() == original


def test_partial_mapping_loss_survives_reopening_without_changing_saved_review(
    workbench, monkeypatch, downloads,
):
    app, storage, state, payload, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    manifest = json.loads(payload)
    active = manifest["runs"][-1]
    active["outcomes"] = dict.fromkeys(active["outcomes"], "passed")
    current = json.dumps(manifest).encode()
    manifest["expected_tests"]["AC-03"].append("category_filter")
    app = _upload(_enable(_upload(app, current)), json.dumps(manifest).encode(), previous=True)

    def check():
        assert any("Review removed test mappings for AC-03." in w.value for w in app.warning)
        assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
        assert any("Review removed test mappings for AC-03." in t.value for t in app.text)
        html = downloads[-1]()
        assert "All mapped current tests report a pass" not in html
        assert "Review removed test mappings for AC-03." in html

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert record.read_bytes() == original


def test_resume_keeps_removed_mapping_visible_and_refuses_lossy_append(
    workbench, monkeypatch, downloads,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, storage, state, previous, current = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    first, last = json.loads(previous), json.loads(current)
    first["runs"].pop(0)
    last["runs"].pop(0)
    first["expected_tests"]["AC-03"].append("category_filter")
    pair = compare_ci_status(state.bundle, json.dumps(first).encode(), json.dumps(last).encode())
    saved = export_ci_continuation(pair).encode()
    app = _upload_resume_file(_resume(app), saved)
    assert not any(item.label.startswith("Append a rerun") for item in app.checkbox)
    assert any("assignments changed" in c.value for c in app.caption)
    assert "Review removed test mappings for AC-03." in downloads[-1]()
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == before


def test_reused_source_is_visible_at_acceptance_and_after_resuming(workbench, monkeypatch):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    data = json.loads(previous)
    run = data["runs"][-1]
    run["outcomes"] = dict.fromkeys(run["outcomes"], "passed")
    run["run_id"] = "71/attempts/1"
    baseline = json.dumps(dict(data, runs=[run])).encode()
    retry = dict(run, run_id="71/attempts/2")
    data["runs"] = [run, retry]

    def check():
        assert any("Run 71 reuses a source link for attempts 1, 2." in w.value for w in app.warning)
        assert any("share a source link" in w.value for w in app.warning)
        assert any("distinct source link" in m for m in _final_acceptance_panel_text(app))
        assert not any("All mapped CI tests" in c.value for c in app.caption)

    app = _upload(app, json.dumps(data).encode())
    check()
    app = _upload(_enable(app), baseline, previous=True)
    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == original


def test_dashboard_keeps_attempt_gap_through_reopening_and_clears_it_on_replacement(
    workbench, monkeypatch,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    data = json.loads(previous)
    run = data["runs"][-1]
    data["runs"] = [run]
    run["outcomes"] = dict.fromkeys(run["outcomes"], "passed")
    run["run_id"] = "71/attempts/1"
    complete = json.dumps(data).encode()
    empty = dict(run, run_id="71/attempts/2", outcomes={}, source_url="https://ci.example.invalid/2")
    app = _upload(app, json.dumps(dict(data, runs=[run, empty])).encode())
    assert any("no reported results for attempt 2" in w.value for w in app.warning)
    assert not any("All mapped CI tests" in c.value for c in app.caption)
    assert any("missing results" in m for m in _final_acceptance_panel_text(app))
    run["run_id"] = "71/attempts/3"
    warning = "CI attempt history is incomplete."

    def check():
        assert sum(w.value.startswith(warning) for w in app.warning) == 1
        assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)
        assert any("Run 71 is missing attempts 1 through 2" in w.value for w in app.warning)

    app = _upload(app, json.dumps(data).encode())
    check()
    app = _upload(_enable(app), complete, previous=True)
    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    uploader, = [item for item in app.file_uploader if item.label == _RESUME_FILE_UPLOAD]
    app = uploader.set_value(None).run()
    assert not app.exception and not any(w.value.startswith(warning) for w in app.warning)
    assert record.read_bytes() == original


def test_replacing_history_does_not_clear_missing_attempt_guidance(workbench, downloads):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    before = record.read_bytes()
    source = json.loads(previous)
    run = source["runs"][-1]

    def attempts(*numbers):
        source["runs"] = [
            dict(run, run_id=f"job-{n}", outcomes=dict.fromkeys(run["outcomes"], "passed"),
                 source_url=f"https://github.com/constructed/export/actions/runs/9/attempts/{n}")
            for n in numbers
        ]
        return json.dumps(source).encode()

    app = _upload(_enable(_upload(app, attempts(1))), attempts(1, 3), previous=True)
    notice = "The earlier gaps remain unconfirmed"
    assert any(notice in line for line in _final_acceptance_panel_text(app))
    assert notice in downloads[-1]()
    assert not any("All mapped CI tests reported a pass" in c.value for c in app.caption)

    app = _upload(app, attempts(1, 2, 3))
    filled = "The current input fills the earlier gaps"
    assert any(filled in item.value for item in app.text)
    assert filled in downloads[-1]()
    assert not any(notice in line for line in _final_acceptance_panel_text(app))
    assert any("All mapped CI tests reported a pass" in c.value for c in app.caption)
    assert record.read_bytes() == before


@pytest.mark.parametrize("replacement", ["absent", "partial", "unnumbered"])
def test_lost_attempt_results_stay_visible_after_reopening(
    workbench, monkeypatch, downloads, replacement,
):
    app, storage, state, previous, _ = workbench
    record = storage / f"{state.review.review_id}.json"
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, _RESUME_FILE_DOWNLOAD)
    source = json.loads(previous)
    active = source["runs"][-1]
    root = "https://github.com/constructed/export/actions/runs/77/attempts/"
    one = dict(active, run_id="initial", source_url=root + "1",
               outcomes=dict.fromkeys(active["outcomes"], "passed"))
    two = dict(active, run_id="retry", source_url=root + "2", outcomes={"csv_header": "skipped"})
    current = [one]
    notice = "Run 77 attempt 2 (retry) is absent from the current input."
    if replacement == "unnumbered":
        current = [dict(one, run_id="job-42", source_url=root.removesuffix("attempts/") + "job/42")]
        notice = "Run 77 attempt 2 (retry) cannot be confirmed from unnumbered links"
    elif replacement == "partial":
        two["outcomes"]["category_filter"] = "passed"
        current.append(dict(two, outcomes={"category_filter": "passed"}))
        notice = "Run 77 attempt 2 (retry) no longer reports csv_header."
    before = json.dumps(dict(source, runs=[one, two])).encode()
    after = json.dumps(dict(source, runs=current)).encode()
    app = _upload(_enable(_upload(app, after)), before, previous=True)

    def check():
        assert any(notice in item.value for item in app.warning)
        assert any("missing results" in line for line in _final_acceptance_panel_text(app))
        assert not any("All mapped CI tests" in item.value for item in app.caption)
        assert notice in downloads[-1]()

    check()
    saved = packages[-1]().encode()
    app = _upload_resume_file(_resume(app), saved)
    check()
    assert packages[-1]().encode() == saved
    assert record.read_bytes() == original
