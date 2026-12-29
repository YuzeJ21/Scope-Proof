"""Explicit, anonymous public PR metadata comparisons for selected saved reviews."""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.criteria.confirmation import (
    is_pr_description_revision,
    pr_description_revision,
)
from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.github.client import (
    GitHubIngestionError,
    GitHubRateLimited,
    PrivateOrInaccessibleRepository,
)
from scopeproof_core.github.discovery import (
    _PublicReader,
    can_discover,
    fetch_linked_issue,
    saved_issue_number,
)
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    GITHUB_REPOSITORY_PATTERN,
    LocalReviewId,
    Review,
    ReviewState,
    source_text_sha256,
)
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.json_store import JsonReviewStore

_Commit = Annotated[str, Field(pattern=EXACT_HEAD_PATTERN)]
_Failure = Literal["Not eligible", "Unavailable", "Rate limited", "Visibility conflict"]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class _Observation(_Record):
    head: _Commit
    base: _Commit
    description_revision: str | None


class PublicSourceRow(_Record):
    review_id: LocalReviewId
    state_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    pr_number: int = Field(gt=0)
    saved_head: str
    saved_base: str
    observed_head: _Commit | None
    observed_base: _Commit | None
    status: Literal["Reassess", "No observed change"] | _Failure
    description: Literal["Not tracked", "Changed", "Matches", "Unavailable"]
    changes: tuple[str, ...]
    recorded_decisions: tuple[str, ...]
    final_acceptance_recorded: bool

    @property
    def conflicts(self) -> bool:
        return bool(self.changes) or self.status == "Visibility conflict"


class PublicSourceReport(_Record):
    checked_at: datetime
    matching_targets: dict[LocalReviewId, tuple[LocalReviewId, ...]]
    guidance: str = (
        "Point-in-time PR metadata only. Open changed records and refresh the source before "
        "reassessing decisions. Only tracked PR descriptions are compared. Review linked "
        "issues, files and CI separately. Matching targets are saved snapshots for comparison "
        "with a historical baseline. No result or acceptance transfers."
    )
    reviews: tuple[PublicSourceRow, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)


def _observe(review: Review, transport: httpx.BaseTransport | None) -> _Observation | _Failure:
    try:
        reader = _PublicReader(review, transport)
        with reader._client:
            pr, _, base, head = reader._read_pull_metadata(
                reader._get(f"{reader.root}/pulls/{review.pr_number}", budget=reader.budget),
                expected_repository=review.repository, expected_pr_number=review.pr_number,
            )
        if not all(re.fullmatch(EXACT_HEAD_PATTERN, sha) for sha in (head, base)):
            return "Unavailable"
        body = pr.get("body")
        known = "body" in pr and (body is None or isinstance(body, str))
        return _Observation(
            head=head, base=base,
            description_revision=pr_description_revision(body or "") if known else None,
        )
    except PrivateOrInaccessibleRepository as error:
        return "Visibility conflict" if error.observed_non_public else "Unavailable"
    except GitHubRateLimited:
        return "Rate limited"
    except (GitHubIngestionError, ValueError):
        return "Unavailable"


def _compare(state: ReviewState, result: _Observation | _Failure) -> PublicSourceRow:
    review = state.review
    source = review.criteria_source_provenance
    tracked = source is not None and is_pr_description_revision(
        review, source.source_uri, source.source_revision,
    )
    changes = []
    description = "Unavailable" if tracked else "Not tracked"
    if isinstance(result, _Observation):
        if review.head_sha != result.head:
            changes.append("PR head changed")
        if review.base_sha != result.base:
            changes.append("PR base changed")
        if source and tracked and result.description_revision is not None:
            if result.description_revision != source.source_revision:
                changes.append("PR description changed")
                description = "Changed"
            else:
                description = "Matches"
        status = "Reassess" if changes else (
            "Unavailable" if description == "Unavailable" else "No observed change"
        )
    else:
        status = result
    return PublicSourceRow(
        review_id=review.review_id, state_fingerprint=JsonReviewStore.state_fingerprint(state),
        repository=review.repository, pr_number=review.pr_number,
        saved_head=review.head_sha, saved_base=review.base_sha,
        observed_head=result.head if isinstance(result, _Observation) else None,
        observed_base=result.base if isinstance(result, _Observation) else None,
        status=status, description=description, changes=tuple(changes),
        recorded_decisions=tuple(
            r.criterion_id for r in state.bundle.resolutions if r.criterion_id
        ) if state.bundle else (),
        final_acceptance_recorded=review.final_acceptance,
    )


def _checked(sources: Mapping[str, ReviewState]) -> dict[str, ReviewState]:
    if not 1 <= len(sources) <= DISCOVERY_PAGE_SIZE:
        raise ValueError("Select saved reviews from one inbox page.")
    states = {key: validated_review_state(s) for key, s in sources.items()}
    if any(key != state.review.review_id for key, state in states.items()):
        raise ValueError("Reload the selected saved reviews.")
    return states


def inspect_public_sources(
    sources: Mapping[str, ReviewState], *, transport: httpx.BaseTransport | None = None,
) -> PublicSourceReport:
    states = _checked(sources)
    observed: dict[tuple[str, int], _Observation | _Failure] = {}
    blocked = set()
    limited = False
    for state in states.values():
        review = state.review
        key = review.repository.casefold(), review.pr_number
        if not can_discover(review) or key in observed or key[0] in blocked:
            continue
        result = "Rate limited" if limited else _observe(review, transport)
        if result == "Visibility conflict":
            blocked.add(key[0])
        limited = result == "Rate limited"
        observed[key] = result

    rows = []
    for state in states.values():
        review = state.review
        key = review.repository.casefold(), review.pr_number
        if not can_discover(review):
            result = "Not eligible"
        elif key[0] in blocked:
            result = "Visibility conflict"
        else:
            result = observed[key]
        rows.append(_compare(state, result))
    # Compare only records covered by the same successful public PR observation.
    targets = {}
    for row in rows:
        if row.status != "Reassess" or not states[row.review_id].bundle:
            continue
        matches = tuple(
            other.review_id for other in rows
            if other.status == "No observed change" and states[other.review_id].bundle
            and other.repository.casefold() == row.repository.casefold()
            and other.pr_number == row.pr_number
            and other.saved_head == row.observed_head and other.saved_base == row.observed_base
        )
        if matches:
            targets[row.review_id] = matches
    return PublicSourceReport(
        checked_at=datetime.now(UTC), reviews=tuple(rows), matching_targets=targets,
    )


class IssueImpact(_Record):
    review_id: LocalReviewId
    state_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    pr_number: int
    saved_revision: str
    revision: Literal["Newer issue", "Same timestamp", "Older issue response"]
    wording_differs: bool
    not_found_verbatim: tuple[str, ...]
    recorded_decisions: tuple[str, ...]
    final_acceptance_recorded: bool

    @property
    def needs_review(self) -> bool:
        return self.revision == "Newer issue" or (
            self.revision == "Same timestamp" and self.wording_differs
        )


class IssueSourceReport(_Record):
    checked_at: datetime
    anchor: LocalReviewId
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    issue_number: int
    updated_at: str
    state: str | None
    state_reason: str | None
    reviews: tuple[IssueImpact, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)
    guidance: str = (
        "Only the selected source PR was rechecked. Other rows cite the same issue. "
        "Local edits may explain wording differences. Exact text can change meaning in context. "
        "Older responses cannot establish freshness. Issue closure cannot verify any requirement."
    )


def check_issue_source(
    sources: Mapping[str, ReviewState], selected: str, *,
    transport: httpx.BaseTransport | None = None,
) -> IssueSourceReport:
    states = _checked(sources)
    if selected not in states or not (number := saved_issue_number(states[selected].review)):
        raise ValueError("Select a saved review with a dated issue in its public repository.")
    anchor = states[selected].review
    issue = fetch_linked_issue(anchor, number, transport=transport)
    body = issue.body or ""
    digest = source_text_sha256(body)
    rows = []
    for key, state in states.items():
        review = state.review
        if (
            review.repository.casefold() != anchor.repository.casefold()
            or saved_issue_number(review) != number
        ):
            continue
        source = review.criteria_source_provenance
        assert source and source.source_revision
        revision = "Same timestamp"
        if issue.updated_at != source.source_revision:
            revision = (
                "Newer issue" if issue.updated_at > source.source_revision
                else "Older issue response"
            )
        rows.append(IssueImpact(
            review_id=key, pr_number=review.pr_number,
            state_fingerprint=JsonReviewStore.state_fingerprint(state),
            saved_revision=source.source_revision, revision=revision,
            wording_differs=source.source_text_sha256 != digest,
            not_found_verbatim=tuple(
                c.criterion_id for c in state.criteria_revision.criteria if c.text not in body
            ),
            recorded_decisions=tuple(
                r.criterion_id for r in state.bundle.resolutions if r.criterion_id
            ) if state.bundle else (),
            final_acceptance_recorded=review.final_acceptance,
        ))
    return IssueSourceReport(
        checked_at=datetime.now(UTC), anchor=selected, repository=anchor.repository,
        issue_number=number, updated_at=issue.updated_at, state=issue.state,
        state_reason=issue.state_reason, reviews=tuple(rows),
    )
