"""Read-only navigation for gaps in automatic retrieval. Never produces EvidenceItems."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import groupby
from pathlib import PurePosixPath

from scopeproof_core.reviews.selected_references import (
    MAX_REFERENCE_PAGE_LINES,
    _eligible_reference_lines,
)
from scopeproof_core.schemas.models import (
    EvidenceType,
    PullRequestSnapshot,
    RetrievedFile,
    ReviewState,
    SelectableReferenceLine,
)

_WORD = re.compile(r"\b[^\W\d]\w*\b")
_BOUNDARY = re.compile(r"_+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_DECLARATION = re.compile(r"\s*(?:class|(?:async\s+)?def)\s+(\w+)")
_SKIP = frozenset((
    "all", "and", "are", "assert", "can", "class", "def", "for", "from", "has", "have",
    "must", "not", "return", "self", "should", "test", "the", "this", "user", "when", "with",
))
_MAX_CONTEXT_DISTANCE = 8


@dataclass(frozen=True)
class RelatedLine:
    line: SelectableReferenceLine
    page_index: int
    explanation: str
    names: tuple[str, ...]


@dataclass(frozen=True)
class RelatedSource:
    suggestions: tuple[RelatedLine, ...] = ()
    examined: int = 0
    weak_matches: int = 0

    @property
    def shared_names(self) -> tuple[str, ...]:
        if len(self.suggestions) != 2:
            return ()
        implementation, test = self.suggestions
        return tuple(sorted(set(implementation.names).intersection(test.names)))


def _terms(text: str, *, test: bool = False) -> tuple[set[str], set[str]]:
    words, names = set(), set()
    for token in _WORD.findall(text):
        parts = [p.casefold() for p in _BOUNDARY.split(token) if p]
        if test and parts[:1] == ["test"]:
            parts = parts[1:]
        if len(parts) > 1:
            names.add("_".join(parts))
        words.update(p for p in parts if len(p) > 2 and p not in _SKIP)
    return words, names


def find_related_source(
    state: ReviewState,
    snapshot: PullRequestSnapshot,
    criterion_id: str,
    unchanged_files: list[RetrievedFile] | None = None,
) -> RelatedSource:
    """Find at most one implementation and one test location in eligible loaded source.

    A named compound must occur in order as a whole identifier, allowing spelling
    variants such as snake_case and camelCase. Prose needs two different words,
    at least one directly on the line. Paths and nearby declarations alone never
    qualify. This is a text lookup, without target imports, execution or scoring
    of the criterion. The caller must still request an explicit line selection.
    """
    if state.bundle is None or not state.criteria_revision.confirmed:
        raise ValueError("Related source requires a confirmed active analysis")
    criterion = next((c for c in state.bundle.criteria if c.criterion_id == criterion_id), None)
    if criterion is None:
        raise ValueError("Select a criterion from the active analysis")
    if any(e.criterion_id == criterion_id for e in state.bundle.evidence):
        return RelatedSource()

    wanted, identifiers = _terms(criterion.text)
    kinds = (EvidenceType.IMPLEMENTATION, EvidenceType.TEST)
    best: dict[EvidenceType, RelatedLine] = {}
    ranks: dict[EvidenceType, tuple[int, int]] = {}
    examined = weak = 0
    # Same validated source inventory, filtering and physical ordering as the manual selector.
    eligible = _eligible_reference_lines(state, snapshot, unchanged_files)
    for (_, path), lines in groupby(eligible, key=lambda line: (line.source_scope, line.file_path)):
        file = PurePosixPath(path)
        module = wanted & _terms(file.stem)[0]
        declaration: SelectableReferenceLine | None = None
        previous = indent = 0
        nearby: set[str] = set()
        for index, line in enumerate(lines):
            kind = line.evidence_type
            if kind not in kinds:
                continue
            examined += 1
            number, raw = line.line_number, line.excerpt
            text = raw.lstrip()
            if declaration and (
                previous + 1 != number or number - declaration.line_number > _MAX_CONTEXT_DISTANCE
                or len(raw) - len(text) <= indent
            ):
                declaration = None
            previous = number
            if text.startswith(("#", "//", "/*", "*")):
                continue
            header = _DECLARATION.match(raw) if file.suffix in {".py", ".pyi"} else None
            if header:
                declaration = line
                indent = len(raw) - len(text)
                nearby = wanted & _terms(header[1])[0]
            terms, names = _terms(raw, test=kind is EvidenceType.TEST)
            direct = wanted & terms
            matches = identifiers & names
            if not direct and not matches:
                continue
            context = nearby - direct if declaration and line != declaration else set()
            filename = module - direct - context
            if (identifiers and not matches) or (
                not identifiers and len(direct | context | filename) < 2
            ):
                weak += 1
                continue
            # Stable tie-breaks follow the manual selector's scope, path and line order.
            rank = (len(matches), len(direct))
            if kind in ranks and rank <= ranks[kind]:
                continue
            if matches:
                reason = "Matching identifier " + ", ".join(sorted(matches))
            else:
                reason = "Line matches " + ", ".join(sorted(direct))
                if context and declaration:
                    reason += (
                        f" · nearby declaration on line {declaration.line_number} matches "
                        + ", ".join(sorted(context))
                    )
                if filename:
                    reason += " · file name matches " + ", ".join(sorted(filename))
            best[kind] = RelatedLine(
                line, index // MAX_REFERENCE_PAGE_LINES, reason, tuple(sorted(names)),
            )
            ranks[kind] = rank
    return RelatedSource(tuple(best[k] for k in kinds if k in best), examined, weak)
