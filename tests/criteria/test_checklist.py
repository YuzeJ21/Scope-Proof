"""Checklist import selects a visible list, never a reviewer decision."""

import pytest

from scopeproof_core.criteria.checklist import parse_checklist
from scopeproof_core.criteria.document import MAX_CRITERIA_DOCUMENT_BYTES
from scopeproof_core.schemas.models import Criterion


@pytest.mark.parametrize("title", [
    "## Acceptance criteria", "h3. Acceptance Criteria", "**Acceptance criteria:**",
    "*Acceptance criteria*:", "Acceptance criteria:", "# Acceptance Criteria",
])
def test_read_checklist_preserves_ticket_order_and_source_lines(title: str) -> None:
    text = (
        f"Description\n- background\n{title}\n- [x] Respect active filters\n"
        "\n# [ ] Preserve `quoted` fields\n2. Report errors\nh3. Notes\n- Follow up"
    )
    assert parse_checklist(text) == [
        Criterion(criterion_id="AC-01", text="Respect active filters", source_span="L4"),
        Criterion(criterion_id="AC-02", text="Preserve `quoted` fields", source_span="L6"),
        Criterion(criterion_id="AC-03", text="Report errors", source_span="L7"),
    ]


@pytest.mark.parametrize(("title", "child"), [
    ("## Acceptance Criteria", "### Offline mode"),
    ("# Acceptance Criteria", "#### With a filter"),
    ("h2. Acceptance Criteria", "h3. Offline mode"),
])
def test_nested_sections_never_end_the_preview_silently(title, child):
    ticket = f"{title}\n- Export matching rows\n{child}\n- Preserve offline selections"
    with pytest.raises(ValueError, match=r"Check line 3.*subsection"):
        parse_checklist(ticket)


def test_markdown_top_level_heading_ends_section_without_changing_jira_tasks():
    text = (
        "## Acceptance Criteria\n# [x] Keep filters\n- [ ] Include totals\n"
        "# Release notes\n- Publish the announcement"
    )
    assert [c.text for c in parse_checklist(text)] == ["Keep filters", "Include totals"]
    jira = "h2. Acceptance Criteria\n# Keep filters\n# Include totals\nh2. Notes\n# Ignore"
    assert [c.text for c in parse_checklist(jira)] == ["Keep filters", "Include totals"]


def test_checklist_changes_trace_exact_positions_without_pairing_rewrites_or_duplicates():
    from scopeproof_core.criteria.checklist import checklist_changes

    earlier = "- A\n- Limit to 10\n- A\n- B\n- C\n- C"
    updated = "Context\n## Acceptance Criteria\n- B\n- Limit to 1\n- A\n- D\n- C\n- C"
    changes = checklist_changes(earlier, updated)
    assert [(row.text, row.earlier, row.updated) for row in changes] == [
        ("A", ((1, "L1"), (3, "L3")), ((3, "L5"),)),
        ("Limit to 10", ((2, "L2"),), ()),
        ("B", ((4, "L4"),), ((1, "L3"),)),
        ("Limit to 1", (), ((2, "L4"),)),
        ("D", (), ((4, "L6"),)),
    ]
    assert not checklist_changes(earlier, earlier.replace("- ", "- [x] "))
    assert not checklist_changes(earlier, "Background\n## Acceptance Criteria\n" + earlier)
    for invalid in ("", "## Acceptance Criteria\n- A\nuntagged", "- A\n" * 101):
        assert not checklist_changes(earlier, invalid)
        assert not checklist_changes(invalid, earlier)


def test_restage_checklist_requires_an_exact_ordered_source_and_known_line_anchors():
    from scopeproof_core.criteria.checklist import restage_checklist

    draft = "## Acceptance Criteria\n- Keep filters\n- Export totals"
    edited = parse_checklist(draft)
    edited[0].text = "Keep the active filters"
    updated = "Context\n" + draft + "\n## Other changes"
    result = restage_checklist(draft, updated, edited)
    assert result and [c.source_span for c in result] == ["L3", "L4"]
    assert edited[0].source_span == "L2" and result[0].text == edited[0].text
    for changed in (
        updated.replace("totals", "amounts"), "- Export totals\n- Keep filters",
        draft + "\n- Check totals", draft + "\nUnmarked text", "", "## Acceptance Criteria",
    ):
        assert restage_checklist(draft, changed, edited) is None
    for stale in (edited[::-1], edited[:1], [], [*edited, edited[0]]):
        assert restage_checklist(draft, updated, stale) is None
    edited[0].source_span = None
    assert restage_checklist(draft, updated, edited) is None


def test_checklist_without_header_is_a_list_only_and_inert() -> None:
    drafts = parse_checklist("[X] Show <img>\r\n* Verify [link](https://bad.invalid)\n")
    assert [draft.text for draft in drafts] == ["Show <img>", "Verify [link](https://bad.invalid)"]


@pytest.mark.parametrize("text", [
    "", "## Acceptance Criteria", "- [x]", "Title\n- Example",
    "- First\ncontinued", "## Acceptance criteria\n- First\n## Acceptance criteria\n- Second",
    "```\n## Acceptance Criteria\n- Example\n```", "h3. Acceptance criteria\n## Notes",
    "- X\n" * 101, "- " + "x" * MAX_CRITERIA_DOCUMENT_BYTES,
])
def test_ambiguous_or_oversize_checklist_fails_closed(text: str) -> None:
    with pytest.raises(ValueError):
        parse_checklist(text)


@pytest.mark.parametrize(("opening", "closing"), [
    ("```json", "```"), ("  ~~~~", "~~~~~"), ("<!--", "-->"),
])
def test_only_visible_section_counts_outside_examples(opening, closing):
    ticket = (
        f"{opening}\n## Acceptance Criteria\n- Hidden example\n{closing}\n"
        "## Acceptance Criteria\n- [x] Export `quoted` CSV\n## Notes\n"
        "```sh\n- More examples\n```"
    )
    assert parse_checklist(ticket) == [
        Criterion(criterion_id="AC-01", text="Export `quoted` CSV", source_span="L6"),
    ]


@pytest.mark.parametrize("ticket", [
    "## Acceptance Criteria\n- First\n~~~\n## Notes\n~~~\n- Second",
    "## Acceptance Criteria\n- Visible\n<!--\n- Hidden condition\n-->",
    "<!--\n## Acceptance Criteria\n- Hidden\n## Notes\n-->",
    "    ## Acceptance Criteria\n    - Hidden",
    "## Acceptance Criteria\n- Visible <!-- note -->",
    "  \t~~~\n## Acceptance Criteria\n- Hidden\n~~~",
    "## Acceptance Criteria\n- Visible\n## Notes\n````\n```",
    "- First\n```\n- Hidden\n```",
    "## Acceptance Criteria\n- First\n## Notes\n~~~\n~~~\n## Acceptance Criteria\n- More",
])
def test_no_inferred_boundary_or_hidden_items(ticket):
    with pytest.raises(ValueError):
        parse_checklist(ticket)
