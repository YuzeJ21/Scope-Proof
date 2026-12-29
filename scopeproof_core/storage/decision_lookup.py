"""Find historical CI citations across an explicit selection without assigning reports."""

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from scopeproof_core.reviews.decision_inputs import (
    MAX_DECISION_FILES,
    DecisionInputs,
    locate_decision_inputs,
)
from scopeproof_core.schemas.models import LocalReviewId, ReviewState
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES


class FileMatch(BaseModel, extra="forbid", strict=True, frozen=True, hide_input_in_errors=True):
    number: int = Field(ge=1, le=MAX_DECISION_FILES)
    status: Literal["Cited", "No citation", "Unreadable or outside selection"]
    reviews: tuple[LocalReviewId, ...]


def _matches(records: tuple[DecisionInputs, ...]) -> tuple[FileMatch, ...]:
    count = records[0].file_count
    cited = {n: [] for n in range(1, count + 1)}
    for record in records:
        used = {n for e in record.events for n in e.comparisons}
        used.update(n for e in record.events for role in e.inputs for n in role.files)
        unused, invalid = set(record.unreferenced), set(record.unreadable)
        if (
            record.file_count != count or used | unused | invalid != cited.keys()
            or used & (unused | invalid) or unused & invalid
        ):
            raise ValueError("Keep the same input order and distinct file roles in each review.")
        for n in used:
            cited[n].append(record.review_id)
    return tuple(
        FileMatch(
            number=n, reviews=tuple(reviews),
            status=(
                "Cited" if reviews
                else "No citation" if any(n in r.unreferenced for r in records)
                else "Unreadable or outside selection"
            ),
        ) for n, reviews in cited.items()
    )


class DecisionLookup(
    BaseModel, extra="forbid", strict=True, frozen=True, hide_input_in_errors=True,
):
    format: Literal["scopeproof-decision-search-v1"] = "scopeproof-decision-search-v1"
    guidance: str = (
        "Numbers follow the original file order. Cited means a matching input or saved pair "
        "was found, possibly only one side. Check each event for missing roles, warnings and "
        "later revocation. An incompatible file in one record can belong to a different record. "
        "This search cannot establish current verification or acceptance."
    )
    files: tuple[FileMatch, ...] = Field(min_length=1, max_length=MAX_DECISION_FILES)
    records: tuple[DecisionInputs, ...] = Field(min_length=2, max_length=DISCOVERY_PAGE_SIZE)

    @model_validator(mode="after")
    def _separate_records(self) -> "DecisionLookup":
        if (
            len({r.review_id for r in self.records}) != len(self.records)
            or any(r.format != "scopeproof-decision-inputs-v1" for r in self.records[1:])
            or self.files != _matches(self.records)
        ):
            raise ValueError("Keep the focused trace and file positions with their own records.")
        return self

    def export(self) -> str:
        raw = self.model_dump_json() + "\n"
        if len(raw.encode()) > MAX_HANDOFF_BYTES:
            raise ValueError("Decision search exceeds 1 MiB. Choose fewer records.")
        return raw


def decision_lookup(
    sources: Mapping[str, ReviewState], files: tuple[bytes, ...], focus: str, *,
    criterion_id: str | None = None, previous_options: bool = False,
    revision_checks: tuple[tuple[int, str], ...] = (),
) -> DecisionLookup:
    if (
        not 2 <= len(sources) <= DISCOVERY_PAGE_SIZE or focus not in sources or not files
        or any(key != state.review.review_id for key, state in sources.items())
    ):
        raise ValueError("Choose files and a focused review from two to ten saved records.")
    # Validate against each record independently, including the enclosing review ID of a pair.
    remaining = MAX_HANDOFF_BYTES
    indexes = []
    for key in (focus, *(k for k in sources if k != focus)):
        result = locate_decision_inputs(
            sources[key], files, criterion_id=criterion_id if key == focus else None,
            previous_options=key == focus and previous_options,
            revision_checks=revision_checks if key == focus else (),
        )
        remaining -= len(result.export().encode())
        if remaining < 0:
            raise ValueError("Decision search exceeds 1 MiB. Choose fewer records.")
        indexes.append(result)
    records = tuple(indexes)
    return DecisionLookup(files=_matches(records), records=records)
