"""Rehearse making and reopening an exact-commit comparison without editing JSON."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from streamlit.testing.v1 import AppTest

from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.launcher import CI_MANIFEST_DIR_ENV, WORKBENCH_STORAGE_ENV
from scopeproof_core.reviews.ci_continuation import load_ci_continuation
from scopeproof_core.reviews.ci_status import load_ci_status_manifest
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.apps.test_ci_comparison import APP_PATH, _capture_downloads, _reopen
from tests.ci_comparison_fixture import ci_comparison_inputs

_INPUTS = Path("docs/examples/ci-handoff/reader/inputs")
_CONFIRM = "I confirm the tested commit"


def _by_label(widgets, label):
    item, = [w for w in widgets if w.label.startswith(label)]
    return item


def _upload(app, label, filename, xml=None):
    payload = xml if xml else (_INPUTS / filename).read_bytes()
    mime = "application/xml" if xml else "application/json"
    app = _by_label(app.file_uploader, label).set_value((filename, payload, mime)).run()
    assert not app.exception
    return app


@pytest.fixture
def guided(tmp_path, monkeypatch):
    state = ci_comparison_inputs()[0]
    storage = tmp_path / "store"
    JsonReviewStore(storage).save(state)
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(storage))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(app, state.review.review_id)
    app = _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    assert not app.exception
    return app, storage / f"{state.review.review_id}.json"


def test_guided_build_b_downloads_and_expiry(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    package = _capture_downloads(monkeypatch, "Download CI comparison file")
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, "Include a targeted").check().run()
    app = _upload(app, "Rerun results", "B-targeted-ci.json")
    assert not html and not prepared and not package
    assert any("Expected []; observed [3]" in x.value for x in app.text)
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    assert "Action required" in html[-1]()
    comparison = load_ci_continuation(ci_comparison_inputs()[0].bundle, package[-1]().encode())
    assert prepared[-1]().encode() == comparison.current_payload
    assert [row.current.status for row in comparison.test_changes()] == [
        "failed", "passed", "failed",
    ]
    assert [r.run_id for r in comparison.current_manifest.runs] == ["B", "B-targeted"]
    old = (html[-1], package[-1], prepared[-1])
    app = _by_label(app.multiselect, "Tests for AC-01").set_value([]).run()
    assert not app.exception
    assert any("Map every" in message.value for message in app.error)
    for callback in old:
        with pytest.raises(DeferredExportUnavailable):
            callback()
    app = _by_label(app.multiselect, "Tests for AC-01").set_value(["category_filter"]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == before


def test_wrong_commit_and_changed_inputs_cancel_preview(guided, monkeypatch):
    app, _ = guided
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(app, "Initial results", "A-ci.json")
    assert any("tested commit differs" in msg.value for msg in app.error)
    assert not downloads
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    single = downloads[-1]
    assert len(load_ci_status_manifest(single().encode()).runs) == 1
    app = _upload(app, "Initial results", "B-targeted-ci.json")
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        single()


def test_single_junit_has_no_implied_source_or_test_mapping(guided, monkeypatch):
    app, _ = guided
    html = _capture_downloads(monkeypatch, "Download CI snapshot")
    app = _upload(app, "Initial results", "first.xml",
                  b'<testsuite name="s"><testcase name="visible"/></testsuite>')
    assert not _by_label(app.text_input, "Initial tested commit").value
    _by_label(app.text_input, "Initial run ID").set_value("run-17")
    _by_label(app.number_input, "Initial attempt number").set_value(1)
    _by_label(app.text_input, "Initial tested commit").set_value(
        ci_comparison_inputs()[0].review.head_sha,
    )
    _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/run/17")
    app = app.run()
    assert not app.exception
    first = _by_label(app.multiselect, "Tests for AC-01")
    assert not first.value
    app = first.set_value([first.options[0]]).run()
    assert not html
    assert any("remain unknown" in msg.value for msg in app.warning)
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    assert "run-17/attempts/1" in html[-1]()
    previous = html[-1]
    app = _by_label(app.text_input, "Initial run ID").set_value("run-18").run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        previous()


def test_replacing_or_removing_template_needs_fresh_confirmation(guided, monkeypatch):
    app, _ = guided
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, "Reuse mappings").check().run()
    app = _upload(app, "Previous mappings", "B-scopeproof-manifest.json")
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    previous = downloads[-1]
    app = _upload(app, "Previous mappings", "B-targeted-scopeproof-manifest.json")
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        previous()
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    app = _by_label(app.checkbox, "Reuse mappings").uncheck().run()
    assert not _by_label(app.checkbox, _CONFIRM).value


def test_grouped_report_is_opt_in_and_download_expires_on_change(guided, monkeypatch):
    app, _ = guided
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    app = _upload(app, "Initial results", "B-ci.json")
    app = _by_label(app.checkbox, "Include a targeted").check().run()
    app = _upload(app, "Rerun results", "B-targeted-ci.json")
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    heading = "Confirmed requirements and supplied results"
    default = html[-1]
    assert heading not in default()
    app = _by_label(app.checkbox, "Group test results").check().run()
    assert not app.exception
    detailed = html[-1]
    assert heading in detailed()
    with pytest.raises(DeferredExportUnavailable):
        default()
    app = _by_label(app.checkbox, "Group test results").uncheck().run()
    assert heading not in html[-1]()
    with pytest.raises(DeferredExportUnavailable):
        detailed()


def test_constructed_ticket_to_rerun_decision_and_report(tmp_path, monkeypatch):
    """Exercise the product route using a mocked public PR and two ordinary XML files."""
    from time import perf_counter

    from scopeproof_core.github.client import GitHubClient
    from scopeproof_core.github.discovery import fetch_linked_issue
    from scopeproof_core.schemas.models import HumanDecision, source_text_sha256
    from tests.github.test_actions_discovery import HEAD, ISSUE, public_api, public_snapshot

    start = perf_counter()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(tmp_path / "records"))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    monkeypatch.setattr(GitHubClient, "fetch_pull_request", lambda *a, **kw: public_snapshot())
    monkeypatch.setattr(GitHubClient, "fetch_candidate_files", lambda *a, **kw: [])
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    monkeypatch.setattr("apps.web.ci_discovery.fetch_linked_issue", lambda *a: issue)
    reports = _capture_downloads(monkeypatch, "Download CI comparison")
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    app.button(key="fetch_pr").click().run()
    _by_label(app.button, "Read public issue").click().run()
    _by_label(app.button, "Use description").click().run()
    app.toggle(key="checklist_mode").set_value(True).run()
    app.button(key=f"prepare_list_{source_text_sha256(ISSUE['body'])}").click().run()
    assert app.button(key="run_analysis").disabled
    app.text_input(key="criteria_source_confirmer").set_value("Constructed reviewer").run()
    app.button(key="confirm_criteria").click().run()
    app.button(key="run_analysis").click().run()
    assert not app.exception
    _by_label(app.toggle, "Prepare CI results").set_value(True).run()
    for attempt, label, result in [(1, "Initial", "<skipped/>"), (2, "Rerun", "<failure/>")]:
        xml = f'<testsuite name="s"><testcase name="csv">{result}</testcase></testsuite>'
        _upload(app, f"{label} results", f"attempt-{attempt}.xml", xml.encode())
        _by_label(app.text_input, f"{label} run ID").set_value("77")
        _by_label(app.number_input, f"{label} attempt number").set_value(attempt)
        _by_label(app.text_input, f"{label} tested commit").set_value(HEAD)
        _by_label(app.text_input, f"{label} HTTPS").set_value(
            f"https://github.com/sample/project/actions/runs/77/attempts/{attempt}",
        ).run()
        if attempt == 1:
            _by_label(app.checkbox, "Include a targeted").check().run()
    box = _by_label(app.multiselect, "Tests for AC-01")
    box.set_value([box.options[0]]).run()
    assert not reports
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    issued = reports[-1]
    html = issued()
    assert "New failures 1" in html and "77/attempts/2" in html
    assert not app.session_state["review_state"].resolution_events
    app.text_input(key="decision_reviewer").set_value("Constructed reviewer").run()
    app.selectbox(key="resolution_decision").set_value(HumanDecision.CHANGE_REQUIRED).run()
    app.text_area(key="resolution_note").set_value("Investigate the reported CSV failure.").run()
    assert not any(b.label == "Download CI comparison" for b in app.get("download_button"))
    with pytest.raises(DeferredExportUnavailable):
        issued()
    app.button(key="save_resolution").click().run()
    assert not app.exception
    state = app.session_state["review_state"]
    assert len(state.resolution_events) == 1
    assert state.resolution_events[0].reviewer == "Constructed reviewer"
    assert not state.review.final_acceptance
    with pytest.raises(DeferredExportUnavailable):
        issued()
    assert any(b.label == "Download CI comparison" for b in app.get("download_button"))
    assert "Recorded final acceptance (unchanged): <strong>No" in reports[-1]()
    print(f"Mocked ticket through JUnit, decision and HTML inspection {perf_counter()-start:.2f}s")

def _zip_report(app, label, entries):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    app = _by_label(app.file_uploader, label + " results").set_value(
        ("artifact.zip", buffer.getvalue(), "application/zip"),
    ).run()
    assert not app.exception
    return app


def test_zip_requires_selection_and_reconfirmation_for_identical_member_bytes(guided, monkeypatch):
    app, record = guided
    original = record.read_bytes()
    html = _capture_downloads(monkeypatch, "Download CI comparison")
    package = _capture_downloads(monkeypatch, "Download CI comparison file")
    initial = (_INPUTS / "B-ci.json").read_bytes()
    rerun = (_INPUTS / "B-targeted-ci.json").read_bytes()
    app = _zip_report(app, "Initial", {"attempt/initial.json": initial})
    choose = _by_label(app.selectbox, "Initial report in ZIP")
    assert choose.value is None and not html
    assert not any(item.label.startswith("Tests for ") for item in app.multiselect)
    choose.select("attempt/initial.json").run()
    _by_label(app.checkbox, "Include a targeted").check().run()
    app = _zip_report(app, "Rerun", {"a.json": rerun, "b.json": rerun})
    _by_label(app.selectbox, "Rerun report in ZIP").select("a.json").run()
    assert not html and not package
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    first = html[-1], package[-1]
    assert "New failures 1" in first[0]()
    assert "Retained failures 1" in first[0]()
    assert "artifact.zip" not in first[1]() and "a.json" not in first[1]()
    _by_label(app.selectbox, "Rerun report in ZIP").select("b.json").run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    for old in first:
        with pytest.raises(DeferredExportUnavailable):
            old()
    _by_label(app.checkbox, _CONFIRM).check().run()
    second = html[-1]
    assert "New failures 1" in second()
    app = _zip_report(app, "Rerun", {"b.json": rerun})
    assert _by_label(app.selectbox, "Rerun report in ZIP").value is None
    with pytest.raises(DeferredExportUnavailable):
        second()
    assert original == record.read_bytes()


def test_zip_keeps_wrong_commit_rejected_and_supports_plain_file_recovery(guided):
    app, _ = guided
    app = _zip_report(app, "Initial", {"previous.json": (_INPUTS / "A-ci.json").read_bytes()})
    _by_label(app.selectbox, "Initial report in ZIP").select("previous.json").run()
    assert any("tested commit differs" in msg.value for msg in app.error)
    app = _zip_report(app, "Initial", {"../bad.xml": b"<testsuite/>"})
    assert any("relative paths" in msg.value for msg in app.error)
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    app = _upload(app, "Initial results", "B-ci.json")
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value


def test_junit_archive_does_not_supply_source_or_reuse_another_members_source(guided):
    app, _ = guided
    xml = b'<testsuite name="ci"><testcase name="csv"/></testsuite>'
    app = _zip_report(app, "Initial", {"x.xml": xml, "y.xml": xml})
    _by_label(app.selectbox, "Initial report in ZIP").select("x.xml").run()
    assert not _by_label(app.text_input, "Initial tested commit").value
    _by_label(app.text_input, "Initial run ID").set_value("77").run()
    _by_label(app.selectbox, "Initial report in ZIP").select("y.xml").run()
    assert not _by_label(app.text_input, "Initial run ID").value
    assert not _by_label(app.text_input, "Initial tested commit").value
    assert not app.exception
