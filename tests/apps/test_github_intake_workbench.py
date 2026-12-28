"""Integration with the PR viewer and the guarded review store."""

from unittest.mock import patch

import pytest

from scopeproof_core.github.client import GitHubNetworkError, PrivateOrInaccessibleRepository
from scopeproof_core.github.discovery import ChangedPullRequest, fetch_linked_issue
from scopeproof_core.schemas.models import RepositoryVisibility, source_text_sha256
from tests.github.test_actions_discovery import ISSUE, public_api, public_snapshot

PR_DRAFT = "Use PR description as an unconfirmed draft"
PR_TEXT = (
    "## Acceptance Criteria\n- [x] Keep filters\n- [ ] Export totals\n"
    "## Notes\n![preview](https://example.invalid/preview.png)"
)


def test_public_pr_description_is_an_opt_in_draft_bound_to_the_text_not_the_head():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    url = "https://github.com/sample/project/pull/44"
    app.text_input(key="pr_url").set_value(url).run()
    snapshot = public_snapshot().model_copy(update={
        "description": PR_TEXT, "html_url": "https://example.invalid/untrusted",
    })
    with (
        patch("scopeproof_core.github.client.GitHubClient.fetch_pull_request",
              return_value=snapshot) as refresh,
        patch("scopeproof_core.github.client.GitHubClient.fetch_candidate_files", return_value=[]),
        patch("apps.web.ci_discovery.fetch_linked_issue") as fetch,
    ):
        app.button(key="fetch_pr").click().run()
        assert not app.exception
        assert PR_TEXT in [node.value for node in app.code]
        assert not app.text_area(key="requirements_input").value
        assert not any(b.label == "Read public issue" for b in app.button)
        next(b for b in app.button if b.label == PR_DRAFT).click().run()
        assert app.text_area(key="requirements_input").value == PR_TEXT
        assert not app.session_state["criteria"] and app.button(key="run_analysis").disabled
        assert not any(b.label == PR_DRAFT for b in app.button)
        assert app.toggle(key="checklist_mode").value
        assert any("L2 · AC-01   Keep filters" in el.value for el in app.code)
        digest = source_text_sha256(PR_TEXT)
        app.button(key=f"prepare_list_{digest}").click().run()
        assert not app.exception
        assert [c.text for c in app.session_state["criteria"]] == ["Keep filters", "Export totals"]
        assert app.text_input(key="criteria_source_reference").value == url
        revision = app.text_input(key="criteria_source_revision").value
        assert revision == f"PR description SHA-256 {digest}"
        assert app.button(key="confirm_criteria").disabled
        assert app.button(key="run_analysis").disabled
        app.text_input(key="criteria_source_confirmer").set_value("Reviewer").run()
        app.button(key="confirm_criteria").click().run()
        assert not app.exception and not app.button(key="run_analysis").disabled
        assert app.session_state["criteria_source_provenance"].source_text_sha256 == digest
        refresh.assert_called_once()
        fetch.assert_not_called()

        refresh.return_value = snapshot.model_copy(update={"description": "- New terms"})
        app.button(key="fetch_pr").click().run()
        assert not app.exception
        assert any("PR description has changed" in w.value for w in app.warning)
        assert app.text_area(key="requirements_input").value == PR_TEXT
        assert app.text_input(key="criteria_source_revision").value.endswith(digest)
        app.text_input(key="criteria_source_confirmer").set_value("Reviewer").run()
        assert app.button(key="confirm_criteria").disabled
        assert any("Confirmation and analysis are paused" in w.value for w in app.warning)
        assert not app.session_state["criteria_confirmed"]
        assert app.button(key="run_analysis").disabled


@pytest.mark.parametrize("via_discovery", [False, True])
def test_saved_pr_checklist_rechecks_the_description_even_on_the_same_commit(via_discovery):
    from scopeproof_core.storage.json_store import default_local_review_directory
    from tests.apps.test_source_attachment import reopen
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    url = "https://github.com/sample/project/pull/44"
    app.text_input(key="pr_url").set_value(url).run()
    snapshot = public_snapshot().model_copy(update={"description": PR_TEXT})
    changed = snapshot.model_copy(update={"description": PR_TEXT.replace("totals", "taxes")})
    with (
        patch("scopeproof_core.github.client.GitHubClient.fetch_pull_request",
              return_value=snapshot) as refresh,
        patch("scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
              return_value=[]) as candidates,
    ):
        app.button(key="fetch_pr").click().run()
        next(b for b in app.button if b.label == PR_DRAFT).click().run()
        app.toggle(key="checklist_mode").set_value(True).run()
        app.button(key=f"prepare_list_{source_text_sha256(PR_TEXT)}").click().run()
        app.text_input(key="criteria_source_confirmer").set_value("Test reviewer").run()
        app.button(key="confirm_criteria").click().run()
        app.button(key="run_analysis").click().run()
        assert not app.exception
        state = app.session_state["review_state"]
        path = default_local_review_directory() / f"{state.review.review_id}.json"
        original = path.read_bytes()
        if via_discovery:
            from functools import partial

            from scopeproof_core.github.discovery import discover_runs
            from tests.github.test_actions_discovery import PR, api

            next(t for t in app.toggle if t.label.startswith("Prepare CI")).set_value(True).run()
            transport = api(("/pulls/44", dict(PR, body=changed.description)))
            with patch("apps.web.ci_discovery.discover_runs", partial(
                discover_runs, transport=transport,
            )):
                next(t for t in app.button if t.label == "Refresh GitHub runs").click().run()
            assert not app.exception
            assert not app.session_state["source_authority_guard"].allows(state)
            assert not any(t.label == "Refresh GitHub runs" for t in app.button)
            assert app.download_button(key="download_json").disabled
            assert app.button(key="record_final_acceptance").disabled
            messages = [*app.error, *app.warning, *app.text]
            assert any("PR description" in item.value for item in messages)
            assert app.session_state["review_state"] == state and path.read_bytes() == original
            return
        app = reopen(state.review.review_id)
        assert not app.button(key="load_reviewed_source").disabled
        assert state.criteria_revision.source_text == PR_TEXT
        assert not state.review.final_acceptance
        refresh.return_value = changed
        candidates.reset_mock()
        app.button(key="load_reviewed_source").click().run()
        assert not app.exception
        assert not app.session_state["source_authority_guard"].allows(state)
        assert app.download_button(key="download_json").disabled
        assert app.button(key="record_final_acceptance").disabled
        assert any("PR description" in item.value for item in [*app.error, *app.warning, *app.text])
        assert not app.session_state["snapshot"]
        assert app.session_state["review_state"] == state and path.read_bytes() == original
        candidates.assert_not_called()
        app.button(key="fetch_pr").click().run()
        assert not app.exception and not app.session_state["criteria_confirmed"]
        assert app.button(key="run_analysis").disabled
        assert app.text_area(key="requirements_input").value == PR_TEXT
        assert any("PR description has changed" in w.value for w in app.warning)
        assert next(b for b in app.button if b.label == "Stage updated PR description").disabled
        assert path.read_bytes() == original


def test_restage_unchanged_checklist_keeps_edits_and_requires_confirmation():
    from scopeproof_core.schemas.models import EvidenceLevel, Priority
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    snapshot = public_snapshot().model_copy(update={"description": PR_TEXT})
    app.session_state["snapshot"] = snapshot
    app.run()
    next(b for b in app.button if b.label == PR_DRAFT).click().run()
    app.button(key=f"prepare_list_{source_text_sha256(PR_TEXT)}").click().run()
    app.selectbox(key="criterion_priority_AC-01").set_value(Priority.SHOULD_HAVE)
    app.selectbox(key="criterion_level_AC-02").set_value(EvidenceLevel.E3)
    app.text_input(key="criterion_text_AC-01").set_value("Keep active filters").run()
    app.text_input(key="criteria_source_confirmer").set_value("Fixture reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception and app.session_state["criteria_confirmed"]

    def preview(body):
        app.session_state["snapshot"] = snapshot.model_copy(update={"description": body})
        app.run()
        assert not app.exception and app.button(key="run_analysis").disabled
        return [b for b in app.button if b.label == "Update description and keep criterion edits"]

    updated = "## Background\nFollow the latest draft.\n" + PR_TEXT
    def changed_rows():
        return [
            row for table in app.dataframe if "Checklist wording" in table.value
            for row in table.value.to_dict("records")
        ]

    assert not preview(updated.replace("totals", "taxes"))
    assert changed_rows() == [
        {"Checklist wording": "Export totals", "Change": "Draft only",
         "Draft list": "#2 · L3", "Updated list": "—"},
        {"Checklist wording": "Export taxes", "Change": "Update only",
         "Draft list": "—", "Updated list": "#2 · L5"},
    ]
    assert not preview("- Export totals\n- Keep filters\n- Keep filters")
    assert [row["Change"] for row in changed_rows()] == ["Repeated wording", "Position changed"]
    assert changed_rows()[0]["Updated list"] == "#2 · L2, #3 · L3"
    assert app.text_input(key="criterion_text_AC-01").value == "Keep active filters"
    assert app.text_area(key="requirements_input").value == PR_TEXT
    keep, = preview(updated)
    assert not changed_rows()
    assert app.text_area(key="requirements_input").value == PR_TEXT
    keep.click()
    # The old click cannot stage a different revision, even with the same list.
    updated += "\nNew review context"
    keep, = preview(updated)
    assert app.text_area(key="requirements_input").value == PR_TEXT
    app.text_input(key="criterion_text_AC-02").set_value("Export matching totals").run()
    keep, = preview(updated)
    keep.click().run()
    assert not app.exception and not app.session_state["criteria_confirmed"]
    assert not app.session_state["criteria_source_provenance"]
    assert app.button(key="run_analysis").disabled and app.button(key="confirm_criteria").disabled
    assert not app.text_input(key="criteria_source_confirmer").value
    assert app.text_area(key="requirements_input").value == updated
    assert app.text_input(key="criterion_text_AC-01").value == "Keep active filters"
    assert app.text_input(key="criterion_text_AC-02").value == "Export matching totals"

    def check_editor_sources():
        for cid, line, original, edited in (
            ("AC-01", "L4", "Keep filters", "Keep active filters"),
            ("AC-02", "L5", "Export totals", "Export matching totals"),
        ):
            editor, = [e for e in app.expander if e.label.startswith(f"{cid} · ")]
            assert any(f"Prepared checklist · {line}" in c.value for c in editor.caption)
            assert editor.text[0].value == original
            assert editor.text_input[0].value == edited
            if app.session_state["criteria_confirmed"]:
                assert [t.value for t in editor.text] == [original, edited]

    check_editor_sources()
    assert not any("PR description has changed" in warning.value for warning in app.warning)
    app.text_input(key="criteria_source_confirmer").set_value("New reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception and not app.button(key="run_analysis").disabled
    check_editor_sources()
    first, second = app.session_state["criteria"]
    assert (first.source_span, second.source_span) == ("L4", "L5")
    assert first.priority == Priority.SHOULD_HAVE
    assert second.required_evidence_level == EvidenceLevel.E3
    assert second.text == "Export matching totals"
    provenance = app.session_state["criteria_source_provenance"]
    assert provenance.source_text_sha256 == source_text_sha256(updated)
    assert provenance.source_revision == f"PR description SHA-256 {source_text_sha256(updated)}"


def _changed_pr_description():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    snapshot = public_snapshot().model_copy(update={"description": "Original requirement"})
    app.session_state["snapshot"] = snapshot
    app.run()
    next(b for b in app.button if b.label == PR_DRAFT).click().run()
    app.button(key="prepare_criteria").click().run()
    updated = snapshot.model_copy(update={"description": "Include filter totals"})
    app.session_state["snapshot"] = updated
    app.run()
    assert not app.exception
    return app, updated


@pytest.mark.parametrize("pending_action", ["confirm_criteria", "run_analysis"])
def test_pr_revision_rechecks_the_description_on_submission(pending_action):
    app, updated = _changed_pr_description()
    original = updated.model_copy(update={"description": "Original requirement"})
    app.session_state["snapshot"] = original
    app.run()
    app.text_input(key="criteria_source_confirmer").set_value("Reviewer").run()
    if pending_action == "run_analysis":
        app.button(key="confirm_criteria").click().run()
    app.button(key=pending_action).click()
    app.session_state["snapshot"] = updated
    app.run()
    assert app.button(key="confirm_criteria").disabled
    assert app.button(key="run_analysis").disabled
    assert app.session_state["criteria_confirmed"] == (pending_action == "run_analysis")
    assert not app.exception and app.session_state["review_state"] is None
    assert app.text_area(key="requirements_input").value == original.description


def test_pr_replacement_shows_the_live_local_criteria_and_unsubmitted_inputs():
    from scopeproof_core.schemas.models import EvidenceLevel, Priority

    app, _ = _changed_pr_description()

    def preview():
        return next(e for e in app.expander if e.label == "What replacement will discard")

    def consent():
        next(c for c in app.checkbox if c.label.startswith("Replace my requirements")).check().run()

    def adopt():
        return next(b for b in app.button if b.label == "Stage updated PR description")

    consent()
    app.text_input(key="criterion_text_AC-01").set_value("Show <tags>")
    app.selectbox(key="criterion_level_AC-01").set_value(EvidenceLevel.E3)
    app.selectbox(key="criterion_priority_AC-01").set_value(Priority.SHOULD_HAVE)
    app.text_input(key="new_criterion_text").set_value("Keep dates")
    app.text_area(key="split_criterion_text").set_value("Line one\nLine two").run()
    assert not app.exception and adopt().disabled
    shown = "\n".join(c.value for c in preview().code)
    assert "AC-01 · Should Have · Requires E3\nShow <tags>" in shown
    assert "AC-01 · Must Have · Requires E1\nOriginal requirement" in shown
    assert "Add criterion\nKeep dates" in shown
    assert "Split AC-01\nLine one\nLine two" in shown
    assert not any("<tags>" in m.value for m in preview().markdown)
    assert app.session_state["criteria"][0].text == "Original requirement"
    consent()
    app.text_area(key="split_criterion_text").set_value("Only one line").run()
    assert adopt().disabled and "Line two" not in "".join(c.value for c in preview().code)
    consent()
    adopt().click().run()
    assert not app.exception and not app.session_state["criteria"]
    assert not any(e.label == "What replacement will discard" for e in app.expander)
    app.button(key="prepare_criteria").click().run()
    assert not app.text_input(key="new_criterion_text").value
    assert not app.text_area(key="split_criterion_text").value
    assert app.text_input(key="criterion_text_AC-01").value == "Include filter totals"
    assert app.button(key="run_analysis").disabled


def test_pr_revision_compares_edits_and_requires_consent_bound_to_text_and_source():
    app, updated = _changed_pr_description()

    def adopt():
        return next(b for b in app.button if b.label == "Stage updated PR description")

    def consent():
        next(c for c in app.checkbox if c.label.startswith("Replace my requirements")).check().run()

    diff = next(c.value for c in app.code if c.value.startswith("--- Draft"))
    assert "-Original requirement" in diff and f"+{updated.description}" in diff
    assert adopt().disabled
    consent()
    assert not adopt().disabled
    app.text_input(key="criterion_text_AC-01").set_value("Local edit").run()
    assert adopt().disabled
    consent()
    replacement = "Export filtered rows"
    app.session_state["snapshot"] = updated.model_copy(update={"description": replacement})
    app.run()
    assert adopt().disabled
    assert app.text_input(key="criterion_text_AC-01").value == "Local edit"
    consent()
    adopt().click().run()
    assert not app.exception and not app.session_state["criteria"]
    assert app.text_area(key="requirements_input").value == replacement
    assert not any("PR description has changed" in w.value for w in app.warning)
    app.button(key="prepare_criteria").click().run()
    assert app.text_input(key="criterion_text_AC-01").value == replacement
    revision = app.text_input(key="criteria_source_revision").value
    assert revision == f"PR description SHA-256 {source_text_sha256(replacement)}"
    assert app.button(key="confirm_criteria").disabled and app.button(key="run_analysis").disabled
    app.text_input(key="criteria_source_confirmer").set_value("Reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception and not app.button(key="run_analysis").disabled


def test_pr_revision_cannot_attach_to_older_criteria_or_discard_matching_edits():
    app, updated = _changed_pr_description()
    app.text_area(key="requirements_input").set_value(updated.description).run()
    assert any("prepared criteria use earlier text" in c.value for c in app.caption)
    assert not any(b.label == "Update revision only" for b in app.button)
    app.button(key="prepare_criteria").click().run()
    app.text_input(key="criterion_text_AC-01").set_value("Local normalization").run()
    next(b for b in app.button if b.label == "Update revision only").click().run()
    assert not app.exception
    assert app.text_input(key="criterion_text_AC-01").value == "Local normalization"
    revision = app.text_input(key="criteria_source_revision").value
    assert revision.endswith(source_text_sha256(updated.description))
    assert app.button(key="run_analysis").disabled
    app.session_state["snapshot"] = updated.model_copy(update={"description": ""})
    app.run()
    assert any("PR description has changed" in w.value for w in app.warning)
    assert not any(b.label == "Stage updated PR description" for b in app.button)
    assert app.text_area(key="requirements_input").value == updated.description
    app.text_input(key="criteria_source_confirmer").set_value("Reviewer").run()
    assert app.button(key="confirm_criteria").disabled
    assert app.text_input(key="criterion_text_AC-01").value == "Local normalization"
    app.text_input(key="criteria_source_reference").set_value("https://example.org/spec").run()
    app.text_input(key="criteria_source_revision").set_value("Approved v2").run()
    assert not app.button(key="confirm_criteria").disabled
    app.button(key="confirm_criteria").click().run()
    assert not app.exception and not app.button(key="run_analysis").disabled


def test_public_pr_draft_preserves_manual_input_and_discard_releases_provenance():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.session_state["snapshot"] = public_snapshot().model_copy(update={"description": PR_TEXT})
    app.text_area(key="requirements_input").set_value("Keep this draft").run()
    assert not any(b.label == PR_DRAFT for b in app.button)
    app.button(key="discard_requirements_draft").click().run()
    next(b for b in app.button if b.label == PR_DRAFT).click().run()
    app.button(key="discard_requirements_draft").click().run()
    assert not app.exception and not app.text_area(key="requirements_input").value
    app.text_area(key="requirements_input").set_value("New manual entry").run()
    app.button(key="prepare_criteria").click().run()
    assert not app.text_input(key="criteria_source_reference").value
    assert not app.text_input(key="criteria_source_revision").value


@pytest.mark.parametrize("change", [
    {"repository_visibility": RepositoryVisibility.UNVERIFIED},
    {"head_sha": "demo"}, {"description": "   "},
])
def test_pr_draft_requires_a_public_source_with_description(change):
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.session_state["snapshot"] = public_snapshot().model_copy(
        update={"description": PR_TEXT, **change},
    )
    app.run()
    assert not app.exception and not any(b.label == PR_DRAFT for b in app.button)
    assert PR_TEXT not in [node.value for node in app.code]


@pytest.mark.parametrize("description", [None, "Fixes: #12. Closes: other/project#9."])
def test_full_workbench_copies_issue_source_but_requires_preparation_and_confirmation(description):
    from tests.apps.test_streamlit_app import new_app

    snapshot = public_snapshot()
    if description:
        snapshot.description = description
    app = new_app()
    app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    with (
        patch("scopeproof_core.github.client.GitHubClient", autospec=True) as client,
        patch("apps.web.ci_discovery.fetch_linked_issue", return_value=fetch_linked_issue(
            public_snapshot(), 12, transport=public_api("/issues/12", ISSUE),
        )) as fetch,
    ):
        refresh = client.return_value.fetch_pull_request
        refresh.return_value = snapshot
        client.return_value.fetch_candidate_files.return_value = []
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


def test_updated_issue_checkboxes_only_move_the_draft_source_without_deciding():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.session_state["snapshot"] = public_snapshot()
    app.run()
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    update = issue.model_copy(update={
        "body": "## Acceptance Criteria\n- [x] Export CSV", "updated_at": "2026-12-01T09:00:00Z",
    })
    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[issue, update]):
        next(b for b in app.button if b.label == "Read public issue").click().run()
        next(b for b in app.button if b.label.startswith("Use description")).click().run()
        app.toggle(key="checklist_mode").set_value(True).run()
        app.button(key=f"prepare_list_{source_text_sha256(issue.body)}").click().run()
        app.text_input(key="criterion_text_AC-01").set_value("Export the selected rows").run()
        next(b for b in app.button if b.label == "Read public issue").click().run()
        assert not any("Checklist wording" in table.value for table in app.dataframe)
        keep = next(b for b in app.button if b.label.startswith("Update description and keep"))
        keep.click().run()
    assert not app.exception and app.button(key="run_analysis").disabled
    assert app.text_input(key="criteria_source_revision").value == update.updated_at
    assert app.text_input(key="criterion_text_AC-01").value == "Export the selected rows"
    assert app.session_state["criteria"][0].source_span == "L2"
    assert not app.session_state["criteria_confirmed"] and not app.session_state["resolutions"]


def test_issue_revision_replacement_needs_consent_for_the_exact_edit_and_new_description():
    app, issue = _confirmed_issue_draft()
    confirmed = app.session_state["criteria_source_provenance"]
    update = issue.model_copy(update={
        "body": "Export CSV with a header", "updated_at": "2026-12-01T09:00:00Z",
    })
    revised = update.model_copy(update={"body": "Export CSV with a timestamp"})
    closed = revised.model_copy(update={"state": "closed", "state_reason": "not_planned"})

    def reread():
        next(b for b in app.button if b.label == "Read public issue").click().run()
        assert not app.exception

    def consent():
        next(c for c in app.checkbox if c.label.startswith("Replace my requirements")).check().run()

    with patch(
        "apps.web.ci_discovery.fetch_linked_issue", side_effect=[update, revised, closed],
    ) as read:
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
        discard = next(e for e in app.expander if e.label == "What replacement will discard")
        assert any("An unsaved change" in c.value for c in discard.code)
        consent()
        reread()
        assert _adopt_revision(app).disabled
        assert any("still in scope" in w.value for w in app.warning)
        assert app.text_input(key="criterion_text_AC-01").value == "An unsaved change"
        consent()
        _adopt_revision(app).click().run()
        assert not app.exception
        assert read.call_count == 3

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


def test_same_issue_timestamp_does_not_hide_changed_text_or_erase_edits():
    app, issue = _confirmed_issue_draft()
    original = app.session_state["criteria_source_provenance"]
    updated = issue.model_copy(update={"body": "Export totals with each category"})
    app.text_input(key="criterion_text_AC-01").set_value("My local edit").run()
    assert not any("same update time" in w.value for w in app.warning)
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=updated):
        next(b for b in app.button if b.label == "Read public issue").click().run()
    assert not app.exception and any("same update time" in w.value for w in app.warning)
    assert app.session_state["criteria_source_provenance"] == original
    assert app.text_input(key="criterion_text_AC-01").value == "My local edit"
    assert _adopt_revision(app).disabled
    next(c for c in app.checkbox if c.label.startswith("Replace my requirements")).check().run()
    _adopt_revision(app).click().run()
    assert app.text_area(key="requirements_input").value == updated.body
    assert app.button(key="run_analysis").disabled
    assert not app.session_state["criteria_source_provenance"]
    assert not any("same update time" in w.value for w in app.warning)
    app.button(key="prepare_criteria").click().run()
    assert app.text_input(key="criteria_source_revision").value == issue.updated_at
    assert app.button(key="confirm_criteria").disabled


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


def test_issue_revision_cannot_attach_to_older_criteria_via_unprepared_text():
    app, issue = _confirmed_issue_draft()
    original = app.session_state["criteria_source_provenance"]
    updated = issue.model_copy(update={
        "body": "Export only approved rows", "updated_at": "2026-12-01T09:00:00Z",
    })
    app.text_area(key="requirements_input").set_value(updated.body).run()
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=updated):
        next(b for b in app.button if b.label == "Read public issue").click().run()
    assert not app.exception
    assert not any(b.label == "Update revision only" for b in app.button)
    assert any("prepared criteria use earlier text" in c.value for c in app.caption)
    assert app.button(key="run_analysis").disabled
    app.button(key="discard_requirements_draft").click().run()
    assert app.text_area(key="requirements_input").value == issue.body
    assert app.text_input(key="criteria_source_revision").value == issue.updated_at
    assert app.session_state["criteria_source_provenance"] == original
    assert _adopt_revision(app).disabled

    app.text_area(key="requirements_input").set_value(updated.body).run()
    app.button(key="prepare_criteria").click().run()
    assert _adopt_revision(app).label == "Update revision only"
    _adopt_revision(app).click().run()
    assert not app.exception
    assert app.text_input(key="criterion_text_AC-01").value == updated.body
    assert app.text_input(key="criteria_source_revision").value == updated.updated_at
    assert app.button(key="run_analysis").disabled
    assert not app.session_state["criteria_confirmed"]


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


def test_discarding_unprepared_issue_releases_its_source_before_manual_entry():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    app.session_state["snapshot"] = public_snapshot()
    app.run()
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", ISSUE))
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue) as fetch:
        next(b for b in app.button if b.label == "Read public issue").click().run()
        next(b for b in app.button if b.label.startswith("Use description")).click().run()
        assert app.text_area(key="requirements_input").value == issue.body
        app.button(key="discard_requirements_draft").click().run()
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


def test_staged_section_opens_preview_once_and_never_prepares_an_ambiguous_list():
    from tests.apps.test_streamlit_app import new_app

    app = new_app()
    body = "## Acceptance criteria\n- Export CSV\n### Offline\n- Preserve order"
    app.session_state["snapshot"] = public_snapshot().model_copy(update={"description": body})
    app.run()
    next(b for b in app.button if b.label == PR_DRAFT).click().run()
    assert app.toggle(key="checklist_mode").value
    assert app.button(key=f"prepare_list_{source_text_sha256(body)}").disabled
    assert any("subsection" in message.value for message in app.warning)
    assert not app.session_state["criteria"] and app.button(key="run_analysis").disabled
    app.toggle(key="checklist_mode").set_value(False).run()
    app.run()
    assert not app.toggle(key="checklist_mode").value
    assert app.text_area(key="requirements_input").value == body
    assert not app.session_state["criteria"] and app.button(key="run_analysis").disabled
