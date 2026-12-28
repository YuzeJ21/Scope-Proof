"""Opt-in, anonymous previews for public GitHub reviews. No archive or code downloads."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from scopeproof_core.criteria.confirmation import (
    is_pr_description_revision,
    pr_description_revision,
)
from scopeproof_core.criteria.service import MARKDOWN_STRIKE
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
    r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?):?\s+#([1-9][0-9]{0,9})\b", re.IGNORECASE,
)


class ChangedPullRequest(GitHubIngestionError):
    """Refreshed commits or PR requirements differ from the reviewed source."""


class RepositoryIdentityConflict(GitHubIngestionError):
    """The supplied repository IDs disagree for the same role."""


class _Preview(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, hide_input_in_errors=True)


class LinkedIssue(_Preview):
    number: _Id
    title: _Name
    body: str | None = Field(max_length=65536)
    updated_at: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
    state: Literal["open", "closed"] | None = Field(default=None, exclude_if=lambda v: v is None)
    state_reason: Literal["completed", "not_planned", "duplicate", "reopened"] | None = Field(
        default=None, exclude_if=lambda v: v is None,
    )

    @model_validator(mode="after")
    def check_state_reason(self) -> LinkedIssue:
        if self.state_reason:
            expected = "open" if self.state_reason == "reopened" else "closed"
            if self.state != expected:
                raise ValueError("Issue state and reason disagree.")
        return self

    @field_validator("updated_at")
    @classmethod
    def require_valid_revision(cls, value: str) -> str:
        # Preserve the exact source label, but reject impossible dates before staging.
        datetime.fromisoformat(value)
        return value


class _RepositoryIdentity(_Preview):
    id: _Id | None = None


class _Project(_RepositoryIdentity):
    full_name: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    private: bool
    visibility: _Name | None = None


class _Revision(_Preview):
    sha: str = Field(pattern=_SHA)
    repo: _RepositoryIdentity | None = Field(default=None, exclude_if=lambda v: v is None)


class _RelatedPull(_Preview):
    number: _Id
    head: _Revision | None = None
    base: _Revision | None = None


class _RunMetadata(_Preview):
    id: _Id
    workflow_id: _Id | None = None
    run_number: _Id | None = None
    event: _Name | None = None
    name: _Name | None = None
    head_sha: str = Field(pattern=_SHA)
    repository: _Project
    head_repository: _RepositoryIdentity | None = None
    run_attempt: int = Field(gt=0, le=2**31 - 1)
    pull_requests: list[_RelatedPull]
    status: _Name
    conclusion: _Name | None

    @property
    def head_repository_id(self) -> int | None:
        return self.head_repository.id if self.head_repository else None


class WorkflowRun(_RunMetadata):
    """Keep reconciled identities distinct from fields on the GitHub run itself."""

    checked_repository_id: _Id | None = Field(default=None, exclude_if=lambda v: v is None)
    checked_head_repository_id: _Id | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def was_skipped(self) -> bool:
        return (self.conclusion or self.status).casefold() == "skipped"


class _RunPage(_Preview):
    total_count: int = Field(ge=0)
    workflow_runs: list[_RunMetadata] = Field(max_length=_PAGE)


class _ArtifactRun(_Preview):
    id: _Id | None = None
    repository_id: _Id | None = None
    head_repository_id: _Id | None = None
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

    def mentions_commit(self, sha: str | None) -> bool:
        """Only compare a whole token against a known SHA. A name is never proof."""
        return bool(sha and not self.expired and re.search(
            rf"(?<![a-z0-9]){re.escape(sha)}(?![a-z0-9])", self.name, re.I | re.ASCII,
        ))

    @property
    def junit_attempt_hint(self) -> tuple[int, int] | None:
        """Recognize only the example workflow's naming convention, never as provenance."""
        match = re.fullmatch(r"junit-([1-9][0-9]{0,18})-attempt-([1-9][0-9]{0,5})", self.name)
        return (int(match[1]), int(match[2])) if match else None

    @property
    def sha256(self) -> str | None:
        return self.digest.removeprefix("sha256:") if self.digest is not None else None


class ArtifactPage(_Preview):
    total_count: int = Field(ge=0)
    artifacts: list[_Artifact] = Field(max_length=_PAGE)

    def matches_run(
        self, run: WorkflowRun, *, repository_id: int | None = None,
        head_repository_id: int | None = None,
    ) -> bool:
        if self.total_count < len(self.artifacts):
            return False
        if len({item.id for item in self.artifacts}) != len(self.artifacts):
            return False
        # A fork can legitimately differ from the workflow repository. Compare
        # each role separately, including across artifacts with partial metadata.
        repositories = {run.repository.id, run.checked_repository_id, repository_id}
        heads = {run.head_repository_id, run.checked_head_repository_id, head_repository_id}
        for item in self.artifacts:
            source = item.workflow_run
            if source is None:
                continue
            if source.id not in (None, run.id) or source.head_sha not in (None, run.head_sha):
                return False
            repositories.add(source.repository_id)
            heads.add(source.head_repository_id)
        return len(repositories - {None}) <= 1 and len(heads - {None}) <= 1


class RunPreview(_Preview):
    retrieved_at: datetime
    runs: tuple[WorkflowRun, ...]
    incomplete: bool
    revision_conflicts: int = Field(default=0, ge=0, le=_PAGE)

    def with_inspected_repositories(self, inspected: WorkflowRun) -> RunPreview:
        """Retain newly observed IDs across the same PR listing, never attempt results."""
        updates = inspected.model_dump(
            include={"checked_repository_id", "checked_head_repository_id"}, exclude_none=True,
        )
        if not updates:
            return self
        for run in self.runs:
            if any(getattr(run, field) not in (None, value) for field, value in updates.items()):
                raise RepositoryIdentityConflict("Conflicting repository IDs in the run list.")
        return RunPreview.model_validate({
            **self.model_dump(exclude={"runs"}),
            "runs": tuple({**run.model_dump(), **updates} for run in self.runs),
        })


class AttemptPreview(_Preview):
    retrieved_at: datetime
    attempt: WorkflowRun
    files: ArtifactPage | None
    test_merge_sha: str | None = Field(
        default=None, pattern=_SHA, exclude_if=lambda value: value is None,
    )
    artifact_conflict: bool = Field(default=False, exclude_if=lambda flag: not flag)

    @model_validator(mode="after")
    def exclude_conflicting_listing(self) -> AttemptPreview:
        if self.artifact_conflict and self.files is not None:
            raise ValueError("A conflicting listing cannot supply artifact metadata.")
        return self

    def matching_artifacts(self, digest: str | None) -> list[_Artifact]:
        """Only live records with a matching archive digest can inform the upload preview."""
        if not digest or not self.files:
            return []
        return sorted(
            (a for a in self.files.artifacts if not a.expired and a.sha256 == digest),
            key=lambda a: a.id,
        )

    def merge_name_hints(self, digest: str | None) -> tuple[int, ...]:
        return tuple(
            item.id for item in self.matching_artifacts(digest)
            if item.mentions_commit(self.test_merge_sha)
        )

    def unmatched_zip_digests(self, digest: str | None) -> tuple[tuple[int, str], ...]:
        """Only compare against a complete, nonempty set of live archive digests."""
        if not digest or not self.files or self.files.total_count != len(self.files.artifacts):
            return ()
        observed = []
        for item in self.files.artifacts:
            if item.expired:
                continue
            value = item.sha256
            if value is None or value == digest:
                return ()
            observed.append((item.id, value))
        return tuple(sorted(observed))

    def conflicting_hints(self, digest: str | None) -> list[tuple[int, int, int]]:
        """An example artifact name is a hint, never proof of which attempt ran."""
        return [
            (item.id, *hint) for item in self.matching_artifacts(digest)
            if (hint := item.junit_attempt_hint)
            and hint != (self.attempt.id, self.attempt.run_attempt)
        ]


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


def public_pr_reference(snapshot: PullRequestSnapshot) -> str | None:
    """Use the verified public identity, never a link from the fetched text."""
    if not _suitable(snapshot):
        return None
    return f"https://github.com/{snapshot.repository}/pull/{snapshot.pr_number}"


_FENCE = re.compile(r"`{3,}|~{3,}")
_INLINE = re.compile(
    r"<!--|-->|`+|<(?P<tag>pre|code|del|strike|s)(?:\s+[^<>]*)?>|</(?:pre|code|del|strike|s)>"
    rf"|{MARKDOWN_STRIKE}",
    re.IGNORECASE | re.ASCII,
)
_NEGATED = re.compile(
    r"(?:\b(?:not|never|cannot)|n['\u2019]t)(?:\s+(?:yet|fully|actually|directly))?\s+$",
    re.IGNORECASE,
)


def _issue_prose(description: str) -> Iterator[tuple[int, str]]:
    """Limit suggestions to prose, without rendering Markdown or joining split references."""
    fence = closing = ""
    for number, line in enumerate(description.splitlines(), 1):
        stripped = line.strip()
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = ""
            continue
        if not closing:
            if line.expandtabs(4).startswith("    ") or stripped.startswith(">"):
                continue
            if marker := _FENCE.match(stripped):
                fence = marker[0]
                continue
        start = 0
        for token in _INLINE.finditer(line):
            if closing:
                if token[0].lower() == closing:
                    start = token.end()
                    closing = ""
            elif token[0] != "-->" and not token[0].startswith("</"):
                yield number, line[start:token.start()]
                if token["strike"]:
                    start = token.end()
                elif token["tag"]:
                    closing = f"</{token['tag'].lower()}>"
                else:
                    closing = "-->" if token[0] == "<!--" else token[0]
        if not closing:
            yield number, line[start:]


class IssueReferenceHint(_Preview):
    number: _Id
    line: int = Field(gt=0)
    phrase: str = Field(min_length=1, max_length=32)


def issue_reference_hints(snapshot: PullRequestSnapshot) -> tuple[IssueReferenceHint, ...]:
    """Cite the first visible affirmative phrase for each proposed local issue."""
    if not _suitable(snapshot):
        return ()
    hints = {}
    for line, fragment in _issue_prose(snapshot.description):
        for match in _CLOSING.finditer(fragment):
            number = int(match[1])
            if number in hints or _NEGATED.search(
                fragment, max(0, match.start() - 64), match.start(),
            ):
                continue
            hints[number] = IssueReferenceHint(
                number=number, line=line, phrase=" ".join(match[0].split()),
            )
            if len(hints) == 5:
                return tuple(hints.values())
    return tuple(hints.values())


def issue_references(snapshot: PullRequestSnapshot) -> tuple[int, ...]:
    """Only the issue numbers shown in the preview are eligible for an explicit read."""
    return tuple(hint.number for hint in issue_reference_hints(snapshot))


class _PublicReader(GitHubClient):
    """Bound each button click to up to two metadata reads between PR identity checks."""

    def __init__(self, source: Review | PullRequestSnapshot, transport: httpx.BaseTransport | None):
        if not _suitable(source) or (isinstance(source, Review) and not can_discover(source)):
            raise ValueError("This source does not allow public discovery.")
        super().__init__(transport=transport, timeout_seconds=5)
        self.source = source
        self.root = f"/repos/{source.repository}"
        self.budget = _FetchBudget(4, 2, 2 * _PAGE, 2**20, 3 * 2**20)
        self.repository_id: int | None = None
        self.head_repository_id: int | None = None

    def check_repositories(self, base: int | None, head: int | None) -> None:
        """A fork may differ from the base. Keep every supplied ID bound to its role."""
        if (
            (base is not None and self.repository_id not in (None, base))
            or (head is not None and self.head_repository_id not in (None, head))
        ):
            raise RepositoryIdentityConflict(
                "GitHub metadata could not be matched due to conflicting repository IDs."
            )
        if base is not None:
            self.repository_id = base
        if head is not None:
            self.head_repository_id = head

    def bind_run(self, run: _RunMetadata) -> WorkflowRun:
        return WorkflowRun(
            **run.model_dump(), checked_repository_id=self.repository_id,
            checked_head_repository_id=self.head_repository_id,
        )

    def check_run_repositories(self, run: _RunMetadata) -> None:
        self.check_repositories(run.repository.id, run.head_repository_id)
        for pr in run.pull_requests:
            if pr.number == self.source.pr_number:
                self.check_repositories(
                    pr.base.repo.id if pr.base and pr.base.repo else None,
                    pr.head.repo.id if pr.head and pr.head.repo else None,
                )

    def check_source(self) -> str | None:
        """Check the reviewed inputs and return an optional open PR test merge SHA."""
        pr, _, base, head = self._read_pull_metadata(
            self._get(f"{self.root}/pulls/{self.source.pr_number}", budget=self.budget),
            expected_repository=self.source.repository, expected_pr_number=self.source.pr_number,
        )
        if (base, head) != (self.source.base_sha, self.source.head_sha):
            raise ChangedPullRequest("The pull request head or base changed. Reload the source.")
        self._check_description(pr)
        head_repo = pr["head"].get("repo")
        self.check_repositories(
            _RepositoryIdentity.model_validate(pr["base"]["repo"]).id,
            _RepositoryIdentity.model_validate(head_repo).id if head_repo is not None else None,
        )
        merge = pr.get("merge_commit_sha")
        if (
            pr.get("state") == "open" and pr.get("merged") is False
            and pr.get("mergeable") is True and isinstance(merge, str)
            and re.fullmatch(_SHA, merge) and merge != head
        ):
            return merge
        return None

    def _check_description(self, pr: dict) -> None:
        if isinstance(self.source, PullRequestSnapshot):
            # Linked issue choices come from the loaded body, even before confirmation.
            expected_revision = pr_description_revision(self.source.description)
        else:
            provenance = self.source.criteria_source_provenance
            if not provenance or not is_pr_description_revision(
                self.source, provenance.source_uri, provenance.source_revision,
            ):
                return
            expected_revision = provenance.source_revision
        body = pr.get("body")
        if "body" not in pr or (body is not None and not isinstance(body, str)):
            raise GitHubIngestionError("Could not verify the reviewed PR description.")
        if pr_description_revision(body or "") != expected_revision:
            raise ChangedPullRequest(
                "The PR description changed. Reload the source and review the requirements."
            )

    def metadata(self, path: str, **params: str) -> object:
        response = self._get(self.root + path, params=params, budget=self.budget)
        self._raise_for_pr(response)
        try:
            return response.json()
        except (RecursionError, ValueError) as error:
            raise GitHubIngestionError("Malformed GitHub metadata.") from error

    def associated(self, run: _RunMetadata) -> bool:
        return (
            not run.repository.private and run.repository.visibility in (None, "public")
            and run.repository.full_name.casefold() == self.source.repository.casefold()
            and run.head_sha == self.source.head_sha
            and any(pr.number == self.source.pr_number for pr in run.pull_requests)
        )

    def matches(self, run: _RunMetadata) -> bool:
        # A number-only association remains usable for discovery. When GitHub
        # supplies revisions, every association for this PR must agree.
        return self.associated(run) and all(
            (pr.head is None or pr.head.sha == self.source.head_sha)
            and (pr.base is None or pr.base.sha == self.source.base_sha)
            for pr in run.pull_requests if pr.number == self.source.pr_number
        )


def fetch_linked_issue(
    snapshot: PullRequestSnapshot, number: int, *, transport: httpx.BaseTransport | None = None,
) -> LinkedIssue:
    if type(number) is not int or number not in issue_references(snapshot):
        raise ValueError("Select an issue referenced by this pull request.")
    client = _PublicReader(snapshot, transport)
    with client._client:
        client.check_source()
        payload = client.metadata(f"/issues/{number}")
        if not isinstance(payload, dict) or "pull_request" in payload:
            raise GitHubIngestionError("The reference is not an issue.")
        issue = LinkedIssue.model_validate(payload)
        client.check_source()
        # A number is only unique within one repository. Check supplied identity
        # links against the request without following or keeping response URLs.
        api_repo = f"https://api.github.com{client.root}"
        expected = {
            "repository_url": api_repo,
            "url": f"{api_repo}/issues/{number}",
            "html_url": f"https://github.com/{snapshot.repository}/issues/{number}",
        }
        if issue.number != number or any(
            not isinstance(payload[key], str) or not payload[key].isascii()
            or payload[key].lower() != url.lower()
            for key, url in expected.items() if key in payload
        ):
            raise GitHubIngestionError("The linked issue could not be matched.")
        return issue


def discover_runs(review: Review, *, transport: httpx.BaseTransport | None = None) -> RunPreview:
    client = _PublicReader(review, transport)
    with client._client:
        client.check_source()
        page = _RunPage.model_validate(client.metadata(
            "/actions/runs", head_sha=review.head_sha, per_page=str(_PAGE),
        ))
        # Filtering by PR first can hide a second head for the same run ID.
        if page.total_count < len(page.workflow_runs):
            raise GitHubIngestionError("GitHub returned an inconsistent run count.")
        if len({run.id for run in page.workflow_runs}) != len(page.workflow_runs):
            raise GitHubIngestionError("GitHub returned ambiguous run identifiers.")
        associated = [run for run in page.workflow_runs if client.associated(run)]
        runs = []
        for run in associated:
            if client.matches(run):
                client.check_run_repositories(run)
                runs.append(run)
            else:
                # A stale revision can belong to a different fork of the same base.
                client.check_repositories(run.repository.id, None)
        client.check_source()
        return RunPreview(
            retrieved_at=datetime.now(UTC), runs=tuple(client.bind_run(run) for run in runs),
            revision_conflicts=len(associated) - len(runs),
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
        before_merge = client.check_source()
        client.check_repositories(run.checked_repository_id, run.checked_head_repository_id)
        client.check_run_repositories(run)
        root = f"/actions/runs/{run.id}"
        observed = _RunMetadata.model_validate(client.metadata(f"{root}/attempts/{attempt}"))
        if (
            not client.matches(observed) or (observed.id, observed.run_attempt) != (run.id, attempt)
            or (run.repository.id is not None and observed.repository.id is None)
            or (run.head_repository_id is not None and observed.head_repository_id is None)
            or (run.workflow_id is not None and observed.workflow_id != run.workflow_id)
            or (run.run_number is not None and observed.run_number != run.run_number)
            or (run.event is not None and observed.event != run.event)
        ):
            raise GitHubIngestionError("The requested GitHub attempt could not be matched.")
        client.check_run_repositories(observed)
        # Artifact metadata describes the run as a whole. It cannot attest to one attempt.
        try:
            files = ArtifactPage.model_validate(client.metadata(
                f"{root}/artifacts", per_page=str(_PAGE),
            ))
        except (GitHubIngestionError, ValueError):
            files = None
        after_merge = client.check_source()
        checked = client.bind_run(observed)
        conflict = files is not None and not files.matches_run(checked)
        return AttemptPreview(
            retrieved_at=datetime.now(UTC), attempt=checked,
            test_merge_sha=after_merge if before_merge == after_merge else None,
            files=None if conflict else files, artifact_conflict=conflict,
        )
