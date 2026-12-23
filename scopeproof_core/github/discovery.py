"""Opt-in, anonymous previews for public GitHub reviews. No archive or code downloads."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from scopeproof_core.github.client import GitHubClient, GitHubIngestionError, _FetchBudget
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    PullRequestSnapshot,
    RepositoryVisibility,
    Review,
    ReviewInputOrigin,
)

_PAGE = 20
_SHA = r"^[0-9a-f]{40}$"
_Id = Annotated[int, Field(gt=0, le=2**63 - 1)]
_Name = Annotated[str, Field(min_length=1, max_length=512)]
_CLOSING = re.compile(
    r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s+#([1-9][0-9]{0,9})\b", re.IGNORECASE,
)


class ChangedPullRequest(GitHubIngestionError):
    """A refreshed head or base differs from the source the user is working with."""


class _Preview(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, hide_input_in_errors=True)


class LinkedIssue(_Preview):
    number: _Id
    title: _Name
    body: str | None = Field(max_length=65536)
    updated_at: str = Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


class _Project(_Preview):
    full_name: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    private: bool


class _RelatedPull(_Preview):
    number: _Id


class WorkflowRun(_Preview):
    id: _Id
    name: _Name | None = None
    head_sha: str = Field(pattern=_SHA)
    repository: _Project
    run_attempt: int = Field(gt=0, le=2**31 - 1)
    pull_requests: list[_RelatedPull]
    status: _Name
    conclusion: _Name | None


class _RunPage(_Preview):
    total_count: int = Field(ge=0)
    workflow_runs: list[WorkflowRun] = Field(max_length=_PAGE)


class _ArtifactRun(_Preview):
    id: _Id | None = None
    head_sha: str | None = Field(default=None, pattern=_SHA)


class _Artifact(_Preview):
    id: _Id
    name: _Name
    expired: bool
    size_in_bytes: int = Field(ge=0)
    workflow_run: _ArtifactRun | None = None
    digest: str | None = None

    @field_validator("digest", mode="before")
    @classmethod
    def normalize_digest(cls, value: object) -> str | None:
        if isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-fA-F]{64}", value):
            return value.lower()
        return None

    @property
    def sha256(self) -> str | None:
        return self.digest.removeprefix("sha256:") if self.digest is not None else None


class ArtifactPage(_Preview):
    total_count: int = Field(ge=0)
    artifacts: list[_Artifact] = Field(max_length=_PAGE)

    def matches_run(self, run: WorkflowRun) -> bool:
        if len({item.id for item in self.artifacts}) != len(self.artifacts):
            return False
        return all(
            source.id in (None, run.id) and source.head_sha in (None, run.head_sha)
            for item in self.artifacts if (source := item.workflow_run) is not None
        )


class RunPreview(_Preview):
    retrieved_at: datetime
    runs: tuple[WorkflowRun, ...]
    incomplete: bool


class AttemptPreview(_Preview):
    retrieved_at: datetime
    attempt: WorkflowRun
    files: ArtifactPage | None


def _suitable(source: Review | PullRequestSnapshot) -> bool:
    return bool(
        source.repository_visibility is RepositoryVisibility.VERIFIED_PUBLIC
        and re.fullmatch(GITHUB_REPOSITORY_PATTERN, source.repository)
        and source.repository.split("/")[1] not in {".", ".."}
        and re.fullmatch(_SHA, source.head_sha)
        and re.fullmatch(_SHA, source.base_sha)
        and 0 < source.pr_number < 2**63
    )


def can_discover(review: Review) -> bool:
    return (
        review.input_origin is ReviewInputOrigin.LIVE_PUBLIC_GITHUB
        and review.criteria_confirmed and _suitable(review)
    )


def issue_references(snapshot: PullRequestSnapshot) -> tuple[int, ...]:
    """Offer local closing references only. Never follow links in a description."""
    if not _suitable(snapshot):
        return ()
    return tuple(dict.fromkeys(int(i) for i in _CLOSING.findall(snapshot.description)))[:5]


class _PublicReader(GitHubClient):
    """Bound each button click to up to two metadata reads between PR identity checks."""

    def __init__(self, source: Review | PullRequestSnapshot, transport: httpx.BaseTransport | None):
        if not _suitable(source) or (isinstance(source, Review) and not can_discover(source)):
            raise ValueError("This source does not allow public discovery.")
        super().__init__(transport=transport, timeout_seconds=5)
        self.source = source
        self.root = f"/repos/{source.repository}"
        self.budget = _FetchBudget(4, 2, 2 * _PAGE, 2**20, 3 * 2**20)

    def check_source(self) -> dict:
        pr, _, base, head = self._read_pull_metadata(
            self._get(f"{self.root}/pulls/{self.source.pr_number}", budget=self.budget),
            expected_repository=self.source.repository, expected_pr_number=self.source.pr_number,
        )
        if (base, head) != (self.source.base_sha, self.source.head_sha):
            raise ChangedPullRequest("The pull request head or base changed. Reload the source.")
        return pr

    def metadata(self, path: str, **params: str) -> object:
        response = self._get(self.root + path, params=params, budget=self.budget)
        self._raise_for_pr(response)
        try:
            return response.json()
        except (RecursionError, ValueError) as error:
            raise GitHubIngestionError("Malformed GitHub metadata.") from error

    def matches(self, run: WorkflowRun) -> bool:
        return (
            not run.repository.private
            and run.repository.full_name.casefold() == self.source.repository.casefold()
            and run.head_sha == self.source.head_sha
            and any(pr.number == self.source.pr_number for pr in run.pull_requests)
        )


def fetch_linked_issue(
    snapshot: PullRequestSnapshot, number: int, *, transport: httpx.BaseTransport | None = None,
) -> LinkedIssue:
    if type(number) is not int or number not in issue_references(snapshot):
        raise ValueError("Select an issue referenced by this pull request.")
    client = _PublicReader(snapshot, transport)
    with client._client:
        pr = client.check_source()
        if pr.get("body") != snapshot.description:
            raise GitHubIngestionError("The linked issue references need refreshing.")
        payload = client.metadata(f"/issues/{number}")
        if not isinstance(payload, dict) or "pull_request" in payload:
            raise GitHubIngestionError("The reference is not an issue.")
        issue = LinkedIssue.model_validate(payload)
        if issue.number != number or client.check_source().get("body") != snapshot.description:
            raise GitHubIngestionError("The linked issue could not be matched.")
        return issue


def discover_runs(review: Review, *, transport: httpx.BaseTransport | None = None) -> RunPreview:
    client = _PublicReader(review, transport)
    with client._client:
        client.check_source()
        page = _RunPage.model_validate(client.metadata(
            "/actions/runs", head_sha=review.head_sha, per_page=str(_PAGE),
        ))
        runs = tuple(run for run in page.workflow_runs if client.matches(run))
        if len({run.id for run in runs}) != len(runs):
            raise GitHubIngestionError("GitHub returned ambiguous run identifiers.")
        client.check_source()
        return RunPreview(
            retrieved_at=datetime.now(UTC), runs=runs,
            incomplete=page.total_count != len(runs) or len(runs) != len(page.workflow_runs),
        )


def inspect_attempt(
    review: Review, run: WorkflowRun, attempt: int, *,
    transport: httpx.BaseTransport | None = None,
) -> AttemptPreview:
    run = WorkflowRun.model_validate(run.model_dump())
    if type(attempt) is not int or not 1 <= attempt <= run.run_attempt:
        raise ValueError("Choose an observed attempt number.")
    client = _PublicReader(review, transport)
    with client._client:
        if not client.matches(run):
            raise ValueError("Select a workflow associated with this review.")
        client.check_source()
        root = f"/actions/runs/{run.id}"
        observed = WorkflowRun.model_validate(client.metadata(f"{root}/attempts/{attempt}"))
        if not client.matches(observed) or (observed.id, observed.run_attempt) != (run.id, attempt):
            raise GitHubIngestionError("The requested GitHub attempt could not be matched.")
        # Artifact metadata describes the run as a whole. It cannot attest to one attempt.
        try:
            files = ArtifactPage.model_validate(client.metadata(
                f"{root}/artifacts", per_page=str(_PAGE),
            ))
            if not files.matches_run(observed):
                files = None
        except (GitHubIngestionError, ValueError):
            files = None
        client.check_source()
        return AttemptPreview(retrieved_at=datetime.now(UTC), attempt=observed, files=files)
