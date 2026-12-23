"""Integration with the PR viewer and the guarded review store."""

from unittest.mock import patch

import pytest

from scopeproof_core.github.client import GitHubNetworkError, PrivateOrInaccessibleRepository
from scopeproof_core.github.discovery import ChangedPullRequest, fetch_linked_issue
from tests.github.test_actions_discovery import ISSUE, public_api, public_snapshot


def test_full_workbench_copies_issue_source_but_requires_preparation_and_confirmation():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    with (
        patch("scopeproof_core.github.client.GitHubClient.fetch_pull_request",
              return_value=public_snapshot()) as refresh,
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
        app.button(key="fetch_pr").click().run()
        assert not app.exception
        assert app.text_area(key="requirements_input").value == ISSUE["body"]
        app.button(key="prepare_criteria").click().run()
        assert not app.exception
        assert app.text_input(key="criteria_source_reference").value.endswith("/issues/12")
        assert app.text_input(key="criteria_source_revision").value == ISSUE["updated_at"]
        assert app.button(key="confirm_criteria").disabled
        assert not app.session_state["criteria_confirmed"]

        app.text_area(key="requirements_input").set_value("").run()
        app.button(key="discard_requirements_draft").click().run()
        assert app.text_area(key="requirements_input").value == ISSUE["body"]
        assert app.text_input(key="criteria_source_reference").value.endswith("/issues/12")
        assert app.text_input(key="criteria_source_revision").value == ISSUE["updated_at"]
        app.text_input(key="criteria_source_confirmer").set_value("Fixture reviewer").run()
        app.button(key="confirm_criteria").click().run()
        assert not app.exception
        confirmed = app.session_state["criteria_source_provenance"]
        assert confirmed is not None and app.session_state["criteria_confirmed"]
        assert not app.button(key="run_analysis").disabled
        criteria = app.session_state["criteria"]
        reference = app.text_input(key="criteria_source_reference").value
        refresh.side_effect = GitHubNetworkError("PR unavailable")
        app.button(key="fetch_pr").click().run()
        assert not app.exception
        assert app.session_state["criteria_source_provenance"] == confirmed
        assert app.session_state["criteria_confirmed"]
        assert app.text_input(key="criteria_source_confirmer").value == "Fixture reviewer"
        assert app.text_input(key="criteria_source_reference").value == reference
        assert app.text_input(key="criteria_source_revision").value == ISSUE["updated_at"]

        refresh.side_effect = None
        refresh.return_value = public_snapshot().model_copy(
            update={"repository": "Sample/Project", "head_sha": "b" * 40},
        )
        app.button(key="fetch_pr").click().run()
        assert not app.exception
        assert app.session_state["snapshot"] == refresh.return_value
        assert app.session_state["criteria"] == criteria
        assert app.text_input(key="criteria_source_reference").value == reference
        assert app.text_input(key="criteria_source_revision").value == ISSUE["updated_at"]
        assert app.text_input(key="criteria_source_confirmer").value == ""
        assert app.session_state["criteria_source_provenance"] is None
        assert app.button(key="confirm_criteria").disabled
        assert app.button(key="run_analysis").disabled
        assert not app.session_state["criteria_confirmed"]
        fetch.assert_called_once()


def _adopt_revision(app):
    return next(b for b in app.button if b.key and b.key.startswith("adopt_issue_revision_"))


def _confirmed_issue_draft():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.session_state["snapshot"] = public_snapshot()
    app.run()
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue):
        next(b for b in app.button if b.label == "Read public issue").click().run()
        next(b for b in app.button if b.label.startswith("Use description")).click().run()
    app.button(key="prepare_criteria").click().run()
    app.text_input(key="criteria_source_confirmer").set_value("Fixture reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception
    assert app.session_state["criteria_confirmed"]
    return app, issue


def test_issue_revision_replacement_needs_consent_for_the_exact_edit_and_new_description():
    app, issue = _confirmed_issue_draft()
    confirmed = app.session_state["criteria_source_provenance"]
    update = issue.model_copy(update={
        "body": "Export CSV with a header", "updated_at": "2026-12-01T09:00:00Z",
    })
    revised = update.model_copy(update={"body": "Export CSV with a timestamp"})

    def reread():
        next(b for b in app.button if b.label == "Read public issue").click().run()
        assert not app.exception

    def consent():
        next(c for c in app.checkbox if c.label.startswith("Replace my requirements")).check().run()

    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[update, revised]) as read:
        reread()
        assert any("Issue #12" in w.value and "newer" in w.value for w in app.warning)
        diff = next(c.value for c in app.code if c.value.startswith("--- Draft"))
        assert f"-{issue.body}" in diff and f"+{update.body}" in diff
        assert app.session_state["criteria_source_provenance"] == confirmed
        assert app.text_area(key="requirements_input").value == issue.body
        assert _adopt_revision(app).disabled
        consent()
        assert not _adopt_revision(app).disabled
        app.text_input(key="criterion_text_AC-01").set_value("An unsaved change").run()
        assert _adopt_revision(app).disabled
        consent()
        reread()
        assert _adopt_revision(app).disabled
        assert app.text_input(key="criterion_text_AC-01").value == "An unsaved change"
        consent()
        _adopt_revision(app).click().run()
        assert not app.exception
        assert read.call_count == 2

    assert app.text_area(key="requirements_input").value == revised.body
    assert not app.session_state["criteria"]
    assert not app.session_state["criteria_confirmed"]
    assert app.session_state["criteria_source_provenance"] is None
    assert app.button(key="run_analysis").disabled
    app.button(key="prepare_criteria").click().run()
    assert app.text_input(key="criterion_text_AC-01").value == revised.body
    assert app.text_input(key="criteria_source_revision").value == revised.updated_at
    assert not app.text_input(key="criteria_source_confirmer").value
    assert app.button(key="confirm_criteria").disabled
    app.text_input(key="criteria_source_confirmer").set_value("Fixture reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception
    assert app.session_state["criteria_source_provenance"].source_revision == revised.updated_at
    assert not app.button(key="run_analysis").disabled


def test_issue_revision_with_identical_text_preserves_normalized_edits_and_resets_confirmation():
    app, issue = _confirmed_issue_draft()
    updated = issue.model_copy(update={"updated_at": "2026-12-01T09:00:00Z"})
    app.text_input(key="criterion_text_AC-01").set_value("Local normalization").run()
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=updated):
        next(b for b in app.button if b.label == "Read public issue").click().run()
    assert not app.exception
    assert any("description matches" in c.value for c in app.caption)
    assert not _adopt_revision(app).disabled
    _adopt_revision(app).click().run()
    assert not app.exception
    assert app.text_input(key="criterion_text_AC-01").value == "Local normalization"
    assert app.text_input(key="criteria_source_revision").value == updated.updated_at
    assert not app.session_state["criteria_confirmed"]
    assert app.button(key="run_analysis").disabled
    assert app.button(key="confirm_criteria").disabled


def test_issue_revision_does_not_replace_empty_older_or_unrelated_sources():
    app, issue = _confirmed_issue_draft()
    confirmed = app.session_state["criteria_source_provenance"]
    empty = issue.model_copy(update={"updated_at": "2026-12-01T09:00:00Z", "body": None})
    older = issue.model_copy(update={"updated_at": "2026-09-01T09:00:00Z"})
    other = empty.model_copy(update={"number": 21, "body": "Unrelated requirement"})
    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[empty, older, other]):
        for item in (empty, older, other):
            if item.number != issue.number:
                next(s for s in app.selectbox if s.label == "Referenced issue").select(21).run()
            next(b for b in app.button if b.label == "Read public issue").click().run()
            assert not app.exception
            assert not any(b.key and b.key.startswith("adopt_issue_revision_") for b in app.button)
            assert app.session_state["criteria_source_provenance"] == confirmed
            assert app.session_state["criteria_confirmed"]
            assert app.text_area(key="requirements_input").value == issue.body


@pytest.mark.parametrize("replacement", [None, "", " \n "], ids=["discard", "erase", "blank"])
def test_discarding_unprepared_issue_releases_its_source_before_manual_entry(replacement):
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.session_state["snapshot"] = public_snapshot()
    app.run()
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue) as fetch:
        next(b for b in app.button if b.label == "Read public issue").click().run()
        next(b for b in app.button if b.label.startswith("Use description")).click().run()
        assert app.text_area(key="requirements_input").value == issue.body
        if replacement is None:
            app.button(key="discard_requirements_draft").click().run()
        else:
            app.text_area(key="requirements_input").set_value(replacement).run()
        assert not app.exception
        assert not app.text_area(key="requirements_input").value
        assert any(b.label.startswith("Use description") for b in app.button)
        app.text_area(key="requirements_input").set_value("Export a manual report").run()
        app.button(key="prepare_criteria").click().run()
        assert not app.exception
        assert app.text_input(key="criteria_source_reference").value == ""
        assert app.text_input(key="criteria_source_revision").value == ""
        assert app.button(key="confirm_criteria").disabled
        assert app.button(key="run_analysis").disabled
        fetch.assert_called_once()


@pytest.mark.parametrize("error", [
    ChangedPullRequest(), PrivateOrInaccessibleRepository(observed_non_public=True),
])
def test_invalidated_issue_lookup_keeps_drafts_bound_to_the_original_pr(error):
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    original = public_snapshot()
    app.session_state["snapshot"] = original
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    issue = fetch_linked_issue(original, 12, transport=public_api("/issues/12", ISSUE))
    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[issue, error]):
        next(b for b in app.button if b.label == "Read public issue").click().run()
        next(b for b in app.button if b.label.startswith("Use description")).click().run()
        app.button(key="prepare_criteria").click().run()
        app.text_input(key="criterion_text_AC-01").set_value("Edited criterion").run()
        app.text_area(key="requirements_input").set_value("Draft revision").run()
        next(b for b in app.button if b.label == "Read public issue").click().run()
    assert not app.exception
    assert app.session_state["snapshot"] is None
    assert not app.session_state["candidate_files"]
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/45").run()
    assert not app.exception
    assert app.button(key="run_analysis").disabled
    assert app.button(key="fetch_pr").disabled
    assert app.text_area(key="requirements_input").value == "Draft revision"
    assert app.text_input(key="criterion_text_AC-01").value == "Edited criterion"

    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    assert not app.button(key="fetch_pr").disabled
    updated = original.model_copy(update={"head_sha": "b" * 40})
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request", return_value=updated,
        ),
        patch("scopeproof_core.github.client.GitHubClient.fetch_candidate_files", return_value=[]),
    ):
        app.button(key="fetch_pr").click().run()
    assert not app.exception
    assert app.session_state["snapshot"] == updated
    assert app.text_area(key="requirements_input").value == "Draft revision"
    assert app.text_input(key="criterion_text_AC-01").value == "Edited criterion"
    assert app.text_input(key="criteria_source_reference").value.endswith("/issues/12")
    assert app.text_input(key="criteria_source_revision").value == issue.updated_at
    assert not app.session_state["criteria_confirmed"]
    assert app.button(key="run_analysis").disabled


def test_active_review_recovers_matching_source_without_reopening():
    from scopeproof_core.storage.json_store import default_local_review_directory

    app, _ = _confirmed_issue_draft()
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    app.button(key="run_analysis").click().run()
    state = app.session_state["review_state"]
    path = default_local_review_directory() / f"{state.review.review_id}.json"
    original = path.read_bytes()
    assert not any(b.key == "load_reviewed_source" for b in app.button)
    changed = public_snapshot().model_copy(update={"base_sha": "c" * 40})
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            side_effect=[changed, public_snapshot()],
        ) as fetch,
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            side_effect=[GitHubNetworkError("Files unavailable."), []],
        ),
    ):
        app.button(key="fetch_pr").click().run()
        assert not app.exception
        assert app.session_state["reopened_review_id"] is None
        assert not app.session_state["source_authority_guard"].allows(state)
        assert app.button(key="fetch_pr").label == "Fetch public PR"
        assert any(
            app.button(key="load_reviewed_source").label in w.value
            and app.button(key="fetch_pr").label in w.value
            for w in app.warning
        )
        assert not app.button(key="load_reviewed_source").disabled
        app.text_input(key="new_criterion_text").set_value("Unsubmitted edit").run()
        assert app.button(key="load_reviewed_source").disabled
        app.button(key="clear_criteria_authoring_drafts").click().run()
        assert not app.button(key="load_reviewed_source").disabled
        app.button(key="load_reviewed_source").click().run()
        assert fetch.call_count == 2
    assert not app.exception
    assert app.session_state["source_authority_guard"].allows(state)
    assert app.session_state["reopened_review_id"] is None
    assert app.session_state["review_state"] == state
    assert not any(b.key == "load_reviewed_source" for b in app.button)
    assert any("Matching reviewed source loaded" in s.value for s in app.success)
    assert not app.download_button(key="download_json").disabled
    assert path.read_bytes() == original


def test_fresh_head_conflict_during_discovery_retires_saved_authority():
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
