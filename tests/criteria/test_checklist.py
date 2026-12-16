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
