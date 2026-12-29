"""Compare numbered citations with a bounded public listing, never a CI verdict."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from scopeproof_core.github.client import (
    GitHubIngestionError,
    GitHubRateLimited,
    PrivateOrInaccessibleRepository,
)
from scopeproof_core.github.discovery import (
    ChangedPullRequest,
    RunPreview,
    can_discover,
    discover_runs,
)
from scopeproof_core.github.public_sources import _checked
from scopeproof_core.reviews.ci_history import SavedActionsRun, saved_actions_runs
from scopeproof_core.reviews.ci_status import load_ci_status_manifest
from scopeproof_core.schemas.models import Review, ReviewState
from scopeproof_core.storage.ci_queue import CIReview, ci_queue
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE

_Failure = Literal["Source changed", "Visibility conflict", "Rate limited", "Unavailable"]


class _Row(BaseModel, strict=True, frozen=True, extra="forbid", hide_input_in_errors=True):
    pass


class AttemptLead(_Row):
    run_id: str = Field(pattern=r"^[1-9][0-9]*$")
    saved_attempt: int = Field(gt=0)
    listed_attempt: int | None = Field(gt=0)
    rows: tuple[int, ...]
    reported_criteria: tuple[str, ...]
    status: Literal[
        "Later attempts", "No later attempt listed", "Fewer attempts listed", "Not matched",
    ]


class AttemptCheck(CIReview):
    status: _Failure | Literal["Not eligible", "No numbered citation", "Checked"]
    partial: bool
    runs: tuple[AttemptLead, ...]
    # For session navigation only. Never expose workflow metadata in a portable summary.
    preview: RunPreview | None = Field(default=None, exclude=True, repr=False)


class AttemptReport(_Row):
    format: Literal["scopeproof-actions-check-v1"] = "scopeproof-actions-check-v1"
    checked_at: datetime
    reviews: tuple[AttemptCheck, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)
    without_reports: tuple[str, ...]
    guidance: str = (
        "Point-in-time public metadata for numbered runs in the current input. The first "
        "page can omit runs. Requirements and row numbers refer to supplied reports only. "
        "Later attempts may run different tests. Verify each job, report and tested commit "
        "before reassessing any decision."
    )


def _lookup(review: Review, transport: httpx.BaseTransport | None) -> RunPreview | _Failure:
    try:
        return discover_runs(review, transport=transport)
    except ChangedPullRequest:
        return "Source changed"
    except PrivateOrInaccessibleRepository as error:
        return "Visibility conflict" if error.observed_non_public else "Unavailable"
    except GitHubRateLimited:
        return "Rate limited"
    except (GitHubIngestionError, ValueError):
        return "Unavailable"


def _lead(citation: SavedActionsRun, listing: RunPreview) -> AttemptLead:
    number = next(
        (r.run_attempt for r in listing.runs if str(r.id) == citation.run_id), None,
    )
    latest = citation.latest_saved
    if number is None:
        status = "Not matched"
    elif number < latest:
        status = "Fewer attempts listed"
    elif number > latest:
        status = "Later attempts"
    else:
        status = "No later attempt listed"
    return AttemptLead(
        run_id=citation.run_id, saved_attempt=latest, listed_attempt=number,
        rows=citation.report_rows, reported_criteria=citation.reported_criteria, status=status,
    )


def inspect_selected_attempts(
    sources: Mapping[str, ReviewState], reports: Mapping[str, Sequence[bytes]], *,
    transport: httpx.BaseTransport | None = None,
) -> AttemptReport:
    """Validate the whole selection before making any anonymous metadata requests."""
    states = _checked(sources)
    queue = ci_queue(states, reports)
    observed = {}
    blocked = set()
    limited = False
    checked = []
    for entry in queue.reviews:
        key = entry.review_id
        review = states[key].review
        repo = review.repository.casefold()
        citations = saved_actions_runs(load_ci_status_manifest(reports[key][-1]), review.head_sha)
        source = review.criteria_source_provenance
        identity = (
            repo, review.pr_number, review.head_sha, review.base_sha,
            source.source_uri, source.source_revision,
        )
        result = None
        if not can_discover(review):
            status = "Not eligible"
        elif not citations:
            status = "No numbered citation"
        else:
            if identity not in observed and repo not in blocked:
                result = "Rate limited" if limited else _lookup(review, transport)
                observed[identity] = result
                if result == "Visibility conflict":
                    blocked.add(repo)
                limited = result == "Rate limited"
            result = observed.get(identity, "Visibility conflict")
            status = "Checked" if isinstance(result, RunPreview) else result
        checked.append((entry, repo, status, citations, result))

    rows = []
    for entry, repo, status, citations, result in checked:
        if repo in blocked:
            status, result = "Visibility conflict", None
        listing = result if isinstance(result, RunPreview) else None
        rows.append(AttemptCheck(
            **entry.model_dump(), status=status, partial=bool(listing and listing.incomplete),
            runs=tuple(_lead(c, listing) for c in citations) if listing else (),
            preview=listing,
        ))
    return AttemptReport(
        checked_at=datetime.now(UTC), reviews=tuple(rows), without_reports=queue.without_reports,
    )
