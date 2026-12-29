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
from scopeproof_core.reviews.ci_history import ActionsGap, SavedActionsRun, saved_actions_runs
from scopeproof_core.reviews.ci_status import CIStatusManifest, validate_ci_manifest_context
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    PullRequestSnapshot,
    RepositoryVisibility,
    Review,
    ReviewBundle,
    ReviewInputOrigin,
    normalized_criteria_sha256,
)
from scopeproof_core.verification.recovery import RecoveryChecklist

_PAGE = 20
_MAX_LISTED = 15 * _PAGE


def _next_page(count: int, total: int) -> int | None:
    if not count or count % _PAGE or count >= min(_MAX_LISTED, total):
        return None
    return count // _PAGE + 1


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
    artifacts: list[_Artifact] = Field(max_length=_MAX_LISTED)

    @property
    def next_page(self) -> int | None:
        return _next_page(len(self.artifacts), self.total_count)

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


class _ArtifactResponse(ArtifactPage):
    artifacts: list[_Artifact] = Field(max_length=_PAGE)


class RunPreview(_Preview):
    retrieved_at: datetime
    runs: tuple[WorkflowRun, ...]
    incomplete: bool
    revision_conflicts: int = Field(default=0, ge=0, le=_PAGE)
    page_ids: tuple[_Id, ...] = Field(default=(), max_length=_PAGE)
    checked_repository_id: _Id | None = None
    checked_head_repository_id: _Id | None = None
    cited_run_id: _Id | None = None
    cited_at: datetime | None = None

    def outside_page(self, gap: ActionsGap | SavedActionsRun) -> bool:
        # A filtered result is not a missing result. Never retry a conflicting page row.
        return (
            len(gap.run_id) <= 19 and int(gap.run_id) < 2**63
            and gap.latest_saved < 2**31
            and int(gap.run_id) not in self.page_ids
            and all(gap.run_id != str(run.id) for run in self.runs)
        )

    def with_inspected_repositories(self, inspected: WorkflowRun) -> RunPreview:
        """Retain newly observed IDs across the same PR listing, never attempt results."""
        updates = inspected.model_dump(
            include={"checked_repository_id", "checked_head_repository_id"}, exclude_none=True,
        )
        if not updates:
            return self
        for run in (self, *self.runs):
            if any(getattr(run, field) not in (None, value) for field, value in updates.items()):
                raise RepositoryIdentityConflict("Conflicting repository IDs in the run list.")
        return RunPreview.model_validate({
            **self.model_dump(exclude={"runs"}), **updates,
            "runs": tuple({**run.model_dump(), **updates} for run in self.runs),
        })


class WorkflowJob(_Preview):
    """Projection of the attempt-specific endpoint. Never retain steps or runner details."""

    id: _Id
    run_id: _Id
    run_attempt: int | None = Field(default=None, gt=0, le=2**31 - 1)
    head_sha: str = Field(pattern=_SHA)
    run_url: _Name | None = None
    name: _Name
    status: _Name
    conclusion: _Name | None

    @property
    def was_skipped(self) -> bool:
        return (self.conclusion or self.status).casefold() == "skipped"


class _JobResponse(_Preview):
    total_count: int = Field(ge=0)
    jobs: list[WorkflowJob] = Field(max_length=_PAGE)


class JobPage(_Preview):
    """Contiguous prefix of one attempt, validated as a whole after each new page."""

    total_count: int = Field(ge=0)
    jobs: list[WorkflowJob] = Field(max_length=_MAX_LISTED)

    @property
    def next_page(self) -> int | None:
        return _next_page(len(self.jobs), self.total_count)

    def matches_attempt(self, run: WorkflowRun) -> bool:
        source = f"https://api.github.com/repos/{run.repository.full_name}/actions/runs/{run.id}"
        return (
            len({job.id for job in self.jobs}) == len(self.jobs) <= self.total_count
            and all(
                job.run_id == run.id and job.run_attempt in (None, run.run_attempt)
                and job.head_sha == run.head_sha
                and (job.run_url is None or job.run_url.casefold() == source.casefold())
                for job in self.jobs
            )
        )


class AttemptPreview(_Preview):
    retrieved_at: datetime
    attempt: WorkflowRun
    files: ArtifactPage | None
    jobs: JobPage | None = Field(default=None, exclude_if=lambda value: value is None)
    jobs_checked_at: datetime | None = Field(default=None, exclude_if=lambda value: value is None)
    test_merge_sha: str | None = Field(
        default=None, pattern=_SHA, exclude_if=lambda value: value is None,
    )
    artifact_conflict: bool = Field(default=False, exclude_if=lambda flag: not flag)

    @model_validator(mode="after")
    def exclude_conflicting_listing(self) -> AttemptPreview:
        if (self.jobs is None) != (self.jobs_checked_at is None) or (
            self.jobs is not None and not self.jobs.matches_attempt(self.attempt)
        ):
            raise ValueError("Job metadata does not match this attempt.")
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
    return _issue_hints(snapshot.description)


def _issue_hints(description: str) -> tuple[IssueReferenceHint, ...]:
    hints = {}
    for line, fragment in _issue_prose(description):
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
        self._linked_description: str | None = None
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

    def check_source(self, *, linked_issue: int | None = None) -> str | None:
        """Check the reviewed inputs and return an optional open PR test merge SHA."""
        pr, _, base, head = self._read_pull_metadata(
            self._get(f"{self.root}/pulls/{self.source.pr_number}", budget=self.budget),
            expected_repository=self.source.repository, expected_pr_number=self.source.pr_number,
        )
        if (base, head) != (self.source.base_sha, self.source.head_sha):
            raise ChangedPullRequest("The pull request head or base changed. Reload the source.")
        self._check_description(pr)
        if linked_issue is not None:
            body = pr.get("body")
            if not isinstance(body, str) or linked_issue not in {
                hint.number for hint in _issue_hints(body)
            }:
                raise GitHubIngestionError("The issue is outside the current PR reference preview.")
            revision = pr_description_revision(body)
            if self._linked_description not in (None, revision):
                raise ChangedPullRequest("The PR description changed during the issue check.")
            self._linked_description = revision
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


def saved_issue_number(review: Review) -> int | None:
    """Recognize the specific local issue URL and UTC revision used by issue intake."""
    source = review.criteria_source_provenance
    if not can_discover(review) or not source or not source.source_revision:
        return None
    match = re.fullmatch(
        rf"https://github[.]com/{re.escape(review.repository)}/issues/([1-9][0-9]{{0,9}})",
        source.source_uri, flags=re.IGNORECASE | re.ASCII,
    )
    try:
        stamp = datetime.strptime(source.source_revision, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    if not match or stamp.strftime("%Y-%m-%dT%H:%M:%SZ") != source.source_revision:
        return None
    return int(match[1])


def fetch_linked_issue(
    snapshot: PullRequestSnapshot | Review, number: int, *,
    transport: httpx.BaseTransport | None = None,
) -> LinkedIssue:
    saved = isinstance(snapshot, Review)
    if type(number) is not int or not (
        number == saved_issue_number(snapshot) if saved else number in issue_references(snapshot)
    ):
        raise ValueError("Select an issue referenced by this pull request.")
    client = _PublicReader(snapshot, transport)
    with client._client:
        client.check_source(linked_issue=number if saved else None)
        payload = client.metadata(f"/issues/{number}")
        if not isinstance(payload, dict) or "pull_request" in payload:
            raise GitHubIngestionError("The reference is not an issue.")
        issue = LinkedIssue.model_validate(payload)
        client.check_source(linked_issue=number if saved else None)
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
            page_ids=tuple(run.id for run in page.workflow_runs),
            checked_repository_id=client.repository_id,
            checked_head_repository_id=client.head_repository_id,
            incomplete=page.total_count != len(runs) or len(runs) != len(page.workflow_runs),
        )


def lookup_cited_run(
    bundle: ReviewBundle, manifest: CIStatusManifest, listing: RunPreview, run_id: str, *,
    transport: httpx.BaseTransport | None = None,
) -> RunPreview:
    """Look up one off-page run by its saved numbered citation, never a supplied URL."""
    manifest = CIStatusManifest.model_validate(manifest.model_dump())
    validate_ci_manifest_context(bundle, manifest, normalized_criteria_sha256(bundle.criteria))
    review = bundle.review
    cited = next((
        r for r in saved_actions_runs(manifest, review.head_sha) if r.run_id == run_id
    ), None)
    if cited is None or not listing.outside_page(cited):
        raise ValueError("Choose a cited run outside the current page.")
    client = _PublicReader(review, transport)
    with client._client:
        client.check_repositories(listing.checked_repository_id, listing.checked_head_repository_id)
        for run in listing.runs:
            if not client.matches(run):
                raise ValueError("Refresh the run list for this PR.")
            client.check_repositories(run.checked_repository_id, run.checked_head_repository_id)
            client.check_run_repositories(run)
        client.check_source()
        observed = _RunMetadata.model_validate(
            client.metadata(f"/actions/runs/{int(cited.run_id)}"),
        )
        if (
            str(observed.id) != cited.run_id or not client.matches(observed)
            or observed.run_attempt < cited.latest_saved
        ):
            raise GitHubIngestionError("The cited workflow could not be matched to this history.")
        client.check_run_repositories(observed)
        client.check_source()
        checked = client.bind_run(observed)
    updated = listing.with_inspected_repositories(checked)
    page = tuple(run for run in updated.runs if run.id != updated.cited_run_id)
    return RunPreview.model_validate({
        **updated.model_dump(exclude={"runs"}), "runs": (*page, checked),
        "cited_run_id": checked.id, "cited_at": datetime.now(UTC),
    })


def inspect_jobs(
    review: Review, preview: AttemptPreview, *, transport: httpx.BaseTransport | None = None,
) -> AttemptPreview:
    """Read one page on a separate click, preserving the existing per-click fetch budget."""
    preview = AttemptPreview.model_validate(preview.model_dump())
    prior = preview.jobs
    number = prior.next_page if prior else 1
    if number is None:
        raise ValueError("No further job page can be checked for this attempt.")
    checked, page = _attempt_page(review, preview, number, artifacts=False, transport=transport)
    batch = _JobResponse.model_validate(page)
    if prior is not None and (
        batch.total_count != prior.total_count
        or len(batch.jobs) != min(_PAGE, prior.total_count - len(prior.jobs))
    ):
        raise GitHubIngestionError("Job listing changed. Inspect the attempt again.")
    jobs = JobPage(
        total_count=batch.total_count, jobs=(prior.jobs if prior else []) + batch.jobs,
    )
    return AttemptPreview(
        retrieved_at=preview.retrieved_at, files=preview.files, attempt=checked,
        artifact_conflict=preview.artifact_conflict, test_merge_sha=preview.test_merge_sha,
        jobs=jobs, jobs_checked_at=datetime.now(UTC),
    )


def inspect_more_artifacts(
    review: Review, preview: AttemptPreview, *, transport: httpx.BaseTransport | None = None,
) -> AttemptPreview:
    """Extend only an inspected run. A later page cannot reset its repository identities."""
    preview = AttemptPreview.model_validate(preview.model_dump())
    prior = preview.files
    if prior is None or prior.next_page is None:
        raise ValueError("No further artifact page can be checked for this run.")
    checked, page = _attempt_page(
        review, preview, prior.next_page, artifacts=True, transport=transport,
    )
    batch = _ArtifactResponse.model_validate(page)
    if (
        batch.total_count != prior.total_count
        or len(batch.artifacts) != min(_PAGE, prior.total_count - len(prior.artifacts))
    ):
        raise GitHubIngestionError("Artifact listing changed. Inspect the attempt again.")
    combined = ArtifactPage(
        total_count=prior.total_count, artifacts=prior.artifacts + batch.artifacts,
    )
    if not combined.matches_run(checked):
        raise RepositoryIdentityConflict("Inconsistent artifact metadata across pages.")
    return AttemptPreview(
        retrieved_at=preview.retrieved_at, files=combined, attempt=checked,
        test_merge_sha=preview.test_merge_sha, jobs=preview.jobs,
        jobs_checked_at=preview.jobs_checked_at,
    )


def _attempt_page(
    review: Review, preview: AttemptPreview, number: int, *,
    artifacts: bool, transport: httpx.BaseTransport | None,
) -> tuple[WorkflowRun, object]:
    params = {"per_page": str(_PAGE)}
    if number > 1:
        params["page"] = str(number)
    run = preview.attempt
    client = _PublicReader(review, transport)
    with client._client:
        if not client.matches(run):
            raise ValueError("Select a workflow associated with this review.")
        before_merge = client.check_source()
        client.check_repositories(run.checked_repository_id, run.checked_head_repository_id)
        client.check_run_repositories(run)
        path = f"/actions/runs/{run.id}/attempts/{run.run_attempt}"
        observed = _RunMetadata.model_validate(client.metadata(path))
        if observed != _RunMetadata.model_validate(run.model_dump()):
            raise GitHubIngestionError("Attempt details changed. Inspect the attempt again.")
        listing = f"/actions/runs/{run.id}/artifacts" if artifacts else f"{path}/jobs"
        page = client.metadata(listing, **params)
        after_merge = client.check_source()
        checked = client.bind_run(observed)
        if preview.files is not None and not preview.files.matches_run(checked):
            raise RepositoryIdentityConflict("Artifact and job repository identities differ.")
        if preview.test_merge_sha is not None and (
            before_merge != preview.test_merge_sha or after_merge != preview.test_merge_sha
        ):
            raise GitHubIngestionError("Test merge changed. Inspect the attempt again.")
        return checked, page


def inspect_attempt(
    review: Review, run: WorkflowRun, attempt: int, *,
    transport: httpx.BaseTransport | None = None,
) -> AttemptPreview:
    run = WorkflowRun.model_validate(run.model_dump())
    if type(attempt) is not int or not 1 <= attempt <= run.run_attempt:
        raise ValueError("Choose an observed attempt number.")
    return _read_attempt(review, run.id, attempt, run, transport)


def inspect_recovery_attempt(
    bundle: ReviewBundle, reviewer: str, plan: RecoveryChecklist, run_id: str, attempt: int,
    *, transport: httpx.BaseTransport | None = None,
) -> AttemptPreview:
    """Read one exact attempt from the live checklist, without following uploaded links."""
    plan.require_attempt(bundle, reviewer, run_id, attempt)
    return _read_attempt(bundle.review, int(run_id), attempt, None, transport)


def _read_attempt(
    review: Review, run_id: int, attempt: int, run: WorkflowRun | None,
    transport: httpx.BaseTransport | None, *, jobs_only: bool = False,
) -> AttemptPreview:
    client = _PublicReader(review, transport)
    with client._client:
        if run and not client.matches(run):
            raise ValueError("Select a workflow associated with this review.")
        before_merge = client.check_source()
        if run:
            client.check_repositories(run.checked_repository_id, run.checked_head_repository_id)
            client.check_run_repositories(run)
        root = f"/actions/runs/{run_id}"
        observed = _RunMetadata.model_validate(client.metadata(f"{root}/attempts/{attempt}"))
        if (
            not client.matches(observed) or (observed.id, observed.run_attempt) != (run_id, attempt)
            or (run and (
                (run.repository.id is not None and observed.repository.id is None)
                or (run.head_repository_id is not None and observed.head_repository_id is None)
                or (run.workflow_id is not None and observed.workflow_id != run.workflow_id)
                or (run.run_number is not None and observed.run_number != run.run_number)
                or (run.event is not None and observed.event != run.event)
            ))
        ):
            raise GitHubIngestionError("The requested GitHub attempt could not be matched.")
        client.check_run_repositories(observed)
        if jobs_only:
            # Spend the existing four-request budget on this attempt instead of run artifacts.
            batch = _JobResponse.model_validate(client.metadata(
                f"{root}/attempts/{attempt}/jobs", per_page=str(_PAGE),
            ))
            after_merge = client.check_source()
            now = datetime.now(UTC)
            return AttemptPreview(
                retrieved_at=now, attempt=client.bind_run(observed), files=None,
                test_merge_sha=after_merge if before_merge == after_merge else None,
                jobs=JobPage(total_count=batch.total_count, jobs=batch.jobs), jobs_checked_at=now,
            )
        # Artifact metadata describes the run as a whole. It cannot attest to one attempt.
        try:
            files = _ArtifactResponse.model_validate(client.metadata(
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
