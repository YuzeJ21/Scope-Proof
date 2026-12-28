"""Streamlit exercises with local transport and fixtures only."""

from unittest.mock import patch

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from scopeproof_core.github.client import GitHubRateLimited
from scopeproof_core.github.discovery import discover_runs, fetch_linked_issue, inspect_attempt
from tests.github.test_actions_discovery import (
    ISSUE,
    PR,
    RUN,
    api,
    public_api,
    public_review,
    public_snapshot,
)


def _actions_panel():
    from apps.web.ci_discovery import render_ci_discovery
    from tests.github.test_actions_discovery import public_review
    from tests.junit_audit_fixture import junit_audit_state

    bundle = junit_audit_state().bundle.model_copy(update={"review": public_review()})
    render_ci_discovery(bundle, widget_suffix="test")


def _issue_panel():
    import streamlit as st

    from apps.web.ci_discovery import render_linked_requirements
    from tests.github.test_actions_discovery import public_snapshot

    render_linked_requirements(public_snapshot())
    st.text_area("Draft", key="requirements_input")


@pytest.mark.parametrize(("trigger", "risk"), [
    (None, "merge commit"), ("pull_request_target", "default branch"),
])
def test_runs_require_explicit_read_and_inspection_and_never_assign_tested_sha(trigger, risk):
    workflow = dict(RUN, event=trigger) if trigger else RUN
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 5, "workflow_runs": [workflow]},
    ))
    inspected = inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", workflow),
        ("/actions/runs/77/artifacts", httpx.Response(403)), ("/pulls/44", PR),
    ))
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs) as read,
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected) as inspect,
    ):
        app = AppTest.from_function(_actions_panel).run()
        assert not app.exception
        read.assert_not_called()
        app.button[0].click().run()
        assert not app.exception
        assert app.selectbox[0].value is None
        assert any("Partial history" in message.value for message in app.warning)
        app.selectbox[0].select(77).run()
        assert not app.exception
        inspect.assert_not_called()
        app.button[1].click().run()
        assert not app.exception
        read.assert_called_once()
        inspect.assert_called_once()
        assert any(risk in message.value for message in app.warning)
        assert app.code[0].value == "https://github.com/sample/project/actions/runs/77/attempts/2"
        assert any("Artifact listing unavailable" in item.value for item in app.caption)
        assert not app.text_input and not app.file_uploader
        app.number_input[0].set_value(1).run()
        assert not any(risk in message.value for message in app.warning)
        read.side_effect = GitHubRateLimited()
        app.button[0].click().run()
        assert not app.exception
        assert not app.selectbox
        assert any("manual upload" in item.value for item in app.warning)


@pytest.mark.parametrize("other_run", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_late_repository_identity_survives_switching_attempts_or_runs(other_run, changed):
    from tests.github.test_actions_discovery import _fork_pr

    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 2, "workflow_runs": [RUN, dict(RUN, id=78)]},
    ))
    target, number = (78, 2) if other_run else (77, 1)
    empty = {"total_count": 0, "artifacts": []}
    calls = []
    transport = api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", empty), ("/pulls/44", _fork_pr()),
        ("/pulls/44", _fork_pr(999) if changed else PR),
        (f"/actions/runs/{target}/attempts/{number}", dict(RUN, id=target, run_attempt=number)),
        (f"/actions/runs/{target}/artifacts", empty), ("/pulls/44", PR), calls=calls,
    )

    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt",
              side_effect=lambda *args: inspect_attempt(*args, transport=transport)),
    ):
        app = AppTest.from_function(_actions_panel).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert app.code and len(calls) == 4
        if other_run:
            app.selectbox[0].select(target).run()
        else:
            app.number_input[0].set_value(number).run()
        assert not app.code and len(calls) == 4
        app.button[1].click().run()
        assert not app.exception
        if changed:
            assert len(calls) == 5 and not app.selectbox and not app.code
            assert any("conflicting repository IDs" in item.value for item in app.warning)
        else:
            assert len(calls) == 8 and app.code[0].value.endswith(f"/{target}/attempts/{number}")
            assert app.session_state["github_attempt"][1].attempt.checked_head_repository_id == 456
        assert all(run.checked_repository_id is None for run in runs.runs)


@pytest.mark.parametrize("origin", ["association", "run"])
def test_repository_conflict_retires_selection_and_requires_fresh_discovery(origin):
    from tests.github.test_actions_discovery import _association, _fork_pr

    if origin == "run":
        listed = dict(RUN, head_repository={"id": 456})
        changed = dict(RUN, head_repository={"id": 999})
    else:
        listed = RUN
        changed = dict(RUN, pull_requests=[_association(head=999)])
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [listed]},
    ))
    calls = []
    transport = api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", listed),
        ("/actions/runs/77/artifacts", {"total_count": 0, "artifacts": []}),
        ("/pulls/44", PR), ("/pulls/44", _fork_pr()),
        ("/actions/runs/77/attempts/2", changed), calls=calls,
    )

    def inspect(*args):
        return inspect_attempt(*args, transport=transport)

    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs) as read,
        patch("apps.web.ci_discovery.inspect_attempt", side_effect=inspect),
    ):
        app = AppTest.from_function(_actions_panel).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert app.code and "github_attempt" in app.session_state
        app.session_state["ci_archive_confirmation"] = "stale"
        app.button[1].click().run()
        assert not app.exception and not app.selectbox and not app.code
        assert len(calls) == 6 and read.call_count == 1
        assert all(key not in app.session_state for key in (
            "github_attempt", "github_runs", "ci_archive_confirmation",
        ))
        assert any("conflicting repository IDs" in w.value for w in app.warning)
        app.button[0].click().run()
        assert app.selectbox[0].value is None and not app.code
        assert not any("conflicting repository IDs" in w.value for w in app.warning)


def test_rejected_artifact_metadata_is_distinct_from_an_unavailable_listing():
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    ))
    artifact = {
        "id": 42, "name": "private_report", "size_in_bytes": 100, "expired": False,
        "digest": "sha256:" + "a" * 64, "workflow_run": {"id": 88},
    }
    inspected = inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": 1, "artifacts": [artifact]}),
        ("/pulls/44", PR),
    ))
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected),
    ):
        app = AppTest.from_function(_actions_panel).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert not app.exception and inspected.files is None
        assert any("Artifact metadata conflicts" in w.value for w in app.warning)
        assert not any("listing unavailable" in c.value for c in app.caption)
        assert not inspected.matching_artifacts("a" * 64)
        assert "private_report" not in inspected.model_dump_json()
        assert "a" * 64 not in inspected.model_dump_json()
        assert any("attempts/2" in c.value for c in app.code)


def test_issue_requires_preview_and_user_action_then_leaves_draft_unconfirmed():
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue) as fetch:
        app = AppTest.from_function(_issue_panel).run()
        fetch.assert_not_called()
        app.button[0].click().run()
        fetch.assert_called_once()
        assert app.text_area[0].value == ""
        assert issue.body in [node.value for node in app.code]
        app.button[1].click().run()
        assert not app.exception
        assert app.text_area[0].value == issue.body
        assert app.session_state["criteria_source_reference"].endswith("/issues/12")
        assert app.session_state["criteria_source_revision"] == issue.updated_at
        assert not app.session_state["criteria_source_confirmer"]
        assert len(app.button) == 1


@pytest.mark.parametrize(("state", "reason", "label", "guidance"), [
    ("closed", "not_planned", "Closed · Not planned", "still in scope"),
    ("closed", "duplicate", "Closed · Duplicate", "original issue"),
    ("closed", "completed", "Closed · Completed", "does not verify"),
    ("closed", None, "Closed · Reason unavailable", "still in scope"),
    ("open", "reopened", "Open · Reopened", ""),
    ("open", None, "Open", ""),
    (None, None, "State unavailable", ""),
])
def test_issue_preview_explains_state_without_granting_acceptance(state, reason, label, guidance):
    payload = dict(ISSUE, state=state, state_reason=reason)
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", payload))
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue) as fetch:
        app = AppTest.from_function(_issue_panel).run()
        fetch.assert_not_called()
        app.button[0].click().run()
        assert not app.exception and not app.text_area[0].value
        assert f"Issue #12 · {label}" in [t.value for t in app.text]
        assert any(guidance in w.value for w in app.warning) == bool(guidance)
        app.button[1].click().run()
        assert app.text_area[0].value == ISSUE["body"]
        assert app.session_state["criteria_source_confirmer"] == ""
        assert app.session_state["criteria_source_revision"] == ISSUE["updated_at"]
        fetch.assert_called_once()


def test_stale_draft_click_cannot_stage_an_issue_that_just_closed():
    def read(state, reason):
        return fetch_linked_issue(public_snapshot(), 12, transport=public_api(
            "/issues/12", dict(ISSUE, state=state, state_reason=reason),
        ))

    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[
        read("open", None), read("closed", "not_planned"),
    ]):
        app = AppTest.from_function(_issue_panel).run()
        app.button[0].click().run()
        app.button[1].click()
        app.button[0].click().run()
        assert not app.exception and not app.text_area[0].value
        assert any("still in scope" in w.value for w in app.warning)
        app.selectbox[0].select(21).run()
        assert not app.warning and not app.code


def test_issue_copy_click_requires_the_displayed_description_even_at_the_same_time():
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    changed = issue.model_copy(update={"body": "Check different behavior"})
    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[issue, changed]):
        app = AppTest.from_function(_issue_panel).run()
        app.button[0].click().run()
        app.button[1].click()
        app.button[0].click().run()
        assert not app.exception and not app.text_area[0].value
        assert changed.body in [node.value for node in app.code]
        app.button[1].click().run()
        assert app.text_area[0].value == changed.body


def test_show_the_selected_closing_phrase_before_any_issue_read():
    source = public_snapshot().model_copy(update={
        "description": "Does not fix #1. Fixes #12.\n~~Fixes #2~~ Resolves: #21.",
    })
    with (
        patch("tests.github.test_actions_discovery.public_snapshot", return_value=source),
        patch("apps.web.ci_discovery.fetch_linked_issue") as fetch,
    ):
        app = AppTest.from_function(_issue_panel).run()
        assert app.selectbox[0].options == ["12", "21"]
        assert "PR description · line 1 · Fixes #12" in [t.value for t in app.text]
        app.selectbox[0].select(21).run()
        assert not app.exception
        assert "PR description · line 2 · Resolves: #21" in [t.value for t in app.text]
        assert not app.text_area[0].value
        fetch.assert_not_called()


def test_issue_read_click_belongs_to_the_displayed_reference():
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue) as fetch:
        app = AppTest.from_function(_issue_panel).run()
        app.selectbox[0].select(21)
        app.button[0].click().run()
        assert not app.exception and not app.code
        fetch.assert_not_called()


def test_issue_preview_never_overwrites_text_and_expires_on_reference_change():
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue):
        app = AppTest.from_function(_issue_panel).run()
        app.text_area[0].set_value("Keep this").run()
        app.button[0].click().run()
        assert len(app.button) == 1
        app.selectbox[0].select(21).run()
        assert not app.exception
        assert not app.code
        assert app.text_area[0].value == "Keep this"


def test_invalid_issue_time_clears_the_preview_and_keeps_the_draft():
    from functools import partial

    valid = dict(ISSUE, updated_at="2024-02-29T12:00:00Z")
    invalid = dict(valid, updated_at="2026-02-29T12:00:00Z", body="Unusable replacement")
    with patch("apps.web.ci_discovery.fetch_linked_issue", partial(
        fetch_linked_issue, transport=public_api("/issues/12", valid),
    )):
        app = AppTest.from_function(_issue_panel).run()
        app.button[0].click().run()
        app.button[1].click().run()
        assert app.session_state["criteria_source_revision"] == valid["updated_at"]
    with patch("apps.web.ci_discovery.fetch_linked_issue", partial(
        fetch_linked_issue, transport=public_api("/issues/12", invalid),
    )):
        app.button[0].click().run()
        assert not app.exception and not app.code
        assert any("Issue unavailable" in item.value for item in app.warning)
        assert "issue_preview" not in app.session_state
        assert app.text_area[0].value == valid["body"]
        assert app.session_state["criteria_source_revision"] == valid["updated_at"]


def test_issue_lookup_stops_if_the_loaded_source_changed():
    from functools import partial

    transport = api(
        ("/pulls/44", PR), ("/issues/12", ISSUE),
        ("/pulls/44", dict(PR, body="The link was removed during lookup.")),
    )
    with patch("apps.web.ci_discovery.fetch_linked_issue", partial(
        fetch_linked_issue, transport=transport,
    )):
        app = AppTest.from_function(_issue_panel).run()
        app.session_state["snapshot"] = public_snapshot()
        app.button[0].click().run()
        assert not app.exception
        assert app.session_state["snapshot"] is None
        assert not app.text_area
        assert any("The PR changed" in message.value for message in app.warning)

def _actions_with_results():
    from apps.web.ci_preparation import render_ci_preparation
    from tests.github.test_actions_discovery import public_review
    from tests.junit_audit_fixture import junit_audit_state

    bundle = junit_audit_state().bundle.model_copy(update={"review": public_review()})
    render_ci_preparation(
        bundle, widget_suffix="test", prepare_download=lambda x: x, review_saved=True,
    )


def _initial_field(app, label):
    field, = [field for field in app.text_input if field.label == f"Initial {label}"]
    return field


def test_copy_inspected_attempt_only_on_request_and_always_recheck_tested_commit():
    workflow = dict(RUN, event="pull_request", workflow_id=111, run_number=90)
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [workflow]},
    ))
    inspected = inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", workflow),
        ("/actions/runs/77/artifacts", httpx.Response(403)), ("/pulls/44", PR),
    ))
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected),
    ):
        app = AppTest.from_function(_actions_with_results).run()
        xml = b'<testsuite name="ci"><testcase name="export"/></testsuite>'
        app.file_uploader[0].set_value(("results.xml", xml, "application/xml")).run()
        assert len(app.button) == 1
        app.button[0].click().run()
        assert "Build #90" in app.selectbox[0].options[0]
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert not app.exception
        assert not _initial_field(app, "run ID").value
        assert not _initial_field(app, "tested commit").value
        assert app.number_input[1].value is None
        assert any("Workflow ID 111" in t.value and "pull_request" in t.value for t in app.text)
        assert any("merge commit" in w.value and "GITHUB_SHA" in w.value for w in app.warning)
        _initial_field(app, "tested commit").set_value(public_review().head_sha).run()
        copy = next(b for b in app.button if "Copy run 77" in b.label)
        copy.click().run()
        assert not app.exception
        assert _initial_field(app, "run ID").value == "77"
        assert app.number_input[1].value == 2
        assert _initial_field(app, "tested commit").value == ""
        assert _initial_field(app, "HTTPS attempt URL").value == (
            "https://github.com/sample/project/actions/runs/77/attempts/2"
        )
        # The picker stays available for drafting while provenance is incomplete.
        pickers = [item for item in app.multiselect if item.label.startswith("Tests for ")]
        assert pickers and not any(item.value for item in pickers)
        pickers[0].set_value(pickers[0].options[:1]).run()
        assert not any(c.label.startswith("I confirm the tested commit") for c in app.checkbox)
        assert not app.get("download_button")
        app.number_input[0].set_value(1).run()
        assert not any("Copy run" in b.label for b in app.button)
        assert app.number_input[1].value == 2
        assert not _initial_field(app, "tested commit").value
        app.number_input[0].set_value(2).run()
        assert not app.exception
        assert not any("Copy run" in b.label for b in app.button)
        assert _initial_field(app, "run ID").value == "77"
        assert app.number_input[1].value == 2
        assert not _initial_field(app, "tested commit").value
        next(b for b in app.button if b.label == "Inspect attempt").click().run()
        assert any("Copy run 77" in b.label for b in app.button)
        assert not _initial_field(app, "tested commit").value


@pytest.mark.parametrize("job", ["", "/job/41"])
def test_claimed_execution_for_the_inspected_skipped_attempt_stays_a_draft(job):
    workflow = dict(RUN, conclusion="skipped")
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [workflow]},
    ))
    inspected = inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", workflow),
        ("/actions/runs/77/artifacts", httpx.Response(403)), ("/pulls/44", PR),
    ))
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected),
    ):
        app = AppTest.from_function(_actions_with_results).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        xml = b'<testsuite name="ci"><testcase name="export"/></testsuite>'
        app.file_uploader[0].set_value(("results.xml", xml, "application/xml")).run()

        def mapping():
            assert not app.exception
            return next(p for p in app.multiselect if p.label.startswith("Tests for AC-01"))

        picked = mapping().options[:1]
        mapping().set_value(picked).run()
        url = "https://github.com/sample/project/actions/runs/77/attempts/"
        _initial_field(app, "run ID").set_value("77")
        app.number_input[1].set_value(2)
        _initial_field(app, "tested commit").set_value(public_review().head_sha)
        _initial_field(app, "HTTPS attempt URL").set_value(url + "2" + job).run()
        assert any("reports execution" in m.value and "skipped" in m.value for m in app.error)
        assert mapping().value == picked
        assert not any(c.label.startswith("I confirm the tested") for c in app.checkbox)
        assert not app.get("download_button")
        app.number_input[1].set_value(1)
        _initial_field(app, "HTTPS attempt URL").set_value(url + "1" + job).run()
        assert not app.error and mapping().value == picked
        confirm, = [c for c in app.checkbox if c.label.startswith("I confirm the tested")]
        assert not confirm.value and not app.get("download_button")


def test_skipped_attempt_cannot_supply_a_copy_shortcut_even_when_the_run_has_a_matching_zip():
    from hashlib import sha256
    from io import BytesIO
    from zipfile import ZipFile

    review = public_review()
    skipped = dict(RUN, conclusion="skipped")
    earlier = dict(RUN, run_attempt=1, conclusion="failure")
    runs = discover_runs(review, transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [skipped]},
    ))
    archive = BytesIO()
    xml = b'<testsuite name="ci"><testcase name="export"/></testsuite>'
    with ZipFile(archive, "w") as pack:
        pack.writestr("results.xml", xml)
    payload = archive.getvalue()
    entry = {"id": 88, "name": "results", "expired": False, "size_in_bytes": len(payload),
             "digest": "sha256:" + sha256(payload).hexdigest()}

    def inspect(run):
        number = run["run_attempt"]
        return inspect_attempt(review, runs.runs[0], number, transport=api(
            ("/pulls/44", PR), (f"/actions/runs/77/attempts/{number}", run),
            ("/actions/runs/77/artifacts", {"total_count": 1, "artifacts": [entry]}),
            ("/pulls/44", PR),
        ))

    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", side_effect=[
            inspect(skipped), inspect(earlier),
        ]),
    ):
        app = AppTest.from_function(_actions_with_results).run()
        app.button[0].click().run()
        assert "Latest attempt · skipped" in app.selectbox[0].options[0]
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        app.file_uploader[0].set_value(("results.xml", xml, "application/xml")).run()
        assert any("attempt 2 as skipped" in w.value for w in app.warning)
        assert not any(b.label.startswith("Copy run") for b in app.button)
        app.file_uploader[0].set_value(("upload.zip", payload, "application/zip")).run()
        app.selectbox[1].select("results.xml").run()
        assert not app.exception and not any(b.label.startswith("Copy run") for b in app.button)
        assert not any("ZIP bytes match" in s.value for s in app.success)
        assert any("#88" in w.value and "skipped" in w.value for w in app.warning)
        url = "https://github.com/sample/project/actions/runs/77/attempts/"
        _initial_field(app, "HTTPS attempt URL").set_value(url + "2").run()
        assert not any(b.label.startswith("Fill from URL") for b in app.button)
        _initial_field(app, "HTTPS attempt URL").set_value(url + "1").run()
        assert any(b.label.startswith("Fill from URL") for b in app.button)
        app.number_input[0].set_value(1).run()
        next(b for b in app.button if b.label == "Inspect attempt").click().run()
        assert not app.exception and not any("as skipped" in w.value for w in app.warning)
        assert any("Copy run 77 · attempt 1" in b.label for b in app.button)
        assert not _initial_field(app, "tested commit").value
        assert not any(c.value for c in app.checkbox if c.label.startswith("I confirm"))


def test_zip_suggests_only_live_digest_matches_and_leaves_attempt_unconfirmed():
    from hashlib import sha256
    from io import BytesIO
    from zipfile import ZipFile

    from scopeproof_core.schemas.models import normalized_criteria_sha256
    from tests.ci_comparison_fixture import ci_comparison_inputs
    from tests.junit_audit_fixture import junit_audit_state

    manifest = ci_comparison_inputs()[1]
    review = public_review()
    manifest.repository = review.repository
    manifest.pr_number = review.pr_number
    manifest.criteria_sha256 = normalized_criteria_sha256(junit_audit_state().bundle.criteria)
    manifest.expected_tests = {"AC-01": ["csv"]}
    url = "https://github.com/sample/project/actions/runs/88/attempts/1"
    manifest.runs = [manifest.runs[-1].model_copy(update={
        "head_sha": review.head_sha, "source_url": url, "outcomes": {"csv": "passed"},
    })]
    archive = BytesIO()
    with ZipFile(archive, "w") as pack:
        pack.writestr("other.json", manifest.model_dump_json())
        manifest.runs[0].source_url = "https://github.com/sample/project/actions/runs/88/job/42"
        pack.writestr("job.json", manifest.model_dump_json())
        earlier = "https://github.com/sample/project/actions/runs/77/attempts/1"
        manifest.runs[0].source_url = earlier
        pack.writestr("earlier.json", manifest.model_dump_json())
        manifest.runs[0].source_url = earlier + "/job/42"
        pack.writestr("earlier-job.json", manifest.model_dump_json())
        manifest.runs[0].source_url = "https://github.com/sample/project/actions/runs/77/job/42"
        manifest.runs[0].run_id = "77/attempts/1"
        pack.writestr("numbered-job.json", manifest.model_dump_json())
        pack.writestr("results.xml", b'<testsuite name="ci"><testcase name="csv"/></testsuite>')
    payload = archive.getvalue()
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    ))
    digest = "sha256:" + sha256(payload).hexdigest()
    artifacts = [
        {"id": 41, "name": "old", "expired": True, "size_in_bytes": len(payload), "digest": digest},
        {"id": 42, "name": "live", "expired": False, "size_in_bytes": len(payload),
         "digest": digest},
    ]
    inspected = inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": 2, "artifacts": artifacts}),
        ("/pulls/44", PR),
    ))
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected),
    ):
        app = AppTest.from_function(_actions_with_results).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        app.file_uploader[0].set_value(("raw.zip", payload, "application/zip")).run()
        assert not app.exception
        matches = [w.value for w in app.success if "run 77" in w.value]
        assert len(matches) == 1 and "#42" in matches[0] and "#41" not in matches[0]
        assert app.selectbox[1].value is None
        app.selectbox[1].select("results.xml").run()
        assert all(not w.value for w in app.text_input)

        def mismatch():
            assert not app.exception
            assert not any("run 77" in w.value for w in app.success)
            assert any("run 77" in w.value and "run 88" in w.value for w in app.warning)

        _initial_field(app, "run ID").set_value("88")
        app.number_input[1].set_value(1)
        _initial_field(app, "tested commit").set_value(review.head_sha)
        _initial_field(app, "HTTPS attempt URL").set_value(url).run()
        mismatch()
        assert _initial_field(app, "run ID").value == "88"
        next(b for b in app.button if "Copy run 77" in b.label).click().run()
        assert not _initial_field(app, "tested commit").value
        assert not any("run 88" in w.value for w in app.warning)
        _initial_field(app, "tested commit").set_value(review.head_sha).run()
        assert any("run 77" in w.value for w in app.success)
        direct = _initial_field(app, "HTTPS attempt URL").value
        # The ZIP preview runs even when a source is only partially entered.
        _initial_field(app, "tested commit").set_value("")
        for origin in ("https://github.com:8443", "http://github.com", "https://user@github.com"):
            alternate = direct.replace("https://github.com", origin)
            _initial_field(app, "HTTPS attempt URL").set_value(alternate).run()
            assert not app.exception
            assert not any("run 77" in w.value for w in app.success)
            assert any("Verify the report source separately" in c.value for c in app.caption)
            assert not any(c.label.startswith("I confirm") for c in app.checkbox)
        _initial_field(app, "tested commit").set_value(review.head_sha)
        _initial_field(app, "HTTPS attempt URL").set_value(direct).run()
        assert any("run 77" in w.value for w in app.success)

        def different_attempt():
            assert not app.exception
            assert not any("run 77" in w.value for w in app.success)
            assert any(
                "#42" in w.value and "run 77" in w.value and "cites attempt 1" in w.value
                and "inspected attempt 2" in w.value for w in app.warning
            )
            assert not any(c.value for c in app.checkbox if c.label.startswith("I confirm"))

        app.number_input[1].set_value(1)
        _initial_field(app, "HTTPS attempt URL").set_value(earlier).run()
        different_attempt()
        assert _initial_field(app, "tested commit").value == review.head_sha
        for member in ("earlier.json", "earlier-job.json", "numbered-job.json"):
            app.selectbox[1].select(member).run()
            different_attempt()
        app.selectbox[1].select("job.json").run()
        mismatch()
        app.selectbox[1].select("other.json").run()
        mismatch()
        assert any(url in t.value for t in app.text)
        assert not any(c.value for c in app.checkbox if c.label.startswith("I confirm"))
        app.number_input[0].set_value(1).run()
        assert not any("run 77" in w.value for w in app.success)
        assert not any("run 88" in w.value for w in app.warning)


def test_test_merge_name_hint_warns_on_matching_zip_without_claiming_tested_commit():
    from hashlib import sha256
    from io import BytesIO
    from zipfile import ZipFile

    archive = BytesIO()
    with ZipFile(archive, "w") as pack:
        pack.writestr("results.xml", b'<testsuite name="ci"><testcase name="csv"/></testsuite>')
    payload = archive.getvalue()
    head, merge = public_review().head_sha, "e" * 40
    pr = dict(PR, state="open", merged=False, mergeable=True, merge_commit_sha=merge)
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    ))
    entries = [
        {"id": i, "name": f"results-{token}-2", "size_in_bytes": len(payload), "expired": i == 5,
         "digest": "sha256:" + (sha256(payload).hexdigest() if i == 1 else str(i) * 64)}
        for i, token in enumerate(
            (merge.upper(), head, merge[:7], merge + "a", merge, f"{head}-{merge}"), 1,
        )
    ]

    def inspect(last):
        return inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
            ("/pulls/44", pr), ("/actions/runs/77/attempts/2", RUN),
            ("/actions/runs/77/artifacts", {"total_count": len(entries), "artifacts": entries}),
            ("/pulls/44", last),
        ))

    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", side_effect=[inspect(pr), inspect(PR)]),
    ):
        app = AppTest.from_function(_actions_with_results).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert not app.exception
        assert f"GitHub test merge · {merge}" in [t.value for t in app.text]
        grid, = [f.value for f in app.dataframe if "Artifact ID" in f.value]
        assert grid["Name hint"].tolist() == [
            "Test merge SHA", "PR head SHA", "Unknown", "Unknown", "—",
            "PR head SHA and test merge SHA",
        ]
        app.file_uploader[0].set_value(("upload.zip", payload, "application/zip")).run()
        assert any("#1" in w.value and "test merge SHA" in w.value for w in app.warning)
        assert app.selectbox[1].value is None
        app.selectbox[1].select("results.xml").run()
        assert any("#1" in w.value and "test merge SHA" in w.value for w in app.warning)
        assert not any("ZIP bytes match" in s.value for s in app.success)
        assert not any(b.label.startswith("Copy run 77") for b in app.button)
        assert not _initial_field(app, "tested commit").value
        assert not any(c.value for c in app.checkbox if c.label.startswith("I confirm"))

        def merge_error():
            return any("matches the inspected test merge" in err.value for err in app.error)

        _initial_field(app, "tested commit").set_value(merge[:7]).run()
        assert not merge_error()
        _initial_field(app, "tested commit").set_value(merge).run()
        assert merge_error() and not _initial_field(app, "run ID").value
        mode = "Use GitHub job summary for initial"
        next(c for c in app.checkbox if c.label.startswith(mode)).check().run()
        url = f"https://github.com/{public_review().repository}/actions/runs/77/attempts/2"
        summary = (f"PR head tested · {merge}\nAttempt · {url}\n"
                   f"ZIP SHA-256 · {sha256(payload).hexdigest()}")
        next(t for t in app.text_area if t.label == "Initial job summary").set_value(summary).run()
        assert merge_error() and not app.get("download_button")
        assert not any(c.label.startswith("I confirm the tested") for c in app.checkbox)
        app.button[1].click().run()
        assert not app.exception and not any(merge in t.value for t in app.text)
        assert not merge_error() and any("tested PR head differs" in err.value for err in app.error)
        next(c for c in app.checkbox if c.label.startswith(mode)).uncheck().run()
        assert not any("test merge SHA" in w.value for w in app.warning)
        assert any(b.label.startswith("Copy run 77") for b in app.button)
        assert not _initial_field(app, "tested commit").value


def test_report_only_artifact_name_disagrees_with_inspected_attempt_without_assigning_it():
    from hashlib import sha256
    from io import BytesIO
    from zipfile import ZipFile

    archive = BytesIO()
    with ZipFile(archive, "w") as pack:
        pack.writestr("results.xml", b'<testsuite name="ci"><testcase name="csv"/></testsuite>')
    payload = archive.getvalue()
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    ))

    def inspect(*names):
        artifacts = [
            {"id": number, "name": name, "expired": False, "size_in_bytes": len(payload),
             "digest": "sha256:" + sha256(payload).hexdigest()}
            for number, name in enumerate(names, 41)
        ]
        return inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
            ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
            ("/actions/runs/77/artifacts", {"total_count": len(names), "artifacts": artifacts}),
            ("/pulls/44", PR),
        ))

    earlier, current = "junit-77-attempt-1", "junit-77-attempt-2"
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", side_effect=[
            inspect(earlier), inspect(current, earlier), inspect("junit-88-attempt-2"),
            inspect("junit-77-attempt-3"), inspect(current), inspect(earlier + "-other"),
        ]),
    ):
        app = AppTest.from_function(_actions_with_results).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        app.file_uploader[0].set_value(("upload.zip", payload, "application/zip")).run()

        def check_warning(identity, *, link=False):
            assert not app.exception
            assert not any("ZIP bytes match" in w.value for w in app.success)
            assert any(
                identity in w.value and "inspected run 77, attempt 2" in w.value
                for w in app.warning
            )
            assert not any(b.label.startswith("Copy run 77") for b in app.button)
            links = [m.value for m in app.markdown if "Open suggested attempt" in m.value]
            assert links == ([
                "[Open suggested attempt 1 on GitHub]"
                "(https://github.com/sample/project/actions/runs/77/attempts/1)"
            ] if link else [])
            assert not any(c.value for c in app.checkbox if c.label.startswith("I confirm"))

        check_warning("#41 suggests run 77, attempt 1", link=True)
        assert app.selectbox[1].value is None
        app.selectbox[1].select("results.xml").run()
        check_warning("#41 suggests run 77, attempt 1", link=True)
        assert all(not field.value for field in app.text_input)
        assert app.number_input[1].value is None
        app.button[1].click().run()
        check_warning("#42 suggests run 77, attempt 1")
        app.button[1].click().run()
        check_warning("#41 suggests run 88, attempt 2")
        app.button[1].click().run()
        check_warning("#41 suggests run 77, attempt 3")
        for _ in range(2):
            app.button[1].click().run()
            assert not app.exception
            assert not any("suggests run" in w.value for w in app.warning)
            assert any("ZIP bytes match #41" in m.value for m in app.success)
            assert not any("Open suggested attempt" in m.value for m in app.markdown)
            assert any(b.label.startswith("Copy run 77") for b in app.button)
            assert all(not field.value for field in app.text_input)
            assert app.number_input[1].value is None


def test_artifact_list_distinguishes_size_name_and_shared_zip_digests_before_upload():
    from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
    from tests.github.test_actions_discovery import _inspect_artifacts

    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    ))
    digest = "sha256:" + "a" * 64
    inspected = _inspect_artifacts(
        {"name": "junit-77-attempt-1", "digest": digest},
        {"name": "junit-77-attempt-2", "digest": digest, "size_in_bytes": MAX_CI_ARTIFACT_BYTES},
        {"name": "junit-77-attempt-2", "expired": True, "digest": digest},
        {"name": "junit-88-attempt-2", "size_in_bytes": MAX_CI_ARTIFACT_BYTES + 1},
        {"name": "junit-77-attempt-2-debug", "size_in_bytes": 0},
        {"name": "other", "digest": "sha256:" + "b" * 64},
    )
    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", return_value=inspected) as inspect,
    ):
        app = AppTest.from_function(_actions_panel).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert not app.exception
        table, = [f.value for f in app.dataframe if "Artifact ID" in f.value]
        rows = table.set_index("Artifact ID")
        assert rows.loc["#1", "Name hint"] == "Other attempt · 1"
        assert rows.loc["#2", "Name hint"] == "Selected attempt · 2"
        assert rows.loc["#2", "ZIP size check"] == "Within 4 MiB"
        assert rows.loc["#3", "ZIP size check"] == "Expired"
        assert rows.loc["#3", "ZIP digest"] == "—"
        assert rows.loc["#4", "Name hint"] == "Other run · 88"
        assert rows.loc["#4", "ZIP size check"] == "Over 4 MiB"
        assert rows.loc["#5", "Name hint"] == "Unknown"
        assert rows.loc["#5", "ZIP size check"] == "Empty"
        assert rows.loc["#5", "ZIP digest"] == "Unavailable"
        assert rows.loc["#6", "ZIP digest"] == "Available"
        assert rows.loc["#2", "ZIP digest"] == "Same as #1"
        assert sum(c.value == digest for c in app.code) == 1
        assert any("#1, #2" in c.value and "same ZIP digest" in c.value for c in app.warning)
        assert not app.success and not app.file_uploader
        app.number_input[0].set_value(1).run()
        assert not app.dataframe and not any("same ZIP digest" in c.value for c in app.warning)
        inspect.assert_called_once()


def test_artifact_preview_explains_size_limits_and_expired_report_recovery():
    from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES

    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    ))
    artifacts = [
        {"id": 41, "name": "large", "expired": False,
         "size_in_bytes": MAX_CI_ARTIFACT_BYTES + 1, "digest": "sha256:" + "1" * 64},
        {"id": 42, "name": "boundary", "expired": False,
         "size_in_bytes": MAX_CI_ARTIFACT_BYTES},
        {"id": 43, "name": "old", "expired": True,
         "size_in_bytes": MAX_CI_ARTIFACT_BYTES + 2, "digest": "sha256:" + "3" * 64},
    ]

    def inspect(rows):
        return inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
            ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
            ("/actions/runs/77/artifacts", {"total_count": 4, "artifacts": rows}),
            ("/pulls/44", PR),
        ))

    with (
        patch("apps.web.ci_discovery.discover_runs", return_value=runs),
        patch("apps.web.ci_discovery.inspect_attempt", side_effect=[
            inspect(artifacts), inspect(artifacts[-1:]),
        ]),
    ):
        app = AppTest.from_function(_actions_panel).run()
        app.button[0].click().run()
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert not app.exception
        warnings = [w.value for w in app.warning if "4 MiB ZIP limit" in w.value]
        assert len(warnings) == 1 and "#41" in warnings[0]
        assert "#42" not in warnings[0] and "#43" not in warnings[0]
        assert "individual" in warnings[0] and "1 MiB" in warnings[0]
        assert any("1" * 64 in b.value for b in app.code)
        assert not any("3" * 64 in b.value for b in app.code)
        assert not any("visible artifacts have expired" in c.value for c in app.caption)

        app.button[1].click().run()
        assert not app.exception
        assert not any("4 MiB ZIP limit" in w.value for w in app.warning)
        assert any("visible artifacts have expired" in c.value and "retained" in c.value
                   for c in app.caption)
        assert any("Only part" in c.value for c in app.caption)
        assert not any("sha256:" in b.value for b in app.code)


def test_reviewer_sees_why_an_otherwise_matching_run_was_excluded():
    conflict = dict(RUN, pull_requests=[{"number": 44, "head": {"sha": "c" * 40}}])
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [conflict]},
    ))
    with patch("apps.web.ci_discovery.discover_runs", return_value=runs):
        app = AppTest.from_function(_actions_panel).run()
        app.button[0].click().run()
        assert not app.exception and not app.selectbox
        assert any("PR head or base" in w.value and "1 run" in w.value for w in app.warning)
        assert not any(b.label == "Inspect attempt" for b in app.button)


def test_issue_candidates_do_not_include_example_or_hidden_references():
    body = "Example `Fixes #9`. <!-- Fixes #8 --> Fixes #12\n~~~\nCloses #10\n~~~"
    snapshot = public_snapshot().model_copy(update={"description": body})
    with (
        patch("tests.github.test_actions_discovery.public_snapshot", return_value=snapshot),
        patch("apps.web.ci_discovery.fetch_linked_issue") as fetch,
    ):
        app = AppTest.from_function(_issue_panel).run()
        assert not app.exception and app.selectbox[0].options == ["12"]
        assert app.text_area[0].value == ""
        fetch.assert_not_called()
