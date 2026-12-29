"""Match reviewer edits to complete, unchanged checklist sentences across revisions."""

from __future__ import annotations

import re
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, Field, computed_field

from scopeproof_core.criteria.checklist import ChecklistPreview, OtherLine, preview_checklist
from scopeproof_core.criteria.scope_questions import compare_lines
from scopeproof_core.schemas.models import Criterion, normalized_criteria_sha256, source_text_sha256


class ChecklistMatch(BaseModel, strict=True, extra="forbid", frozen=True):
    earlier_span: str | None
    source_wording: str
    criterion: Criterion


class SurroundingChange(BaseModel, strict=True, extra="forbid", frozen=True):
    """Exact wording in the same section. Do not copy unselected text to a CLI receipt."""

    earlier_lines: tuple[Annotated[int, Field(gt=0)], ...] = Field(max_length=200)
    updated_lines: tuple[Annotated[int, Field(gt=0)], ...] = Field(max_length=200)
    related_id: str | None = Field(pattern=r"^AC-\d{2,}$")
    question: str | None = Field(max_length=256)


class ChecklistReconciliation(BaseModel, strict=True, extra="forbid", frozen=True):
    confirmed: Literal[False] = False
    earlier_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    earlier_criteria_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    updated_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rows: tuple[ChecklistMatch, ...] = Field(min_length=1, max_length=100)

    unmatched: tuple[ChecklistMatch, ...] = Field(default=(), max_length=100)
    surrounding_changes: tuple[SurroundingChange, ...] = Field(
        default=(), max_length=400, exclude_if=lambda v: not v,
    )
    surrounding_incomplete: bool = Field(default=False, exclude_if=lambda v: not v)

    def prepare(self, retire: list[str]) -> list[Criterion]:
        expected = {r.criterion.criterion_id for r in self.unmatched}
        if len(retire) != len(expected) or set(retire) != expected:
            raise ValueError(
                "A source item changed or disappeared. Explicitly retire each unmatched "
                "earlier ID once before staging this draft."
            )
        return [row.criterion for row in self.rows]

    @computed_field
    @property
    def preview_sha256(self) -> str:
        return source_text_sha256(self.model_dump_json(exclude_computed_fields=True))


def complete_anchors(source: ChecklistPreview, criteria: list[Criterion]) -> bool:
    """IDs persist across moves. Require a whole checklist and ordered, unique extra lines."""
    if not len(source.listed) <= len(criteria) <= 100:
        return False
    spans = {c.source_span for c in criteria}
    expected = [c.source_span for c in source.listed]
    expected.extend(f"L{r.number}" for r in source.other_lines if f"L{r.number}" in spans)
    return (
        [c.source_span for c in criteria] == expected
        and len({c.criterion_id for c in criteria}) == len(criteria)
        and all(re.fullmatch(r"AC-(?:0[1-9]|[1-9][0-9]{1,8})", c.criterion_id) for c in criteria)
    )


def _key(text: str) -> str:
    # Treat near duplicates as ambiguous, but never use this key for positive matches.
    return " ".join(text.casefold().split())


def _other_key(row: OtherLine) -> tuple[str, str]:
    return _key(row.section), _key(row.text)


def _surrounding_changes(
    earlier: ChecklistPreview, current: ChecklistPreview, matches: list[ChecklistMatch],
) -> tuple[SurroundingChange, ...]:
    def positions(preview: ChecklistPreview) -> dict[tuple[str, str], list[int]]:
        groups: dict[tuple[str, str], list[int]] = {}
        for line in preview.other_lines:
            groups.setdefault((line.section, line.text), []).append(line.number)
        return groups

    if earlier.beyond_preview or current.beyond_preview:
        return ()
    before, after = positions(earlier), positions(current)
    if before.keys() == after.keys() and all(len(before[k]) == len(after[k]) for k in before):
        return ()
    # Checklist positions can change. Translate a local cue using its current source
    # span so the comparison names the proposed ID, never a temporary list position.
    ids = {m.criterion.source_span: m.criterion.criterion_id for m in matches}
    cues = {q.line.number: q for q in compare_lines(current).questions}
    changes = []
    for key in before | after:
        old, new = before.get(key, ()), after.get(key, ())
        if len(old) == len(new):
            continue
        cue = cues.get(new[0]) if new else None
        changes.append(SurroundingChange(
            earlier_lines=tuple(old), updated_lines=tuple(new),
            related_id=ids.get(cue.related.source_span) if cue and cue.related else None,
            question=cue.question if cue else None,
        ))
    return tuple(changes)


def reconcile_checklist(
    draft: str, updated: str, criteria: list[Criterion],
) -> ChecklistReconciliation:
    """Keep the original all-matched API fail-closed."""
    plan = preview_reconciliation(draft, updated, criteria)
    plan.prepare([])
    return plan


def preview_reconciliation(
    draft: str, updated: str, criteria: list[Criterion], *, include_lines: list[int] | None = None,
) -> ChecklistReconciliation:
    """Never pair a rewrite to an old edit by position, similarity or reused ID."""
    return reconcile_previews(
        preview_checklist(draft), preview_checklist(updated), criteria, include_lines=include_lines,
    )


def reconcile_previews(
    earlier: ChecklistPreview, current: ChecklistPreview, criteria: list[Criterion], *,
    include_lines: list[int] | None = None,
) -> ChecklistReconciliation:
    """Use the same two source previews for comparison, selection and draft preparation."""
    if not complete_anchors(earlier, criteria):
        raise ValueError("Match each original checklist item to one prepared criterion in order.")
    for source in (earlier, current):
        if len({_key(c.text) for c in source.listed}) != len(source.listed):
            raise ValueError("Resolve repeated checklist wording before carrying over edits.")
    by_span = {c.source_span: c for c in criteria}
    by_text = {c.text: by_span[c.source_span] for c in earlier.listed}
    extras = include_lines or []
    current.prepare(current.source_text_sha256, extras)
    matches = []
    next_number = max(int(c.criterion_id[3:]) for c in criteria) + 1

    def keep(old: Criterion, span: str | None, wording: str) -> ChecklistMatch:
        return ChecklistMatch(
            earlier_span=old.source_span, source_wording=wording,
            criterion=Criterion.model_validate({**old.model_dump(), "source_span": span}),
        )

    def fresh(span: str | None, wording: str) -> ChecklistMatch:
        nonlocal next_number
        if next_number > 999_999_999:
            raise ValueError("No fresh checklist ID available. Prepare a new draft.")
        item = Criterion(criterion_id=f"AC-{next_number:02d}", text=wording, source_span=span)
        next_number += 1
        return ChecklistMatch(earlier_span=None, source_wording=wording, criterion=item)

    wording = {c.source_span: c.text for c in earlier.listed}
    for item in current.listed:
        if item.text in by_text:
            matches.append(keep(by_text[item.text], item.source_span, item.text))
        else:
            matches.append(fresh(item.source_span, item.text))

    selected = {}
    if len(criteria) > len(earlier.listed):
        if earlier.beyond_preview or current.beyond_preview:
            raise ValueError("Compare additional source lines manually beyond the preview limits.")
        counts = [Counter(map(_other_key, src.other_lines)) for src in (earlier, current)]
        for row in earlier.other_lines:
            if (old := by_span.get(f"L{row.number}")) is not None:
                if any(count[_other_key(row)] > 1 for count in counts):
                    raise ValueError("A selected source line has ambiguous wording.")
                selected[row.section, row.text] = old
                wording[old.source_span] = row.text
    for row in current.other_lines:
        if (old := selected.get((row.section, row.text))) is not None:
            if row.number in extras:
                raise ValueError("This line is already retained in the updated checklist.")
            matches.append(keep(old, f"L{row.number}", row.text))
        elif row.number in extras:
            matches.append(fresh(f"L{row.number}", row.text))
    if len(matches) > 100:
        raise ValueError("The updated checklist and selected lines exceed 100 criteria.")
    kept = {match.earlier_span for match in matches}
    unmatched = tuple(
        ChecklistMatch(
            earlier_span=c.source_span, source_wording=wording[c.source_span], criterion=c,
        ) for c in criteria if c.source_span not in kept
    )
    return ChecklistReconciliation(
        earlier_sha256=earlier.source_text_sha256, updated_sha256=current.source_text_sha256,
        earlier_criteria_sha256=normalized_criteria_sha256(criteria), rows=tuple(matches),
        unmatched=unmatched,
        surrounding_changes=_surrounding_changes(earlier, current, matches),
        surrounding_incomplete=bool(earlier.beyond_preview or current.beyond_preview),
    )
