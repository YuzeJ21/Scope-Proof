"""A reviewer can hand off several PRs and open the exact check after local validation."""

import json

import pytest

from apps.web.deferred_exports import DeferredExportUnavailable
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from tests.apps.test_ci_comparison import _capture_downloads
from tests.apps.test_saved_discovery import load_details
from tests.apps.test_streamlit_app import new_app
from tests.saved_comparison_fixture import saved_requirements_states
from tests.storage.test_review_inbox import accepted_report
from tests.verification.test_reassessment import saved_builds


def test_inspect_shared_evidence_and_expire(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.storage.test_evidence_reuse import shared_builds

    files = _capture_downloads(monkeypatch, "Download shared evidence comparison")
    store = JsonReviewStore(default_local_review_directory())
    states = shared_builds(store)
    ids = [s.review.review_id for s in states]
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    assert not files
    app.toggle(key="inspect_reuse").set_value(True).run()
    assert not app.exception and any("Result text differs" in t.value for t in app.warning)
    assert main(["handoff", *ids, "--shared-evidence", "--storage-dir", str(store.directory)]) == 0
    export = files[-1]
    assert export() == capsys.readouterr().out
    next(s for s in app.selectbox if s.label == "Shared evidence").set_value(1).run()
    assert any("1 passed" in t.value and "Unassigned" in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        export()
    pick = next(s for s in app.selectbox if s.label == "Saved evidence to inspect")
    pick.set_value(next(i for i, label in enumerate(pick.options)
                        if ids[1] in label and "AC-02" in label)).run()
    next(b for b in app.button if b.label == "Inspect saved evidence").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == ids[1]
    latest = files[-1]
    states[1].review.tool_version = states[1].bundle.review.tool_version = "fixture-change"
    store.save(states[1])
    with pytest.raises(DeferredExportUnavailable):
        latest()


def test_find_changed_rule_across_a_build_and_prepare_its_worksheet(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_rule_pairs import paired_rules

    store = JsonReviewStore(default_local_review_directory())
    ids, _ = paired_rules(store)
    downloads = _capture_downloads(monkeypatch, "Download rule worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="trace_selected").set_value(True).run()
    app.selectbox(key="trace_anchor").set_value(ids[0]).run()

    def picker(label):
        return next(s for s in app.selectbox if s.label == label)

    picker("Requirement to follow").set_value("AC-01").run()
    picker("Other build to inspect").set_value(ids[1]).run()
    next(t for t in app.toggle if t.label == "Find related rules across this build").set_value(
        True,
    ).run()
    leads = picker("Inspect a possible rule match")
    assert leads.value is None and not any("Count 21" in c.value for c in app.code)
    leads.select(next(o for o in leads.options if "AC-02 · sentence 2" in o)).run()
    assert not app.exception and any("Count 21" in c.value for c in app.code)
    assert not downloads and picker("Build for this rule").value is None
    picker("Build for this rule").set_value("other").run()
    next(t for t in app.text_input if t.label == "Rule worksheet reviewer").set_value("QA").run()
    next(c for c in app.checkbox if c.label.startswith("Include the selected")).check().run()
    original = downloads[-1]
    sheet, = WorksheetArchive.read(original(), issued_only=True).sheets
    assert sheet.context.review_id == ids[1] and sheet.checks[0].criterion_id == "AC-02"
    next(t for t in app.toggle if t.label == "Ask a local assistant about rewrites").set_value(
        True,
    ).run()
    actor = next(t for t in app.text_input if t.label == "Reviewer looking for rewrites")
    actor.set_value("QA").run()
    prompt = next(c.value for c in app.code if '"context"' in c.value)
    reply = json.dumps({
        "context": json.loads(prompt.splitlines()[-1])["context"],
        "matches": [{"anchor": 3, "requirement": 2, "other": 1}],
    })
    next(t for t in app.text_area if t.label == "Local rewrite suggestions").set_value(reply).run()
    hints = picker("Inspect a possible rule match")
    assert hints.value is None and "Local suggestion" in hints.options[0]
    assert not any(s.label == "Build for this rule" for s in app.selectbox)
    hints.select(hints.options[0]).run()
    assert picker("Build for this rule").value is None
    assert any("Only managers may export" in c.value and "Suggested checks" in c.value
               for c in app.code)
    app.text_input(key=actor.key).set_value("Another reviewer").run()
    assert picker("Inspect a possible rule match").value is None
    assert not any("Local suggestion" in s for s in picker("Inspect a possible rule match").options)
    picker("Requirement to follow").set_value("AC-02").run()
    with pytest.raises(DeferredExportUnavailable):
        original()
    assert all(not store.load(k).bundle.resolutions for k in ids)


def _selected_rule(ids, sentence):
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="trace_selected").set_value(True).run()
    app.selectbox(key="trace_anchor").set_value(ids[0]).run()

    def select(label, value):
        next(s for s in app.selectbox if s.label == label).set_value(value).run()

    select("Requirement to follow", "AC-01")
    select("Other build to inspect", ids[1])
    select("Compare evidence with this requirement", "AC-02")
    next(t for t in app.toggle if t.label == "Compare individual rules").set_value(True).run()
    select("Anchor sentence", 1)
    select("Other sentence", sentence)
    assert not next(s for s in app.selectbox if s.label == "Build for this rule").value
    select("Build for this rule", "other")
    next(t for t in app.text_input if t.label == "Rule worksheet reviewer").set_value("QA").run()
    return app, select


def test_issue_one_compared_rule_without_reselecting_scenarios(monkeypatch, capsys, tmp_path):
    from scopeproof_core.cli import main
    from tests.verification.test_rule_pairs import paired_rules

    store = JsonReviewStore(default_local_review_directory())
    ids, args = paired_rules(store)
    downloads = _capture_downloads(monkeypatch, "Download rule worksheets")
    app, select = _selected_rule(ids, 2)
    assert not app.exception and not downloads
    assert any("Count 21" in c.value and "Count 11" not in c.value for c in app.code)
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    download = downloads[-1]
    plan = [*args, "--reviewer", "QA", "--rule-pair", "1", "2", "--plan-side", "other"]
    assert main(plan) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    archive = tmp_path / "rule.zip"
    assert main([*plan, "--sheet-zip", pin, "--output", str(archive)]) == 0
    assert download() == archive.read_bytes()
    select("Anchor sentence", 2)
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert not any(c.value for c in app.checkbox if c.label.startswith("Include the selected"))
    assert all(not store.load(k).bundle.resolutions for k in ids)


def test_compare_rule_suggestions_stay_optional_and_clear_on_reviewer_change(capsys):
    from scopeproof_core.cli import main
    from tests.verification.test_rule_pairs import paired_rules

    store = JsonReviewStore(default_local_review_directory())
    ids, args = paired_rules(store)
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="trace_selected").set_value(True).run()
    app.selectbox(key="trace_anchor").set_value(ids[0]).run()
    for label, value in (
        ("Requirement to follow", "AC-01"), ("Other build to inspect", ids[1]),
        ("Compare evidence with this requirement", "AC-02"),
    ):
        next(s for s in app.selectbox if s.label == label).set_value(value).run()
    assert not app.exception
    next(t for t in app.toggle if t.label == "Compare individual rules").set_value(True).run()
    assert not any('"context"' in c.value for c in app.code)
    next(t for t in app.toggle if t.label == "Suggest sentence pairs locally").set_value(True).run()
    reviewer = next(t for t in app.text_input if t.label == "Reviewer comparing rules")
    reviewer.set_value("QA").run()
    assert main([*args, "--reviewer", "QA", "--rule-request"]) == 0
    request = capsys.readouterr().out.strip()
    assert any(c.value == request for c in app.code)
    raw = json.dumps({
        "context": json.loads(request.splitlines()[-1])["context"],
        "pairs": [{"anchor": 1, "other": 2}],
    })
    next(t for t in app.text_area if t.label == "Local sentence suggestions").set_value(raw).run()
    assert not any("Count 21" in c.value for c in app.code)
    next(b for b in app.button if b.label == "Compare sentences 1 and 2").click().run()
    assert main([*args, "--rule-pair", "1", "2"]) == 0
    guide = capsys.readouterr().out.strip()
    assert any(c.value == guide for c in app.code)
    app.text_input(key=reviewer.key).set_value("Other QA").run()
    assert not app.exception and not app.session_state["review_state"]
    assert not any("Count 21" in c.value for c in app.code)
    assert not any(b.label.startswith("Compare sentences") for b in app.button)
    assert all(not store.load(k).bundle.resolutions for k in ids)


def test_compare_explicit_checks_without_transferring_a_decision(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.storage.test_requirement_trace import changed_citations

    files = _capture_downloads(monkeypatch, "Download selected evidence comparison")
    store = JsonReviewStore(default_local_review_directory())
    ids = changed_citations(store)
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="trace_selected").set_value(True).run()
    app.selectbox(key="trace_anchor").set_value("baseline").run()
    next(s for s in app.selectbox if s.label == "Requirement to follow").set_value("AC-01").run()
    assert not files
    next(s for s in app.selectbox if s.label == "Other build to inspect").set_value(
        "different",
    ).run()
    assert not files
    menu = next(s for s in app.selectbox if s.label == "Compare evidence with this requirement")
    menu.set_value("AC-03").run()
    assert not app.exception and app.session_state["review_state"] is None
    assert any("Different excerpt" in t.value for t in app.text)
    assert any("tests/test_exports.py" in t.value for t in app.text)
    assert not any("export_csv(updated)" in c.value for c in app.code)
    next(t for t in app.toggle if t.label == "Show saved source excerpts").set_value(True).run()
    assert any("export_csv(updated)" in c.value for c in app.code)
    assert not any("Private rationale" in t.value for t in app.text)
    assert main(["handoff", *ids, "--storage-dir", str(store.directory), "--compare-checks",
                 "baseline", "AC-01", "different", "AC-03"]) == 0
    original = files[-1]
    assert original() == capsys.readouterr().out
    next(s for s in app.selectbox if s.label == "Other build to inspect").set_value("changed").run()
    with pytest.raises(DeferredExportUnavailable):
        original()
    next(s for s in app.selectbox if s.label == "Compare evidence with this requirement").set_value(
        "AC-02",
    ).run()
    latest = files[-1]
    record = store.load("baseline")
    record.review.tool_version = record.bundle.review.tool_version = "fixture-change"
    store.save(record)
    with pytest.raises(DeferredExportUnavailable):
        latest()
    assert not store.load("different").bundle.resolutions


def test_trace_selected_builds_reopen_another_id_and_expire_the_download(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.storage.test_requirement_trace import trace_selection

    files = _capture_downloads(monkeypatch, "Download requirement comparison")
    store = JsonReviewStore(default_local_review_directory())
    states = trace_selection(store)
    ids = [s.review.review_id for s in states]
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    assert not files
    app.toggle(key="trace_selected").set_value(True).run()
    app.selectbox(key="trace_anchor").set_value("anchor").run()
    next(s for s in app.selectbox if s.label == "Requirement to follow").set_value("AC-01").run()
    assert not app.exception
    assert any("AC-02" in t.value and "Other ID" in t.value for t in app.text)
    assert any("ID absent" in t.value for t in app.text)
    assert any("Reviewed commit changed" in t.value for t in app.text)
    assert main(["handoff", *ids, "--trace", "anchor", "AC-01",
                 "--storage-dir", str(store.directory)]) == 0
    first = files[-1]
    assert first() == capsys.readouterr().out
    next(b for b in app.button if b.label == "Inspect AC-02 in changed").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "changed"
    assert app.session_state["review_state"].bundle.resolutions[0].criterion_id == "AC-02"
    with pytest.raises(DeferredExportUnavailable):
        first()
    latest = files[-1]
    states[1].review.tool_version = states[1].bundle.review.tool_version = "fixture-change"
    store.save(states[1])
    with pytest.raises(DeferredExportUnavailable):
        latest()


def test_select_independent_scenarios_for_a_private_worksheet_pack(monkeypatch, capsys, tmp_path):
    from scopeproof_core.cli import main
    from tests.verification.test_pack_questions import scenario_pack

    store = JsonReviewStore(default_local_review_directory())
    sources, args = scenario_pack(store)
    first, _ = sources
    assert main([*args, "--preview-scenarios", first]) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    selected = [*args, "--scenario", first, "AC-01.1", pin, "--scenario", first, "AC-01.3", pin]
    assert main(selected) == 0
    receipt = json.loads(capsys.readouterr().out)
    archive = tmp_path / "cases.zip"
    export = ["--sheet-zip", receipt["preview_sha256"], "--output", str(archive)]
    assert main([*selected, *export]) == 0
    downloads = _capture_downloads(monkeypatch, "Download blank worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(sources)).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("QA").run()
    for n in [1, 2]:
        next(m for m in app.multiselect if m.label == f"Checks for worksheet {n}").set_value(
            ["AC-01"],
        ).run()
    next(t for t in app.toggle if t.label == "Choose worksheet scenarios").set_value(True).run()
    menus = [m for m in app.multiselect if m.label.startswith("Scenarios for ")]
    assert len(menus) == 2 and not any(m.value for m in menus)
    menus[0].set_value(["AC-01.1", "AC-01.3"]).run()
    assert not app.exception and not downloads
    assert any("Count 11" in t.value and "Export only if approved" in t.value for t in app.code)
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    download = downloads[-1]
    assert download() == archive.read_bytes()
    app.multiselect(key=menus[0].key).set_value(["AC-01.1"]).run()
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert not any(c.value for c in app.checkbox if c.label.startswith("Include the selected"))
    assert all(store.load(k) == s for k, s in sources.items())


def test_select_local_questions_for_one_worksheet_in_a_reassessment(monkeypatch):
    from tests.verification.test_session_ideas import fixture_reply
    from tests.verification.test_sheet_pack import reassessment_builds

    store = JsonReviewStore(default_local_review_directory())
    _, ids, _ = reassessment_builds(store)
    downloads = _capture_downloads(monkeypatch, "Download reassessment plan")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="handoff_reassess").set_value(True).run()
    app.toggle(key="reassessment_pack").set_value(True).run()
    next(m for m in app.multiselect if m.label == "Comparisons to assign").set_value([0, 1]).run()
    app.text_input(key="reassessment_reviewer").set_value("QA").run()
    assert not any("numbered requirement" in c.value for c in app.code)
    next(t for t in app.toggle if t.label == "Consider local AI questions").set_value(True).run()
    next(m for m in app.multiselect if m.label == "Worksheets for suggestions").set_value(
        [ids[1]],
    ).run()
    prompt, = [c.value for c in app.code if "numbered requirement" in c.value]
    assert "Export only" not in prompt
    raw = fixture_reply(json.loads(prompt.splitlines()[-1]))
    next(t for t in app.text_area if "Suggested questions" in t.label).set_value(raw).run()
    assert not app.exception and not downloads
    assert any("Optional question" in t.value for t in app.text)
    options = [c for c in app.checkbox if c.label.startswith("Add question to ")]
    assert len(options) == 2 and not any(c.value for c in options)
    options[0].check().run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    prior = downloads[-1]
    selected, untouched = json.loads(prior())["sheets"]
    assert selected["questions"][0]["criterion_id"] == "AC-01"
    assert "questions" not in untouched
    app.text_input(key="reassessment_reviewer").set_value("New reviewer").run()
    assert not any(c.value for c in app.checkbox if c.label.startswith("Add question to "))
    with pytest.raises(DeferredExportUnavailable):
        prior()


def test_choose_directions_for_reassessment_worksheets_and_expire_baseline(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.verification.test_sheet_pack import reassessment_builds

    store = JsonReviewStore(default_local_review_directory())
    states, ids, args = reassessment_builds(store)
    downloads = _capture_downloads(monkeypatch, "Download reassessment worksheets")
    receipts = _capture_downloads(monkeypatch, "Download reassessment plan")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="handoff_reassess").set_value(True).run()
    app.toggle(key="reassessment_pack").set_value(True).run()
    choices = next(m for m in app.multiselect if m.label == "Comparisons to assign")
    assert not choices.value and len(choices.options) == 2
    choices.set_value([0, 1]).run()
    checks = [m for m in app.multiselect if m.label.startswith("Recheck in ")]
    assert sorted(m.value for m in checks) == [["AC-01"], ["AC-01", "AC-02"]]
    assert not app.exception and not downloads
    app.text_input(key="reassessment_reviewer").set_value("QA").run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    assert main(args) == 0
    assert json.loads(receipts[-1]()) == json.loads(capsys.readouterr().out)
    original = downloads[-1]
    assert original()
    app.multiselect(key=checks[0].key).set_value([]).run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        original()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    latest = downloads[-1]
    assert latest()
    states[0].review.tool_version = states[0].bundle.review.tool_version = "changed"
    store.save(states[0])
    with pytest.raises(DeferredExportUnavailable):
        latest()


def test_reassess_same_head_from_queue_without_transferring_acceptance(monkeypatch):
    from tests.storage.test_reassessment_queue import same_head

    files = _capture_downloads(monkeypatch, "Download verification session")
    store = JsonReviewStore(default_local_review_directory())
    old, target = same_head(store)
    current, prior = target.review.review_id, old.review.review_id
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([current, prior]).run()
    app.toggle(key="handoff_reassess").set_value(True).run()
    assert not app.exception and not files
    assert any("AC-02" in t.value and "JUnit mapping changed" in t.value for t in app.text)
    assert any("1 failures" in t.value for t in app.text)
    assert not app.session_state["review_state"]
    next(b for b in app.button if b.label == "Start fresh checks on target").click().run()
    assert not app.exception and app.session_state["review_state"].review.review_id == current
    assert app.selectbox(key="saved_comparison_baseline").value == f"saved:{prior}"
    assert not app.session_state["review_state"].bundle.resolutions
    assert not app.session_state["review_state"].review.final_acceptance
    download = files[-1]
    checks = json.loads(download())["checks"]
    assert any(c["criterion_id"] == "AC-02" for c in checks)
    assert all(not any(c["observation"].values()) for c in checks)
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before
    old.review.tool_version = old.bundle.review.tool_version = "changed"
    store.save(old)
    with pytest.raises(DeferredExportUnavailable):
        download()


def test_shared_issue_to_fresh_checks_and_independent_records(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.storage.test_shared_issues import split_reviews

    summaries = _capture_downloads(monkeypatch, "Download shared issues")
    archives = _capture_downloads(monkeypatch, "Download shared issue worksheets")
    store = JsonReviewStore(default_local_review_directory())
    records = split_reviews()
    files = [store.save(s) for s in records.values()]
    original = [p.read_bytes() for p in files]
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    assert not summaries and not archives
    app.toggle(key="inspect_shared_issues").set_value(True).run()
    assert not app.exception
    assert any("Recorded decisions differ" in t.value for t in app.warning)
    assert any("AC-03" in t.value and "No decision" in t.value for t in app.text)
    args = ["handoff", *records, "--shared-issues", "--storage-dir", str(store.directory)]
    assert main(args) == 0
    first = summaries[-1]
    assert first() == capsys.readouterr().out

    def rule(index):
        next(s for s in app.selectbox if s.label == "Confirmed wording").set_value(index).run()

    rule(2)
    assert any("No verbatim match" in t.value and "#2" in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        first()
    rule(1)
    next(t for t in app.text_input if t.label == "Shared issue worksheet reviewer").set_value(
        "QA",
    ).run()
    checks = next(m for m in app.multiselect if m.label == "Open checks for this wording")
    assert len(checks.options) == 2 and not checks.value
    checks.set_value(checks.options).run()
    assert not archives
    next(c for c in app.checkbox if c.label.startswith("Include the selected")).check().run()
    assert not app.exception
    issued = archives[-1]
    sheets = WorksheetArchive.read(issued(), issued_only=True).sheets
    assert [(s.context.review_id, [c.criterion_id for c in s.checks]) for s in sheets] == [
        ("a", ["AC-02"]), ("b", ["AC-01"]),
    ]
    target = next(s for s in app.selectbox if s.label == "Issue check to inspect")
    target.select(next(o for o in target.options if "#2" in o)).run()
    next(b for b in app.button if b.label == "Open issue check").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "b"
    assert app.session_state["selected_criterion"] == "AC-01"
    assert [p.read_bytes() for p in files] == original
    with pytest.raises(DeferredExportUnavailable):
        issued()
    latest = summaries[-1]
    changed = records["a"]
    changed.review.tool_version = changed.bundle.review.tool_version = "later"
    store.save(changed)
    with pytest.raises(DeferredExportUnavailable):
        latest()


def test_compare_issue_rewrites_and_choose_only_the_needed_worksheets(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.storage.test_shared_issues import split_reviews

    store = JsonReviewStore(default_local_review_directory())
    records = split_reviews(rewrite=True)
    files = [store.save(s) for s in records.values()]
    before = [p.read_bytes() for p in files]
    packs = _capture_downloads(monkeypatch, "Download shared issue worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="inspect_shared_issues").set_value(True).run()
    next(s for s in app.selectbox if s.label == "Confirmed wording").set_value(2).run()
    next(t for t in app.toggle if t.label == "Look for rewritten checks").set_value(True).run()
    next(t for t in app.text_input if t.label == "Shared issue worksheet reviewer").set_value(
        "QA",
    ).run()
    next(t for t in app.toggle if t.label == "Ask about shared issue rewrites").set_value(
        True,
    ).run()
    prompt = next(c.value for c in app.code if "Look for a rule rewritten" in c.value)
    reply = json.dumps({
        "context": json.loads(prompt.splitlines()[-1])["context"],
        "matches": [{"anchor": 1, "requirement": 1, "other": 1}],
    })
    next(t for t in app.text_area if t.label == "Proposed issue rewrites").set_value(reply).run()
    select = next(m for m in app.multiselect if m.label == "Possible rewrites to inspect")
    assert not select.value and len(select.options) == 2
    select.set_value([0, 1]).run()
    assert not app.exception
    assert any("put category before id" in t.value for t in app.code)
    assert any("No verbatim match" in t.value for t in app.text)
    next(t for t in app.toggle if t.label == "Inspect evidence for these issue checks").set_value(
        True,
    ).run()
    assert sum("Decision brief ·" in t.value for t in app.text) == 3
    assert any("Static sources only" in t.value for t in app.text)
    picks = next(m for m in app.multiselect if m.label == "Open checks to verify separately")
    assert not picks.value and len(picks.options) == 3 and not packs
    picks.set_value([o for o in picks.options if "AC-03" in o]).run()
    next(c for c in app.checkbox if c.label.startswith("Include the selected")).check().run()
    issued = packs[-1]
    sheets = WorksheetArchive.read(issued(), issued_only=True).sheets
    assert len(sheets) == 2
    assert [s.checks[0].requirement for s in sheets] == [
        records[r].bundle.criteria[2].text for r in ["a", "b"]
    ]
    next(t for t in app.text_area if t.label == "Proposed issue rewrites").set_value(
        reply + " ",
    ).run()
    with pytest.raises(DeferredExportUnavailable):
        issued()
    assert not next(m for m in app.multiselect if m.label == "Possible rewrites to inspect").value
    assert not app.exception and [p.read_bytes() for p in files] == before


def test_check_shared_issue_and_revisit_only_associated_reviews():
    from unittest.mock import patch

    from scopeproof_core.github.public_sources import check_issue_source
    from tests.github.test_selected_public_sources import linked_reader, ticket_review

    states = [
        ticket_review("a", 1), ticket_review("b", 2, revision="2026-11-30T00:00:00Z"),
        ticket_review("c", 3, ticket=13),
    ]
    store = JsonReviewStore(default_local_review_directory())
    paths = [store.save(s) for s in states]
    before = [p.read_bytes() for p in paths]
    app = load_details(new_app())
    calls = []
    transport = linked_reader(states[0], calls)
    with patch("apps.web.review_handoff.check_issue_source", side_effect=lambda sources, selected:
               check_issue_source(sources, selected, transport=transport)) as read:
        app.multiselect(key="handoff_ids").set_value(["a", "b", "c"]).run()
        app.toggle(key="inspect_shared_issues").set_value(True).run()
        assert not any(t.label == "Shared issue worksheet reviewer" for t in app.text_input)
        next(s for s in app.selectbox if s.label == "Confirmed wording").set_value(1).run()
        assert any(t.label == "Shared issue worksheet reviewer" for t in app.text_input)
        app.selectbox(key="issue_origin").select("a").run()
        read.assert_not_called()
        app.button(key="check_issue_source").click().run()
        assert not app.exception
        read.assert_called_once()
        assert any("Newer issue" in line.value for line in app.text)
        assert any("Local edits" in line.value for line in app.caption)
        assert any("AC-01" in line.value and "verbatim" in line.value for line in app.text)
        guard = app.session_state["source_authority_guard"]
        assert not guard.allows(states[1]) and guard.allows(states[2])
        assert not any(t.label == "Shared issue worksheet reviewer" for t in app.text_input)
        guard.restore(states[1])
        assert not guard.allows(states[1])
        assert [p.read_bytes() for p in paths] == before


@pytest.mark.parametrize("newer", [True, False])
def test_issue_recheck_follows_the_reopened_pr_until_reviewed(newer):
    from unittest.mock import patch

    from scopeproof_core.github.discovery import LinkedIssue
    from scopeproof_core.github.public_sources import check_issue_source
    from tests.github.test_actions_discovery import public_snapshot
    from tests.github.test_selected_public_sources import linked_reader, ticket_review

    stamp = "2026-12-02T09:00:00Z"
    older = "2026-11-30T00:00:00Z"
    state = ticket_review("target", 2, revision=older if newer else stamp)
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    before = path.read_bytes()
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(["target"]).run()
    app.selectbox(key="issue_origin").select("target").run()
    transport = linked_reader(state, [])
    with patch("apps.web.review_handoff.check_issue_source", side_effect=lambda sources, selected:
               check_issue_source(sources, selected, transport=transport)):
        app.button(key="check_issue_source").click().run()
    next(b for b in app.button if b.label.startswith("Reopen #2 to revisit")).click().run()
    review = state.review
    assert app.session_state["reopened_review_id"] == review.review_id
    snapshot = public_snapshot().model_copy(update={
        "repository": review.repository, "pr_number": 2, "description": "Fixes #12",
        "base_sha": review.base_sha, "head_sha": review.head_sha,
    })
    issue = LinkedIssue(number=12, title="Updated", updated_at=stamp, body="Export only CSV")
    with (
        patch("scopeproof_core.github.client.GitHubClient", autospec=True) as client,
        patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[
            issue.model_copy(update={"updated_at": older}), issue,
        ]) as read,
    ):
        client.return_value.fetch_pull_request.return_value = snapshot
        client.return_value.fetch_candidate_files.return_value = []
        app.button(key="fetch_pr").click().run()
        assert not app.exception and app.session_state["review_state"] is None
        app.text_input(key="criteria_source_confirmer").set_value("Reviewer").run()
        assert app.button(key="confirm_criteria").disabled
        app.text_input(key="criteria_source_revision").set_value(stamp).run()
        assert app.button(key="confirm_criteria").disabled
        read.assert_not_called()
        next(b for b in app.button if b.label == "Read public issue").click().run()
        assert any("predates" in w.value for w in app.warning)
        assert app.button(key="confirm_criteria").disabled
        next(b for b in app.button if b.label == "Read public issue").click().run()
        assert read.call_count == 2 and app.button(key="confirm_criteria").disabled
    assert app.text_area(key="requirements_input").value == state.criteria_revision.source_text
    if newer:
        next(c for c in app.checkbox if c.label.startswith("Replace my requirements")).check().run()
        next(b for b in app.button if b.key and b.key.startswith("adopt_issue_")).click().run()
        assert app.text_area(key="requirements_input").value == issue.body
        app.button(key="prepare_criteria").click().run()
    else:
        keep = next(b for b in app.button if b.label == "Keep saved wording for reconfirmation")
        keep.click().run()
    assert not app.session_state["criteria_confirmed"]
    app.text_input(key="criteria_source_confirmer").set_value("New reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception and not app.button(key="run_analysis").disabled
    assert path.read_bytes() == before
    assert not app.session_state["source_authority_guard"].allows(state)


@pytest.mark.parametrize("same_head", [False, True])
def test_public_change_to_blank_checks_on_matching_saved_target(monkeypatch, same_head):
    from unittest.mock import patch

    import httpx

    from scopeproof_core.github.public_sources import inspect_public_sources
    from tests.github.test_selected_public_sources import metadata, public_builds

    baseline, current = public_builds(same_head=same_head)
    store = JsonReviewStore(default_local_review_directory())
    paths = [store.save(s) for s in (baseline, current)]
    before = [p.read_bytes() for p in paths]
    previous, target = baseline.review.review_id, current.review.review_id
    sheets = _capture_downloads(monkeypatch, "Download verification session")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([target, previous]).run()
    response = metadata(current)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=response))
    with patch("apps.web.review_handoff.inspect_public_sources", side_effect=lambda sources:
               inspect_public_sources(sources, transport=transport)) as check:
        app.button(key="handoff_check_public").click().run()
        assert not app.exception and not sheets
        assert not any(t.key == "plan_sheets" for t in app.toggle)
        assert len(app.selectbox(key="handoff_target").options) == 1
        app.toggle(key="handoff_reassess").set_value(True).run()
        reason = "PR base changed" if same_head else "Reviewed commit changed"
        assert any("AC-01" in t.value and reason in t.value for t in app.text)
        next(b for b in app.button if b.label == "Start fresh checks on target").click().run()
        assert not app.exception and app.session_state["reopened_review_id"] == target
        assert app.selectbox(key="saved_comparison_baseline").value == f"saved:{previous}"
        download = sheets[-1]
        sheet = json.loads(download())
        assert sheet["context"]["head_sha"] == current.review.head_sha
        row, = sheet["checks"]
        assert row["criterion_id"] == "AC-01" and not any(row["observation"].values())
        assert not app.session_state["review_state"].bundle.resolutions
        assert not app.session_state["source_authority_guard"].allows(baseline)
        check.assert_called_once()
        response = metadata(current, head="f" * 40)
        app.button(key="handoff_check_public").click().run()
        assert not app.exception
        assert not any(s.key == "handoff_target" for s in app.selectbox)
        assert not any(b.label == "Start fresh checks on target" for b in app.button)
        with pytest.raises(DeferredExportUnavailable):
            download()
    assert [p.read_bytes() for p in paths] == before


def test_inbox_public_check_is_explicit_and_blocks_the_old_context(monkeypatch):
    from unittest.mock import patch

    import httpx

    from scopeproof_core.github.public_sources import inspect_public_sources
    from tests.github.test_selected_public_sources import metadata, public_state

    state = public_state()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download blank worksheets")
    app = load_details(new_app())
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json=metadata(state, head="b" * 40)),
    )
    with patch(
        "apps.web.review_handoff.inspect_public_sources",
        side_effect=lambda sources: inspect_public_sources(sources, transport=transport),
    ) as check:
        app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
        app.toggle(key="plan_sheets").set_value(True).run()
        app.text_input(key="pack_reviewer").set_value("Reviewer").run()
        next(m for m in app.multiselect if m.label.startswith("Checks for worksheet")).set_value(
            ["AC-03"],
        ).run()
        consent = next(
            c for c in app.checkbox if c.label.startswith("Include the selected wording")
        )
        consent.check().run()
        earlier = packages[-1]
        assert earlier()
        check.assert_not_called()
        app.button(key="handoff_check_public").click().run()
        assert not app.exception
        assert any("PR head changed" in line.value for line in app.text)
        assert not app.session_state["source_authority_guard"].allows(state)
        with pytest.raises(DeferredExportUnavailable):
            earlier()
        app.run()
        check.assert_called_once()
        assert not any(t.label == "Prepare blank worksheets" for t in app.toggle)
        assert path.read_bytes() == before


def test_download_plan_find_missing_checks_and_expire_reissue(monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.verification.session import export_session, read_sheet
    from tests.verification.test_session import filled_sheet
    from tests.verification.test_sheet_pack import saved_pair

    receipts = _capture_downloads(monkeypatch, "Download worksheet plan")
    reissues = _capture_downloads(monkeypatch, "Download missing worksheets")
    store = JsonReviewStore(default_local_review_directory())
    states = saved_pair(store)
    before = [store.state_fingerprint(state) for state in states]
    ids = [s.review.review_id for s in states]
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("Private QA").run()
    for index, cid in enumerate(("AC-03", "AC-01")):
        picks = [m for m in app.multiselect if m.label.startswith("Checks for worksheet")]
        picks[index].set_value([cid]).run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    receipt = receipts[-1]()
    assert "Private QA" not in receipt
    app.toggle(key="plan_sheets").set_value(False).run()
    with pytest.raises(DeferredExportUnavailable):
        receipts[-1]()
    partial = filled_sheet(export_session(states[0].bundle, "Private QA", ["AC-03"]))
    app.file_uploader(key="handoff_sheets").set_value([
        ("one.json", partial, "application/json"),
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("Private QA").run()
    app.file_uploader(key="worksheet_plan").set_value(
        ("plan.json", receipt.encode(), "application/json"),
    ).run()
    assert not app.exception and not reissues
    assert any("1 missing" in c.value for c in app.caption)
    next(c for c in app.checkbox if c.label.startswith("Prepare missing")).check().run()
    assert not app.exception
    callback = reissues[-1]
    with ZipFile(BytesIO(callback())) as archive:
        name, = archive.namelist()
        blank = read_sheet(archive.read(name))
        assert blank.context.review_id == ids[1]
        assert blank.checks[0].criterion_id == "AC-01"
    app.text_input(key="handoff_reviewer").set_value("Other QA").run()
    with pytest.raises(DeferredExportUnavailable):
        callback()
    assert any("worksheet plan" in w.value.lower() for w in app.warning)
    assert before == [store.state_fingerprint(store.load(key)) for key in ids]


def _check_attempts(app, inputs):
    app.multiselect(key="handoff_ids").set_value(list(inputs)).run()
    app.toggle(key="batch_ci_review").set_value(True).run()
    app.file_uploader(key="triage_ci_inputs").set_value([
        (f"{key}.json", data, "application/json") for key, data in inputs.items()
    ]).run()
    assert not app.exception
    return next(b for b in app.button if b.label == "Check for later Actions attempts")


def test_inspect_later_attempts_across_saved_prs_on_demand():
    from unittest.mock import patch

    from tests.github.test_selected_attempts import accepted_input, reader

    state, raw = accepted_input()
    second, other = accepted_input("other", 2)
    store = JsonReviewStore(default_local_review_directory())
    paths = [store.save(s) for s in (state, second)]
    before = [p.read_bytes() for p in paths]
    calls = []
    from scopeproof_core.github.discovery import discover_runs

    transport = reader(state, calls)
    app = load_details(new_app())
    with (
        patch("scopeproof_core.github.attempt_check.discover_runs", side_effect=lambda review, **kw:
              discover_runs(review, transport=transport)),
        patch("apps.web.ci_discovery.discover_runs") as duplicate,
        patch("apps.web.ci_discovery.inspect_attempt") as inspect,
    ):
        button = _check_attempts(app, {"public-a": raw, "other": other})
        assert not calls
        button.click().run()
        assert not app.exception and len(calls) == 4
        assert any("Run 77" in t.value and "2 through 4" in t.value and "AC-01" in t.value
                   for t in app.text)
        assert any("Review 2" in t.value and "Unavailable" in t.value for t in app.text)
        app.text_input(key="triage_reviewer").set_value("Other reviewer").run()
        assert not any("2 through 4" in t.value for t in app.text)
        next(b for b in app.button if b.label == "Check for later Actions attempts").click().run()
        next(b for b in app.button if b.label == "Inspect later attempts · Review 1").click().run()
        assert not app.exception and app.session_state["review_state"] == state
        assert app.session_state["handoff_inspection"].manifests == (raw,)
        assert app.selectbox(key="selected_criterion").value == "AC-01"
        assert any(b.label == "Inspect later attempt 2 · Run 77" for b in app.button)
        assert not any(t.label.startswith("I confirm the tested") for t in app.checkbox)
        assert len(calls) == 8
        app.run()
        assert any(b.label == "Inspect later attempt 2 · Run 77" for b in app.button)
        duplicate.assert_not_called()
        duplicate.side_effect = ValueError("Unavailable")
        next(b for b in app.button if b.label == "Refresh GitHub runs").click().run()
        app.run()
        assert not app.exception
        assert not any(b.label.startswith("Inspect later attempt ") for b in app.button)
        inspect.assert_not_called()
    assert [p.read_bytes() for p in paths] == before


def test_batch_attempt_check_blocks_changed_source():
    from unittest.mock import patch

    from scopeproof_core.github.discovery import discover_runs
    from tests.github.test_selected_attempts import accepted_input, reader

    state, raw = accepted_input()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = load_details(new_app())
    transport = reader(state, [], changed=True)
    with patch(
        "scopeproof_core.github.attempt_check.discover_runs",
        side_effect=lambda review, **kw: discover_runs(review, transport=transport),
    ):
        _check_attempts(app, {"public-a": raw}).click().run()
    assert not app.exception and not app.session_state["source_authority_guard"].allows(state)
    assert not any(b.label.startswith("Inspect later") for b in app.button)
    assert not any(t.key == "plan_sheets" for t in app.toggle)
    assert path.read_bytes() == before


def test_ci_queue_to_blank_checks_without_duplicate_uploads(tmp_path, monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.storage.test_ci_queue import queue_plan

    store = JsonReviewStore(default_local_review_directory())
    ids, inputs, args = queue_plan(store, tmp_path)
    assert main(args) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    archive = tmp_path / "expected.zip"
    assert main([*args, "--sheet-zip", pin, "--output", str(archive)]) == 0
    downloads = _capture_downloads(monkeypatch, "Download CI follow-up worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="batch_ci_review").set_value(True).run()
    app.file_uploader(key="triage_ci_inputs").set_value([
        (f"{i}.json", data, "application/json") for i, data in enumerate(inputs)
    ]).run()
    next(s for s in app.selectbox if s.label == "Current report for review 2").select(1).run()
    next(t for t in app.toggle if t.label == "Prepare checks from CI follow-ups").set_value(
        True
    ).run()
    assert not app.exception and not downloads
    selector, = [s for s in app.multiselect if s.label.startswith("CI checks for review")]
    assert selector.value == ["AC-01"] and selector.label == "CI checks for review 1"
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    download = downloads[-1]
    assert download() == archive.read_bytes()
    assert not app.session_state["review_state"] and store.load(ids[1]).review.final_acceptance
    app.multiselect(key=selector.key).set_value([]).run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        download()


@pytest.mark.parametrize("pair", [False, True])
def test_recover_attempt_from_inbox_and_cancel_without_reuploading(monkeypatch, pair):
    from scopeproof_core.reviews.ci_continuation import load_ci_continuation
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _upload
    from tests.storage.test_ci_queue import queue_inputs

    states, inputs = queue_inputs()
    state = states[1]
    store = JsonReviewStore(default_local_review_directory())
    record = store.save(state)
    before = record.read_bytes()
    baseline = json.loads(inputs[0])
    current = inputs[0]
    payloads = [current]
    if pair:
        previous = {**baseline, "runs": baseline["runs"][:1]}
        payloads.append(json.dumps(previous).encode())
    files = _capture_downloads(monkeypatch, "Download CI comparison file")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.toggle(key="batch_ci_review").set_value(True).run()
    app.file_uploader(key="triage_ci_inputs").set_value([
        (f"{i}.json", data, "application/json") for i, data in enumerate(payloads)
    ]).run()
    if pair:
        _by_label(app.selectbox, "Current report for review").select(1).run()
    _by_label(app.button, "Inspect review 1 · AC-02").click().run()
    assert not app.exception
    recover = "Recover attempts from this inbox report"
    _by_label(app.toggle, recover).set_value(True).run()
    assert not app.exception
    assert not any(f.label in {"Prepared CI manifest", "Saved CI comparison file"}
                   for f in app.file_uploader)
    retry = {**baseline, "runs": [dict(
        run_id="retry", source_url="https://ci.example.org/retry",
        head_sha=state.review.head_sha, outcomes={"second_private": "passed"},
    )]}
    _upload(app, "New rerun results", "retry.json", json.dumps(retry).encode())
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    download = files[-1]
    result = load_ci_continuation(state.bundle, download().encode())
    assert result.previous_payload == current
    assert result.current_manifest.runs[:-1] == result.previous_manifest.runs
    changed = next(ch for ch in result.test_changes() if ch.test_id == "second_private")
    assert changed.current.status == "unknown"
    _by_label(app.toggle, recover).set_value(False).run()
    assert not app.exception and app.session_state["handoff_inspection"].manifests == tuple(
        reversed(payloads)
    )
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert record.read_bytes() == before and app.session_state["review_state"] == state


@pytest.mark.parametrize("rerun", [False, True])
def test_continue_ci_inspection_after_a_decision_without_changing_reports(monkeypatch, rerun):
    from scopeproof_core.schemas.models import HumanDecision
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _upload
    from tests.ci_comparison_fixture import ci_comparison_inputs
    from tests.storage.test_ci_queue import queue_inputs

    state, _, _, previous, current = ci_comparison_inputs()
    other, reports = queue_inputs()
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    unrelated = store.save(other[1])
    before = path.read_bytes(), unrelated.read_bytes()
    files = _capture_downloads(monkeypatch, "Download CI comparison file")
    app = load_details(new_app())
    key = state.review.review_id
    app.multiselect(key="handoff_ids").set_value([key, other[1].review.review_id]).run()
    app.toggle(key="batch_ci_review").set_value(True).run()
    if rerun:
        baseline = json.loads(previous)
        baseline["runs"] = baseline["runs"][-1:]
        previous = json.dumps(baseline).encode()
    inputs = [previous] if rerun else [previous, current]
    app.file_uploader(key="triage_ci_inputs").set_value([
        (f"{i}.json", data, "application/json") for i, data in enumerate([*inputs, reports[0]])
    ]).run()
    if not rerun:
        _by_label(app.selectbox, "Current report for review 1").select(2).run()
    _by_label(app.button, "Inspect review 1 · AC-01").click().run()
    assert not app.exception and app.session_state["handoff_inspection"].manifests == tuple(inputs)
    if rerun:
        _by_label(app.toggle, "Recover attempts from this inbox report").set_value(True).run()
        payload = json.loads(previous)
        payload["runs"] = [{
            "run_id": "follow-up", "head_sha": state.review.head_sha,
            "source_url": "https://ci.example.org/follow-up",
            "outcomes": {"category_filter": "passed"},
        }]
        _upload(app, "New rerun results", "follow.json", json.dumps(payload).encode())
        _by_label(app.checkbox, _CONFIRM).check().run()
    issued = files[-1]
    comparison = issued()
    assert "second_private" not in comparison
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
    app.text_area(key="resolution_note").set_value("Investigate the filter result.").run()
    assert path.read_bytes() == before[0]
    with pytest.raises(DeferredExportUnavailable):
        issued()
    if rerun:
        assert any("Conflicting" in str(d.value) for d in app.dataframe)
    assert not any(b.label.startswith("Next undecided CI check") and not b.disabled
                   for b in app.button)
    app.button(key="save_resolution").click().run()
    assert not app.exception and len(store.load(key).resolution_events) == 1
    assert "handoff_inspection" in app.session_state
    assert app.session_state["handoff_inspection"].manifests == tuple(inputs)
    assert files[-1]() == comparison
    if rerun:
        assert _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.button, "Next undecided CI check · AC-02").click().run()
    assert not app.exception and app.selectbox(key="selected_criterion").value == "AC-02"
    if not rerun:
        assert _by_label(app.selectbox, "Inspect CI criterion").value == "AC-02"
    assert files[-1]() == comparison and unrelated.read_bytes() == before[1]
    assert not store.load(key).review.final_acceptance
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
    app.text_area(key="resolution_note").set_value("Request an entitlement check.").run()
    app.button(key="save_resolution").click().run()
    assert not app.exception
    recorded = store.load(key)
    assert [e.criterion_id for e in recorded.resolution_events] == ["AC-01", "AC-02"]
    assert not recorded.review.final_acceptance and "second_private" not in path.read_text()
    latest = files[-1]
    assert latest() == comparison
    app.text_input(key="decision_reviewer").set_value("Different reviewer").run()
    assert "handoff_inspection" not in app.session_state
    with pytest.raises(DeferredExportUnavailable):
        latest()


@pytest.mark.parametrize("saved", [False, True])
def test_inspect_prior_acceptance_from_batch_ci_without_attaching_other_reports(monkeypatch, saved):
    from hashlib import sha256

    from tests.storage.test_ci_queue import queue_inputs

    states, inputs = queue_inputs()
    store = JsonReviewStore(default_local_review_directory())
    before = {p: p.read_bytes() for p in (store.save(state) for state in states)}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([s.review.review_id for s in states]).run()
    app.toggle(key="batch_ci_review").set_value(True).run()
    files = inputs
    if saved:
        from tests.storage.test_ci_queue import saved_comparison

        pair = saved_comparison(states[1], inputs)
        files = [pair, inputs[1]]
        app.file_uploader(key="triage_ci_inputs").set_value([
            ("wrong.json", pair.replace(b'"sha256":"', b'"sha256":"bad'), "application/json"),
        ]).run()
        assert app.warning and not any(b.label.startswith("Inspect review") for b in app.button)
    app.file_uploader(key="triage_ci_inputs").set_value([
        (f"{i}.json", data, "application/json") for i, data in enumerate(files)
    ]).run()
    assert not app.exception and not app.session_state["review_state"]
    if saved:
        assert not any(s.label.startswith("Current report for") for s in app.selectbox)
        for i in (2, 0):
            assert any(sha256(inputs[i]).hexdigest() in t.value for t in app.text)
    else:
        next(s for s in app.selectbox if s.label == "Current report for review 2").select(1).run()
    assert not app.exception and any("Mapping removed" in t.value for t in app.text)
    assert not any("private_other_test" in t.value for t in app.text)
    next(b for b in app.button if b.label == "Inspect review 2 · AC-02").click().run()
    assert not app.exception and app.session_state["review_state"] == states[1]
    assert app.session_state["review_state"].review.final_acceptance
    assert app.selectbox(key="selected_criterion").value == "AC-02"
    assert next(s for s in app.selectbox if s.label == "Inspect CI criterion").value == "AC-02"
    assert not any(t.label.startswith("Recover attempts") for t in app.toggle)
    assert any("does not retain all previous runs" in c.value for c in app.caption)
    assert [t.value.split()[-1] for t in app.text if t.value.startswith("Restored input")] == [
        sha256(inputs[i]).hexdigest() for i in (2, 0)
    ]
    app.text_input(key="decision_reviewer").set_value("Different reviewer").run()
    assert not any(t.value.startswith("Restored input") for t in app.text)
    assert all(p.read_bytes() == data for p, data in before.items())


def test_route_ci_reports_to_worksheets_and_choose_comparison_order(monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.verification.session import read_sheet
    from tests.verification.test_return_manifests import planned_returns

    states, returns, inputs = planned_returns()
    store = JsonReviewStore(default_local_review_directory())
    for state in states:
        store.save(state)
    downloads = _capture_downloads(monkeypatch, "Download blank worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([s.review.review_id for s in states]).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("Fixture QA").run()
    for i, cid in enumerate(("AC-03", "AC-01"), 1):
        next(m for m in app.multiselect if m.label == f"Checks for worksheet {i}").set_value(
            [cid]
        ).run()

    def upload(files):
        app.file_uploader(key="plan_ci_inputs").set_value([
            (f"unknown{i}.json", data, "application/json") for i, data in enumerate(files)
        ]).run()
        assert not app.exception

    def consent():
        return [c for c in app.checkbox if c.label.startswith("Include the selected wording")]

    upload(inputs)
    assert not consent()
    current = next(m for m in app.selectbox if m.label == "Current report for worksheet 1")
    current.set_value(1).run()
    assert not app.exception
    assert any("AC-01 · Current test 1 · failed" in t.value for t in app.text)
    consent()[0].check().run()
    original = downloads[-1]
    with ZipFile(BytesIO(original())) as archive:
        assert [read_sheet(archive.read(n)).planned_ci for n in archive.namelist()] == [
            read_sheet(raw).planned_ci for raw in reversed(returns)
        ]
    upload([inputs[0], inputs[1], b'{"private_invalid": true}'])
    assert not consent() and all("private_invalid" not in w.value for w in app.warning)
    with pytest.raises(DeferredExportUnavailable):
        original()
    upload(inputs[:2])
    assert not consent()[0].value and not app.session_state["review_state"]


def test_prepare_separate_pr_sheets_together_and_expire_the_download(monkeypatch, tmp_path, capsys):
    from scopeproof_core.cli import main
    from tests.verification.test_sheet_pack import plan_args, saved_pair

    def consent():
        return next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))

    files = _capture_downloads(monkeypatch, "Download blank worksheets")
    store = JsonReviewStore(default_local_review_directory())
    states = saved_pair(store)
    ids = [s.review.review_id for s in states]
    args = plan_args(store, states)
    assert main(args) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    target = tmp_path / "expected.zip"
    assert main([*args, "--sheet-zip", pin, "--output", str(target)]) == 0
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("Private QA").run()
    assert not app.exception and not files
    for index, cid in enumerate(("AC-03", "AC-01")):
        pickers = [m for m in app.multiselect if m.label.startswith("Checks for worksheet")]
        pickers[index].set_value([cid]).run()
    assert not app.exception and not app.session_state["review_state"]
    assert not files
    consent().check().run()
    assert not app.exception
    assert files[-1]() == target.read_bytes()
    stale = files[-1]
    app.text_input(key="pack_reviewer").set_value("Other").run()
    with pytest.raises(DeferredExportUnavailable):
        stale()
    assert not consent().value
    consent().check().run()
    download = files[-1]
    original = states[1].model_copy(deep=True)
    states[1].review.tool_version = states[1].bundle.review.tool_version = "changed"
    store.save(states[1])
    with pytest.raises(DeferredExportUnavailable):
        download()
    store.save(original)
    with pytest.raises(DeferredExportUnavailable):
        download()


def test_reconcile_different_selections_and_choose_the_new_build_explicitly(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.storage.test_review_handoff import changed_selection

    store = JsonReviewStore(default_local_review_directory())
    raw, prior, current, retained = changed_selection(store)
    saved = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    files = _capture_downloads(monkeypatch, "Download handoff differences")
    sessions = _capture_downloads(monkeypatch, "Download verification session")
    app = load_details(new_app())
    ids = [current, retained]
    app.multiselect(key="handoff_ids").set_value(ids).run()

    def upload(data):
        field = next(u for u in app.file_uploader if u.label == "Check a previous handoff")
        field.set_value(("previous.json", data, "application/json")).run()
        assert not app.exception

    upload(raw)
    assert any("same saved review IDs" in w.value for w in app.warning)
    next(t for t in app.toggle if t.label == "Reconcile a changed selection").set_value(True).run()
    assert not app.exception and files
    assert any("Changed requirement summaries · AC-01" in t.value for t in app.text)
    assert any("Earlier selection only" in t.value and prior in t.value for t in app.text)
    assert not any(s.label == "Earlier review and new build" for s in app.selectbox)
    assert not sessions and not app.session_state["review_state"]
    first = files[-1]
    path = store.directory / "prior.txt"
    path.write_bytes(raw)
    assert main(["handoff", *ids, "--storage-dir", str(store.directory),
                 "--reconcile-handoff", str(path)]) == 0
    assert first() == capsys.readouterr().out
    app.multiselect(key="handoff_ids").set_value([*ids, prior]).run()
    with pytest.raises(DeferredExportUnavailable):
        first()
    pair = next(s for s in app.selectbox if s.label == "Earlier review and new build")
    assert pair.value is None and len(pair.options) == 1 and not sessions
    pair.select(pair.options[0]).run()
    assert any("Affected open checks · AC-01" in t.value for t in app.text)
    offered = files[-1]
    tampered = json.loads(raw)
    tampered["records"][0]["recorded_final_acceptance"] = True
    upload(json.dumps(tampered).encode())
    assert not any(b.label == "Open affected checks" for b in app.button)
    with pytest.raises(DeferredExportUnavailable):
        offered()
    upload(raw)
    pair = next(s for s in app.selectbox if s.label == "Earlier review and new build")
    assert pair.value is None
    pair.select(pair.options[0]).run()
    next(b for b in app.button if b.label == "Open affected checks").click().run()
    assert not app.exception
    sheet = json.loads(sessions[-1]())
    assert sheet["context"]["review_id"] == current
    check, = sheet["checks"]
    assert check["criterion_id"] == "AC-01" and not any(check["observation"].values())
    assert app.session_state["saved_comparison_selection"].baseline_review_id == prior
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == saved


def test_preview_return_and_open_a_specific_check_in_a_multi_pr_handoff(monkeypatch):
    files = _capture_downloads(monkeypatch, "Download review handoff")
    store = JsonReviewStore(default_local_review_directory())
    accepted = accepted_report()
    other = saved_requirements_states()[0]
    ids = [accepted.review.review_id, other.review.review_id]
    for state in (accepted, other):
        store.save(state)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    assert not files
    app.multiselect(key="handoff_ids").set_value(ids).run()
    assert not app.exception
    raw = files[-1]()
    assert len(json.loads(raw)["records"]) == 2
    assert "Saved JUnit failure" in raw
    uploader, = [u for u in app.get("file_uploader") if u.label == "Check a previous handoff"]
    uploader.set_value(("previous.json", raw.encode(), "application/json")).run()
    assert not app.exception
    assert sum("Matches saved record" in t.value for t in app.text) == 2
    download = files[-1]
    # The inbox shortcut points at AC-02. The reviewer chooses AC-01 instead.
    target, = [b for b in app.button if b.label == "Inspect #17 · AC-01"]
    target.click().run()
    assert not app.exception
    assert app.selectbox(key="selected_criterion").value == "AC-01"
    assert app.session_state["review_state"].review.review_id == ids[0]
    assert app.session_state["review_state"].review.final_acceptance
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before


def test_review_overlapping_returns_side_by_side_and_repeat_without_staging(monkeypatch):
    from tests.verification.test_overlapping_returns import overlapping

    downloads = _capture_downloads(monkeypatch, "Download blank recheck")
    state, first, second = overlapping()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()

    def upload(b):
        app.file_uploader(key="handoff_sheets").set_value([
            ("same.json", data, "application/json") for data in (first, b)
        ]).run()

    upload(second)
    app.text_input(key="handoff_reviewer").set_value("Fixture QA").run()
    assert not app.exception
    next(t for t in app.toggle if t.label == "Compare overlapping checks").set_value(True).run()
    assert not app.exception
    assert any("result, limitations" in t.value for t in app.text)
    assert all("Private first" not in t.value for t in app.text)
    next(c for c in app.checkbox if c.label == "Show observations for AC-03").check().run()
    assert any("Private first" in t.value for t in app.text)
    assert any("Different observation" in t.value for t in app.text)
    assert not any(b.label.startswith(("Stage AC-", "Open return")) for b in app.button)
    download = downloads[-1]
    check, = json.loads(download())["checks"]
    assert check["criterion_id"] == "AC-03" and not any(check["observation"].values())
    upload(second.replace(b"Different observation", b"Edited observation"))
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert all("Edited observation" not in t.value for t in app.text)
    assert path.read_bytes() == before and not app.session_state["review_state"]


def test_finish_disjoint_returns_without_retyping_or_editing_complete_observations(monkeypatch):
    from tests.apps.test_session_capture import _click, _field
    from tests.apps.test_streamlit_app import runtime_key
    from tests.verification.test_combined_returns import separate_returns

    files = _capture_downloads(monkeypatch, "Download return file")
    state, first, second = separate_returns()
    second = second.replace(b"Private second", b"")
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("same.json", raw, "application/json") for raw in (first, second)
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("Fixture QA").run()
    assert not app.exception and not files
    _click(app, "Finish return #1 · AC-02")
    assert _field(app, "What did you check?").value
    assert not _field(app, "What did you observe?").value
    assert not any(b.label.startswith("Finish return") and not b.disabled for b in app.button)
    _field(app, "What did you observe?").set_value("Visible to reviewer").run()
    _click(app, "Previous check")
    assert not _field(app, "What did you check?").value
    assert next(b for b in app.button if b.label == "Previous check").disabled
    _click(app, "Prepare return file")
    result = json.loads(files[-1]())
    assert result["checks"][:2] == json.loads(first)["checks"]
    assert result["checks"][2]["observation"]["result"] == "Visible to reviewer"
    _click(app, "Review these observations")
    assert any(b.label == "Stage AC-02 observation" for b in app.button)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert path.read_bytes() == before and not app.session_state["review_state"].bundle.resolutions


def test_finish_return_requires_all_original_inputs_and_fresh_review():
    from tests.apps.test_session_capture import _click, _field
    from tests.verification.test_remaining_checks import observations

    state, raw, manifest = observations()
    store = JsonReviewStore(default_local_review_directory())
    path = store.save(state)
    before = path.read_bytes()
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("partial.json", raw, "application/json"),
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    assert not any(b.label.startswith("Finish return") for b in app.button)
    app.file_uploader(key="handoff_return_ci").set_value([
        ("results.json", manifest, "application/json"),
    ]).run()
    _click(app, "Finish return with CI #1 · AC-01")
    assert _field(app, "What did you check?").value == "Keep this partial scenario"
    assert len(app.session_state["observation_editor"].sheet.planned_ci) == 1
    assert not app.session_state["review_state"].review.final_acceptance
    assert path.read_bytes() == before


def test_open_disjoint_sheets_together_without_staging_or_blending_observations():
    from tests.apps.test_streamlit_app import runtime_key
    from tests.verification.test_combined_returns import separate_returns

    state, first, second = separate_returns()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("same.json", raw, "application/json") for raw in (first, second)
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("Fixture QA").run()
    assert not app.exception
    assert any("File 2 · AC-02" in t.value for t in app.text)
    assert all("Private" not in t.value for t in app.text)
    next(b for b in app.button if b.label == "Open combined return #1 · AC-02").click().run()
    assert not app.exception and app.session_state["review_state"] == state
    assert any("Private second" in t.value for t in app.text)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    next(b for b in app.button if b.label == "Inspect AC-03").click().run()
    assert any("Private first" in t.value for t in app.text)
    assert path.read_bytes() == before and not state.review.final_acceptance


def test_compare_resumed_zip_privately_and_reject_an_overwritten_answer(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_assignment_progress import resumed_pack

    store = JsonReviewStore(default_local_review_directory())
    states, issued, earlier, updates = resumed_pack(store)
    downloads = _capture_downloads(monkeypatch, "Download reconciled return ZIP")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_sheets").set_value(
        [("old.json", earlier, "application/json")],
    ).run()
    app.toggle(key="reconcile_assignments").set_value(True).run()

    def attach(book):
        app.file_uploader(key="updated_return").set_value(
            ("working.zip", book.return_zip(), "application/zip"),
        ).run()
        assert not app.exception

    attach(updates)
    assert not downloads
    frame, = [d.value for d in app.dataframe if "Added fields" in d.value]
    assert frame["Source"].tolist() == ["Earlier", "Updated", "Updated"]
    assert "Private updated" not in str(frame)
    consent = next(c for c in app.checkbox if c.label.startswith("Include private observations"))
    consent.check().run()
    download = downloads[-1]
    result = WorksheetArchive.read(download(), returns_only=True)
    assert len(result.sheets) == 2 and len(result.sheets[0].checks) == 2
    first = updates.sheets[0]
    draft = first.checks[0].observation.model_copy(update={"environment": "Changed lab"})
    attach(WorksheetArchive(sheets=(first.with_observation(0, draft), updates.sheets[1])))
    assert any("environment" in w.value and "AC-03" in w.value for w in app.warning)
    assert not any("Changed lab" in w.value for w in app.warning)
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert len(downloads) == 1 and all(store.load(k) == s for k, s in states.items())


def test_resume_unfinished_assignment_matches_cli_and_expires_on_draft_changes(
    monkeypatch, capsys, tmp_path,
):
    from scopeproof_core.cli import main
    from tests.verification.test_assignment_progress import follow_up_args, unfinished_assignment

    store = JsonReviewStore(default_local_review_directory())
    states, _, issued, returned = unfinished_assignment(store)
    args = [*follow_up_args(store, tmp_path, states, issued, returned), "--resume-unfinished"]
    assert main(args) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    expected = tmp_path / "resume.zip"
    assert main([*args, "--sheet-zip", pin, "--output", str(expected)]) == 0
    downloads = _capture_downloads(monkeypatch, "Download private resume ZIP")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()

    def attach(data):
        app.file_uploader(key="handoff_sheets").set_value(
            [("one.json", data, "application/json")],
        ).run()
        assert not app.exception

    attach(returned)
    app.toggle(key="resume_assignments").set_value(True).run()
    assert not downloads and not any("Private pending lab" in t.value for t in app.text)
    consent = next(c for c in app.checkbox if c.label.startswith("Include private draft"))
    assert not consent.value
    consent.check().run()
    old = downloads[-1]
    assert old() == expected.read_bytes()
    attach(returned.replace(b"Private pending lab", b"New pending lab"))
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert not next(c.value for c in app.checkbox if c.label.startswith("Include private draft"))
    assert len(downloads) == 1 and all(store.load(k) == s for k, s in states.items())


def test_plan_missing_after_decision_and_expire_on_new_response(monkeypatch, capsys, tmp_path):
    from scopeproof_core.cli import main
    from tests.verification.test_assignment_progress import follow_up_args, progress_inputs
    from tests.verification.test_session import filled_sheet

    store = JsonReviewStore(default_local_review_directory())
    states, plan, issued, returned = progress_inputs(store)
    args = follow_up_args(store, tmp_path, states, issued, returned)
    assert main(args) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    expected = tmp_path / "pending.zip"
    assert main([*args, "--sheet-zip", pin, "--output", str(expected)]) == 0
    downloads = _capture_downloads(monkeypatch, "Download follow-up worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    first = ("one.json", returned, "application/json")
    app.file_uploader(key="handoff_sheets").set_value([first]).run()
    assert not downloads
    next(t for t in app.toggle if t.label == "Plan still-missing checks").set_value(True).run()
    assert not app.exception and not downloads
    choice = next(m for m in app.multiselect if m.label == "Missing checks to assign")
    assert len(choice.options) == len(choice.value) == 1
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    old = downloads[-1]
    assert old() == expected.read_bytes()
    second = ("two.json", filled_sheet(plan.sheets[1].sheet.export()), "application/json")
    app.file_uploader(key="handoff_sheets").set_value([first, second]).run()
    assert not app.exception and not any(t.label == "Plan still-missing checks" for t in app.toggle)
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert all(store.load(k) == s for k, s in states.items())


def test_compare_private_observations_on_a_closed_check_without_staging():
    from tests.verification.test_assignment_progress import closed_assignment

    store = JsonReviewStore(default_local_review_directory())
    state, issued, returned = closed_assignment(store)
    original = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()

    def upload(raw):
        app.file_uploader(key="handoff_sheets").set_value([
            ("one.json", raw, "application/json"),
        ]).run()
        assert not app.exception

    upload(returned)
    assert any("Revisit recorded acceptance" in t.value for t in app.warning)
    assert not any("Private original" in t.value for t in app.text)
    picker = next(s for s in app.selectbox if s.label == "Compare a return with a saved decision")
    assert picker.value is None and "result" in picker.options[0]
    picker.select(picker.options[0]).run()
    assert any("Private original result" in t.value for t in app.text)
    assert any("Observed a missing header" in t.value for t in app.text)
    assert not any(b.label.startswith("Stage") for b in app.button)
    upload(returned.replace(b"missing header", b"new observation"))
    assert not any("Private original" in t.value or "new observation" in t.value for t in app.text)
    assert not app.session_state["review_state"]
    picker = next(s for s in app.selectbox if s.label == "Compare a return with a saved decision")
    picker.select(picker.options[0]).run()
    next(b for b in app.button if b.label == "Open saved decision without staging").click().run()
    assert not app.exception and app.session_state["review_state"] == state
    assert app.session_state["selected_criterion"] == "AC-01"
    assert not any("new observation" in t.value for t in app.text)
    assert {p: p.read_bytes() for p in original} == original


def test_track_after_recording_a_decision_and_open_only_the_saved_check():
    from tests.verification.test_assignment_progress import progress_inputs

    store = JsonReviewStore(default_local_review_directory())
    states, _, issued, returned = progress_inputs(store)
    original = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("one.json", returned, "application/json"),
    ]).run()
    assert not app.exception
    table, = [frame.value for frame in app.dataframe if "Response" in frame.value]
    assert table["Response"].tolist() == ["Observation supplied", "Blank", "Missing"]
    assert table["Current check"].tolist() == ["Open", "No longer open", "Open"]
    assert not any(b.label.startswith("Open return") for b in app.button)
    assert not any("Observed a missing header" in t.value for t in app.text)
    assert not any("missing worksheets" in b.label for b in app.get("download_button"))
    next(b for b in app.button if b.label == "Inspect current requirement").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == next(iter(states))
    assert app.session_state["selected_criterion"] == "AC-01"
    assert not any("Observed a missing header" in t.value for t in app.text)
    assert {p: p.read_bytes() for p in original} == original


def test_replan_a_renumbered_check_in_a_return_pack(monkeypatch):
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_session_replan import guided_return, moved_build

    store = JsonReviewStore(default_local_review_directory())
    current = moved_build()
    store.save(current)
    book = WorksheetArchive(sheets=(read_sheet(guided_return()),))
    downloads = _capture_downloads(monkeypatch, "Download replanned worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([current.review.review_id]).run()
    field = app.file_uploader(key="handoff_sheets")
    field.set_value([("earlier.zip", book.return_zip(), "application/zip")]).run()
    app.text_input(key="handoff_reviewer").set_value("Local reviewer").run()
    app.toggle(key="replan_returns").set_value(True).run()
    next(m for m in app.multiselect if m.label == "Earlier file and target build").set_value(
        [0],
    ).run()
    assert not downloads and not app.exception
    next(b for b in app.button if b.label == "Add AC-02 as a blank check").click().run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    old = downloads[-1]
    target, = WorksheetArchive.read(old()).sheets
    assert not target.planned_ci and target.context.head_sha == current.review.head_sha
    check, = target.checks
    assert check.criterion_id == "AC-02" and not any(check.observation.model_dump().values())
    app.toggle(key="replan_unfinished").set_value(True).run()
    assert not any(b.label.startswith("Add AC-02") for b in app.button)
    with pytest.raises(DeferredExportUnavailable):
        old()


def test_replan_earlier_zip_on_selected_builds_only_and_expire(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_replan_returns import earlier_batch

    store = JsonReviewStore(default_local_review_directory())
    states, book = earlier_batch(store)
    ids = [s.review.review_id for s in states]
    downloads = _capture_downloads(monkeypatch, "Download replanned worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    field = app.file_uploader(key="handoff_sheets")
    field.set_value([("earlier.zip", book.return_zip(), "application/zip")]).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    assert not downloads
    app.toggle(key="replan_returns").set_value(True).run()
    choose = next(m for m in app.multiselect if m.label == "Earlier file and target build")
    assert not choose.value and len(choose.options) == 2
    choose.set_value([0, 1]).run()
    assert any("Wording changed" in t.value for t in app.text)
    assert not any("Observed a missing header" in t.value for t in app.text)
    assert not app.exception and not downloads
    first, second = [m for m in app.multiselect if m.label.startswith("Fresh checks for file")]
    assert first.value == ["AC-01", "AC-02"] and second.value == []
    second.set_value(["AC-01"]).run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    old = downloads[-1]
    new = WorksheetArchive.read(old())
    assert [s.context.review_id for s in new.sheets] == ids
    assert all(not s.planned_ci for s in new.sheets)
    assert new.sheets[1].checks[0].requirement == "Export only visible entries"
    app.toggle(key="replan_unfinished").set_value(True).run()
    assert not app.exception and not app.session_state["review_state"]
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert not any(b.label.startswith("Open return") for b in app.button)


def test_inbox_routes_returned_sheets_by_review_and_keeps_staging_explicit():
    from tests.apps.test_streamlit_app import runtime_key
    from tests.verification.test_handoff_returns import returned_reviews

    store = JsonReviewStore(default_local_review_directory())
    (first, one), (other, two) = returned_reviews()
    before = {path: path.read_bytes() for path in (store.save(first), store.save(other))}
    app = load_details(new_app())
    ids = [first.review.review_id, other.review.review_id]
    app.multiselect(key="handoff_ids").set_value(ids).run()
    field, = (f for f in app.file_uploader if f.label == "Returned verification sheets")
    field.set_value([
        ("return.json", two, "application/json"), ("return.json", one, "application/json"),
    ]).run()
    assert not app.exception
    assert not any(b.label.startswith("Open return") for b in app.button)
    app.text_input(key="handoff_reviewer").set_value("Fixture QA").run()
    assert not app.exception
    assert not any("Private" in t.value for t in app.text)
    assert sum(b.label.startswith("Open return") for b in app.button) == 2
    assert any("Shared artifact reference across builds" in w.value for w in app.warning)
    next(b for b in app.button if b.label == "Open return #7 · AC-01").click().run()
    assert any("When opened" in w.value and "Result text differs" in w.value for w in app.warning)
    assert not app.exception
    assert app.session_state["review_state"] == other
    assert any("Private other" in t.value for t in app.text)
    assert not any("Private first" in t.value for t in app.text)
    app.text_input(key="decision_reviewer").set_value("Different reviewer").run()
    assert not any("Private other" in t.value for t in app.text)
    assert not any(b.label == "Stage AC-01 observation" for b in app.button)
    next(b for b in app.button if b.label == "Open return #1 · AC-03").click().run()
    assert not app.exception
    assert app.session_state["review_state"] == first
    assert app.selectbox(key="selected_criterion").value == "AC-03"
    assert app.text_input(key="decision_reviewer").value == "Fixture QA"
    assert any("Private first" in t.value for t in app.text)
    assert not any("Private other" in t.value for t in app.text)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    next(b for b in app.button if b.label == "Stage AC-03 observation").click().run()
    assert not app.exception
    assert app.text_input(key=runtime_key(app, "runtime_result")).value == "Private first"
    assert app.selectbox(key="resolution_decision").value is None
    assert all(path.read_bytes() == data for path, data in before.items())


@pytest.mark.parametrize("saved", [False, True])
def test_open_original_ci_pair_from_unordered_inbox_files_and_expire_on_reviewer_change(
    monkeypatch, saved,
):
    from tests.apps.test_streamlit_app import runtime_key
    from tests.verification.test_return_manifests import planned_returns

    downloads = _capture_downloads(monkeypatch, "Download CI comparison")
    store = JsonReviewStore(default_local_review_directory())
    states, sheets, inputs = planned_returns()
    before = {path: path.read_bytes() for path in (store.save(s) for s in states)}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([s.review.review_id for s in states]).run()

    def upload(label, files):
        field, = (f for f in app.file_uploader if f.label == label)
        field.set_value([("duplicate-name.json", data, "application/json") for data in files]).run()
        assert not app.exception

    upload("Returned verification sheets", sheets)
    app.text_input(key="handoff_reviewer").set_value("Fixture QA").run()
    label = "Match original CI manifests"
    upload(label, inputs[:-1])
    action = "Open return with CI #1 · AC-03"
    assert not any(b.label == action for b in app.button)
    assert any("Planned input 1 · Missing" in t.value for t in app.text)
    if saved:
        from tests.storage.test_ci_queue import saved_comparison

        upload(label, [inputs[1], saved_comparison(states[0], inputs)])
        numbers = (2, 3)
    else:
        upload(label, inputs)
        numbers = (3, 1)
    for slot, number in enumerate(numbers, 1):
        assert any(f"Planned input {slot} · Manifest {number}" in t.value for t in app.text)
    assert not downloads
    next(b for b in app.button if b.label == action).click().run()
    assert not app.exception
    assert app.session_state["review_state"] == states[0]
    assert any("Original CI inputs match in order" in t.value for t in app.caption)
    assert any(b.label == "Stage AC-03 observation" for b in app.button)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert any(t.label == "CI for returned check · AC-03" for t in app.expander)
    assert not any(t.label == "CI status manifest" for t in app.file_uploader)
    assert downloads
    fetch = downloads[-1]
    assert "category_filter" in fetch()
    app.text_input(key="decision_reviewer").set_value("Changed").run()
    assert not app.exception
    assert not any(b.label.startswith("Stage AC-") for b in app.button)
    assert any(t.label == "CI status manifest" for t in app.file_uploader)
    with pytest.raises(DeferredExportUnavailable):
        fetch()
    assert all(path.read_bytes() == data for path, data in before.items())


def test_replace_matched_ci_preserves_sheet_but_waits_for_the_original_input():
    from tests.apps.test_ci_comparison import _upload
    from tests.verification.test_return_manifests import planned_returns

    store = JsonReviewStore(default_local_review_directory())
    states, sheets, inputs = planned_returns()
    record = store.save(states[1])
    before = record.read_bytes()
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([states[1].review.review_id]).run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("return.json", sheets[0], "application/json"),
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("Fixture QA").run()
    app.file_uploader(key="handoff_return_ci").set_value([
        ("report.json", inputs[1], "application/json"),
    ]).run()
    next(b for b in app.button if b.label == "Open return with CI #7 · AC-01").click().run()
    assert not app.exception
    assert any(b.label == "Stage AC-01 observation" for b in app.button)
    next(b for b in app.button if b.label == "Use different CI inputs").click().run()
    _upload(app, inputs[1] + b"\n")
    assert any("Restore the original CI inputs" in w.value for w in app.warning)
    assert not any(b.label == "Stage AC-01 observation" for b in app.button)
    _upload(app, inputs[1])
    assert not app.exception
    assert any(b.label == "Stage AC-01 observation" for b in app.button)
    assert record.read_bytes() == before


def test_save_one_decision_then_review_the_next_and_carry_only_pending_work(monkeypatch):
    from tests.apps.test_session_capture import _field
    from tests.apps.test_streamlit_app import runtime_key
    from tests.verification.test_remaining_checks import observations

    files = _capture_downloads(monkeypatch, "Download remaining checks")
    state, raw, manifest = observations()
    store = JsonReviewStore(default_local_review_directory())
    store.save(state)
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("observations.json", raw, "application/json"),
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_return_ci").set_value([
        ("report.json", manifest, "application/json"),
    ]).run()

    def click(label):
        next(b for b in app.button if b.label == label and not b.disabled).click().run()
        assert not app.exception

    click("Open return with CI #1 · AC-03")
    click("Stage AC-03 observation")
    assert not files
    app.button(key=runtime_key(app, "request_runtime_changes")).click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    assert len(saved.bundle.runtime_evidence) == 1
    assert saved.bundle.runtime_evidence[0].result == "Observed a missing header"
    assert any("AC-03 · Context changed" in t.value for t in app.text)
    assert any("Original CI inputs match in order" in t.value for t in app.caption)
    assert not any(b.label == "Stage AC-03 observation" for b in app.button)
    assert not files
    next(c for c in app.checkbox if c.label == "Prepare remaining checks").check().run()
    fetch = files[-1]
    subset = json.loads(fetch())
    assert subset["checks"] == json.loads(raw)["checks"][1:]
    assert "Observed a missing header" not in fetch()
    click("Next returned observation · AC-02")
    assert app.selectbox(key="selected_criterion").value == "AC-02"
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert not app.text_area(key="resolution_note").value
    assert any("Second result" in t.value for t in app.text)
    click("Stage AC-02 observation")
    assert app.text_input(key=runtime_key(app, "runtime_result")).value == "Second result"
    assert store.load(state.review.review_id) == saved
    with pytest.raises(DeferredExportUnavailable):
        fetch()
    app.button(key=runtime_key(app, "save_runtime_evidence")).click().run()
    assert not app.exception
    saved = store.load(state.review.review_id)
    assert [r.criterion_id for r in saved.resolution_events] == ["AC-03", "AC-02"]
    assert {r.criterion_id: r.decision.value for r in saved.bundle.resolutions} == {
        "AC-02": "manually_verified", "AC-03": "change_required",
    }
    assert not saved.review.final_acceptance
    assert any("AC-02 · No longer open" in t.value for t in app.text)
    assert any("AC-01 · Incomplete" in t.value for t in app.text)
    assert not any(b.label.startswith("Next returned observation") for b in app.button)

    next(c for c in app.checkbox if c.label == "Prepare remaining checks").check().run()
    click("Continue remaining checks here")
    assert _field(app, "What did you check?").value == "Keep this partial scenario"
    for name, value in (
        ("Where did you run it?", "Constructed fixture"), ("Artifact reference", "local-67"),
        ("What did you observe?", "Completed the partial entry"),
    ):
        _field(app, name).set_value(value).run()
    click("Prepare return file")
    click("Review these observations")
    click("Inspect AC-01")
    assert any("Completed the partial entry" in t.value for t in app.text)
    assert any(b.label == "Stage AC-01 observation" for b in app.button)
    assert not app.text_input(key=runtime_key(app, "runtime_result")).value
    assert store.load(state.review.review_id) == saved


@pytest.mark.parametrize("definitions", [False, True])
def test_choose_target_from_handoff_and_start_a_fresh_focused_session(monkeypatch, definitions):
    files = _capture_downloads(monkeypatch, "Download verification session")
    store = JsonReviewStore(default_local_review_directory())
    if definitions:
        target, base = saved_requirements_states()
        store.save(target)
        store.save(base)
    else:
        base, target = saved_builds(store)
    current, prior = target.review.review_id, base.review.review_id
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([current, prior]).run()
    assert not app.exception and not files
    picker = app.selectbox(key="handoff_target")
    assert picker.value is None
    picker.set_value(current).run()
    assert not app.session_state["review_state"]
    assert any("AC-01" in t.value for t in app.text if "Affected open" in t.value)
    if definitions:
        assert any("Requirements only" in t.value for t in app.caption)
    else:
        assert any("Reviewed commit changed" in t.value for t in app.text)
        assert any("Other open checks · AC-02" in t.value for t in app.caption)
    next(b for b in app.button if b.label == "Open affected checks").click().run()
    assert not app.exception
    assert app.session_state["review_state"].review.review_id == current
    assert app.selectbox(key="saved_comparison_baseline").value == f"saved:{prior}"
    assert app.checkbox(key="show_verification_session").value
    selection = "saved_requirements_selection" if definitions else "saved_comparison_selection"
    assert app.session_state[selection].baseline_review_id == prior
    download = files[-1]
    raw = download()
    assert "Confidential baseline comment" not in raw
    row, = json.loads(raw)["checks"]
    assert row["criterion_id"] == "AC-01" and not any(row["observation"].values())
    assert target.review.head_sha in raw and base.review.head_sha not in raw
    picker = next(m for m in app.multiselect if m.label == "Checks to take offline")
    assert picker.value == ["AC-01"]
    picker.set_value([]).run()
    assert not app.exception
    assert not next(m for m in app.multiselect if m.label == "Checks to take offline").value
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before


def test_changed_requirements_on_one_commit_show_earlier_decision_and_start_empty(monkeypatch):
    from tests.verification.test_reassessment import revised_ticket

    files = _capture_downloads(monkeypatch, "Download verification session")
    store = JsonReviewStore(default_local_review_directory())
    base, target = revised_ticket(store)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    ids = [s.review.review_id for s in (base, target)]
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.selectbox(key="handoff_target").set_value(ids[1]).run()
    assert not app.exception and not files
    assert any("Same commit" in c.value for c in app.caption)
    assert any("Earlier definition only · Accepted exception" in t.value for t in app.text)
    assert any("Export CSV" in t.value for t in app.text)
    assert any("Export only visible CSV rows" in t.value for t in app.text)
    assert all("Confidential exception" not in t.value for t in app.text)
    next(b for b in app.button if b.label == "Open affected checks").click().run()
    assert not app.exception
    assert any("Earlier definition only · Accepted exception" in t.value for t in app.text)
    sheet = files[-1]()
    assert "Confidential exception" not in sheet and "Export CSV" not in sheet
    check, = json.loads(sheet)["checks"]
    assert check["criterion_id"] == "AC-01" and not any(check["observation"].values())
    assert not app.session_state["review_state"].bundle.resolutions
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before


def test_stale_pair_never_opens_a_session_or_substitutes_another_pr():
    store = JsonReviewStore(default_local_review_directory())
    base, target = saved_builds(store)
    other = accepted_report()
    store.save(other)
    app = load_details(new_app())
    ids = [s.review.review_id for s in (other, base, target)]
    app.multiselect(key="handoff_ids").set_value(ids).run()
    picker = app.selectbox(key="handoff_target")
    assert len(picker.options) == 2 and all("#17" not in text for text in picker.options)
    picker.set_value(target.review.review_id).run()
    launch = next(b for b in app.button if b.label == "Open affected checks")
    base.review.tool_version = base.bundle.review.tool_version = "0.0.changed"
    store.save(base)
    launch.click().run()
    assert not app.exception and not app.session_state["review_state"]
    assert not any(b.label == "Open affected checks" for b in app.button)
    assert any("No partial handoff" in t.value for t in app.warning)


def test_stale_member_or_pending_draft_expires_the_entire_download(monkeypatch):
    files = _capture_downloads(monkeypatch, "Download review handoff")
    store = JsonReviewStore(default_local_review_directory())
    states = saved_requirements_states()
    ids = [state.review.review_id for state in states]
    for state in states:
        store.save(state)
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    download = files[-1]
    changed = states[1].model_copy(deep=True)
    changed.review.tool_version = changed.bundle.review.tool_version = "0.0.changed"
    store.save(changed)
    with pytest.raises(DeferredExportUnavailable):
        download()
    store.save(states[1])
    with pytest.raises(DeferredExportUnavailable):
        download()
    app.run()
    assert not app.exception
    fresh = files[-1]
    assert len(json.loads(fresh())["records"]) == 2
    app.text_area(key="requirements_input").set_value("Preserve these edits").run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        fresh()
    assert not any(b.label.startswith("Inspect #") for b in app.button)
    assert app.text_area(key="requirements_input").value == "Preserve these edits"


def test_shared_issue_ci_pins_each_build_and_opens_only_the_selected_reports(
    monkeypatch, tmp_path, capsys,
):
    from hashlib import sha256

    from scopeproof_core.cli import main
    from scopeproof_core.schemas.models import normalized_criteria_sha256
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.ci_comparison_fixture import ci_comparison_inputs
    from tests.storage.test_shared_issues import split_reviews

    records = split_reviews()
    store = JsonReviewStore(default_local_review_directory())
    files = [store.save(s) for s in records.values()]
    original = [p.read_bytes() for p in files]
    summaries = _capture_downloads(monkeypatch, "Download shared issues")
    archives = _capture_downloads(monkeypatch, "Download shared issue worksheets")
    previous, current = ci_comparison_inputs()[-2:]
    other = json.dumps(dict(
        json.loads(current), pr_number=2,
        criteria_sha256=normalized_criteria_sha256(records["b"].bundle.criteria),
    )).encode()
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="inspect_shared_issues").set_value(True).run()
    initial = summaries[-1]
    app.toggle(key="compare_issue_ci").set_value(True).run()
    app.file_uploader(key="issue_ci_inputs").set_value([
        (str(i) + ".json", data, "application/json")
        for i, data in enumerate([current, other, previous])
    ]).run()
    with pytest.raises(DeferredExportUnavailable):
        initial()
    next(s for s in app.selectbox if s.label == "Current report for review 1").set_value(1).run()
    assert not app.exception
    args = ["handoff", *records, "--shared-issues", "--storage-dir", str(store.directory)]
    for name, rid, data in (("old", "a", previous), ("now", "a", current), ("pr2", "b", other)):
        path = tmp_path / name
        path.write_bytes(data)
        args.extend(["--plan-ci", rid, str(path)])
    assert main(args) == 0
    assert summaries[-1]() == capsys.readouterr().out
    next(s for s in app.selectbox if s.label == "Confirmed wording").set_value(1).run()
    assert any("a · AC-02" in t.value and "Skipped" in t.value for t in app.text)
    assert any("b · AC-01" in t.value and "Failed" in t.value for t in app.text)
    checks = next(m for m in app.multiselect if m.label == "Open checks for this wording")
    checks.set_value(checks.options).run()
    next(c for c in app.checkbox if c.label.startswith("Include the selected")).check().run()
    issued = archives[-1]
    sheets = WorksheetArchive.read(issued(), issued_only=True).sheets
    assert [s.planned_ci for s in sheets] == [
        tuple(sha256(b).hexdigest() for b in [previous, current]), (sha256(other).hexdigest(),),
    ]
    target = next(s for s in app.selectbox if s.label == "Issue check to inspect")
    target.select(next(o for o in target.options if "#2" in o)).run()
    with pytest.raises(DeferredExportUnavailable):
        issued()
    next(b for b in app.button if b.label == "Open issue check").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "b"
    assert app.session_state["handoff_inspection"].manifests == (other,)
    assert app.session_state["selected_criterion"] == "AC-01"
    assert [p.read_bytes() for p in files] == original


def test_compare_files_without_saved_reviews_and_expire_on_replacement(
    monkeypatch, tmp_path, capsys,
):
    from scopeproof_core.cli import main
    from tests.storage.test_handoff_files import comparison_inputs

    left, right, _, _, kept = comparison_inputs(tmp_path / "on_another_machine")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(left)
    b.write_bytes(right)
    downloads = _capture_downloads(monkeypatch, "Download file comparison")
    app = new_app()
    app.toggle(key="compare_handoff_files").set_value(True).run()
    app.file_uploader(key="handoff_file_a").set_value(("a.json", left, "application/json")).run()
    assert not downloads
    app.file_uploader(key="handoff_file_b").set_value(("b.json", right, "application/json")).run()
    assert not app.exception and not app.session_state["review_state"]
    assert any(kept in t.value and "AC-01" in t.value and "accepted exception" in t.value
               for t in app.text)
    assert main(["compare-handoffs", str(a), str(b)]) == 0
    output = downloads[-1]
    assert output() == capsys.readouterr().out
    field = app.file_uploader(key="handoff_file_a")
    field.set_value(("a.json", b"secret", "application/json")).run()
    assert not app.exception and len(downloads) == 1
    assert all("secret" not in w.value for w in app.warning)
    with pytest.raises(DeferredExportUnavailable):
        output()
    assert not list(default_local_review_directory().glob("*.json"))


def test_inspect_shared_ci_source_across_builds_and_replace_reports():
    from tests.storage.test_ci_queue import cited_jobs

    records, first, other, sibling = cited_jobs()
    store = JsonReviewStore(default_local_review_directory())
    for state in records.values():
        store.save(state)
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="batch_ci_review").set_value(True).run()

    def upload(left):
        app.file_uploader(key="triage_ci_inputs").set_value([
            ("one.json", left, "application/json"), ("two.json", other, "application/json"),
        ]).run()
        assert not app.exception

    upload(first)
    assert any("Same test reported passing and failing" in w.value for w in app.warning)
    for rid, cid in [("a", "AC-01"), ("b", "AC-02")]:
        assert any(f"{rid} · current row 1 · {cid}" in t.value for t in app.text)
    upload(sibling)
    assert not any("Same test reported passing and failing" in w.value for w in app.warning)
    assert not any(b.label == "Inspect shared CI citation" for b in app.button)
    upload(first)
    target = next(s for s in app.selectbox if s.label == "Shared CI citation to inspect")
    index = next(i for i, label in enumerate(target.options) if "b · AC-02" in label)
    target.set_value(index).run()
    next(b for b in app.button if b.label == "Inspect shared CI citation").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "b"
    assert all(store.load(k) == v for k, v in records.items())


def test_find_and_assign_moved_requirement_without_inheriting_decision(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.verification.test_sheet_pack import moved_requirement

    store = JsonReviewStore(default_local_review_directory())
    records = moved_requirement(store)
    receipts = _capture_downloads(monkeypatch, "Download reassessment plan")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="handoff_reassess").set_value(True).run()
    assert any("AC-01" in t.value and "AC-02" in t.value and "Same wording" in t.value
               for t in app.text)
    app.toggle(key="reassessment_pack").set_value(True).run()
    next(m for m in app.multiselect if m.label == "Comparisons to assign").set_value([0]).run()
    checks = next(m for m in app.multiselect if m.label == "Recheck in changed")
    assert checks.value == ["AC-01"] and checks.options == ["AC-01", "AC-02"]
    checks.set_value(["AC-02"]).run()
    app.text_input(key="reassessment_reviewer").set_value("QA").run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    assert not app.exception
    assert main([
        "handoff", *records, "--storage-dir", str(store.directory), "--plan-checks",
        "--reviewer", "QA", "--from-reassessment", *records, "--choose", "changed", "AC-02",
    ]) == 0
    assert json.loads(receipts[-1]()) == json.loads(capsys.readouterr().out)
    next(b for b in app.button if b.label == "Inspect matching wording").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "changed"
    assert all(store.load(k) == state for k, state in records.items())


def test_batch_interaction_order_matches_cli_and_expires_when_reversed(
    monkeypatch, tmp_path, capsys,
):
    from scopeproof_core.cli import main
    from tests.verification.test_sheet_pack import paired_plan

    store = JsonReviewStore(default_local_review_directory())
    records, args = paired_plan(store)
    key, _ = records
    downloads = _capture_downloads(monkeypatch, "Download blank worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("Private QA").run()
    for i, ids in enumerate((["AC-03", "AC-01"], ["AC-01"])):
        picks = [m for m in app.multiselect if m.label.startswith("Checks for worksheet")]
        picks[i].set_value(ids).run()
    next(t for t in app.toggle if t.label == "Check requirements together").set_value(True).run()
    select = next(m for m in app.multiselect if m.label == f"Checks to combine for {key}")
    select.set_value(["AC-01", "AC-03"]).run()
    assert not any(c.label.startswith("Include the selected wording") for c in app.checkbox)
    next(s for s in app.selectbox if s.label == f"Interaction for {key}").set_value("order").run()
    assert any("Check AC-01 then AC-03" in t.value for t in app.text)
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    assert not app.exception
    assert main(args) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    path = tmp_path / "paired.zip"
    assert main([*args, "--sheet-zip", pin, "--output", str(path)]) == 0
    exported = downloads[-1]
    assert exported() == path.read_bytes()
    app.multiselect(key=select.key).set_value(["AC-03", "AC-01"]).run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        exported()
    assert all(store.load(k) == s for k, s in records.items())


def test_explicit_batch_idea_selection_is_scoped_and_reversible(monkeypatch, tmp_path, capsys):
    from hashlib import sha256

    from scopeproof_core.cli import main
    from tests.verification.test_pack_questions import combined_reply, scenario_pack

    store = JsonReviewStore(default_local_review_directory())
    records, args = scenario_pack(store)
    first, second = records
    receipts = _capture_downloads(monkeypatch, "Download worksheet plan")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("QA").run()
    for i in (1, 2):
        next(m for m in app.multiselect if m.label == f"Checks for worksheet {i}").set_value(
            ["AC-01"],
        ).run()
    next(t for t in app.toggle if t.label == "Consider local AI questions").set_value(True).run()
    sheets = next(m for m in app.multiselect if m.label == "Worksheets for suggestions")
    sheets.set_value([first, second]).run()
    next(t for t in app.toggle if t.label == "Use one request for these worksheets").set_value(
        True,
    ).run()
    assert not app.exception
    prompt, = [c.value for c in app.code if "numbered requirement" in c.value]
    reply = combined_reply(json.loads(prompt.splitlines()[-1]))
    box = next(t for t in app.text_area if t.label == "Combined suggestions (JSON)")
    box.set_value(reply).run()
    options = [c for c in app.checkbox if c.label.startswith("Add question to ")]
    assert len(options) == 2 and not any(c.value for c in options)
    next(c for c in options if second in c.label).check().run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    assert not app.exception
    exported = receipts[-1]
    path = tmp_path / "local-reply.json"
    path.write_text(reply)
    assert main([
        *args, "--batch-ideas", first, "--batch-ideas", second, "--batch-reply", str(path),
        "--use-question", second, "AC-01", sha256(reply.encode()).hexdigest(),
    ]) == 0
    assert json.loads(exported()) == json.loads(capsys.readouterr().out)
    app.text_area(key=box.key).set_value(reply.replace("Never resend.", "Made up.")).run()
    assert not app.exception and not any(
        c.label.startswith("Add question to ") for c in app.checkbox
    )
    with pytest.raises(DeferredExportUnavailable):
        exported()
    assert all(store.load(k) == state for k, state in records.items())


def test_resumed_return_conflict_review_preserves_earlier_fields_and_expires(monkeypatch):
    from scopeproof_core.verification.session import read_sheet
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_assignment_progress import competing_updates

    store = JsonReviewStore(default_local_review_directory())
    states, issued, earlier, updates = competing_updates(store)
    files = _capture_downloads(monkeypatch, "Download reconciled return ZIP")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("old.json", earlier, "application/json"),
    ]).run()
    app.toggle(key="reconcile_assignments").set_value(True).run()
    app.file_uploader(key="updated_return").set_value(
        ("return.zip", updates.return_zip(), "application/zip"),
    ).run()
    assert not app.exception
    assert not any("Private replacement" in w.value for w in [*app.warning, *app.text])
    next(t for t in app.toggle if t.label == "Inspect private conflicting fields").set_value(
        True,
    ).run()
    assert any("Private replacement" in t.value for t in app.text)
    retain = next(m for m in app.multiselect if m.label == "Keep earlier responses intact")
    assert len(retain.options) == 2 and not retain.value and not files
    app.multiselect(key=retain.key).set_value(retain.options[:1]).run()
    assert not any(c.label.startswith("Include private observations") for c in app.checkbox)
    app.multiselect(key=retain.key).set_value(retain.options).run()
    choice = next(c for c in app.checkbox if c.label.startswith("Include private observations"))
    choice.check().run()
    assert not app.exception
    download = files[-1]
    book = WorksheetArchive.read(download(), returns_only=True)
    assert book.sheets == (read_sheet(earlier), updates.sheets[1])
    app.multiselect(key=retain.key).set_value([]).run()
    with pytest.raises(DeferredExportUnavailable):
        download()
    assert all(store.load(k) == s for k, s in states.items())


def _cross_build_inspection(*, accepted):
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
    from tests.storage.test_ci_queue import cited_run

    store = JsonReviewStore(default_local_review_directory())
    prior, current = saved_builds(store)
    prior = append_resolution(prior, ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED, comment="Earlier review",
    ))
    prior = append_resolution(prior, ResolutionEvent(final_acceptance=True))
    store.save(prior)
    active, peer = (prior, current) if accepted else (current, prior)
    url = "https://ci.example.org/run/100"
    here = cited_run(active, url)
    there = cited_run(peer, url, "failed").replace(b"private_job", b"peer_only_job")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(
        [active.review.review_id, peer.review.review_id],
    ).run()
    app.toggle(key="batch_ci_review").set_value(True).run()
    app.file_uploader(key="triage_ci_inputs").set_value([
        ("first.json", here, "application/json"), ("other.json", there, "application/json"),
    ]).run()
    assert not app.exception
    next(b for b in app.button if b.label == "Inspect review 1 · AC-01").click().run()
    assert not app.exception
    assert app.session_state["handoff_inspection"].manifests == (here,)
    return app, store, active, peer


def test_cross_build_warning_survives_active_decision_and_expires_on_peer_change():
    from scopeproof_core.schemas.models import HumanDecision

    app, store, active, peer = _cross_build_inspection(accepted=False)
    key = active.review.review_id
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
    app.text_area(key="resolution_note").set_value("Investigate conflicting reports").run()
    assert any("Inbox comparison" in w.value and "AC-01" in w.value
               and "opposing" in w.value.lower() for w in app.warning)
    assert store.load(key) == active and store.load(peer.review.review_id) == peer
    app.button(key="save_resolution").click().run()
    assert not app.exception and any("Inbox comparison" in w.value for w in app.warning)
    after = store.load(key)
    assert "peer_only_job" not in after.model_dump_json()
    assert not after.review.final_acceptance
    peer.review.tool_version = peer.bundle.review.tool_version = "peer-changed"
    store.save(peer)
    app.run()
    assert any("Inbox comparison expired" in w.value for w in app.warning)
    assert not any("Inbox comparison ·" in w.value for w in app.warning)
    assert store.load(key) == after


def test_revoke_note_keeps_original_shared_source_warning_without_peer_reports():
    app, store, active, peer = _cross_build_inspection(accepted=True)
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Check which commit actually ran.").run()
    assert not app.exception
    assert any("Inbox comparison ·" in w.value and "AC-01" in w.value for w in app.warning)
    assert not any("peer_only_job" in t.value for t in app.text)
    next(b for b in app.button if b.label == "Use different CI inputs").click().run()
    assert not app.exception and not any("Inbox comparison ·" in w.value for w in app.warning)
    assert app.text_area(key="final_acceptance_note").value == "Check which commit actually ran."
    assert store.load(active.review.review_id) == active and active.review.final_acceptance
    assert store.load(peer.review.review_id) == peer


def test_peer_comparison_never_takes_another_lock_inside_active_review(monkeypatch):
    from contextlib import contextmanager

    active = set()
    nested = []
    original = JsonReviewStore.locked_load
    bulk = JsonReviewStore.locked_review_ids

    @contextmanager
    def inspect_one(store, key):
        with original(store, key) as record:
            active.add(key)
            try:
                yield record
            finally:
                active.discard(key)

    @contextmanager
    def inspect_many(store, keys):
        if active and set(keys) - active:
            nested.append(tuple(keys))
        with bulk(store, keys) as records:
            yield records

    monkeypatch.setattr(JsonReviewStore, "locked_load", inspect_one)
    monkeypatch.setattr(JsonReviewStore, "locked_review_ids", inspect_many)
    app, _, _, _ = _cross_build_inspection(accepted=True)
    assert any("Inbox comparison ·" in w.value for w in app.warning)
    assert not nested


def test_rebuild_earlier_instructions_by_file_and_retire_download(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_replan_returns import earlier_instructions

    store = JsonReviewStore(default_local_review_directory())
    states, book = earlier_instructions(store)
    ids = [s.review.review_id for s in states]
    files = _capture_downloads(monkeypatch, "Download replanned worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("earlier.zip", book.return_zip(), "application/zip"),
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.toggle(key="replan_returns").set_value(True).run()
    next(m for m in app.multiselect if m.label == "Earlier file and target build").set_value(
        [0, 1],
    ).run()
    second = next(m for m in app.multiselect if m.label.startswith("Fresh checks for file 2"))
    second.set_value(["AC-01"]).run()
    assert not app.exception and not files
    option, = [c for c in app.checkbox if c.label.startswith("Repeat instructions from file")]
    assert not option.value and "file 1" in option.label
    option.check().run()
    assert any("Check AC-02 then AC-01" in t.value for t in app.text)
    assert any("Optional question" in c.value and "Count 11" in c.value for c in app.code)
    assert not any("local-run-15" in c.value for c in app.code)
    assert not files
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    issued = files[-1]
    first, other = WorksheetArchive.read(issued()).sheets
    assert first.checks[0].extra.focus == "permission" and first.checks[1].scenarios
    assert not first.planned_ci and not other.checks[0].interaction
    assert not any(row.observation.result for row in first.checks)
    app.toggle(key="replan_unfinished").set_value(True).run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        issued()
    assert not any(c.value for c in app.checkbox if c.label.startswith("Repeat instructions"))


def test_compare_rerun_beside_closed_return_and_expire_private_selection():
    from tests.verification.test_assignment_progress import closed_assignment, decision_report

    store = JsonReviewStore(default_local_review_directory())
    state, issued, returned = closed_assignment(store, with_ci=True)
    returned = returned.replace(b"Observed a missing header", b"Private original result")
    original = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("one.json", returned, "application/json"),
    ]).run()
    assert not any("Revisit recorded acceptance" in t.value for t in app.warning)
    app.toggle(key="track_assignment_ci").set_value(True).run()

    def upload(label, outcome):
        picker = next(f for f in app.file_uploader if f.label == label)
        picker.set_value([("ci.json", decision_report(state, outcome), "application/json")]).run()
        assert not app.exception

    upload("Original assignment CI files", "passed")
    upload("Proposed assignment reruns", "failed")
    assert any("Revisit recorded acceptance" in t.value for t in app.warning)
    assert any("Conflicting proposed tests 1" in t.value for t in app.text)
    assert not any("Private original" in t.value or "private_shared" in t.value for t in app.text)
    picker = next(s for s in app.selectbox if s.label == "Compare a return with a saved decision")
    picker.select(picker.options[0]).run()
    assert any("Private original result" in t.value for t in app.text)
    upload("Proposed assignment reruns", "skipped")
    assert not any("Private original" in t.value or "Failures 1" in t.value for t in app.text)
    assert any("Skips 1" in t.value for t in app.text)
    upload("Proposed assignment reruns", "passed")
    assert not any("Skips 1" in t.value for t in app.text)
    assert not app.session_state["review_state"]
    assert {p: p.read_bytes() for p in original} == original


def test_assignment_progress_snapshot_matches_cli_expires_and_opens_only_local_checks(
    monkeypatch, tmp_path, capsys,
):
    from scopeproof_core.cli import main
    from tests.verification.test_assignment_progress import progress_inputs

    downloads = _capture_downloads(monkeypatch, "Download assignment progress")
    store = JsonReviewStore(default_local_review_directory())
    states, _, issued, returned = progress_inputs(store)
    original = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.toggle(key="progress_history").set_value(True).run()
    first = downloads[-1]
    old = first()
    path = tmp_path / "issued.zip"
    path.write_bytes(issued)
    assert main(["handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA",
                 "--track-worksheets", str(path)]) == 0
    assert old == capsys.readouterr().out
    app.file_uploader(key="handoff_sheets").set_value([
        ("one.json", returned, "application/json"),
    ]).run()
    with pytest.raises(DeferredExportUnavailable):
        first()
    app.file_uploader(key="prior_assignment_progress").set_value(
        ("earlier.json", old.encode(), "application/json"),
    ).run()
    assert not app.exception
    changes, = [d.value for d in app.dataframe if "Progress change" in d.value]
    assert len(changes) == 2
    assert not any(w in downloads[-1]() for w in ("Observed a missing", "private", "local-run-"))
    latest = downloads[-1]
    next(b for b in app.button if b.label == "Open changed requirement").click().run()
    assert not app.exception and app.session_state["review_state"] == next(iter(states.values()))
    assert app.session_state["selected_criterion"] == "AC-01"
    with pytest.raises(DeferredExportUnavailable):
        latest()
    assert {p: p.read_bytes() for p in original} == original


@pytest.mark.parametrize("empty", [False, True])
def test_open_exact_run_after_checking_a_local_zip_without_uploading_it(empty):
    from unittest.mock import patch

    from scopeproof_core.github.run_artifacts import inspect_run_artifacts
    from tests.github.test_selected_attempts import accepted_input, run_reader
    from tests.verification.test_candidate_reports import candidates

    state, raw = accepted_input()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    data = candidates(raw)
    if empty:
        manifest = json.loads(raw)
        manifest["runs"][0]["outcomes"] = {}
        raw = json.dumps(manifest).encode()
    calls = []
    transport = run_reader(state, data, calls)

    def check(*args, **kwargs):
        return inspect_run_artifacts(*args, **kwargs, transport=transport)

    app = load_details(new_app())
    with (
        patch("apps.web.review_handoff.inspect_run_artifacts", side_effect=check),
        patch("apps.web.ci_discovery.discover_runs") as automatic,
    ):
        _check_attempts(app, {"public-a": raw})
        assert not calls
        next(b for b in app.button if b.label == "Check cited run and artifacts").click().run()
        assert not app.exception and len(calls) == 4
        label = "No mapped result" if empty else "AC-01"
        assert any("Run 77" in t.value and label in t.value for t in app.text)
        picker = next(f for f in app.file_uploader if f.label == "Compare a local artifact ZIP")
        picker.set_value(("local.zip", data, "application/zip")).run()
        assert not app.exception and len(calls) == 4
        assert any("Matching live artifact IDs · 321" in t.value for t in app.text)
        assert any("AC-01 · ZIP SHA-256" in t.value for t in app.text)
        assert any("Candidate reports disagree" in w.value for w in app.warning)
        assert any("ZIP and original file disagree" in w.value for w in app.warning) != empty
        assert not any("PRIVATE logs" in str(d.value) for d in app.dataframe)
        app.text_input(key="triage_reviewer").set_value("Another reviewer").run()
        assert not any("Matching live artifact" in t.value for t in app.text)
        assert not any(b.label == "Open cited run in review" for b in app.button)
        next(b for b in app.button if b.label == "Check cited run and artifacts").click().run()
        next(b for b in app.button if b.label == "Open cited run in review").click().run()
        assert not app.exception and len(calls) == 8
        assert app.session_state["handoff_inspection"].manifests == (raw,)
        assert app.session_state["review_state"] == state
        assert app.selectbox(key="selected_criterion").value == "AC-01"
        if empty:
            assert any("reported result for every run" in e.value for e in app.caption)
            assert not any(b.label.startswith("Inspect later attempt") for b in app.button)
        else:
            assert any(b.label == "Inspect later attempt 2 · Run 77" for b in app.button)
        assert not any(w.label.startswith("I confirm the tested") for w in app.checkbox)
        automatic.assert_not_called()
        assert path.read_bytes() == before


@pytest.mark.parametrize("changed", [False, True])
def test_targeted_run_prefers_the_missing_attempt_and_rechecks_the_pr(changed):
    from unittest.mock import patch

    from scopeproof_core.github.run_artifacts import inspect_run_artifacts
    from tests.github.test_selected_attempts import accepted_input, run_reader

    state, raw = accepted_input()
    manifest = json.loads(raw)
    initial = manifest["runs"][0]
    manifest["runs"].append(dict(
        initial, run_id="later", source_url=initial["source_url"][:-1] + "3",
    ))
    raw = json.dumps(manifest).encode()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    original = path.read_bytes()
    calls = []
    transport = run_reader(state, b"fixture", calls, changed=changed)
    app = load_details(new_app())
    with patch("apps.web.review_handoff.inspect_run_artifacts", side_effect=lambda *a, **kw:
               inspect_run_artifacts(*a, **kw, transport=transport)):
        _check_attempts(app, {"public-a": raw})
        next(b for b in app.button if b.label == "Check cited run and artifacts").click().run()
        assert not app.exception and len(calls) == 4
        if changed:
            assert not app.session_state["source_authority_guard"].allows(state)
            assert not any(b.label == "Open cited run in review" for b in app.button)
        else:
            assert any("Missing attempt 2" in w.value for w in app.warning)
            next(b for b in app.button if b.label == "Open cited run in review").click().run()
            assert not app.exception and len(calls) == 4
            assert any(b.label == "Inspect missing attempt 2 · Run 77" for b in app.button)
            assert not any(b.label == "Inspect later attempt 4 · Run 77" for b in app.button)
        assert path.read_bytes() == original


def test_choose_rewrites_from_a_removed_requirement_and_expire_old_selection(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.verification.test_sheet_pack import split_args, split_requirements

    store = JsonReviewStore(default_local_review_directory())
    records = split_requirements(store)
    receipts = _capture_downloads(monkeypatch, "Download reassessment plan")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="handoff_reassess").set_value(True).run()
    app.toggle(key="reassessment_pack").set_value(True).run()
    next(m for m in app.multiselect if m.label == "Comparisons to assign").set_value([0]).run()
    app.text_input(key="reassessment_reviewer").set_value("QA").run()
    next(m for m in app.multiselect if m.label == "Earlier decisions to trace in split").set_value(
        ["AC-01"]
    ).run()
    label = "Rewritten checks in split for AC-01"
    targets = next(m for m in app.multiselect if m.label == label)
    assert not targets.value and not receipts
    assert "Shared words" in targets.options[0]
    targets.set_value(["AC-03", "AC-04"]).run()
    assert not app.exception
    assert any("Invoice totals include tax" in t.value for t in app.text)
    assert any("AC-04" in t.value and "sales tax" in t.value for t in app.text)
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    assert not app.exception and main(split_args(store)) == 0
    reader = receipts[-1]
    assert json.loads(reader()) == json.loads(capsys.readouterr().out)
    next(m for m in app.multiselect if m.label == label).set_value(["AC-03"]).run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        reader()
    assert all(store.load(k) == v for k, v in records.items())


def test_review_a_split_after_a_decision_and_open_the_unanswered_target(monkeypatch):
    from tests.verification.test_assignment_progress import split_progress

    store = JsonReviewStore(default_local_review_directory())
    records, plan, issued, answer = split_progress(store)
    receipts = _capture_downloads(monkeypatch, "Download assignment progress")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(("i.zip", issued, "application/zip")).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("a.json", answer, "application/json"),
    ]).run()
    raw = plan.model_dump_json().encode()
    app.file_uploader(key="trace_reassessment").set_value(("p.json", raw, "application/json")).run()
    assert not app.exception
    grid, = [d.value for d in app.dataframe if "Earlier decision" in d.value]
    assert grid["Target check"].tolist() == ["AC-03", "AC-04"]
    assert grid["Returned work"].tolist() == ["Observation supplied", "Missing"]
    assert grid["Current decision"].tolist() == ["accepted exception", "—"]
    assert not any("Private new rationale" in t.value for t in app.text)
    app.toggle(key="progress_history").set_value(True).run()
    reader = receipts[-1]
    assert json.loads(reader())["reassessment"]["plan_sha256"] == plan.preview_sha256
    app.file_uploader(key="trace_reassessment").set_value(None).run()
    assert not any("Earlier decision" in d.value for d in app.dataframe)
    with pytest.raises(DeferredExportUnavailable):
        reader()
    app.file_uploader(key="trace_reassessment").set_value(("p.json", raw, "application/json")).run()
    next(b for b in app.button if b.label == "Inspect linked target").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "split"
    assert app.session_state["selected_criterion"] == "AC-04"
    assert all(store.load(k) == v for k, v in records.items())


def test_inspect_unassigned_titles_before_issuing_a_rule(monkeypatch):
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive
    from tests.verification.test_rule_pairs import paired_rules, rule_reports

    store = JsonReviewStore(default_local_review_directory())
    ids, _ = paired_rules(store)
    downloads = _capture_downloads(monkeypatch, "Download rule worksheets")
    app, select = _selected_rule(ids, 1)
    assert not app.exception
    assert any("full check" in t.value for t in app.caption)
    next(t for t in app.toggle if t.label == "Look for tests for this rule").set_value(True).run()
    upload = next(f for f in app.file_uploader if f.label == "JUnit reports for this rule")
    upload.set_value(("cases.zip", rule_reports(), "application/zip")).run()
    assert not app.exception
    rows, = [d.value for d in app.dataframe if "Opposing results" in d.value]
    assert rows["Opposing results"].tolist() == ["2", "2", "2"]
    assert rows["Zero assertions"].tolist() == ["2", "2", ""]
    select("Inspect report member", 2)
    assert any("testManagersExport" in t.value for t in app.text)
    assist = next(t for t in app.toggle if t.label == "Suggest other test names locally")
    assist.set_value(True).run()
    prompt, = [c.value for c in app.code if "alternative identifiers" in c.value]
    assert "Only managers may export." in prompt and "testManagers" not in prompt
    reply = json.dumps({
        "context": json.loads(prompt.splitlines()[-1])["context"],
        "names": [{"quote": "Only managers may export.", "term": "supervisor_download"}],
    })
    names = next(t for t in app.text_area if t.label == "Suggested rule names (JSON)")
    names.set_value(reply).run()
    assert not app.exception and not downloads
    rows, = [d.value for d in app.dataframe if "Opposing results" in d.value]
    assert rows["Skipped"].tolist() == ["3", "3", "3"]
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    read = downloads[-1]
    sheet, = WorksheetArchive.read(read(), issued_only=True).sheets
    assert not sheet.checks[0].scenarios and "supervisor" not in sheet.export()
    app.session_state["source_authority_guard"].block(store.load(ids[1]))
    app.run()
    assert not app.exception
    assert not any(t.label == "Build for this rule" for t in app.selectbox)
    assert any(t.label == "Other sentence" for t in app.selectbox)
    with pytest.raises(DeferredExportUnavailable):
        read()
    assert all(not store.load(k).bundle.resolutions for k in ids)


def test_plan_unassigned_issue_work_and_expire_on_a_new_return(monkeypatch, capsys, tmp_path):
    from scopeproof_core.cli import main
    from scopeproof_core.verification.sheet_pack import sheet_plan
    from tests.verification.test_issue_assignments import partial_issue
    from tests.verification.test_session import filled_sheet

    store = JsonReviewStore(default_local_review_directory())
    states, issued, answer = partial_issue(store)
    original, reply = tmp_path / "issued.zip", tmp_path / "one.json"
    original.write_bytes(issued)
    reply.write_bytes(answer)
    args = ["handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA",
            "--issue-assignments", "--received", str(reply)]
    assert main([*args, "--track-worksheets", str(original)]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    plan = [*args, "--plan-checks", "--from-assignment", str(original), "--choose", "b", "AC-01"]
    assert main(plan) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    target = tmp_path / "new.zip"
    assert main([*plan, "--sheet-zip", pin, "--output", str(target)]) == 0
    downloads = _capture_downloads(monkeypatch, "Download unassigned worksheets")
    summaries = _capture_downloads(monkeypatch, "Download issue assignments")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(("i.zip", issued, "application/zip")).run()
    first = ("one.json", answer, "application/json")
    app.file_uploader(key="handoff_sheets").set_value([first]).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.toggle(key="issue_assignments").set_value(True).run()
    assert not app.exception and not downloads
    read = summaries[-1]
    assert json.loads(read()) == snapshot
    grid, = [d.value for d in app.dataframe if "In this assignment" in d.value]
    assert len(grid) == 6 and "Private new reason" not in str(grid)
    assert any("0 still open" in t.value for t in app.text)
    assert any("3 open checks outside" in t.value for t in app.text)
    menu = next(m for m in app.multiselect if m.label == "Unassigned checks to prepare")
    assert not menu.value
    menu.set_value([("b", "AC-01")]).run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    prior = downloads[-1]
    assert prior() == target.read_bytes()
    different = sheet_plan(states, "QA", [("b", "AC-01")])
    extra = filled_sheet(different.sheets[0].sheet.export())
    app.file_uploader(key="handoff_sheets").set_value([
        first, ("two.json", extra, "application/json"),
    ]).run()
    assert not app.exception
    for download in (read, prior):
        with pytest.raises(DeferredExportUnavailable):
            download()
    assert not next(m for m in app.multiselect if m.label == "Unassigned checks to prepare").value
    pick = next(s for s in app.selectbox if s.label == "Shared issue check to open")
    pick.set_value(("b", "AC-03")).run()
    next(b for b in app.button if b.label == "Inspect saved issue check").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "b"
    assert app.session_state["selected_criterion"] == "AC-03"
    assert all(store.load(k) == v for k, v in states.items())


def test_reconcile_a_second_issue_assignment_without_duplicating_checks(monkeypatch):
    from scopeproof_core.verification.sheet_pack import sheet_plan
    from tests.verification.test_issue_assignments import partial_issue
    from tests.verification.test_session import filled_sheet

    store = JsonReviewStore(default_local_review_directory())
    states, issued, first = partial_issue(store)
    second = sheet_plan(states, "QA", [("b", "AC-01")])
    extra = ("two.zip", second.archive(second.preview_sha256), "application/zip")
    answer = filled_sheet(second.sheets[0].sheet.export())
    overlaps = sheet_plan(states, "QA", [("b", "AC-01"), ("b", "AC-03")])
    third = ("three.zip", overlaps.archive(overlaps.preview_sha256), "application/zip")
    snapshots = _capture_downloads(monkeypatch, "Download issue assignments")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("one.zip", issued, "application/zip"),
    ).run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("b.json", answer, "application/json"), ("first.json", first, "application/json"),
    ]).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.toggle(key="issue_assignments").set_value(True).run()

    def upload(batches):
        uploader = next(f for f in app.file_uploader if f.label == "Other issued worksheet ZIPs")
        uploader.set_value(batches).run()
        assert not app.exception

    upload([extra])
    prior = snapshots[-1]
    check = json.loads(prior())["issues"][0]["rules"][1]["checks"][1]
    assert check["zip_numbers"] == [2] and check["response"] == "Observation supplied"
    assert len(next(m for m in app.multiselect if m.label == "Unassigned checks to prepare")
               .options) == 2
    upload([extra, third])
    with pytest.raises(DeferredExportUnavailable):
        prior()
    assert any("Multiple ZIPs" in w.value for w in app.warning)
    grid, = [d.value for d in app.dataframe if "In this assignment" in d.value]
    overlap = grid[grid["In this assignment"] == "Overlapping ZIPs"].iloc[0]
    assert overlap["ZIPs"] == "2, 3" and overlap["Response"] == "—"
    upload([extra, extra])
    assert any("distinct assignment ZIP" in w.value for w in app.warning)
    assert not any(m.label == "Unassigned checks to prepare" for m in app.multiselect)


def test_inspect_titles_for_blank_checks_without_changing_plan(monkeypatch, capsys):
    from scopeproof_core.cli import main
    from tests.verification.test_rule_pairs import rule_reports, title_builds

    store = JsonReviewStore(default_local_review_directory())
    args = title_builds(store)
    records = {k: store.load(k) for k in ("first", "second")}
    plans = _capture_downloads(monkeypatch, "Download worksheet plan")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("Private QA").run()
    for n, cid in enumerate(("AC-01", "AC-02")):
        picks = [m for m in app.multiselect if m.label.startswith("Checks for worksheet")]
        picks[n].set_value([cid]).run()
    option = next(t for t in app.toggle if t.label == "Find tests for selected checks")
    option.set_value(True).run()
    upload = next(f for f in app.file_uploader if f.label == "JUnit ZIP for selected checks")
    upload.set_value(("test.zip", rule_reports(), "application/zip")).run()
    assert not app.exception
    table, = [d.value for d in app.dataframe if "Shared title members" in d.value]
    assert table["Shared title members"].tolist() == ["2, 3, 4", "", "2, 3, 4"]
    assert any("multiple checks" in w.value for w in app.warning)
    assert not plans
    pick = next(s for s in app.selectbox if s.label == "Planned sentence to inspect")
    assert pick.value is None
    pick.set_value(1).run()
    assert any("No matching supported titles" in t.value for t in app.info)
    next(t for t in app.text_input if t.label == "Search by test name").set_value(
        "supervisor_download",
    ).run()
    rows, = [d.value for d in app.dataframe if "Opposing results" in d.value]
    assert rows["Skipped"].tolist() == ["3", "3", "3"]
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    read = plans[-1]
    assert main(args) == 0
    assert json.loads(read()) == json.loads(capsys.readouterr().out)
    app.text_input(key="pack_reviewer").set_value("Other reviewer").run()
    assert not app.exception and not any("Shared title members" in d.value for d in app.dataframe)
    with pytest.raises(DeferredExportUnavailable):
        read()
    assert all(store.load(k) == state for k, state in records.items())


def test_revisit_a_report_claiming_execution_for_a_skipped_job():
    from unittest.mock import patch

    from scopeproof_core.github.job_citations import inspect_cited_jobs
    from tests.github.test_selected_attempts import job_reader, saved_job_reports

    state, raw = saved_job_reports()
    record = JsonReviewStore(default_local_review_directory()).save(state)
    before = record.read_bytes()
    calls = []
    transport = job_reader(state, calls)
    app = load_details(new_app())
    with patch("apps.web.review_handoff.inspect_cited_jobs", side_effect=lambda *a, **kw:
               inspect_cited_jobs(*a, **kw, transport=transport)):
        _check_attempts(app, {"public-a": raw})
        assert not calls
        next(b for b in app.button if b.label == "Check job citations").click().run()
        assert not app.exception and len(calls) == 4
        assert any("Skipped job 42" in w.value and "AC-01" in w.value for w in app.warning)
        table, = [d.value for d in app.dataframe if "Job citation" in d.value]
        assert table["Job citation"].tolist() == [
            "Skipped job reports execution", "Skipped job", "Not listed",
        ]
        assert "PRIVATE" not in str(table) and "category_filter" not in str(table)
        app.text_input(key="triage_reviewer").set_value("New reviewer").run()
        assert not any("Job citation" in d.value for d in app.dataframe)
        next(b for b in app.button if b.label == "Check job citations").click().run()
        next(b for b in app.button if b.label == "Inspect disputed execution").click().run()
        assert not app.exception and len(calls) == 8
        assert any("Skipped job 42" in w.value for w in app.warning)
        assert "Skipped job 42" in app.session_state["handoff_inspection"].reminder("AC-01")
        assert not app.session_state["handoff_inspection"].reminder("AC-02")
        assert app.session_state["selected_criterion"] == "AC-01"
        assert app.session_state["handoff_inspection"].manifests == (raw,)
        assert app.session_state["review_state"] == state
        assert record.read_bytes() == before


def test_select_an_offline_build_pair_and_expire_the_download(monkeypatch, tmp_path, capsys):
    from scopeproof_core.cli import main
    from tests.storage.test_handoff_files import comparison_inputs

    left, right, first, second, _ = comparison_inputs(tmp_path / "source")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(left)
    b.write_bytes(right)
    downloads = _capture_downloads(monkeypatch, "Download build inspection")
    app = new_app()
    app.toggle(key="compare_handoff_files").set_value(True).run()
    app.file_uploader(key="handoff_file_a").set_value(("a.json", left, "application/json")).run()
    app.file_uploader(key="handoff_file_b").set_value(("b.json", right, "application/json")).run()
    assert not downloads and not app.exception
    picker = next(s for s in app.selectbox if s.label == "Inspect builds for the same PR")
    assert any(first in o and second in o for o in picker.options)
    picker.set_value((first, second)).run()
    assert not app.exception and not app.session_state["review_state"]
    assert any("A · AC-01 · accepted" in t.value for t in app.text)
    assert any("B · AC-01 · No decision" in t.value for t in app.text)
    assert any("B · 2 without decisions" in t.value for t in app.text)
    assert main(["compare-handoffs", str(a), str(b), "--inspect-builds", first, second]) == 0
    read = downloads[-1]
    assert read() == capsys.readouterr().out
    app.file_uploader(key="handoff_file_b").set_value(("b.json", left, "application/json")).run()
    assert not app.exception and not any("B · 2 without decisions" in t.value for t in app.text)
    with pytest.raises(DeferredExportUnavailable):
        read()


def test_choose_a_local_assistant_pair_for_one_worksheet(monkeypatch, tmp_path, capsys):
    from scopeproof_core.cli import main
    from tests.verification.test_sheet_pack import paired_plan, worksheet_pair_reply

    store = JsonReviewStore(default_local_review_directory())
    records, manual = paired_plan(store)
    key, _ = records
    downloads = _capture_downloads(monkeypatch, "Download blank worksheets")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="plan_sheets").set_value(True).run()
    app.text_input(key="pack_reviewer").set_value("Private QA").run()
    for i, ids in enumerate((["AC-03", "AC-01"], ["AC-01"])):
        picks = [m for m in app.multiselect if m.label.startswith("Checks for worksheet")]
        picks[i].set_value(ids).run()
    next(t for t in app.toggle if t.label == "Check requirements together").set_value(True).run()
    next(t for t in app.toggle if t.label == f"Consider local AI pairs for {key}").set_value(
        True,
    ).run()
    assert main([*manual[:-5], "--pair-request", key]) == 0
    prompt = capsys.readouterr().out.strip()
    assert any(c.value == prompt for c in app.code)
    reply = worksheet_pair_reply(prompt)
    field = next(t for t in app.text_area if t.label == f"Suggested pairs for {key} (JSON)")
    field.set_value(reply).run()
    assert not app.exception and not downloads
    option = next(s for s in app.selectbox if s.label == f"Suggested interaction for {key}")
    assert option.value is None
    option.set_value(1).run()
    assert any("reverse the order" in t.value for t in app.text)
    assert not any(c.label.startswith("Include the selected wording") for c in app.checkbox)
    next(c for c in app.checkbox if c.label == f"Add this interaction to {key}").check().run()
    consent = next(c for c in app.checkbox if c.label.startswith("Include the selected wording"))
    consent.check().run()
    read = downloads[-1]
    assert main(manual) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    path = tmp_path / "manual.zip"
    assert main([*manual, "--sheet-zip", pin, "--output", str(path)]) == 0
    assert read() == path.read_bytes()
    app.text_area(key=field.key).set_value(reply.replace('"order"', '"exception"')).run()
    assert not app.exception
    assert next(s for s in app.selectbox if s.label == f"Suggested interaction for {key}").value \
        is None
    with pytest.raises(DeferredExportUnavailable):
        read()
    assert all(store.load(k) == s for k, s in records.items())


def test_trace_an_unnumbered_job_from_an_accepted_review():
    from unittest.mock import patch

    from scopeproof_core.github.job_citations import trace_job
    from tests.github.test_selected_attempts import direct_job_reader, plain_job

    state, raw = plain_job()
    path = JsonReviewStore(default_local_review_directory()).save(state)
    before = path.read_bytes()
    calls = []
    app = load_details(new_app())
    with patch("apps.web.review_handoff.trace_job", side_effect=lambda *a, **kw:
               trace_job(*a, **kw, transport=direct_job_reader(state, calls))):
        app.multiselect(key="handoff_ids").set_value(["public-a"]).run()
        app.toggle(key="batch_ci_review").set_value(True).run()
        app.file_uploader(key="triage_ci_inputs").set_value([
            ("ci.json", raw, "application/json"),
        ]).run()
        assert not calls and not app.exception
        next(b for b in app.button if b.label == "Look up job attempt").click().run()
        assert not app.exception and len(calls) == 4
        assert any("Job 42 · Attempt 2" in t.value and "3 later attempts" in t.value
                   for t in app.text)
        assert any("Skipped job 42" in w.value and "AC-01" in w.value for w in app.warning)
        app.text_input(key="triage_reviewer").set_value("QA").run()
        assert not any("Job 42 · Attempt 2" in t.value for t in app.text)
        next(b for b in app.button if b.label == "Look up job attempt").click().run()
        next(b for b in app.button if b.label == "Inspect job report").click().run()
        assert not app.exception and len(calls) == 8
        assert app.session_state["selected_criterion"] == "AC-01"
        assert app.session_state["handoff_inspection"].manifests == (raw,)
        assert any("Skipped job 42" in w.value for w in app.warning)
        assert app.session_state["review_state"] == state
        assert before == path.read_bytes()


def test_revisit_cross_zip_failure_and_expire_when_the_proposal_changes(
    monkeypatch, capsys, tmp_path,
):
    from scopeproof_core.cli import main
    from tests.verification.test_issue_assignments import split_ci_args, split_ci_assignments

    store = JsonReviewStore(default_local_review_directory())
    states, files = split_ci_assignments(store)
    first, second, original_b, original_a, proposed = files
    downloads = _capture_downloads(monkeypatch, "Download issue assignments")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("one.zip", first, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.toggle(key="issue_assignments").set_value(True).run()
    picker = next(f for f in app.file_uploader if f.label == "Other issued worksheet ZIPs")
    picker.set_value([("two.zip", second, "application/zip")]).run()
    app.toggle(key="track_assignment_ci").set_value(True).run()

    def reports(label, data):
        upload = next(f for f in app.file_uploader if f.label == label)
        files = [(f"ci-{n}.json", x, "application/json") for n, x in enumerate(data)]
        upload.set_value(files).run()
        assert not app.exception

    reports("Original assignment CI files", [original_b, original_a])
    reports("Proposed assignment reruns", [proposed])
    assert any("Opposing results across builds" in w.value for w in app.warning)
    table, = [d.value for d in app.dataframe if "In this assignment" in d.value]
    row = table[(table["ZIPs"] == "2") & (table["Check"] == "AC-01")].iloc[0]
    assert "Failure" in row["CI follow-up"]
    assert any("Revisit saved decision" in s for s in table["CI follow-up"])
    read = downloads[-1]
    assert main(split_ci_args(store, states, files, tmp_path)) == 0
    assert read() == capsys.readouterr().out
    reports("Proposed assignment reruns", [proposed.replace(b"failed", b"skipped")])
    assert not any("Opposing results across builds" in w.value for w in app.warning)
    with pytest.raises(DeferredExportUnavailable):
        read()
    assert all(store.load(k) == s for k, s in states.items())


def _open_rerun_queue(ids, issued, originals, proposed, *, second=None):
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(ids).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    if second:
        app.toggle(key="issue_assignments").set_value(True).run()
        picker = next(f for f in app.file_uploader if f.label == "Other issued worksheet ZIPs")
        picker.set_value([("also.zip", second, "application/zip")]).run()
    app.toggle(key="track_assignment_ci").set_value(True).run()
    for label, reports in (
        ("Original assignment CI files", originals), ("Proposed assignment reruns", [proposed]),
    ):
        upload = next(f for f in app.file_uploader if f.label == label)
        items = [(f"ci-{i}.json", raw, "application/json") for i, raw in enumerate(reports)]
        upload.set_value(items).run()
    assert not app.exception
    return app


def test_inspect_assigned_inputs_after_a_proposal_without_attaching_it():
    from tests.verification.test_issue_assignments import split_ci_assignments

    store = JsonReviewStore(default_local_review_directory())
    states, files = split_ci_assignments(store)
    first, second, original_b, original_a, proposed = files
    app = _open_rerun_queue(list(states), first, [original_b, original_a], proposed, second=second)
    selector = next(s for s in app.selectbox if s.label == "Assigned CI to revisit")
    assert len(selector.options) == 2 and selector.value is None
    selector.set_value(("b", "AC-01")).run()
    next(b for b in app.button if b.label == "Open original assignment CI").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "b"
    opened = app.session_state["handoff_inspection"]
    assert opened.manifests == (original_b,) and opened.reviewer == "QA"
    assert "Failure" in opened.reminder("AC-01") and not opened.reminder("AC-03")
    assert any("Opposing results across builds" in w.value and "ZIP 2" in w.value
               for w in app.warning)
    app.text_area(key="resolution_note").set_value("Check both original jobs").run()
    peer = states["a"]
    peer.review.tool_version = peer.bundle.review.tool_version = "updated-source"
    store.save(peer)
    app.run()
    assert not app.exception and any("Inbox comparison expired" in w.value for w in app.warning)
    assert "Failure" not in app.session_state["handoff_inspection"].reminder("AC-01")
    assert app.text_area(key="resolution_note").value == "Check both original jobs"
    assert store.load("b") == states["b"]


def test_review_original_ci_for_a_closed_assignment_after_a_failed_rerun():
    from tests.verification.test_assignment_progress import closed_assignment, decision_report

    store = JsonReviewStore(default_local_review_directory())
    state, issued, _ = closed_assignment(store, with_ci=True)
    key = state.review.review_id
    original, proposed = (decision_report(state, x) for x in ("passed", "failed"))
    app = _open_rerun_queue([key], issued, [original], proposed)
    selector = next(s for s in app.selectbox if s.label == "Assigned CI to revisit")
    selector.set_value((key, "AC-01")).run()
    next(b for b in app.button if b.label == "Open original assignment CI").click().run()
    assert not app.exception and app.session_state["handoff_inspection"].manifests == (original,)
    app.button(key="add_final_acceptance_note").click().run()
    app.text_area(key="final_acceptance_note").set_value("Recheck the failed position").run()
    assert any("Revisit recorded acceptance" in w.value and "Proposed file 1" in w.value
               for w in app.warning)
    next(b for b in app.button if b.label == "Use different CI inputs").click().run()
    assert app.text_area(key="final_acceptance_note").value == "Recheck the failed position"
    assert store.load(key) == state and state.review.final_acceptance


def test_same_build_disagreement_follows_only_the_selected_review_and_expires():
    from tests.storage.test_ci_queue import same_build_reports

    records, first, other = same_build_reports()
    store = JsonReviewStore(default_local_review_directory())
    for state in records.values():
        store.save(state)
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(records)).run()
    app.toggle(key="batch_ci_review").set_value(True).run()
    app.file_uploader(key="triage_ci_inputs").set_value([
        ("one.json", first, "application/json"), ("two.json", other, "application/json"),
    ]).run()
    for n, key in enumerate(records, 1):
        next(s for s in app.selectbox if s.label == f"Review for file {n}").set_value(key).run()
    assert not app.exception and any("on the same build" in w.value for w in app.warning)
    assert not any("across builds" in w.value for w in app.warning)
    next(b for b in app.button if b.label == "Inspect shared CI citation").click().run()
    assert not app.exception and app.session_state["handoff_inspection"].manifests == (first,)
    assert any("Inbox comparison · AC-01" in w.value and "on the same build" in w.value
               for w in app.warning)
    assert all(store.load(k) == v for k, v in records.items())
    peer = records["b"]
    peer.review.tool_version = peer.bundle.review.tool_version = "peer-changed"
    store.save(peer)
    app.run()
    assert any("Inbox comparison expired" in w.value for w in app.warning)
    assert not any("Inbox comparison ·" in w.value for w in app.warning)
    assert store.load("a") == records["a"]


def test_search_one_zip_before_issuing_sheets_and_open_only_original_accepted_ci():
    from tests.storage.test_ci_queue import inbox_candidate

    states, files, payload = inbox_candidate()
    store = JsonReviewStore(default_local_review_directory())
    for state in states.values():
        store.save(state)
    app = load_details(new_app())
    _check_attempts(app, files)
    upload = next(u for u in app.file_uploader if u.label == "Search one ZIP across reviews")
    upload.set_value(("local.zip", payload, "application/zip")).run()
    assert not app.exception and any("multiple reviews" in w.value for w in app.warning)
    assert any("Later rerun · Run 77 · Attempt 2 · Job 912" in t.value for t in app.text)
    assert any("disagree at test positions 1" in w.value for w in app.warning)
    assert not any(b.label.startswith("Inspect review 1 ·") for b in app.button)
    changed = ("invalid.zip", b"invalid", "application/zip")
    app.file_uploader(key=upload.key).set_value(changed).run()
    assert not any(b.label == "Inspect original CI for this ZIP match" for b in app.button)
    app.file_uploader(key=upload.key).set_value(("local.zip", payload, "application/zip")).run()
    next(b for b in app.button if b.label == "Inspect original CI for this ZIP match").click().run()
    assert not app.exception
    inspection = app.session_state["handoff_inspection"]
    assert inspection.manifests == (files["first"],)
    assert app.session_state["reopened_review_id"] == "first"
    app.button(key="add_final_acceptance_note").click().run()
    assert any("Candidate ZIP" in w.value and "AC-01" in w.value and "disagree" in w.value
               for w in app.warning)
    assert not any("private-rerun" in t.value for t in app.text)
    assert all(store.load(k) == s for k, s in states.items())


@pytest.mark.parametrize("kind", ["Later rerun", "Missing attempt", "Parallel job"])
def test_prepare_one_inbox_zip_report_without_reupload_and_retire_confirmation(monkeypatch, kind):
    from scopeproof_core.reviews.ci_continuation import load_ci_continuation
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label
    from tests.storage.test_ci_queue import inbox_candidate

    states, files, payload = inbox_candidate(kind)
    store = JsonReviewStore(default_local_review_directory())
    for state in states.values():
        store.save(state)
    downloads = _capture_downloads(monkeypatch, "Download CI comparison file")
    app = load_details(new_app())
    _check_attempts(app, files)
    upload = next(u for u in app.file_uploader if u.label == "Search one ZIP across reviews")
    upload.set_value(("local.zip", payload, "application/zip")).run()
    label = "Prepare selected ZIP report"
    picker = _by_label(app.selectbox, "Report to prepare from this ZIP")
    assert picker.value is None and len(picker.options) == 1
    assert _by_label(app.button, label).disabled
    picker.set_value(1).run()
    _by_label(app.button, label).click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "first"
    title = {"Later rerun": "New rerun", "Missing attempt": "Missing attempt",
             "Parallel job": "Parallel job"}[kind]
    assert not any(u.label == f"{title} results" for u in app.file_uploader)
    inspection = app.session_state["handoff_inspection"]
    assert inspection.recovery.lead.kind == kind
    assert inspection.manifests == (files["first"],) and inspection.recovery.lead.member == 1
    assert not _by_label(app.checkbox, _CONFIRM).value and not downloads
    expected = _by_label(app.text_input, f"{title} expected ZIP SHA-256")
    expected.set_value("0" * 64).run()
    assert not any(c.label == _CONFIRM for c in app.checkbox)
    app.text_input(key=expected.key).set_value(inspection.recovery.archive_sha256).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    read = downloads[-1]
    comparison = load_ci_continuation(states["first"].bundle, read().encode())
    assert comparison.previous_payload == files["first"]
    expected_runs = ["initial", "private-rerun"]
    if kind == "Missing attempt":
        expected_runs.append("last")
    assert [r.run_id for r in comparison.current_manifest.runs] == expected_runs
    assert next(iter(comparison.test_changes())).current.status == "unknown"
    _by_label(app.toggle, "Recover attempts from this inbox report").set_value(False).run()
    assert not app.exception
    with pytest.raises(DeferredExportUnavailable):
        read()
    assert all(store.load(k) == s for k, s in states.items())


def test_prepare_unbound_xml_from_inbox_requires_an_independent_source(monkeypatch):
    from scopeproof_core.reviews.ci_continuation import load_ci_continuation
    from tests.apps.test_ci_preparation import _CONFIRM, _by_label, _source_preview
    from tests.storage.test_ci_queue import inbox_candidate

    states, files, payload = inbox_candidate()
    store = JsonReviewStore(default_local_review_directory())
    for state in states.values():
        store.save(state)
    downloads = _capture_downloads(monkeypatch, "Download CI comparison file")
    app = load_details(new_app())
    _check_attempts(app, files)
    upload = _by_label(app.file_uploader, "Search one ZIP across reviews")
    upload.set_value(("mixed.zip", payload, "application/zip")).run()
    choice = _by_label(app.selectbox, "JUnit report to check")
    assert choice.value is None and len(choice.options) == 1
    choice.set_value(2).run()
    _by_label(app.button, "Provide source for selected JUnit").click().run()
    assert not app.exception and app.session_state["reopened_review_id"] == "first"
    selected = app.session_state["handoff_inspection"].recovery
    assert selected.lead is None and selected.member == 2
    assert not _by_label(app.text_input, "New rerun tested commit").value
    assert not _by_label(app.text_input, "New rerun run ID").value
    assert not any(u.label == "New rerun results" for u in app.file_uploader)
    assert not downloads and not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    _by_label(app.checkbox, "Use GitHub job summary for new rerun").check().run()
    review = states["first"].review
    summary = (
        f"PR head tested · {review.head_sha}\n"
        f"Attempt · https://github.com/{review.repository}/actions/runs/77/attempts/2\n"
        f"ZIP SHA-256 · {selected.archive_sha256}\nArtifact ID · 81\n"
        f"JUnit XML SHA-256 · {selected.report_sha256}"
    )

    def paste(text):
        _by_label(app.text_area, "New rerun job summary").set_value(text).run()
        assert not app.exception

    for wrong in (selected.report_sha256, review.head_sha, selected.archive_sha256):
        paste(summary.replace(wrong, "0" * len(wrong)))
        assert app.error and not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    paste(summary)
    row = _source_preview(app).loc["77/attempts/2"]
    assert row["Job summary XML"] == "Original XML matches"
    assert row["Report SHA-256"] == selected.report_sha256
    assert not downloads and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    read = downloads[-1]
    comparison = load_ci_continuation(states["first"].bundle, read().encode())
    assert comparison.previous_payload == files["first"]
    assert [r.run_id for r in comparison.current_manifest.runs] == ["initial", "77/attempts/2"]
    paste(summary.replace(selected.report_sha256, "f" * 64))
    with pytest.raises(DeferredExportUnavailable):
        read()
    _by_label(app.checkbox, "Prepare opaque IDs for new rerun").check().run()
    assert not app.exception
    receipt, = [json.loads(c.value) for c in app.code if '"original_xml_sha256"' in c.value]
    assert receipt["original_xml_sha256"] == selected.report_sha256
    assert receipt["archive_sha256"] == selected.archive_sha256
    assert receipt["opaque_ids"] and receipt["report_sha256"] != selected.report_sha256
    assert not any(c.label.startswith(_CONFIRM) and c.value for c in app.checkbox)
    assert all(store.load(k) == s for k, s in states.items())


def test_private_return_comparison_expires_and_never_stages_an_answer(
    monkeypatch, tmp_path, capsys,
):
    from scopeproof_core.cli import main
    from tests.verification.test_assignment_progress import revised_responses

    store = JsonReviewStore(default_local_review_directory())
    states, issued, old, new, _ = revised_responses(store)
    downloads = _capture_downloads(monkeypatch, "Download response changes")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(states)).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_sheets").set_value([("new.json", new, "application/json")]).run()
    app.toggle(key="compare_responses").set_value(True).run()
    picker = next(u for u in app.file_uploader if u.label == "Earlier response files")
    picker.set_value([("old.json", old, "application/json")]).run()
    assert not app.exception and any("Revisit decision" in w.value for w in app.warning)
    assert not any("Private opposite result" in c.value for c in app.code)
    args = ["handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA"]
    for option, raw in (("--track-worksheets", issued), ("--received", new),
                        ("--earlier-response", old)):
        path = tmp_path / option[2:]
        path.write_bytes(raw)
        args.extend([option, str(path)])
    assert main(args) == 0
    assert downloads[-1]() == capsys.readouterr().out
    next(t for t in app.toggle if t.label == "Show changed values privately").set_value(True).run()
    assert any("Private opposite result" in c.value for c in app.code)
    read = downloads[-1]
    assert "Private opposite result" not in read()
    altered = new.replace(b"Private opposite result", b"Other private result")
    app.file_uploader(key="handoff_sheets").set_value(
        [("new.json", altered, "application/json")],
    ).run()
    assert not any("Other private result" in c.value for c in app.code)
    with pytest.raises(DeferredExportUnavailable):
        read()
    next(b for b in app.button if b.label == "Open affected decision").click().run()
    assert not app.exception and app.session_state["selected_criterion"] == "AC-03"
    assert "handoff_return" not in app.session_state
    assert all(store.load(k) == s for k, s in states.items())


def test_follow_changed_response_to_the_linked_observation_and_retire_private_values(monkeypatch):
    from tests.verification.test_assignment_progress import closed_assignment

    store = JsonReviewStore(default_local_review_directory())
    state, issued, returned = closed_assignment(store)
    original = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    earlier = json.loads(returned)
    earlier["checks"][0]["observation"].update(
        result="Private original result", environment="Old private lab",
        scenario="Old private steps",
    )
    latest = json.loads(returned)
    latest["checks"][0]["observation"].update(scenario="New private steps", limitations="")
    downloads = _capture_downloads(monkeypatch, "Download response changes")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value([state.review.review_id]).run()
    app.toggle(key="track_worksheets").set_value(True).run()
    app.file_uploader(key="issued_worksheets").set_value(
        ("issued.zip", issued, "application/zip"),
    ).run()
    app.text_input(key="handoff_reviewer").set_value("QA").run()
    app.file_uploader(key="handoff_sheets").set_value([
        ("new.json", json.dumps(latest).encode(), "application/json"),
    ]).run()
    app.toggle(key="compare_responses").set_value(True).run()
    picker = next(u for u in app.file_uploader if u.label == "Earlier response files")
    picker.set_value([("old.json", json.dumps(earlier).encode(), "application/json")]).run()
    assert not app.exception
    text = downloads[-1]()
    assert not any(s in text.lower() for s in ("private", "missing header", "one sample"))
    row, = json.loads(text)["changes"]
    assert row["matches_saved"] == {
        "scenario": "Neither", "result": "Earlier only", "environment": "Latest only",
        "limitations": "Earlier only",
    }
    next(t for t in app.toggle if t.label == "Show changed values privately").set_value(True).run()
    assert any("Old private lab" in c.value for c in app.code)
    assert any("Private original result" in c.value for c in app.code)
    next(b for b in app.button if b.label == "Open affected decision").click().run()
    assert not app.exception and app.session_state["review_state"] == state
    assert not any("private steps" in c.value or "private lab" in c.value for c in app.code)
    assert any("AC-01" in w.value and "Earlier only" in w.value and "result" in w.value
               and "Neither" in w.value for w in app.warning)
    assert "handoff_return" not in app.session_state
    assert "private steps" not in repr(app.session_state["response_notice"])
    latest["checks"][0]["observation"]["scenario"] = "Another private correction"
    app.file_uploader(key="handoff_sheets").set_value([
        ("new.json", json.dumps(latest).encode(), "application/json"),
    ]).run()
    assert "response_notice" not in app.session_state
    next(b for b in app.button if b.label == "Open affected decision").click().run()
    assert "response_notice" in app.session_state
    app.text_input(key="decision_reviewer").set_value("Other").run()
    assert "response_notice" not in app.session_state
    assert {p: p.read_bytes() for p in original} == original


def test_inbox_locates_historical_reports_once_and_expires_when_another_review_changes(
    tmp_path, monkeypatch, capsys,
):
    from scopeproof_core.cli import main
    from tests.reviews.test_decision_inputs import batch_command, mixed_history

    store = JsonReviewStore(default_local_review_directory())
    ids, raw, _ = mixed_history(tmp_path, store)
    before = {k: store.load(k) for k in ids}
    downloads = _capture_downloads(monkeypatch, "Download decision search across reviews")
    app = load_details(new_app())
    app.multiselect(key="handoff_ids").set_value(list(ids)).run()
    app.toggle(key="inbox_decision_search").set_value(True).run()
    app.file_uploader(key="inbox_decision_files").set_value([
        (f"private{i}.json", data, "application/json") for i, data in enumerate(raw)
    ]).run()
    assert not app.exception
    first = downloads[-1]
    assert any("File 3 · Cited" in t.value for t in app.text)
    assert any("File 5 · Unreadable or outside selection" in t.value for t in app.text)
    assert any("revocation" in t.value.lower() for t in app.text)
    for rid in reversed(ids):
        focus = next(s for s in app.selectbox if s.label == "Decision history to inspect")
        focus.set_value(rid).run()
        assert not app.exception and any(f"Decision history · {rid}" in t.value for t in app.text)
        assert json.loads(downloads[-1]())["records"][0]["review_id"] == rid
    next(s for s in app.selectbox if s.label == "Requirement in selected history").set_value(
        "AC-03",
    ).run()
    earlier = next(s for s in app.multiselect if s.label == "Compare earlier requirement IDs")
    earlier.select(earlier.options[0]).run()
    assert not app.exception and any("Current #1 · Conflict" in t.value for t in app.text)
    assert not any("private_test" in t.value for t in app.text)
    assert not app.session_state["review_state"]
    assert "handoff_inspection" not in app.session_state
    with pytest.raises(DeferredExportUnavailable):
        first()
    assert main(batch_command(tmp_path, store, ids, raw)) == 0
    read = downloads[-1]
    assert read() == capsys.readouterr().out
    assert {k: store.load(k) for k in ids} == before
    store.delete(ids[1])
    with pytest.raises(DeferredExportUnavailable):
        read()
