"""Read a flat pasted checklist for explicit review, without interpreting checked items."""

from __future__ import annotations

import re

from scopeproof_core.criteria.document import MAX_CRITERIA_DOCUMENT_BYTES
from scopeproof_core.schemas.models import Criterion

_TITLE = re.compile(
    r"(?:(?:#{1,6}|h[1-6]\.)\s+)?(?:\*{1,2})?acceptance criteria:?(?:\*{1,2})?:?",
    re.IGNORECASE,
)
_HEADING = re.compile(r"^(?:#{2,6}|h[1-6]\.)\s+\S", re.IGNORECASE)
_MARKER = re.compile(r"^(?:[-*•+#]|[0-9]+[.)])\s+")
_CHECKBOX = re.compile(r"^\[[ xX]\](?:\s+|$)")


def parse_checklist(text: str) -> list[Criterion]:
    """Preserve list order, exact item wording and line numbers for an opt-in preview."""
    if len(text.encode()) > MAX_CRITERIA_DOCUMENT_BYTES:
        raise ValueError("Paste up to 1 MiB of requirements for a checklist preview.")
    lines = [line.strip() for line in text.splitlines()]
    if any(line.startswith(("```", "~~~", "{code", "{noformat")) for line in lines):
        raise ValueError("Remove code blocks before previewing a checklist.")
    titles = [i for i, line in enumerate(lines) if _TITLE.fullmatch(line)]
    if len(titles) > 1:
        raise ValueError("Use one Acceptance Criteria section at a time.")
    start = titles[0] + 1 if titles else 0
    criteria = []
    for number, line in enumerate(lines[start:], start=start + 1):
        if not line:
            continue
        if titles and _HEADING.match(line):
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
