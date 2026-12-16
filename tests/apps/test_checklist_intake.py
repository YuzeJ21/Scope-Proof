"""Ticket intake remains an explicit local draft and is never an acceptance shortcut."""

from unittest.mock import patch

from scopeproof_core.github.discovery import fetch_linked_issue
from scopeproof_core.schemas.models import source_text_sha256
from tests.apps.test_streamlit_app import load_demo, new_app
from tests.github.test_actions_discovery import ISSUE, public_api, public_snapshot

TICKET = (
    "Description\nExport accuracy\n## Acceptance Criteria\n- [x] Export CSV\n"
    "- [ ] Escape the `values`\n## Implementation notes\n- Ignore me"
)


def test_preview_linked_issue_does_not_confirm_criteria_or_assume_checked_means_pass() -> None:
    issue = fetch_linked_issue(
        public_snapshot(), 12,
        transport=public_api("/issues/12", {**ISSUE, "body": TICKET}),
    )
    with patch("apps.web.ci_discovery.fetch_linked_issue", return_value=issue) as fetch:
        app = new_app()
        app.session_state["snapshot"] = public_snapshot()
        app = app.run()
        fetch.assert_not_called()
        read, = (b for b in app.button if b.label == "Read public issue")
        app = read.click().run()
        copy, = (b for b in app.button if b.label == "Use description as an unconfirmed draft")
        app = copy.click().run()
        assert not app.exception
        assert app.text_area(key="requirements_input").value == TICKET
        app = app.toggle(key="checklist_mode").set_value(True).run()
        assert not app.session_state["criteria"]
        assert app.button(key="run_analysis").disabled
        assert any("L4 · AC-01   Export CSV" in el.value for el in app.code)
        app = app.button(key=f"prepare_list_{source_text_sha256(TICKET)}").click().run()
        assert not app.exception
        assert app.session_state["source_text"] == TICKET
        assert [item.text for item in app.session_state["criteria"]] == [
            "Export CSV", "Escape the `values`",
        ]
        assert app.text_input(key="criteria_source_reference").value.endswith("/issues/12")
        assert not app.session_state["criteria_confirmed"]
        assert app.button(key="run_analysis").disabled
        app = app.text_input(key="criteria_source_confirmer").set_value("Fixture reviewer").run()
        app = app.button(key="confirm_criteria").click().run()
        assert not app.exception
        assert not app.button(key="run_analysis").disabled
        provenance = app.session_state["criteria_source_provenance"]
        assert provenance.source_text_sha256 == source_text_sha256(TICKET)
        assert provenance.source_revision == issue.updated_at
        assert not app.session_state["resolutions"]
        fetch.assert_called_once()


def test_ambiguous_preview_preserves_prior_confirmation_and_prevents_stale_analysis() -> None:
    app = load_demo(new_app()).button(key="confirm_criteria").click().run()
    assert not app.button(key="run_analysis").disabled
    confirmed_source = app.session_state["source_text"]
    old_criteria = list(app.session_state["criteria"])
    app = app.text_area(key="requirements_input").set_value(TICKET).run()
    app = app.toggle(key="checklist_mode").set_value(True).run()
    key = f"prepare_list_{source_text_sha256(TICKET)}"
    assert not app.button(key=key).disabled
    bad = "## Acceptance Criteria\n- Valid task\nAmbiguous second line"
    app = app.text_area(key="requirements_input").set_value(bad).run()
    assert not app.exception
    assert key not in [button.key for button in app.button]
    assert app.button(key=f"prepare_list_{source_text_sha256(bad)}").disabled
    assert any("Check line 3" in item.value for item in app.warning)
    assert app.button(key="run_analysis").disabled
    assert app.button(key="confirm_criteria").disabled
    assert app.session_state["source_text"] == confirmed_source
    assert app.session_state["criteria"] == old_criteria
    app = app.button(key="discard_requirements_draft").click().run()
    assert not app.exception
    assert not app.button(key="run_analysis").disabled


def test_sample_criteria_cannot_be_carried_into_a_live_pr() -> None:
    app = load_demo(new_app())
    app = app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            return_value=public_snapshot(),
        ),
        patch("scopeproof_core.github.client.GitHubClient.fetch_candidate_files", return_value=[]),
    ):
        app = app.button(key="fetch_pr").click().run()
    assert not app.exception
    assert app.session_state["snapshot"] == public_snapshot()
    assert not app.session_state["criteria"]
    assert not app.text_area(key="requirements_input").value
    assert not app.session_state["criteria_confirmed"]
    assert app.button(key="run_analysis").disabled
    assert any(button.label == "Read public issue" for button in app.button)


def test_switching_pr_requires_discarding_pending_ticket_text_explicitly() -> None:
    app = new_app()
    app.session_state["snapshot"] = public_snapshot()
    app = app.text_area(key="requirements_input").set_value(TICKET).run()
    app = app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/45").run()
    assert app.button(key="fetch_pr").disabled
    assert app.text_area(key="requirements_input").value == TICKET
    discard, = (c for c in app.checkbox if c.label.startswith("Discard the staged"))
    app = discard.check().run()
    assert not app.button(key="fetch_pr").disabled
    changed = public_snapshot().model_copy(update={"pr_number": 45})
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request", return_value=changed,
        ),
        patch("scopeproof_core.github.client.GitHubClient.fetch_candidate_files", return_value=[]),
    ):
        app = app.button(key="fetch_pr").click().run()
    assert not app.exception
    assert app.session_state["snapshot"] == changed
    assert not app.text_area(key="requirements_input").value


def test_switching_from_edited_sample_protects_new_draft_criteria() -> None:
    app = load_demo(new_app())
    app = app.text_input(key="new_criterion_text").set_value("Do not lose my draft").run()
    app = app.button(key="add_criterion_ui").click().run()
    app = app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/44").run()
    assert not app.exception
    assert app.button(key="fetch_pr").disabled
    assert app.session_state["criteria"][-1].text == "Do not lose my draft"
    discard, = (c for c in app.checkbox if c.label.startswith("Discard the staged"))
    app = discard.check().run()
    assert not app.button(key="fetch_pr").disabled
    app = app.text_input(key="pr_url").set_value("https://github.com/sample/project/pull/45").run()
    assert app.button(key="fetch_pr").disabled
