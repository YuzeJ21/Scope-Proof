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
        assert app.toggle(key="checklist_mode").value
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


def test_preview_marks_crossed_out_words_and_tracks_explicit_scope_edits():
    ticket = TICKET.replace("Export CSV", "Export ~~CSV~~ JSON")
    app = new_app()
    app.text_area(key="requirements_input").set_value(ticket).run()
    app.toggle(key="checklist_mode").set_value(True).run()
    assert any("crossed-out wording" in w.value and "AC-01 (L4)" in w.value for w in app.warning)
    assert any("Export ~~CSV~~ JSON" in block.value for block in app.code)
    app.button(key=f"prepare_list_{source_text_sha256(ticket)}").click().run()
    assert not app.exception and not app.session_state["criteria_confirmed"]
    assert app.session_state["criteria"][0].text == "Export ~~CSV~~ JSON"
    assert any("AC-01" in w.value and "crossed-out wording" in w.value for w in app.warning)
    app.text_input(key="criterion_text_AC-01").set_value("Export JSON").run()
    assert not any("crossed-out wording" in w.value for w in app.warning)
    assert app.button(key="run_analysis").disabled
    app.text_input(key="criteria_source_reference").set_value("https://example.org/ticket/42")
    app.text_input(key="criteria_source_confirmer").set_value("Fixture reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception and app.session_state["criteria_confirmed"]
    first, second = app.session_state["criteria"]
    assert (first.text, first.source_span, second.criterion_id) == ("Export JSON", "L4", "AC-02")
    assert app.session_state["source_text"] == ticket and not app.session_state["resolutions"]


def test_reviewer_can_include_an_outside_rule_and_source_changes_retire_selection():
    from tests.criteria.test_checklist_scope import SOURCE

    app = new_app()
    app.text_area(key="requirements_input").set_value(SOURCE).run()
    app.toggle(key="checklist_mode").set_value(True).run()

    def picker():
        assert not app.exception
        return next(m for m in app.multiselect if m.label == "Include other source lines")

    assert not picker().value
    picker().set_value([9, 2]).run()
    assert not app.session_state["criteria"]
    assert any("L9 · AC-03   Never include secret rows." in t.value for t in app.code)
    before = next(b.key for b in app.button if b.label == "Prepare listed criteria")
    changed = SOURCE.replace("secret rows", "restricted rows")
    app.text_area(key="requirements_input").set_value(changed).run()
    assert not picker().value and before not in {b.key for b in app.button}
    picker().set_value([9]).run()
    next(b for b in app.button if b.label == "Prepare listed criteria").click().run()
    assert not app.exception
    assert [(c.source_span, c.text) for c in app.session_state["criteria"]] == [
        ("L7", "Export matching records."), ("L9", "Never include restricted rows."),
    ]
    assert not app.session_state["criteria_confirmed"] and app.button(key="run_analysis").disabled
    assert any("Additional source · L9" in t.value for t in app.caption)
    app.text_input(key="criteria_source_reference").set_value("https://example.org/ticket/42")
    app.text_input(key="criteria_source_confirmer").set_value("Fixture reviewer").run()
    app.button(key="confirm_criteria").click().run()
    assert not app.exception and app.session_state["criteria_confirmed"]
    assert app.session_state["source_text"] == changed and not app.session_state["resolutions"]


def test_compare_omissions_keeps_original_scope_and_requires_selection():
    import json

    from tests.criteria.test_scope_questions import TICKET as ticket

    app = new_app()
    app.text_area(key="requirements_input").set_value(ticket).run()
    app.toggle(key="checklist_mode").set_value(True).run()

    def widget(items, label):
        return next(item for item in items if item.label == label)

    widget(app.toggle, "Check for overlooked requirements").set_value(True).run()
    assert not app.exception and not widget(app.multiselect, "Include other source lines").value
    assert any("24 hours" in t.value and "AC-01" in t.value for t in app.code)
    widget(app.multiselect, "Lines for a local assistant").set_value([15]).run()
    prompt = next(c.value for c in app.code if "suggestions" in c.value)
    assert "secret rows" not in prompt
    reply = json.dumps({
        "context": json.loads(prompt.splitlines()[-1])["context"],
        "suggestions": [{"position": 1, "focus": "limit"}],
    })
    widget(app.text_area, "Local scope reply").set_value(reply).run()
    assert not app.exception and not widget(app.multiselect, "Include other source lines").value
    assert not app.session_state["criteria"] and app.button(key="run_analysis").disabled
    widget(app.button, "Include L15 from the comparison").click().run()
    assert not app.exception and widget(app.multiselect, "Include other source lines").value == [15]
    assert not app.session_state["criteria_confirmed"]
    app.text_area(key="requirements_input").set_value(ticket.replace("24", "48")).run()
    assert not widget(app.multiselect, "Include other source lines").value
    assert not any(t.value == reply for t in app.text_area)
    widget(app.button, "Prepare listed criteria").click().run()
    assert len(app.session_state["criteria"]) == 2 and app.button(key="run_analysis").disabled


def test_editor_quotes_only_matched_checklist_lines_from_the_prepared_text():
    app = new_app()
    app.text_area(key="requirements_input").set_value(TICKET).run()
    app.toggle(key="checklist_mode").set_value(True).run()
    app.button(key=f"prepare_list_{source_text_sha256(TICKET)}").click().run()

    def editor(cid):
        panel, = [e for e in app.expander if e.label.startswith(f"{cid} · ")]
        return panel

    assert any("Prepared checklist · L4" in c.value for c in editor("AC-01").caption)
    assert [t.value for t in editor("AC-02").text] == ["Escape the `values`"]
    assert not any("Ignore me" in t.value for t in app.text)
    app.text_area(key="split_criterion_text").set_value("Export filtered CSV\nUse UTF-8").run()
    app.button(key="split_criterion_ui").click().run()
    assert not app.exception
    assert [t.value for t in editor("AC-01").text] == ["Export CSV", "Export filtered CSV"]
    assert [t.value for t in editor("AC-03").text] == ["Use UTF-8"]
    assert not any("Prepared checklist" in c.value for c in editor("AC-03").caption)
    assert any("Prepared checklist · L5" in c.value for c in editor("AC-02").caption)
    app.text_area(key="requirements_input").set_value(TICKET.replace("CSV", "PDF")).run()
    assert not any("Prepared checklist" in c.value for c in app.caption)
    assert app.button(key="run_analysis").disabled and app.button(key="confirm_criteria").disabled
    app.button(key="discard_requirements_draft").click().run()
    assert [t.value for t in editor("AC-01").text] == ["Export CSV", "Export filtered CSV"]
    assert not app.session_state["criteria_confirmed"] and not app.session_state["resolutions"]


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


def test_subsection_cannot_prepare_a_partial_list_or_lose_the_ticket():
    ticket = "## Acceptance Criteria\n- Export CSV\n### Empty selection\n- Show a warning"
    app = new_app().run()
    app.text_area(key="requirements_input").set_value(ticket).run()
    app.toggle(key="checklist_mode").set_value(True).run()
    assert not app.exception
    assert any("Check line 3" in warning.value for warning in app.warning)
    assert app.text_area(key="requirements_input").value == ticket
    assert app.button(key=f"prepare_list_{source_text_sha256(ticket)}").disabled
    assert not app.session_state["criteria"] and app.button(key="run_analysis").disabled
    flat = ticket.replace("### Empty selection\n- Show", "- For an empty selection, show")
    app.text_area(key="requirements_input").set_value(flat).run()
    app.button(key=f"prepare_list_{source_text_sha256(flat)}").click().run()
    assert not app.exception
    assert [(c.source_span, c.text) for c in app.session_state["criteria"]] == [
        ("L2", "Export CSV"), ("L3", "For an empty selection, show a warning"),
    ]
    assert not app.session_state["criteria_confirmed"] and app.button(key="run_analysis").disabled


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


def test_ticket_examples_are_preserved_with_the_visible_list_and_never_executed():
    app = new_app()
    text = "```python\nraise AssertionError()\n```\n" + TICKET
    app.text_area(key="requirements_input").set_value(text).run()
    app.toggle(key="checklist_mode").set_value(True).run()
    assert any("L7 · AC-01   Export CSV" in el.value for el in app.code)
    assert app.button(key="run_analysis").disabled
    app.button(key=f"prepare_list_{source_text_sha256(text)}").click().run()
    assert not app.exception
    assert app.session_state["source_text"] == text
    assert [item.source_span for item in app.session_state["criteria"]] == ["L7", "L8"]
    assert not app.session_state["criteria_confirmed"]
    assert app.button(key="run_analysis").disabled


def test_multi_item_reply_keeps_local_questions_and_one_action_per_source_line():
    import json

    from tests.criteria.test_scope_questions import TICKET as ticket

    app = new_app()
    app.text_area(key="requirements_input").set_value(ticket).run()
    app.toggle(key="checklist_mode").set_value(True).run()

    def widget(items, label):
        return next(item for item in items if item.label == label)

    widget(app.toggle, "Check for overlooked requirements").set_value(True).run()
    widget(app.multiselect, "Compare against").set_value(["AC-01", "AC-02"]).run()
    widget(app.multiselect, "Lines for a local assistant").set_value([15]).run()
    prompt = next(c.value for c in app.code if "suggestions" in c.value)
    assert "Archive" in prompt and "secret rows" not in prompt and "export rights" not in prompt
    context = json.loads(prompt.splitlines()[-1])["context"]

    def apply(suggestions):
        reply = json.dumps({"context": context, "suggestions": suggestions})
        widget(app.text_area, "Local scope reply").set_value(reply).run()
        assert not app.exception and not app.session_state["criteria_confirmed"]
        assert app.button(key="run_analysis").disabled
        assert not widget(app.multiselect, "Include other source lines").value
        buttons = [b.label for b in app.button if "from the comparison" in b.label]
        assert buttons == [f"Include L{n} from the comparison" for n in (2, 10, 15)]
        assert any("secret rows" in t.value for t in app.code)
        assert any("what happens at the boundary" in t.value for t in app.caption)

    apply([])
    apply([{"target": 2, "position": 1, "focus": "condition"}])
    assert any("prerequisite" in t.value and "Assistant" in t.value for t in app.caption)
    assert any("outside the request" in t.value for t in app.caption)
    widget(app.button, "Include L10 from the comparison").click().run()
    assert widget(app.multiselect, "Include other source lines").value == [10]
    widget(app.button, "Prepare listed criteria").click().run()
    assert not app.exception and not app.session_state["criteria_confirmed"]
    assert [c.source_span for c in app.session_state["criteria"]] == ["L7", "L8", "L10"]
    assert app.button(key="run_analysis").disabled


def test_recover_an_issue_requirement_from_the_pr_without_mixing_source_anchors():
    from scopeproof_core.criteria.confirmation import pr_description_revision
    from tests.criteria.test_checklist_scope import ISSUE_LIST, PR_LIST
    from tests.github.test_actions_discovery import PR, api

    snapshot = public_snapshot().model_copy(update={"description": PR_LIST})
    pull = "/pulls/44", {**PR, "body": PR_LIST}
    issue = fetch_linked_issue(
        snapshot, 12, transport=api(pull, ("/issues/12", {**ISSUE, "body": ISSUE_LIST}), pull),
    )
    changed = issue.model_copy(update={"updated_at": "2026-11-30T12:00:00Z"})
    app = new_app()
    app.session_state["snapshot"] = snapshot
    app.run()

    def read():
        next(b for b in app.button if b.label == "Read public issue").click().run()
        assert not app.exception

    def picker():
        return next(m for m in app.multiselect if m.label == "Matching lines in the PR description")

    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[issue, changed]) as fetch:
        assert not any("PR list" in d.value for d in app.dataframe)
        read()
        table, = [d.value for d in app.dataframe if "PR list" in d.value]
        assert "Never include secret rows." in set(table["Checklist wording"])
        assert "Issue list only" in set(table["Comparison"])
        assert len(picker().options) == 1 and not picker().value
        picker().set_value([8]).run()
        read()
        assert not picker().value and not app.session_state["criteria"]
        picker().set_value([8]).run()
        next(b for b in app.button if b.label == "Stage PR description with selected lines").click()
        app.run()
        assert not app.exception and fetch.call_count == 2
        assert app.text_area(key="requirements_input").value == PR_LIST
        extra, = [m for m in app.multiselect if m.label == "Include other source lines"]
        assert extra.value == [8]
        assert not app.session_state["criteria_confirmed"]
        assert app.button(key="run_analysis").disabled
        next(b for b in app.button if b.label == "Prepare listed criteria").click().run()
        assert app.session_state["criteria"][-1].source_span == "L8"
        assert app.session_state["source_text"] == PR_LIST
        assert app.text_input(key="criteria_source_reference").value.endswith("/pull/44")
        revision = app.text_input(key="criteria_source_revision").value
        assert revision == pr_description_revision(PR_LIST)
        assert not any(b.label.startswith("Stage PR description") for b in app.button)
        assert not app.session_state["criteria_confirmed"]
        assert app.button(key="run_analysis").disabled


def test_compare_limits_outside_matching_lists_before_choosing_the_issue():
    from tests.criteria.test_checklist_scope import ISSUE_RULES, PR_RULES
    from tests.github.test_actions_discovery import PR, api

    snapshot = public_snapshot().model_copy(update={"description": PR_RULES})
    pull = "/pulls/44", {**PR, "body": PR_RULES}
    issue = fetch_linked_issue(
        snapshot, 12, transport=api(pull, ("/issues/12", {**ISSUE, "body": ISSUE_RULES}), pull),
    )
    changed = issue.model_copy(update={"updated_at": "2026-11-30T12:00:00Z"})
    app = new_app()
    app.session_state["snapshot"] = snapshot
    app.run()

    def select(source):
        return next(m for m in app.multiselect if m.label == f"Other rules in the {source}")

    with patch("apps.web.ci_discovery.fetch_linked_issue", side_effect=[issue, changed]) as fetch:
        next(b for b in app.button if b.label == "Read public issue").click().run()
        grid, = [d.value for d in app.dataframe if "Outside both lists" in d.value]
        wording = grid["Outside both lists"].tolist()
        assert "Export a maximum of 100 records." in wording
        assert "Export a maximum of 10 records." in wording
        assert not any(x in str(wording) for x in ("500 records", "blocked records", "Private"))
        assert not select("issue description").value
        select("issue description").set_value([4]).run()
        next(b for b in app.button if b.label == "Read public issue").click().run()
        assert not select("issue description").value
        select("PR description").set_value([6]).run()
        select("issue description").set_value([4]).run()
        next(b for b in app.button if b.label == "Stage issue description with selected lines"
             ).click().run()
        assert fetch.call_count == 2 and not app.exception
        next(b for b in app.button if b.label == "Prepare listed criteria").click().run()
        assert app.session_state["source_text"] == ISSUE_RULES
        assert [(c.source_span, c.text) for c in app.session_state["criteria"]] == [
            ("L2", "Export matching records."), ("L4", "Export a maximum of 10 records."),
        ]
        assert app.text_input(key="criteria_source_reference").value.endswith("/issues/12")
        assert not app.session_state["criteria_confirmed"]
        assert app.button(key="run_analysis").disabled
