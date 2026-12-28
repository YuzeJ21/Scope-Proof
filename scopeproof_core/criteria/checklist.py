"""Read a flat pasted checklist for explicit review, without interpreting checked items."""

from __future__ import annotations

import re
from typing import NamedTuple

from scopeproof_core.criteria.document import MAX_CRITERIA_DOCUMENT_BYTES
from scopeproof_core.schemas.models import Criterion

_TITLE = re.compile(
    r"(?:(?:#{1,6}|h[1-6]\.)\s+)?(?:\*{1,2})?acceptance criteria:?(?:\*{1,2})?:?",
    re.IGNORECASE,
)
_HEADING = re.compile(r"^(#{1,6}|h[1-6]\.)\s+(\S.*)", re.IGNORECASE)
_MARKER = re.compile(r"^(?:[-*•+#]|[0-9]+[.)])\s+")
_CHECKBOX = re.compile(r"^\[[ xX]\](?:\s+|$)")


def _heading(line: str) -> tuple[str, int]:
    match = _HEADING.match(line)
    if not match or (match[1] == "#" and _CHECKBOX.match(match[2])):
        return "", 0
    if match[1].startswith("#"):
        return "markdown", len(match[1])
    return "jira", int(match[1][1])


_FENCE = re.compile(r"`{3,}|~{3,}")


def _checklist_lines(text: str) -> list[str | None]:
    """Mark literal blocks in place so they can neither start nor end a section."""
    lines = []
    fence = ""
    comment = False
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        indented = raw[:4].expandtabs(4).startswith("    ")
        if fence:
            if not indented and line.startswith(fence) and not line.strip(fence[0]):
                fence = ""
        elif comment or "<!--" in line:
            content = line if comment else line.removeprefix("<!--")
            _, end, trailing = content.partition("-->")
            if "<!--" in content or trailing:
                raise ValueError(f"Check line {number}. Keep comments on separate lines.")
            comment = not end
        elif marker := _FENCE.match(line):
            fence = marker[0]
            if indented or (fence[0] == "`" and "`" in line[len(fence):]):
                raise ValueError(f"Check the code block on line {number}.")
        elif indented and _TITLE.fullmatch(line):
            raise ValueError(f"Check line {number}. Move the heading out of indented code.")
        elif line.startswith(("{code", "{noformat")):
            raise ValueError("Remove Jira code blocks before previewing a checklist.")
        else:
            lines.append(line)
            continue
        lines.append(None)
    if fence or comment:
        raise ValueError("Close the code block or comment before previewing a checklist.")
    return lines


def has_acceptance_heading(text: str) -> bool:
    """Offer a preview even when the section needs correction before preparation."""
    return any(_TITLE.fullmatch(line.strip()) for line in text.splitlines())


def parse_checklist(text: str) -> list[Criterion]:
    """Preserve list order, exact item wording and line numbers for an opt-in preview."""
    if len(text.encode()) > MAX_CRITERIA_DOCUMENT_BYTES:
        raise ValueError("Paste up to 1 MiB of requirements for a checklist preview.")
    lines = _checklist_lines(text)
    titles = [i for i, line in enumerate(lines) if line and _TITLE.fullmatch(line)]
    if len(titles) > 1:
        raise ValueError("Use one Acceptance Criteria section at a time.")
    start = titles[0] + 1 if titles else 0
    style, level = _heading(lines[titles[0]] or "") if titles else ("", 0)
    criteria = []
    for number, line in enumerate(lines[start:], start=start + 1):
        if line is None:
            raise ValueError(
                f"Check line {number}. Keep code blocks and comments outside the "
                "Acceptance Criteria section."
            )
        if not line:
            continue
        if titles:
            next_style, depth = _heading(line)
            if next_style == style and depth > level:
                raise ValueError(
                    f"Check line {number}. This subsection may contain additional requirements. "
                    "Use one flat list and include each condition in its item."
                )
            # A single hash also numbers items in Jira and plain checklists.
            jira_item = next_style == "markdown" and depth == 1 and style != "markdown"
            if next_style and not jira_item:
                break
        item, marker = _MARKER.subn("", line, count=1)
        item, checkbox = _CHECKBOX.subn("", item, count=1)
        if not (marker or checkbox) or not item.strip():
            raise ValueError(
                f"Check line {number}. Use one bullet, number or task per line. "
                "For a full ticket, put the list under an Acceptance Criteria heading."
            )
        if len(criteria) == 100:
            raise ValueError("Preview up to 100 items at a time.")
        criteria.append(Criterion(
            criterion_id=f"AC-{len(criteria) + 1:02d}", text=item, source_span=f"L{number}",
        ))
    if not criteria:
        raise ValueError("Add at least one acceptance criterion to the list.")
    return criteria


class ChecklistChange(NamedTuple):
    text: str
    earlier: tuple[tuple[int, str], ...]
    updated: tuple[tuple[int, str], ...]


def _positions(text: str) -> dict[str, list[tuple[int, str]]]:
    positions: dict[str, list[tuple[int, str]]] = {}
    for index, item in enumerate(parse_checklist(text), 1):
        if item.source_span is None:
            raise ValueError("Missing checklist line.")
        positions.setdefault(item.text, []).append((index, item.source_span))
    return positions


def checklist_changes(draft: str, updated: str) -> list[ChecklistChange]:
    """Compare exact list wording and positions, never infer identity from an ID or line."""
    try:
        before, after = _positions(draft), _positions(updated)
    except ValueError:
        return []  # A partial parse would suggest a misleading addition or removal.
    changes = []
    for text in before | after:
        old, new = before.get(text, []), after.get(text, [])
        if [i for i, _ in old] != [i for i, _ in new]:
            changes.append(ChecklistChange(text, tuple(old), tuple(new)))
    return changes


def restage_checklist(
    draft: str, updated: str, criteria: list[Criterion],
) -> list[Criterion] | None:
    """Move edits to fresh source lines only for a one-to-one, unchanged checklist."""
    if not criteria or any(not item.source_span for item in criteria):
        return None
    try:
        previous = parse_checklist(draft)
        current = parse_checklist(updated)
    except ValueError:
        return None
    if len(previous) != len(current) or len(previous) != len(criteria):
        return None
    result = []
    for old, new, edited in zip(previous, current, criteria, strict=True):
        if (
            old.text != new.text or old.criterion_id != edited.criterion_id
            or old.source_span != edited.source_span
        ):
            return None
        result.append(Criterion.model_validate({
            **edited.model_dump(), "source_span": new.source_span,
        }))
    return result
