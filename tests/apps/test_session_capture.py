"""Offline check entry needs only the sheet. Return still requires a validated review."""

import json

import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from scopeproof_core.verification.session import export_session, review_session
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_simulated_ci_manifest_workbench import _reopen
from tests.apps.test_streamlit_app import new_app, runtime_key
from tests.ci_comparison_fixture import ci_comparison_inputs


def _click(app, label):
    next(b for b in app.button if b.label == label).click().run()
    assert not app.exception


def _field(app, label):
    return next(w for w in [*app.text_input, *app.text_area] if w.label == label)


def _open(app, raw):
    _click(app, "Fill a verification file")
    uploader, = [u for u in app.get("file_uploader") if u.label == "Verification file to fill"]
    uploader.set_value(("checks.json", raw, "application/json")).run()
    assert not app.exception


def test_record_a_skipped_and_executed_case_without_losing_the_existing_draft(monkeypatch):
    from scopeproof_core.verification.session import read_sheet
    from tests.verification.test_session_scenarios import case_sheet

    downloads = _capture_downloads(monkeypatch, "Download return file")
    state, original = case_sheet()
    app = new_app()
    _open(app, original.export().encode())
    _click(app, "Open checks")
    _field(app, "Where did you run it?").set_value("Private test lab").run()
    _field(app, "Artifact reference").set_value("local-run-7").run()
    _field(app, "What did you check?").set_value("Existing setup").run()

    def select_case(guide, case):
        choice = next(s for s in app.selectbox if s.label == "Case to record")
        choice.set_value((guide, case)).run()

    select_case(2, 1)
    _click(app, "Record why this case was not run")
    _field(app, "Reason not run").set_value("No second account").run()
    assert not any(b.label == "Prepare return file" for b in app.button)
    _click(app, "Add to limitations")
    assert not _field(app, "What did you observe?").value
    assert "No second account" in _field(app, "Limitations (optional)").value
    select_case(1, 2)
    _click(app, "Record actual case result")
    assert not _field(app, "Actual input or action").value
    assert not _field(app, "Observed case result").value
    _field(app, "Actual input or action").set_value("Used ten rows").run()
    _click(app, "Append case observation")
    assert _field(app, "Actual input or action").value == "Used ten rows"
    _field(app, "Observed case result").set_value("Only nine appeared").run()
    _click(app, "Append case observation")
    assert _field(app, "What did you check?").value.startswith("Existing setup\n")
    assert _field(app, "Where did you run it?").value == "Private test lab"
    _click(app, "Prepare return file")
    old = downloads[-1]
    returned = read_sheet(old().encode())
    check, = returned.checks
    assert check.observation.result == "Sentence 1 · Boundary · Case 2 — Only nine appeared"
    assert "No second account" in check.observation.limitations
    assert check.observation.artifact_reference == "local-run-7"
    assert review_session(
        state.bundle, "Local reviewer", old().encode(),
    ).checks[0].status == "Inspect observation"
    _click(app, "Continue editing")
    with pytest.raises(DeferredExportUnavailable):
        old()
    select_case(1, 1)
    _click(app, "Record actual case result")
    _field(app, "Actual input or action").set_value("Abandoned edit").run()
    _click(app, "Cancel case note")
    assert _field(app, "What did you check?").value == check.observation.scenario
    assert not app.session_state["review_state"]


def test_navigate_to_shared_reference_across_worksheets_without_losing_drafts():
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_handoff_returns import returned_reviews

    (first, one), (other, two) = returned_reviews()
    book = WorksheetArchive(sheets=(read_sheet(one), read_sheet(two)))
    app = new_app()
    _click(app, "Fill a verification file")
    picker = next(u for u in app.file_uploader if u.label == "Verification file to fill")
    picker.set_value(("returns.zip", book.return_zip(), "application/zip")).run()
    _field(app, "Session reviewer").set_value("Fixture QA").run()
    _click(app, "Open checks")
    assert _field(app, "What did you observe?").value == ""
    _field(app, "What did you check?").set_value("My draft").run()
    assert any("Shared artifact reference" in w.value for w in app.warning)
    next(s for s in app.selectbox if s.label == "Jump to a worksheet check").select((1, 0)).run()
    _click(app, "Open selected check")
    assert _field(app, "What did you observe?").value == "Private other"
    _field(app, "Artifact reference").set_value("other-run").run()
    assert not any("Shared artifact reference" in w.value for w in app.warning)
    next(s for s in app.selectbox if s.label == "Jump to a worksheet check").select((0, 1)).run()
    _click(app, "Open selected check")
    assert _field(app, "What did you check?").value == "My draft"
    assert not app.session_state["review_state"]
    assert first.review.review_id != other.review.review_id


def test_open_zip_switch_reviews_resume_and_reconcile_one_return(tmp_path, monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.apps.test_saved_discovery import load_details
    from tests.verification.test_worksheet_archive import workbook

    store = JsonReviewStore(default_local_review_directory())
    sources, plan, original = workbook(store)
    before = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    downloads = _capture_downloads(monkeypatch, "Download return ZIP")

    def open_zip(data):
        app = new_app()
        _click(app, "Fill a verification file")
        picker = next(u for u in app.file_uploader if u.label == "Verification file to fill")
        picker.set_value(("batch.zip", data, "application/zip")).run()
        _field(app, "Session reviewer").set_value("QA").run()
        _click(app, "Open checks")
        return app

    app = open_zip(original)
    _field(app, "What did you check?").set_value("Private first").run()
    _click(app, "Open worksheet 2")
    assert not _field(app, "What did you check?").value
    _field(app, "What did you check?").set_value("Private second").run()
    _click(app, "Open worksheet 1")
    assert _field(app, "What did you check?").value == "Private first"
    _click(app, "Prepare return ZIP")
    assert not downloads
    next(c for c in app.checkbox if c.label.startswith("Include all")).check().run()
    live = downloads[-1]
    returned = live()
    _click(app, "Continue editing")
    with pytest.raises(DeferredExportUnavailable):
        live()
    assert not app.session_state["review_state"]
    resumed = open_zip(returned)
    assert _field(resumed, "What did you check?").value == "Private first"
    _click(resumed, "Open worksheet 2")
    assert _field(resumed, "What did you check?").value == "Private second"

    path = tmp_path / "returns.zip"
    path.write_bytes(returned)
    receipt = tmp_path / "plan.json"
    receipt.write_text(plan.model_dump_json())
    args = ["handoff", *sources, "--reviewer", "QA", "--storage-dir", str(store.directory),
            "--return-sheet", str(path)]
    assert main([*args, "--worksheet-plan", str(receipt)]) == 0
    summary = capsys.readouterr().out
    assert "Private" not in summary
    assert [item["status"] for item in json.loads(summary)["checks"]] == ["Incomplete"] * 2
    inbox = load_details(new_app())
    inbox.multiselect(key="handoff_ids").set_value(list(sources)).run()
    inbox.file_uploader(key="handoff_sheets").set_value([
        ("return.zip", returned, "application/zip")
    ]).run()
    inbox.text_input(key="handoff_reviewer").set_value("QA").run()
    assert not inbox.exception
    assert len([b for b in inbox.button if b.label.startswith("Finish return #")]) == 2
    assert not any("Private" in text.value for text in inbox.text)
    assert all(p.read_bytes() == raw for p, raw in before.items())


def test_workbook_report_search_keeps_drafts_and_does_not_route_an_ambiguous_report(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_candidate_reports import mixed_workbook

    book, files, candidate = mixed_workbook()
    downloads = _capture_downloads(monkeypatch, "Download return ZIP")
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Private draft on one").run()
    original = next(u for u in app.file_uploader if u.label == "Original CI files for this ZIP")
    original.set_value([("m.json", b, "application/json") for b in files[::-1]]).run()
    upload = next(
        u for u in app.file_uploader if u.label == "Search a report ZIP across worksheets"
    )
    upload.set_value(("mixed.zip", candidate, "application/zip")).run()
    assert not app.exception and any("Several worksheets" in w.value for w in app.warning)
    assert not any("ZIP report" in d.value for d in app.dataframe)
    picker = next(s for s in app.selectbox if s.label == "Inspect report leads on worksheet")
    picker.set_value(2).run()
    frame, = [d.value for d in app.dataframe if "ZIP report" in d.value]
    assert list(frame["Current failures"])[:3] == ["Excluded", "", "2"]
    assert _field(app, "What did you check?").value == "Private draft on one"
    assert not _field(app, "What did you observe?").value
    _click(app, "Open worksheet 2")
    assert not _field(app, "What did you check?").value
    assert any("Several worksheets" in w.value for w in app.warning)
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    payload = downloads[-1]()
    first, second = WorksheetArchive.read(payload, returns_only=True).sheets
    assert first.checks[0].observation.scenario == "Private draft on one"
    assert not any(second.checks[0].observation.model_dump().values())
    assert b"shared.xml" not in payload and b"junit.private" not in payload


def test_use_one_ci_selection_across_checks_and_keep_it_out_of_returns(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_worksheet_ci import offline_zip

    book, pair, single = offline_zip()
    downloads = _capture_downloads(monkeypatch, "Download return ZIP")
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep my first draft").run()

    def upload(*payloads):
        field = next(u for u in app.file_uploader if u.label == "Original CI files for this ZIP")
        field.set_value([("report.json", b, "application/json") for b in payloads]).run()
        assert not app.exception

    upload(single)
    assert any("Missing CI inputs 1, 2" in c.value for c in app.caption)
    upload(single, pair)
    assert any("Conflicting outcomes" in t.value for t in app.text)
    jump = next(t for t in app.selectbox if t.label == "Jump to a worksheet check")
    assert any("File 2" in s and "failed" in s for s in jump.options)
    jump.select(jump.options[2]).run()
    _click(app, "Open selected check")
    assert any("Current test 1 · failed" in t.value for t in app.text)
    assert not any("Conflicting outcomes" in t.value for t in app.text)
    assert not _field(app, "What did you check?").value
    _click(app, "Open worksheet 1")
    assert _field(app, "What did you check?").value == "Keep my first draft"
    assert any("Conflicting outcomes" in t.value for t in app.text)
    upload(single, pair + b"bad")
    assert app.warning and not any("Conflicting outcomes" in t.value for t in app.text)
    upload(pair, single)
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    output = downloads[-1]()
    assert b"category_filter" not in output and b"private_other_test" not in output
    first, second = WorksheetArchive.read(output, returns_only=True).sheets
    assert first.checks[0].observation.scenario == "Keep my first draft"
    assert not any(second.checks[0].observation.model_dump().values())
    assert not app.session_state["review_state"]


def test_inspect_a_second_candidate_check_without_moving_or_filling_the_draft(monkeypatch):
    from tests.verification.test_candidate_reports import candidates, triage_reports
    from tests.verification.test_worksheet_ci import offline_inputs

    downloads = _capture_downloads(monkeypatch, "Download return file")
    worksheet, files = offline_inputs()
    app = new_app()
    _open(app, worksheet)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Still on first").run()
    picker = next(u for u in app.file_uploader if u.label == "Original CI files for this worksheet")
    picker.set_value([(str(i) + ".json", b, "application/json") for i, b in enumerate(files)]).run()

    def inspect(raw):
        label = "Find mapped tests in a report ZIP"
        upload = next(u for u in app.file_uploader if u.label == label)
        upload.set_value(("results.zip", raw, "application/zip")).run()
        assert not app.exception

    inspect(triage_reports(files[-1]))
    grid, = [d.value for d in app.dataframe if "Skip only" in d.value]
    assert list(grid["Check"]) == ["AC-01", "AC-01", "AC-03", "AC-03"]
    assert list(grid["Skip only"]) == ["", "", "1", "1"]
    detail = next(s for s in app.selectbox if s.label == "Inspect ZIP members for")
    detail.set_value("AC-03").run()
    frame, = [d.value for d in app.dataframe if "ZIP report" in d.value]
    assert frame["Current skips"].tolist()[:2] == ["1", "1"]
    assert _field(app, "What did you check?").value == "Still on first"
    assert any("Conflicting outcomes" in t.value for t in app.text)
    inspect(candidates(files[-1]))
    assert next(s for s in app.selectbox if s.label == "Inspect ZIP members for").value == "AC-01"
    inspect(b"PKbroken")
    assert not any("Skip only" in d.value for d in app.dataframe)
    assert any("Conflicting outcomes" in t.value for t in app.text)
    _click(app, "Prepare return file")
    expected = json.loads(worksheet)
    expected["checks"][0]["observation"]["scenario"] = "Still on first"
    assert json.loads(downloads[-1]()) == expected


def test_inspect_original_ci_offline_without_changing_observations(monkeypatch):
    from tests.verification.test_worksheet_ci import offline_inputs

    downloads = _capture_downloads(monkeypatch, "Download return file")
    worksheet, files = offline_inputs()
    app = new_app()
    _open(app, worksheet)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep this draft").run()

    def upload(payloads):
        label = "Original CI files for this worksheet"
        field = next(u for u in app.file_uploader if u.label == label)
        files = [(f"{n}.json", b, "application/json") for n, b in enumerate(payloads)]
        field.set_value(files).run()
        assert not app.exception

    upload(files[::-1])
    from tests.verification.test_candidate_reports import candidates

    search = next(u for u in app.file_uploader if u.label == "Find mapped tests in a report ZIP")
    search.set_value(("results.zip", candidates(files[-1]), "application/zip")).run()
    assert not app.exception
    assert any("Candidate reports disagree" in w.value for w in app.warning)
    assert any("ZIP report" in d.value for d in app.dataframe)
    assert any("Conflicting outcomes" in t.value for t in app.text)
    assert any("Run 77 · Missing 2 through 3" in t.value for t in app.text)
    assert _field(app, "What did you check?").value == "Keep this draft"
    assert not _field(app, "What did you observe?").value
    _click(app, "Next check")
    # Job 12 of the same run did report a test for AC-03 in the previous file.
    assert not any("Run 77 · Missing" in t.value or "Job 11" in t.value for t in app.text)
    assert any("Previous report 3 · Run 77 · Attempt 2 · Job 12" in t.value for t in app.text)
    assert any("AC-03 · Current test" in t.value for t in app.text)
    _click(app, "Previous check")
    upload([files[0], files[1] + b" "])
    assert not any("Conflicting outcomes" in t.value for t in app.text)
    assert any("original" in w.value for w in app.warning)
    assert _field(app, "What did you check?").value == "Keep this draft"
    _click(app, "Prepare return file")
    revised = json.loads(worksheet)
    revised["checks"][0]["observation"]["scenario"] = "Keep this draft"
    assert json.loads(downloads[-1]()) == revised
    assert not app.session_state["review_state"]


def test_offline_capture_pause_resume_and_reconcile_without_original_review(monkeypatch):
    downloads = _capture_downloads(monkeypatch, "Download return file")
    bundle = ci_comparison_inputs()[0].bundle
    source = export_session(bundle, "QA", ["AC-01", "AC-03"], planned_ci=("1" * 64,))
    store = JsonReviewStore(default_local_review_directory())
    app = new_app()
    _open(app, source.encode())
    _field(app, "Session reviewer").set_value("Other").run()
    _click(app, "Open checks")
    assert any("same reviewer" in w.value for w in app.warning)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    assert any(t.value == bundle.criteria[0].text for t in app.text)
    _field(app, "What did you check?").set_value("Scenario A").run()
    _click(app, "Next check")
    assert _field(app, "What did you check?").value == ""
    for field, value in [
        ("What did you check?", "Scenario B"), ("Where did you run it?", "Local fixture"),
        ("Artifact reference", "run-27"), ("What did you observe?", "No header"),
    ]:
        _field(app, field).set_value(value).run()
    _click(app, "Prepare return file")
    first = downloads[-1]
    saved = first().encode()
    assert json.loads(saved)["context"] == json.loads(source)["context"]
    assert not app.session_state["review_state"] and store.list_review_ids() == []
    _click(app, "Continue editing")
    with pytest.raises(DeferredExportUnavailable):
        first()
    app = new_app()
    _open(app, saved)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    assert _field(app, "What did you check?").value == "Scenario A"
    _click(app, "Next check")
    assert _field(app, "What did you observe?").value == "No header"
    assert store.list_review_ids() == []
    progress = review_session(bundle, "QA", saved, supplied_ci=("1" * 64,))
    assert [i.status for i in progress.checks] == ["Incomplete", "Inspect observation"]
    assert progress.checks[1].draft.scenario == "Scenario B"


def test_capture_in_place_can_return_to_the_same_review_without_transferring_files():
    state = ci_comparison_inputs()[0]
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = _reopen(new_app(), state.review.review_id)
    app.checkbox(key="show_verification_session").check().run()
    cid = app.selectbox(key="selected_criterion").value
    choices, = (m for m in app.multiselect if m.label == "Checks to take offline")
    choices.set_value([cid]).run()
    _click(app, "Fill these checks here")
    for field, value in [
        ("What did you check?", "Scenario C"), ("Where did you run it?", "Local fixture"),
        ("Artifact reference", "run-28"), ("What did you observe?", "One row missing"),
    ]:
        _field(app, field).set_value(value).run()
    _click(app, "Prepare return file")
    _click(app, "Review these observations")
    assert _field(app, "Observed result (required)").value == ""
    _click(app, f"Stage {cid} observation")
    assert app.text_input(key=runtime_key(app, "runtime_result")).value == "One row missing"
    assert not app.session_state["review_state"].review.final_acceptance
    assert path.read_bytes() == before


def test_inspect_new_rerun_while_recording_offline_observations(monkeypatch):
    from tests.verification.test_worksheet_ci import proposed_rerun

    returns = _capture_downloads(monkeypatch, "Download return file")
    worksheet, files, proposed, pair = proposed_rerun()
    app = new_app()
    _open(app, worksheet)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Do not replace").run()
    label = "Original CI files for this worksheet"
    original = next(u for u in app.file_uploader if u.label == label)
    original.set_value([
        (str(i) + ".json", b, "application/json") for i, b in enumerate(files)
    ]).run()

    def compare(raw):
        field = next(u for u in app.file_uploader if u.label == "Compare a new CI report")
        field.set_value(("file.json", raw, "application/json")).run()
        assert not app.exception

    compare(pair)
    assert any("AC-01" in t.value and "Conflicting" in t.value for t in app.text)
    assert any("AC-03" in t.value and "Removed" in t.value for t in app.text)
    assert _field(app, "What did you check?").value == "Do not replace"
    _click(app, "Next check")
    assert any("AC-03" in t.value and "Removed" in t.value for t in app.text)
    compare(files[-1])
    assert not any("Removed" in t.value for t in app.text)
    assert any("different" in w.value for w in app.warning)
    compare(proposed)
    _click(app, "Prepare return file")
    expected = json.loads(worksheet)
    expected["checks"][0]["observation"]["scenario"] = "Do not replace"
    assert json.loads(returns[-1]()) == expected and not app.session_state["review_state"]


def test_batch_reruns_follow_navigation_without_entering_the_return(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_candidate_reports import archive
    from tests.verification.test_worksheet_ci import pack_reruns

    returns = _capture_downloads(monkeypatch, "Download return ZIP")
    book, pair, other, first, second = pack_reruns()
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Independent draft").run()

    def upload(label, *data):
        picker = next(u for u in app.file_uploader if u.label == label)
        picker.set_value([("same.json", d, "application/json") for d in data]).run()
        assert not app.exception

    upload("Original CI files for this ZIP", other, pair)
    label = "Compare new CI reports across worksheets"
    upload(label, second, first)
    reports = archive(("second.json", second), ("other.json", other))
    shared = next(
        u for u in app.file_uploader if u.label == "Search a report ZIP across worksheets"
    )
    shared.set_value(("candidate.zip", reports, "application/zip")).run()
    assert not app.exception
    left, right = [d.value for d in app.dataframe if "Follow-up positions" in d.value]
    assert not any(left["Pass members"]) and not any(left["Failure members"])
    assert right.iloc[0]["Opposes proposal"] == "2" and right.iloc[0]["Opposes assigned"] == "1"
    assert any("Worksheet 1 · Proposed file 2" in t.value for t in app.text)
    assert any("Worksheet 2 · Proposed file 1" in t.value for t in app.text)
    lookups = [b for b in app.checkbox if b.label == "Show follow-up test IDs for local lookup"]
    assert len(lookups) == 2
    lookups[1].check().run()
    assert any(c.value.strip() == "private_other_test" for c in app.code)
    assert not any("category_filter" in c.value for c in app.code)
    jump = next(t for t in app.selectbox if t.label == "Jump to a worksheet check")
    option = next(s for s in jump.options if "File 2" in s and "Rerun conflict" in s)
    jump.select(option).run()
    _click(app, "Open selected check")
    assert not _field(app, "What did you check?").value
    assert any("Worksheet 2 · Proposed file 1" in t.value for t in app.text)
    upload(label, first, first)
    assert any("one new report" in w.value for w in app.warning)
    assert not any("Proposed file" in t.value for t in app.text)
    _click(app, "Open worksheet 1")
    assert _field(app, "What did you check?").value == "Independent draft"
    upload(label, first, second)
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    original = WorksheetArchive.read(book)
    result = WorksheetArchive.read(returns[-1](), returns_only=True)
    assert result.sheets[0].checks[0].observation.scenario == "Independent draft"
    assert result.sheets[0].planned_ci == original.sheets[0].planned_ci
    assert result.sheets[1] == original.sheets[1]


def test_revisit_an_unlabelled_case_from_pack_preview_without_losing_notes(monkeypatch):
    from scopeproof_core.verification.session import CaseNote, read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.saved_comparison_fixture import saved_requirements_states
    from tests.verification.test_session_scenarios import case_sheet

    _, guided = case_sheet()
    other = saved_requirements_states()[0]
    first = read_sheet(export_session(other.bundle, "Local reviewer", ["AC-01"]).encode())
    guided = guided.with_case_note(0, CaseNote(guide=1, case=2, setup="Ten rows", result="Nine"))
    draft = guided.checks[0].observation.model_copy(update={
        "environment": "Test", "artifact_reference": "Local",
    })
    guided = guided.with_observation(0, draft)
    book = WorksheetArchive(sheets=(first, guided))
    downloads = _capture_downloads(monkeypatch, "Download return ZIP")
    app = new_app()
    _open(app, book.return_zip())
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("First draft").run()
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    old = downloads[-1]
    picker = next(t for t in app.selectbox if t.label == "Case note to revisit")
    assert all("File 2" in s for s in picker.options)
    assert not any("Boundary · Case 2" in s for s in picker.options)
    picker.select(next(s for s in picker.options if "Boundary · Case 3" in s)).run()
    _click(app, "Revisit selected case")
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert next(s for s in app.selectbox if s.label == "Case to record").value == (1, 3)
    assert _field(app, "What did you observe?").value == draft.result
    _click(app, "Record why this case was not run")
    _field(app, "Reason not run").set_value("No extra data").run()
    _click(app, "Add to limitations")
    _click(app, "Prepare return ZIP")
    assert any("Not run label" in t.value for t in app.text)
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    returned = WorksheetArchive.read(downloads[-1](), returns_only=True)
    assert returned.sheets[0].checks[0].observation.scenario == "First draft"
    check, = returned.sheets[1].checks
    assert check.observation.result == draft.result
    assert "No extra data" in check.observation.limitations


def test_jump_between_offline_shared_sources_without_mutating_return(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_worksheet_ci import offline_shared_jobs

    book, files, proposed, unrelated = offline_shared_jobs()
    returns = _capture_downloads(monkeypatch, "Download return ZIP")
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep on first sheet").run()

    def upload(label, data):
        picker = next(u for u in app.file_uploader if u.label == label)
        picker.set_value([("same.json", d, "application/json") for d in data]).run()
        assert not app.exception

    upload("Original CI files for this ZIP", files)
    assert any("Worksheet 2 · previous row 1 · AC-01" in t.value for t in app.text)
    label = "Compare new CI reports across worksheets"
    upload(label, [proposed])
    assert any("Opposing results across builds" in w.value for w in app.warning)
    assert any("Worksheet 2 · proposed row 1 · AC-01" in t.value for t in app.text)
    jump = next(t for t in app.selectbox if t.label == "Jump to a worksheet check")
    assert all("Opposing CI results" in option for option in jump.options)
    jump.select(jump.options[1]).run()
    _click(app, "Open selected check")
    assert not _field(app, "What did you check?").value
    upload(label, [unrelated])
    assert not any("Opposing results across builds" in w.value for w in app.warning)
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    returned = WorksheetArchive.read(returns[-1](), returns_only=True)
    assert returned.sheets[0].checks[0].observation.scenario == "Keep on first sheet"
    assert returned.sheets[1] == WorksheetArchive.read(book).sheets[1]


def test_follow_an_actions_lead_without_filling_a_draft(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_candidate_reports import recovery_workbook

    book, files, reports = recovery_workbook()
    downloads = _capture_downloads(monkeypatch, "Download return ZIP")
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _click(app, "Open worksheet 2")
    _field(app, "What did you check?").set_value("Draft on two").run()
    original = next(u for u in app.file_uploader if u.label == "Original CI files for this ZIP")
    original.set_value([("m.json", b, "application/json") for b in files]).run()
    upload = next(
        u for u in app.file_uploader if u.label == "Search a report ZIP across worksheets"
    )
    upload.set_value(("mixed.zip", reports, "application/zip")).run()
    assert not app.exception
    picker, = [s for s in app.selectbox if s.label == "Inspect an Actions lead"]
    assert picker.value is None and len(picker.options) == 3
    assert "Missing attempt" in picker.options[0] and "Job 123" in picker.options[0]
    picker.set_value(picker.options[0]).run()
    assert not app.exception
    assert any("Preview only" in t.value for t in app.text)
    assert any("worksheet 2" in c.value for c in app.caption)
    frame, = [d.value for d in app.dataframe if "ZIP report" in d.value]
    assert frame["ZIP report"].iloc[0] == "private/gap.json"
    assert _field(app, "What did you check?").value == "Draft on two"
    assert not _field(app, "What did you observe?").value
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    payload = downloads[-1]()
    first, second = WorksheetArchive.read(payload, returns_only=True).sheets
    assert not any(first.checks[0].observation.model_dump().values())
    assert second.checks[0].observation.scenario == "Draft on two"
    assert b"gap.json" not in payload and b"private-123" not in payload


def test_inspect_retest_ids_locally_and_leave_the_return_untouched(monkeypatch):
    from tests.verification.test_worksheet_ci import retest_inputs

    downloads = _capture_downloads(monkeypatch, "Download return file")
    worksheet, files = retest_inputs()
    app = new_app()
    _open(app, worksheet)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep my draft").run()

    def attach(payloads):
        label = "Original CI files for this worksheet"
        field = next(u for u in app.file_uploader if u.label == label)
        uploads = [(f"{n}.json", b, "application/json") for n, b in enumerate(payloads)]
        field.set_value(uploads).run()
        assert not app.exception

    attach(files)
    plan = next(t for t in app.toggle if t.label == "Plan retests for this worksheet")
    plan.set_value(True).run()
    table, = [d.value for d in app.dataframe if "Current test positions" in d.value]
    assert len(table) == 6 and "AC-03.2" in table["Current test positions"].iloc[1]
    assert "Conflicting outcomes" in table["Why inspect"].iloc[0]
    assert not any("shared_failure" in c.value for c in app.code)
    reveal = next(c for c in app.checkbox if c.label == "Show exact test IDs for local lookup")
    reveal.check().run()
    text, = [c.value for c in app.code if "shared_failure" in c.value]
    assert text.count("shared_failure") == 1 and "private_conflict" in text
    assert "removed_case" not in text and "clean_case" not in text
    assert _field(app, "What did you check?").value == "Keep my draft"
    assert not _field(app, "What did you observe?").value
    attach(files[:1])
    assert not any("shared_failure" in c.value for c in app.code)
    _click(app, "Prepare return file")
    result = downloads[-1]()
    assert "shared_failure" not in str(result) and "private_conflict" not in str(result)
    assert json.loads(result)["checks"][0]["observation"]["scenario"] == "Keep my draft"


def test_inspect_retest_sources_without_changing_the_active_draft():
    from tests.verification.test_worksheet_ci import retest_follow_up

    worksheet, files, proposed = retest_follow_up()
    app = new_app()
    _open(app, worksheet)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep this draft").run()
    label = "Original CI files for this worksheet"
    original = next(u for u in app.file_uploader if u.label == label)
    original.set_value([
        (str(i) + ".json", b, "application/json") for i, b in enumerate(files)
    ]).run()
    field = next(u for u in app.file_uploader if u.label == "Compare a new CI report")
    field.set_value(("rerun.json", proposed, "application/json")).run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Assigned retest" in d.value]
    assert len(table) == 6
    assert table["Repeated source and result"].iloc[0] == "1"
    assert table["Changed claim on existing source"].iloc[1] == "1"
    assert table["Different source"].iloc[1] == "3"
    assert "AC-03.3" in table["Proposed positions"].iloc[1]
    assert "Other commit" in table["Reported rows"].iloc[4]
    assert "shared_failure" not in str(table)
    assert _field(app, "What did you check?").value == "Keep this draft"
    assert not _field(app, "What did you observe?").value


def test_private_next_retests_expire_on_proposal_change_without_losing_notes():
    from tests.verification.test_worksheet_ci import partial_retest

    worksheet, files, proposed = partial_retest()
    app = new_app()
    _open(app, worksheet)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Inspect the follow-up").run()
    label = "Original CI files for this worksheet"
    original = next(u for u in app.file_uploader if u.label == label)
    original.set_value([
        (str(i) + ".json", b, "application/json") for i, b in enumerate(files)
    ]).run()

    def compare(raw):
        field = next(u for u in app.file_uploader if u.label == "Compare a new CI report")
        field.set_value(("rerun.json", raw, "application/json")).run()
        assert not app.exception

    compare(proposed)
    table, = [d.value for d in app.dataframe if "Proposed retest" in d.value]
    assert len(table) == 7 and table.iloc[2]["Proposed retest"] == "AC-01.3, AC-03.1"
    assert "clean_case" not in str(table)
    label = "Show follow-up test IDs for local lookup"
    next(box for box in app.checkbox if box.label == label).check().run()
    assert any("clean_case" in c.value and "absent_case" not in c.value for c in app.code)
    compare(proposed + b" ")
    assert not next(box for box in app.checkbox if box.label == label).value
    assert not any("clean_case" in c.value for c in app.code)
    assert _field(app, "What did you check?").value == "Inspect the follow-up"
    assert not _field(app, "What did you observe?").value


def test_search_the_existing_zip_for_newly_assigned_retests_without_changing_drafts(monkeypatch):
    from scopeproof_core.verification.report_candidates import ReportArchive
    from tests.verification.test_candidate_reports import after_rerun_zip
    from tests.verification.test_worksheet_ci import partial_retest

    worksheet, files, proposal = partial_retest()
    artifact = after_rerun_zip(proposal)
    app = new_app()
    _open(app, worksheet)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep my original draft").run()

    def upload(label):
        return next(u for u in app.file_uploader if u.label == label)

    upload("Original CI files for this worksheet").set_value([
        (str(i) + ".json", b, "application/json") for i, b in enumerate(files)
    ]).run()
    upload("Find mapped tests in a report ZIP").set_value(
        ("a.zip", artifact, "application/zip")
    ).run()
    reads = []
    original = ReportArchive.read

    def count(raw):
        reads.append(raw)
        return original(raw)

    monkeypatch.setattr(ReportArchive, "read", staticmethod(count))
    upload("Compare a new CI report").set_value(("rerun.json", proposal, "application/json")).run()
    assert not app.exception and reads == [artifact]
    table, = [d.value for d in app.dataframe if "Follow-up positions" in d.value]
    assert table.iloc[2]["Follow-up positions"] == "AC-01.3, AC-03.1"
    assert table.iloc[2]["ZIP disagreements"] == "Pass and failure"
    assert table.iloc[-1]["Skip members"] == "1, 2, 5"
    assert "new_skip" not in str(table)
    upload("Find mapped tests in a report ZIP").set_value(None).run()
    assert not any("Follow-up positions" in d.value for d in app.dataframe)
    assert _field(app, "What did you check?").value == "Keep my original draft"
    assert not _field(app, "What did you observe?").value


def test_search_loose_reports_across_assignments_and_keep_conflicts_out_of_returns(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_candidate_reports import mixed_workbook

    book, files, _ = mixed_workbook()
    downloads = _capture_downloads(monkeypatch, "Download return ZIP")
    receipts = _capture_downloads(monkeypatch, "Download JUnit pack receipt")
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep this draft").run()
    next(u for u in app.file_uploader if u.label == "Original CI files for this ZIP").set_value([
        ("m.json", b, "application/json") for b in files
    ]).run()
    xml = b'<testsuite name="private"><testcase name="shared"/></testsuite>'
    failed = xml.replace(b'/>', b'><failure>Private failure</failure></testcase>')
    next(t for t in app.toggle if t.label == "Search loose XML across worksheets").set_value(
        True,
    ).run()

    def upload(data):
        picker = next(u for u in app.file_uploader if u.label == "JUnit reports across worksheets")
        picker.set_value([("same.xml", b, "text/xml") for b in data]).run()
        assert not app.exception

    upload([xml, failed])
    assert any("1 test ID with opposing results" in w.value for w in app.warning)
    assert any("Several worksheets" in w.value for w in app.warning)
    assert not any("Private failure" in str(d.value) for d in app.dataframe)
    select = next(s for s in app.selectbox if s.label == "Inspect report leads on worksheet")
    select.set_value(1).run()
    table, = [d.value for d in app.dataframe if "ZIP report" in d.value]
    assert table["ZIP report"].tolist() == ["report-01.xml", "report-02.xml"]
    assert any("Candidate reports disagree" in w.value for w in app.warning)
    read = receipts[-1]
    receipt = read()
    assert "private" not in receipt and "Private failure" not in receipt
    selector = next(u for u in app.file_uploader if u.label == "Original JUnit pack receipt")
    selector.set_value(("receipt.json", receipt.encode(), "application/json")).run()
    upload([failed, xml])
    with pytest.raises(DeferredExportUnavailable):
        read()
    match, = [d.value for d in app.dataframe if "Original XML SHA-256" in d.value]
    assert match["XML input"].tolist() == [2, 1] and match["ZIP member"].tolist() == [1, 2]
    assert receipts[-1]() == receipt
    assert any("All original XML files match" in t.value for t in app.caption)
    upload([failed.replace(b"Private failure", b"Edited details"), xml])
    assert any("prepared bytes only" in w.value for w in app.warning)
    assert not any("ZIP report" in d.value for d in app.dataframe)
    assert not any("Original XML SHA-256" in d.value for d in app.dataframe)
    selector = next(u for u in app.file_uploader if u.label == "Original JUnit pack receipt")
    selector.set_value(None).run()
    upload([xml, b"<bad>"])
    assert any("Report 2" in w.value for w in app.warning)
    assert not any("ZIP report" in d.value for d in app.dataframe)
    assert _field(app, "What did you check?").value == "Keep this draft"
    assert not _field(app, "What did you observe?").value
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    first, other = WorksheetArchive.read(downloads[-1](), returns_only=True).sheets
    assert first.checks[0].observation.scenario == "Keep this draft"
    assert not any(other.checks[0].observation.model_dump().values())


def test_received_pack_comparison_expires_and_never_fills_a_draft(monkeypatch, tmp_path, capsys):
    from scopeproof_core.cli import main
    from scopeproof_core.verification.junit_pack import pack_junit_reports
    from tests.verification.test_candidate_reports import mixed_workbook

    book, files, _ = mixed_workbook()
    xml = b'<testsuite name="private"><testcase name="shared"/></testsuite>'
    failed = xml.replace(b'/>', b'><failure>Private failure</failure></testcase>')
    pack = pack_junit_reports([xml, failed])
    downloads = _capture_downloads(monkeypatch, "Download received ZIP comparison")
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep this draft").run()
    next(u for u in app.file_uploader if u.label == "Original CI files for this ZIP").set_value([
        ("m.json", b, "application/json") for b in files
    ]).run()
    upload = next(
        u for u in app.file_uploader if u.label == "Search a report ZIP across worksheets"
    )
    upload.set_value(("received.zip", pack.payload, "application/zip")).run()
    assert not downloads
    picker = next(u for u in app.file_uploader if u.label == "Receipt for received ZIP")
    receipt = pack.model_dump_json().encode()
    picker.set_value(("receipt.json", receipt, "application/json")).run()
    assert not app.exception and any("opposing results" in w.value for w in app.warning)
    assert any("Several worksheets" in w.value for w in app.warning)
    path, pin = tmp_path / "received.zip", tmp_path / "pin.json"
    path.write_bytes(pack.payload)
    pin.write_bytes(receipt)
    read = downloads[-1]
    assert main(["inspect-junit-pack", str(path), "--receipt", str(pin)]) == 0
    assert read() == capsys.readouterr().out
    damaged = receipt.replace(b'"conflicting_tests":1', b'"conflicting_tests":0')
    app.file_uploader(key=picker.key).set_value(("changed.json", damaged, "application/json")).run()
    assert not app.exception and any("receipt differs" in w.value for w in app.warning)
    assert not any("Several worksheets" in w.value for w in app.warning)
    with pytest.raises(DeferredExportUnavailable):
        read()
    assert _field(app, "What did you check?").value == "Keep this draft"
    assert not _field(app, "What did you observe?").value


def test_explicit_rerun_choice_expires_when_the_report_changes_and_never_enters_a_return(
    monkeypatch,
):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_worksheet_ci import ambiguous_pack, offline_inputs

    book, _, _, proposed = ambiguous_pack()
    returns = _capture_downloads(monkeypatch, "Download return ZIP")
    app = new_app()
    _open(app, book)
    _field(app, "Session reviewer").set_value("QA").run()
    _click(app, "Open checks")
    _field(app, "What did you check?").set_value("Keep this draft").run()

    def upload(label, reports):
        picker = next(u for u in app.file_uploader if u.label == label)
        picker.set_value([("same.json", d, "application/json") for d in reports]).run()
        assert not app.exception

    upload("Original CI files for this ZIP", offline_inputs()[1])
    label = "Compare new CI reports across worksheets"
    upload(label, [proposed])

    def picker():
        return next(s for s in app.selectbox if s.label == "Worksheet for proposed file 1")

    assert picker().value is None and len(picker().options) == 2
    assert not any("Proposed file 1" in t.value for t in app.text)
    picker().set_value(2).run()
    assert any("Worksheet 2 · Proposed file 1" in t.value and "Reviewer selected" in t.value
               for t in app.text)
    _field(app, "What did you check?").set_value("Updated draft").run()
    assert picker().value == 2
    upload(label, [proposed + b"\n"])
    assert picker().value is None
    assert not any("Proposed file 1" in t.value for t in app.text)
    _click(app, "Prepare return ZIP")
    next(w for w in app.checkbox if w.label.startswith("Include all worksheets")).check().run()
    result = WorksheetArchive.read(returns[-1](), returns_only=True)
    assert result.sheets[0].checks[0].observation.scenario == "Updated draft"
    assert result.sheets[1:] == WorksheetArchive.read(book).sheets[1:]
