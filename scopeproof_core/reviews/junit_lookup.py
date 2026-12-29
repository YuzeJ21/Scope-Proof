"""Reviewer-selected search terms for one unassigned JUnit case at a time."""

from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, Field

from scopeproof_core.importers.ci_attempt import ParsedCIAttempt
from scopeproof_core.importers.junit import ParsedJUnitArtifact
from scopeproof_core.importers.junit_draft import JUnitMappingDraft
from scopeproof_core.reviews.junit_suggestions import (
    assigned_name_cautions,
    matching_titles,
    review_suggestions,
)
from scopeproof_core.reviews.reference_terms import NameRequest, identifier_words
from scopeproof_core.schemas.models import LocalReviewId, ReviewState
from scopeproof_core.storage.json_store import JsonReviewStore


class _Entry(BaseModel, strict=True, frozen=True, extra="forbid", hide_input_in_errors=True):
    pass


class _Case(_Entry):
    case_id: str = Field(pattern=r"^suite-\d{4}-case-\d{4}$")
    test_name: str = Field(max_length=512)
    wording_hint: str | None
    reason: str
    caution: str | None


class _Search(_Entry):
    term: str = Field(max_length=80)
    quote: str | None = Field(max_length=512)
    matches: tuple[_Case, ...] = Field(max_length=512)


class TitleLookup(_Entry):
    format: Literal["scopeproof-junit-search-v1"] = "scopeproof-junit-search-v1"
    review_id: LocalReviewId
    criterion_id: str
    state_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    artifact_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    guidance: str = (
        "Private search of unstaged case titles. A name match cannot establish coverage, "
        "a mapping or a test result. Inspect the assertion and confirm each link yourself."
    )
    searches: tuple[_Search, ...] = Field(max_length=3)


def junit_name_request(
    state: ReviewState, draft: JUnitMappingDraft, criterion_id: str, actor: str,
) -> NameRequest:
    if draft.state_fingerprint != JsonReviewStore.state_fingerprint(state):
        raise ValueError("Refresh the JUnit mapping draft for this review.")
    binding = sha256(b"junit-title-search-v1\0" + draft.model_dump_json().encode()).hexdigest()
    return NameRequest.for_review(state, criterion_id, actor, binding)


def find_titles(
    state: ReviewState, draft: JUnitMappingDraft, criterion_id: str, actor: str,
    parsed: ParsedJUnitArtifact, attempt: ParsedCIAttempt, *,
    term: str | None = None, reply: str | None = None,
) -> TitleLookup:
    bundle = state.bundle
    if (
        not bundle or not bundle.review.can_analyze or not state.criteria_revision.confirmed
        or draft.state_fingerprint != JsonReviewStore.state_fingerprint(state)
        or not any(c.criterion_id == criterion_id for c in bundle.criteria)
        or not actor.strip() or attempt.format != "junit"
        or parsed.artifact_sha256 != draft.artifact_sha256
        or attempt.artifact_sha256 != draft.artifact_sha256
        or (term is None) == (reply is None)
    ):
        raise ValueError("Choose a current report, requirement, reviewer and one search mode.")
    if reply is not None:
        request = junit_name_request(state, draft, criterion_id, actor)
        terms = [(n.term, n.quote) for n in request.read(reply)]
    else:
        terms = [(term, None)]

    staged = {s.scope_id for s in draft.selections}
    cases = (case for suite in parsed.suites for case in suite.test_cases)
    remaining = {
        test: case for test, case in zip(attempt.outcomes, cases, strict=True)
        if case.suite_id not in staged and case.test_case_id not in staged
    }
    positions = dict(
        variants=attempt.junit_variants, title_lengths=attempt.junit_title_lengths,
        title_operators=attempt.junit_title_operators,
        uncertain_parameters=attempt.junit_uncertain_parameters,
    )
    # Keep the original wording comparison, including withheld and competing matches.
    suggestions = review_suggestions(bundle, list(attempt.outcomes), **positions)
    searches = []
    for name, quote in terms:
        try:
            matches = matching_titles(attempt, identifier_words(name))
        except ValueError:
            raise ValueError("Enter up to five lowercase words such as idempotency_key.") from None
        chosen = [key for key in remaining if key in matches]
        cautions = {row.test_id: row.reason for row in assigned_name_cautions(
            bundle, {criterion_id: chosen}, named_ids=frozenset(attempt.junit_name_sha256),
            **positions,
        )}
        searches.append(_Search(
            term=name, quote=quote, matches=tuple(
                _Case(
                    case_id=remaining[test].test_case_id, test_name=remaining[test].test_name,
                    wording_hint=(
                        suggestions[test].hint.criterion_id if suggestions[test].hint else None
                    ),
                    reason=suggestions[test].reason, caution=cautions.get(test),
                )
                for test in chosen
            ),
        ))
    return TitleLookup(
        review_id=state.review.review_id, criterion_id=criterion_id,
        state_fingerprint=draft.state_fingerprint, artifact_sha256=draft.artifact_sha256,
        searches=tuple(searches),
    )
