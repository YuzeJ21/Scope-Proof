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
from tests.apps.test_ci_comparison import (
    APP_PATH,
    _capture_downloads,
    _reopen,
    _resume,
    _upload_resume_file,
)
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
    assert "3 awaiting a decision" in detailed()
    preview, = [df.value for df in app.dataframe if "Recorded decision" in df.value]
    header = preview.set_index("Requirement").loc["AC-03"]
    assert header["Reported CI"] == "Passed" and header["Gate effect"] == "Blocking"
    assert header["Recorded decision"] == "Awaiting decision"
    with pytest.raises(DeferredExportUnavailable):
        default()
    app = _by_label(app.checkbox, "Group test results").uncheck().run()
    assert heading not in html[-1]()
    with pytest.raises(DeferredExportUnavailable):
        detailed()


def test_constructed_ticket_to_rerun_decision_and_report(tmp_path, monkeypatch):
    """Exercise the product route using a mocked public PR and two ordinary XML files."""
    from functools import partialmethod
    from time import perf_counter

    from scopeproof_core.github.client import GitHubClient
    from scopeproof_core.github.discovery import fetch_linked_issue
    from scopeproof_core.schemas.models import HumanDecision, source_text_sha256
    from tests.github.test_actions_discovery import HEAD, ISSUE, api, public_api, public_snapshot

    start = perf_counter()
    monkeypatch.setenv(WORKBENCH_STORAGE_ENV, str(tmp_path / "records"))
    monkeypatch.delenv(CI_MANIFEST_DIR_ENV, raising=False)
    init = partialmethod(GitHubClient.__init__, transport=api())
    monkeypatch.setattr(GitHubClient, "__init__", init)
    monkeypatch.setattr(GitHubClient, "fetch_pull_request", lambda *a, **kw: public_snapshot())
    monkeypatch.setattr(GitHubClient, "fetch_candidate_files", lambda *a, **kw: [])
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    monkeypatch.setattr("apps.web.ci_discovery.fetch_linked_issue", lambda *a: issue)
    reports = _capture_downloads(monkeypatch, "Download CI comparison")
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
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
    _check_resumed_discovery(app, packages, state)


def _check_resumed_discovery(app, packages, state):
    from unittest.mock import patch

    from scopeproof_core.github.discovery import discover_runs, inspect_attempt
    from tests.github.test_actions_discovery import PR, RUN, api, public_api

    original = state.model_dump_json()
    saved = packages[-1]().encode()
    third = dict(RUN, run_attempt=3)
    runs = discover_runs(state.review, transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [third]},
    ))
    inspected = inspect_attempt(state.review, runs.runs[0], 3, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/3", third),
        ("/actions/runs/77/artifacts", {"total_count": 0, "artifacts": []}), ("/pulls/44", PR),
    ))
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs) as refresh,
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected) as inspect,
    ):
        app = _upload_resume_file(_resume(app), saved)
        assert not any(b.label == "Refresh GitHub runs" for b in app.button)
        _by_label(app.checkbox, "Append a rerun").check().run()
        refresh.assert_not_called()
        _by_label(app.button, "Refresh GitHub runs").click().run()
        _by_label(app.selectbox, "Workflow run").select(77).run()
        inspect.assert_not_called()
        _by_label(app.button, "Inspect attempt").click().run()
        xml = b'<testsuite name="s"><testcase name="csv"/></testsuite>'
        _upload(app, "New rerun results", "third.xml", xml)
        assert not _by_label(app.text_input, "New rerun run ID").value
        _by_label(app.button, "Copy run 77").click().run()
        assert _by_label(app.number_input, "New rerun attempt number").value == 3
        assert not _by_label(app.text_input, "New rerun tested commit").value
        assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
        _by_label(app.text_input, "New rerun tested commit").set_value(state.review.head_sha).run()
        assert not _by_label(app.checkbox, _CONFIRM).value
        _by_label(app.checkbox, _CONFIRM).check().run()
        assert not app.exception
        refresh.assert_called_once()
        inspect.assert_called_once()
        extended = load_ci_continuation(state.bundle, packages[-1]().encode())
        assert extended.current_manifest.runs[-1].run_id == "77/attempts/3"
        assert extended.test_changes()[0].current.status == "unknown"
        assert app.session_state["review_state"].model_dump_json() == original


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


def test_five_attempts_keep_conflicts_visible_and_require_reconfirmation(guided, monkeypatch):
    app, record = guided
    original = record.read_bytes()
    package = _capture_downloads(monkeypatch, "Download CI comparison file")
    _, manifest, _, _, _ = ci_comparison_inputs()

    def supply(label, n, test, status, *, swap=False):
        run = manifest.runs[-1].model_copy(update={
            "run_id": f"job-{n}", "outcomes": {test: status},
            "source_url": f"https://ci.example.org/runs/{n}",
        })
        mapping = dict(manifest.expected_tests)
        if swap:
            mapping["AC-01"], mapping["AC-03"] = mapping["AC-03"], mapping["AC-01"]
        data = manifest.model_copy(update={"runs": [run], "expected_tests": mapping})
        _upload(app, label + " results", f"{n}.json", data.model_dump_json().encode())

    supply("Initial", 1, "category_filter", "failed")
    _by_label(app.checkbox, "Include a targeted").check().run()
    supply("Rerun", 2, "csv_header", "passed")
    _by_label(app.checkbox, _CONFIRM).check().run()
    earlier = package[-1]
    _by_label(app.number_input, "Additional reruns").set_value(3).run()
    with pytest.raises(DeferredExportUnavailable):
        earlier()
    supply("Rerun 2", 3, "category_filter", "passed")
    supply("Rerun 3", 4, "csv_header", "skipped")
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    supply("Rerun 4", 5, "row_entitlement", "failed", swap=True)
    assert any("Mappings for AC-01 differ" in w.value for w in app.warning)
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    _by_label(app.multiselect, "Tests for AC-01").set_value(["category_filter"]).run()
    _by_label(app.multiselect, "Tests for AC-03").set_value(["csv_header"]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    preview, = [df.value for df in app.dataframe if "Rerun 4" in df.value]
    assert preview.set_index("Test").loc["row_entitlement", "Rerun 4"] == "Failed"
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    final = package[-1]
    saved = load_ci_continuation(ci_comparison_inputs()[0].bundle, final().encode())
    assert len(saved.current_manifest.runs) == 5
    assert {r.test_id: (r.current.status, r.current.run_ids) for r in saved.test_changes()} == {
        "category_filter": ("unknown", ("job-1", "job-3")),
        "csv_header": ("passed", ("job-2",)),
        "row_entitlement": ("failed", ("job-5",)),
    }
    _by_label(app.number_input, "Additional reruns").set_value(0).run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        final()
    assert original == record.read_bytes()


def test_expected_zip_digest_stops_mismatches_and_revokes_downloads(guided, monkeypatch):
    from hashlib import sha256

    app, _ = guided
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _zip_report(app, "Initial", {"B.json": (_INPUTS / "B-ci.json").read_bytes()})
    _by_label(app.selectbox, "Initial report in ZIP").select("B.json").run()
    digest = sha256(_by_label(app.file_uploader, "Initial results").value.getvalue()).hexdigest()
    label = "Initial expected ZIP SHA-256"
    _by_label(app.text_input, label).set_value("sha256:" + digest.upper()).run()
    assert any("matches the supplied SHA-256" in t.value for t in app.success)
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = downloads[-1]
    _by_label(app.text_input, label).set_value("0" * 64).run()
    assert any("does not match" in item.value for item in app.error)
    assert not any(i.label.startswith(_CONFIRM) for i in app.checkbox)
    with pytest.raises(DeferredExportUnavailable):
        old()
    _by_label(app.text_input, label).set_value("bad value").run()
    assert any("64 hexadecimal" in item.value for item in app.error)
    _by_label(app.text_input, label).set_value("").run()
    assert not _by_label(app.checkbox, _CONFIRM).value


def test_group_junit_maps_only_unassigned_matches_and_requires_confirmation(guided, monkeypatch):
    app, record = guided
    saved = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    app = _upload(
        app, "Initial results", "export.xml",
        b'<testsuite name="export"><testcase name="csv_header"/><testcase name="csv_rows"/>'
        b'<testcase name="csv_access"/><testcase name="permissions"/></testsuite>',
    )
    _by_label(app.text_input, "Initial run ID").set_value("run-41")
    _by_label(app.number_input, "Initial attempt number").set_value(1)
    _by_label(app.text_input, "Initial tested commit").set_value(
        ci_comparison_inputs()[0].review.head_sha,
    )
    _by_label(app.text_input, "Initial HTTPS").set_value("https://ci.example.org/run/41")
    app.run()
    first = _by_label(app.multiselect, "Tests for AC-01")
    access, header, rows, permissions = first.options
    first.set_value([access]).run()
    _by_label(app.multiselect, "Tests for AC-02").set_value([permissions]).run()
    _by_label(app.text_input, "Filter unmapped").set_value("unrelated").run()
    assert not any(b.label.startswith("Assign ") for b in app.button)
    _by_label(app.text_input, "Filter unmapped").set_value("CSV_").run()
    destination = _by_label(app.selectbox, "Destination requirement")
    assert destination.value is None
    destination.select("AC-02").run()
    _by_label(app.button, "Assign 2 shown to AC-02").click().run()
    assert not app.exception and not prepared
    assert _by_label(app.multiselect, "Tests for AC-01").value == [access]
    assert _by_label(app.multiselect, "Tests for AC-02").value == [header, rows, permissions]
    assert not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    old = prepared[-1]
    manifest = load_ci_status_manifest(old().encode())
    assert manifest.expected_tests == {"AC-01": [access], "AC-02": [header, rows, permissions]}
    _by_label(app.multiselect, "Tests for AC-02").set_value([permissions]).run()
    with pytest.raises(DeferredExportUnavailable):
        old()
    _by_label(app.selectbox, "Destination requirement").select("AC-03").run()
    _by_label(app.button, "Assign 2 shown to AC-03").click().run()
    assert not _by_label(app.checkbox, _CONFIRM).value
    assert record.read_bytes() == saved


def test_pending_rerun_keeps_saved_conflict_visible_and_downloads_expired(guided, monkeypatch):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, record = guided
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, first, last, _, _ = ci_comparison_inputs()
    first.runs.pop(0)
    last.runs.pop(0)
    last.runs[-1].outcomes["category_filter"] = "passed"
    pair = compare_ci_status(
        state.bundle, first.model_dump_json().encode(), last.model_dump_json().encode(),
    )
    app = _upload_resume_file(_resume(app), export_ci_continuation(pair).encode())
    saved_download = packages[-1]
    app = _by_label(app.checkbox, "Append a rerun").check().run()
    label = "Saved comparison · Rerun pending confirmation"

    def pending():
        assert not app.exception
        assert any(label in item.value for item in app.markdown)
        assert sum(w.value.startswith("1 test has conflicting pass") for w in app.warning) == 1
        conflicts, = [d.value for d in app.dataframe if "Conflicting test" in d.value]
        assert set(conflicts["Run"]) == {"B", "B-targeted"}
        assert not any(b.key in {"download_ci_continuation", "download_ci_comparison"}
                       for b in app.download_button)
        with pytest.raises(DeferredExportUnavailable):
            saved_download()

    pending()
    app = _upload(app, "New rerun results", "B-targeted-ci.json")
    assert any("distinct run attempts" in e.value for e in app.error)
    pending()
    retry = last.runs[-1].model_copy(update={
        "run_id": "third", "source_url": "https://ci.example.org/third",
        "outcomes": {"csv_header": "failed"},
    })
    last.runs = [retry]
    app = _upload(app, "New rerun results", "third.json", last.model_dump_json().encode())
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    pending()
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception and not any(label in item.value for item in app.markdown)
    assert sum(w.value.startswith("2 tests have conflicting pass") for w in app.warning) == 1
    assert packages[-1] is not saved_download
    assert record.read_bytes() == original


def test_resume_then_append_preserves_earlier_failure_and_original_file(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    bundle = ci_comparison_inputs()[0].bundle
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    _upload(app, "Initial results", "B-ci.json")
    _by_label(app.checkbox, "Include a targeted").check().run()
    _upload(app, "Rerun results", "B-targeted-ci.json")
    _by_label(app.checkbox, _CONFIRM).check().run()
    original = packages[-1]().encode()
    baseline = load_ci_continuation(bundle, original)
    reopened = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app = _reopen(reopened, bundle.review.review_id)
    app = _upload_resume_file(_resume(app), original)
    previous = packages[-1]
    _by_label(app.checkbox, "Append a rerun").check().run()
    with pytest.raises(DeferredExportUnavailable):
        previous()
    assert not any(i.label.startswith("Initial results") for i in app.file_uploader)
    _upload(app, "New rerun results", "B-targeted-ci.json")
    assert any("distinct run attempts" in e.value for e in app.error)
    assert not any(i.label.startswith(_CONFIRM) for i in app.checkbox)
    run = baseline.current_manifest.runs[0].model_copy(update={
        "run_id": "retry", "source_url": "https://ci.example.org/retry",
        "outcomes": {"category_filter": "passed", "new_check": "skipped"},
    })
    retry = baseline.current_manifest.model_copy(update={
        "runs": [run], "expected_tests": {"AC-01": ["category_filter", "new_check"]},
    })
    _upload(app, "New rerun results", "retry.json", retry.model_dump_json().encode())
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    new = _by_label(app.multiselect, "New tests for AC-01")
    assert new.options == new.value == ["new_check"]
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    extended = packages[-1]
    manifest = prepared[-1]
    saved = extended().encode()
    after = load_ci_continuation(bundle, saved)
    assert after.previous_payload == baseline.current_payload
    assert after.current_payload == manifest().encode()
    assert after.current_manifest.runs == [*baseline.current_manifest.runs, run]
    assert after.current_manifest.expected_tests["AC-01"] == ["category_filter", "new_check"]
    results = {r.test_id: r.current for r in after.test_changes()}
    assert results["category_filter"].status == "unknown"
    assert results["category_filter"].run_ids == ("B", "retry")
    assert sum(w.value.startswith("1 test has conflicting pass") for w in app.warning) == 1
    assert results["row_entitlement"].status == "failed"
    _upload_resume_file(app, saved)
    assert not _by_label(app.checkbox, "Append a rerun").value
    for callback in (extended, manifest):
        with pytest.raises(DeferredExportUnavailable):
            callback()
    assert packages[-1]().encode() == saved
    _upload_resume_file(app, original)
    assert packages[-1]().encode() == original
    assert record.read_bytes() == before


def test_reuse_requires_a_choice_for_disagreements_and_separates_missing_from_skips(
    guided, monkeypatch,
):
    app, record = guided
    before = record.read_bytes()
    prepared = _capture_downloads(monkeypatch, "Download prepared manifest")
    source = ci_comparison_inputs()[1]
    mapping = {
        "AC-01": ["csv_header"], "AC-02": ["row_entitlement"],
        "AC-03": ["category_filter", "old_header"],
    }
    template = source.model_copy(update={"expected_tests": mapping})
    _upload(app, "Initial results", "B-ci.json")
    _by_label(app.checkbox, "Reuse mappings").check().run()
    _upload(app, "Previous mappings", "old.json", template.model_dump_json().encode())
    table, = [d.value for d in app.dataframe if "Previous requirements" in d.value]
    rows = table.set_index("Test ID")
    assert rows.loc["csv_header", "Previous requirements"] == "AC-01"
    assert rows.loc["csv_header", "Initial requirements"] == "AC-03"
    assert rows.loc["csv_header", "Mapping"] == "Changed"
    assert rows.loc["row_entitlement", "Results in uploads"] == "Explicitly skipped"
    assert rows.loc["old_header", "Results in uploads"] == "No result"
    assert not _by_label(app.multiselect, "Tests for AC-01").value
    assert _by_label(app.multiselect, "Tests for AC-03").value == ["old_header"]
    assert not any(w.label.startswith(_CONFIRM) for w in app.checkbox)
    _by_label(app.multiselect, "Tests for AC-01").set_value(["category_filter"]).run()
    _by_label(app.multiselect, "Tests for AC-03").set_value(["csv_header", "old_header"]).run()
    assert not _by_label(app.checkbox, _CONFIRM).value and not prepared
    _by_label(app.checkbox, _CONFIRM).check().run()
    result = load_ci_status_manifest(prepared[-1]().encode())
    assert len(result.runs) == 1 and result.runs[0].outcomes["category_filter"] == "failed"
    assert "old_header" not in result.runs[0].outcomes
    assert result.expected_tests["AC-03"] == ["csv_header", "old_header"]
    assert record.read_bytes() == before


def test_guided_manifest_shows_attempt_gap_before_confirmation_and_rechecks_replacement(
    guided, monkeypatch,
):
    app, record = guided
    before = record.read_bytes()
    downloads = _capture_downloads(monkeypatch, "Download prepared manifest")
    manifest = ci_comparison_inputs()[1]
    manifest.runs = manifest.runs[-1:]
    run = manifest.runs[0]
    run.outcomes = dict.fromkeys(run.outcomes, "passed")
    url = f"https://github.com/{manifest.repository}/actions/runs/91/attempts/"
    run.source_url = url + "3"
    app = _upload(app, "Initial results", "third.json", manifest.model_dump_json().encode())
    notice = "Run 91 is missing attempts 1 through 2 for this commit."
    assert any(notice in w.value for w in app.warning)
    assert not downloads and not _by_label(app.checkbox, _CONFIRM).value
    app = _by_label(app.checkbox, _CONFIRM).check().run()
    assert any("CI attempt history is incomplete." in w.value for w in app.warning)
    old = downloads[-1]
    run.source_url = url + "1"
    app = _upload(app, "Initial results", "first.json", manifest.model_dump_json().encode())
    assert not any(notice in w.value for w in app.warning)
    assert not _by_label(app.checkbox, _CONFIRM).value
    with pytest.raises(DeferredExportUnavailable):
        old()
    assert record.read_bytes() == before


def test_partial_manifests_cannot_silently_combine_different_assignments(guided, monkeypatch):
    app, record = guided
    before = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, manifest, _, _, _ = ci_comparison_inputs()

    def report(label, requirement):
        name = label.replace(" ", "-")
        run = manifest.runs[-1].model_copy(update={
            "run_id": name, "source_url": f"https://ci.example.org/{name}",
            "outcomes": {"category_filter": "passed"},
        })
        mapping = {requirement: ["category_filter"]}
        if label == "Initial":
            mapping[requirement].append("csv_header")
            run.outcomes["csv_header"] = "passed"
        data = manifest.model_copy(update={"runs": [run], "expected_tests": mapping})
        _upload(app, label + " results", label + ".json", data.model_dump_json().encode())

    report("Initial", "AC-01")
    _by_label(app.checkbox, "Include a targeted").check().run()
    report("Rerun", "AC-03")
    assert _by_label(app.multiselect, "Tests for AC-01").value == ["csv_header"]
    assert not _by_label(app.multiselect, "Tests for AC-03").value
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    differences, = [d.value for d in app.dataframe if "Initial requirements" in d.value]
    assert differences.iloc[0]["Initial requirements"] == "AC-01"
    assert differences.iloc[0]["Rerun requirements"] == "AC-03"
    for cid in ("AC-01", "AC-03"):
        field = _by_label(app.multiselect, f"Tests for {cid}")
        field.set_value([*field.value, "category_filter"]).run()
    _by_label(app.checkbox, _CONFIRM).check().run()
    saved = packages[-1]().encode()
    assert load_ci_continuation(state.bundle, saved).current_manifest.expected_tests == {
        "AC-01": ["category_filter", "csv_header"], "AC-03": ["category_filter"],
    }
    app = _upload_resume_file(_resume(app), saved)
    _by_label(app.checkbox, "Append a rerun").check().run()
    report("New rerun", "AC-01")
    assert any("saved mapping" in e.value for e in app.error)
    assert not any(item.label.startswith(_CONFIRM) for item in app.checkbox)
    conflicts, = [d.value for d in app.dataframe if "Rerun requirements" in d.value]
    assert conflicts.iloc[0]["Saved requirements"] == "AC-01, AC-03"
    assert conflicts.iloc[0]["Rerun requirements"] == "AC-01"
    assert record.read_bytes() == before


def test_duplicate_link_requires_correction_before_preparing_an_extendable_pair(
    guided, monkeypatch,
):
    app, record = guided
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, source, _, _, _ = ci_comparison_inputs()
    source.runs = source.runs[-1:]
    _upload(app, "Initial results", "first.json", source.model_dump_json().encode())
    _by_label(app.checkbox, "Include a targeted").check().run()
    run = source.runs[0]
    run.run_id = "second"
    run.outcomes = {"row_entitlement": "failed"}
    _upload(app, "Rerun results", "second.json", source.model_dump_json().encode())
    assert any("distinct source" in e.value for e in app.error)
    assert not packages and not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    run.source_url = "https://ci.example.org/runs/second"
    _upload(app, "Rerun results", "corrected.json", source.model_dump_json().encode())
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    _by_label(app.checkbox, _CONFIRM).check().run()
    pair = packages[-1]().encode()
    reopened = load_ci_continuation(state.bundle, pair)
    assert reopened.current_manifest.runs[-1].source_url == run.source_url
    app = _upload_resume_file(_resume(app), pair)
    assert not _by_label(app.checkbox, "Append a rerun").value
    assert record.read_bytes() == original


def test_reopen_fill_missing_attempt_preserves_saved_bytes_and_requires_confirmation(
    guided, monkeypatch,
):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    app, record = guided
    original = record.read_bytes()
    packages = _capture_downloads(monkeypatch, "Download CI comparison file")
    state, source, _, _, _ = ci_comparison_inputs()

    def attempt(number, status):
        return source.runs[-1].model_copy(update={
            "run_id": f"job-{number}", "outcomes": {"csv_header": status},
            "source_url": f"https://github.com/constructed/export/actions/runs/9/attempts/{number}",
        })

    def payload(*runs):
        return source.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    one, three = attempt(1, "passed"), attempt(3, "passed")
    baseline = payload(one, three)
    pair = compare_ci_status(state.bundle, payload(one), baseline)
    saved = export_ci_continuation(pair).encode()
    app = _upload_resume_file(_resume(app), saved)
    previous = packages[-1]
    _by_label(app.checkbox, "Fill a missing attempt").check().run()
    with pytest.raises(DeferredExportUnavailable):
        previous()
    _upload(app, "Missing attempt results", "four.json", payload(attempt(4, "failed")))
    assert any("missing" in e.value for e in app.error)
    assert not any(c.label.startswith(_CONFIRM) for c in app.checkbox)
    two = attempt(2, "failed")
    _upload(app, "Missing attempt results", "two.json", payload(two))
    assert not app.error and not _by_label(app.checkbox, _CONFIRM).value
    assert any("CI attempt history is incomplete" in w.value for w in app.warning)
    assert not any("conflicting pass" in w.value for w in app.warning)
    _by_label(app.checkbox, _CONFIRM).check().run()
    assert not app.exception
    extended = packages[-1]
    result = extended().encode()
    restored = load_ci_continuation(state.bundle, result)
    assert restored.previous_payload == baseline
    assert restored.current_manifest.runs == [one, two, three]
    assert any("conflicting pass" in w.value for w in app.warning)
    assert not any("CI attempt history is incomplete" in w.value for w in app.warning)
    assert any(
        "Earlier gap filled · Previous · Run 9 is missing attempt 2" in item.value
        for item in app.info
    )
    assert not any("Check the missing attempt reports" in item.value for item in app.text)
    assert any("Only the previous CI input" in c.value for c in app.caption)
    _upload_resume_file(app, result)
    assert not any(c.label.startswith("Fill a missing attempt") for c in app.checkbox)
    assert not _by_label(app.checkbox, "Append a rerun").value
    assert packages[-1]().encode() == result
    _upload_resume_file(app, saved)
    assert packages[-1]().encode() == saved
    with pytest.raises(DeferredExportUnavailable):
        extended()
    assert record.read_bytes() == original
