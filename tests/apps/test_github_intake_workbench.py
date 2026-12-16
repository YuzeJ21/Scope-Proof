"""Integration with the PR viewer and the guarded review store."""

from unittest.mock import patch

from scopeproof_core.github.discovery import fetch_linked_issue
from tests.github.test_actions_discovery import ISSUE, public_api, public_snapshot


def test_full_workbench_copies_issue_source_but_requires_preparation_and_confirmation():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    with (
        patch("scopeproof_core.github.client.GitHubClient.fetch_pull_request",
              return_value=public_snapshot()),
        patch("scopeproof_core.github.client.GitHubClient.fetch_candidate_files", return_value=[]),
        patch("apps.web.ci_discovery.fetch_linked_issue", return_value=fetch_linked_issue(
            public_snapshot(), 12, transport=public_api("/issues/12", ISSUE),
        )) as fetch,
    ):
        app.button(key="fetch_pr").click().run()
        assert not app.exception
        fetch.assert_not_called()
        next(b for b in app.button if b.label == "Read public issue").click().run()
        next(b for b in app.button if b.label.startswith("Use description")).click().run()
        assert not app.exception
        assert app.text_area(key="requirements_input").value == ISSUE["body"]
        assert not app.session_state["criteria"]
        app.button(key="prepare_criteria").click().run()
        assert not app.exception
        assert app.text_input(key="criteria_source_reference").value.endswith("/issues/12")
        assert app.text_input(key="criteria_source_revision").value == ISSUE["updated_at"]
        assert app.button(key="confirm_criteria").disabled
        assert not app.session_state["criteria_confirmed"]


def test_fresh_head_conflict_during_discovery_retires_saved_authority():
    from scopeproof_core.github.discovery import ChangedPullRequest
    from tests.apps.test_source_attachment_safety import simulated_live_saved_source

    app, state, _, _, store = simulated_live_saved_source()
    next(t for t in app.toggle if t.label.startswith("Prepare CI")).set_value(True).run()
    with patch("apps.web.ci_discovery.discover_runs", side_effect=ChangedPullRequest(
        "The PR head changed.",
    )) as read:
        next(t for t in app.button if t.label == "Refresh GitHub runs").click().run()
        read.assert_called_once()
    assert not app.exception
    assert not app.session_state["source_authority_guard"].allows(state)
    assert not any(t.label == "Refresh GitHub runs" for t in app.button)
    assert store.load(state.review.review_id) == state
