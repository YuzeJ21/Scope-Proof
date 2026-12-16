"""Streamlit exercises with local transport and fixtures only."""

from unittest.mock import patch

import httpx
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


def test_runs_require_explicit_read_and_inspection_and_never_assign_tested_sha():
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 5, "workflow_runs": [RUN]},
    ))
    inspected = inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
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
        assert any("merge commit" in message.value for message in app.warning)
        assert app.code[0].value == "https://github.com/sample/project/actions/runs/77/attempts/2"
        assert any("Artifact listing unavailable" in item.value for item in app.caption)
        assert not app.text_input and not app.file_uploader
        app.number_input[0].set_value(1).run()
        assert not any("merge commit" in message.value for message in app.warning)
        read.side_effect = GitHubRateLimited()
        app.button[0].click().run()
        assert not app.exception
        assert not app.selectbox
        assert any("manual upload" in item.value for item in app.warning)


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


def test_issue_lookup_stops_if_the_loaded_source_changed():
    from scopeproof_core.github.discovery import ChangedPullRequest

    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=ChangedPullRequest()):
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


def test_copy_inspected_attempt_only_on_request_and_always_recheck_tested_commit():
    runs = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    ))
    inspected = inspect_attempt(public_review(), runs.runs[0], 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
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
        app.selectbox[0].select(77).run()
        app.button[1].click().run()
        assert not app.exception
        assert not app.text_input[0].value and not app.text_input[1].value
        assert app.number_input[1].value is None
        app.text_input[1].set_value(public_review().head_sha).run()
        copy = next(b for b in app.button if "Copy run 77" in b.label)
        copy.click().run()
        assert not app.exception
        assert app.text_input[0].value == "77"
        assert app.number_input[1].value == 2
        assert app.text_input[1].value == ""
        assert app.text_input[2].value == "https://github.com/sample/project/actions/runs/77/attempts/2"
        assert not app.multiselect
        app.number_input[0].set_value(1).run()
        assert not any("Copy run" in b.label for b in app.button)
        assert app.number_input[1].value == 2
        assert not app.text_input[1].value
