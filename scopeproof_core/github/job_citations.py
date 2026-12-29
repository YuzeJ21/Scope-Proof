"""Compare cited execution claims with the public job list for one saved attempt."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, computed_field

from scopeproof_core.github.discovery import (
    RunPreview,
    WorkflowJob,
    _PublicReader,
    _read_attempt,
    _RunMetadata,
)
from scopeproof_core.github.public_sources import _checked
from scopeproof_core.reviews.ci_history import numbered_attempt, source_link_warning
from scopeproof_core.reviews.ci_status import (
    CIStatusManifest,
    CIStatusRun,
    github_actions_identity,
    github_actions_job_id,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewState
from scopeproof_core.storage.ci_queue import CIReview, ci_queue


class JobCitation(BaseModel, strict=True, frozen=True, extra="forbid"):
    role: Literal["Previous", "Current"]
    row: int = Field(ge=1, le=100)
    job: int = Field(gt=0, lt=2**63)
    status: Literal[
        "Skipped job reports execution", "Skipped job", "Listed", "Not on page", "Not listed",
    ]
    execution: tuple[str, ...] = Field(max_length=512)
    skip_only: tuple[str, ...] = Field(max_length=512)


class CitedJobs(CIReview):
    format: Literal["scopeproof-cited-jobs-v1"] = "scopeproof-cited-jobs-v1"
    run_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    attempt: int = Field(ge=1, le=999999)
    checked_at: datetime
    total_jobs: int = Field(ge=0)
    partial: bool
    uncited_jobs: tuple[int, ...] = Field(max_length=20)
    citations: tuple[JobCitation, ...] = Field(min_length=1, max_length=200)
    guidance: str = (
        "Only numbered job citations on the reviewed head are compared. Execution means a "
        "supplied pass or failure. Recheck any such claim for a skipped job. Uncited IDs may "
        "have no report. A listing cannot establish the checkout, test execution or coverage. "
        "No result or decision changed."
    )


def _rows(
    manifest: CIStatusManifest, head: str, run_id: str,
) -> Iterator[tuple[int, int, int, CIStatusRun]]:
    for n, row in enumerate(manifest.runs, 1):
        if row.head_sha != head:
            continue
        source = numbered_attempt(row)
        if not source or source[0] != ("github.com:443/actions", run_id):
            continue
        job = github_actions_job_id(urlsplit(row.source_url).path)
        if job and len(job) <= 19 and int(job) < 2**63:
            yield source[1], n, int(job), row


def cited_job_attempts(manifest: CIStatusManifest, head: str, run_id: str) -> list[int]:
    if len(run_id) > 19 or not run_id.isascii() or not run_id.isdigit() or int(run_id) >= 2**63:
        return []
    return sorted({a for a, *_ in _rows(manifest, head, run_id) if 1 <= a <= 999999})


def _claims(manifest: CIStatusManifest, row: CIStatusRun) -> tuple[list[str], list[str]]:
    executed = {test for test, value in row.outcomes.items() if value != "skipped"}
    execution, skip_only = [], []
    for cid, tests in sorted(manifest.expected_tests.items()):
        if not executed.isdisjoint(tests):
            execution.append(cid)
        elif not row.outcomes.keys().isdisjoint(tests):
            skip_only.append(cid)
    return execution, skip_only


def inspect_cited_jobs(
    sources: Mapping[str, ReviewState], reports: Mapping[str, Sequence[bytes]], key: str,
    run_id: str, attempt: int, *, prior: RunPreview | None = None,
    transport: httpx.BaseTransport | None = None,
) -> CitedJobs:
    states = _checked(sources)
    queue = ci_queue(states, reports)
    entry = next((r for r in queue.reviews if r.review_id == key), None)
    if not entry:
        raise ValueError("Choose a saved review with validated CI inputs.")
    manifests = [load_ci_status_manifest(raw) for raw in reports[key]]
    if type(attempt) is not int or attempt not in cited_job_attempts(
        manifests[-1], entry.head_sha, run_id,
    ):
        raise ValueError("Choose a numbered job attempt cited on the current reviewed head.")
    run = None
    if prior:
        run = next((r for r in prior.runs if str(r.id) == run_id), None)
        if not run or run.run_attempt < attempt:
            raise ValueError("Check the cited run and its association with this PR first.")
    preview = _read_attempt(
        states[key].review, int(run_id), attempt, run, transport, jobs_only=True,
    )
    page = preview.jobs
    assert page is not None
    jobs = {job.id: job for job in page.jobs}
    partial = len(jobs) < page.total_count
    citations = []
    for manifest in manifests:
        for number, n, job_id, row in _rows(manifest, entry.head_sha, run_id):
            if number != attempt:
                continue
            execution, skip_only = _claims(manifest, row)
            job = jobs.get(job_id)
            if job is None:
                status = "Not on page" if partial else "Not listed"
            elif job.was_skipped:
                status = "Skipped job reports execution" if execution else "Skipped job"
            else:
                status = "Listed"
            citations.append(JobCitation(
                role="Current" if manifest is manifests[-1] else "Previous",
                row=n, job=job_id, status=status, execution=tuple(execution),
                skip_only=tuple(skip_only),
            ))
    return CitedJobs(
        **entry.model_dump(), run_id=run_id, attempt=attempt, checked_at=preview.retrieved_at,
        total_jobs=page.total_count, partial=partial, citations=tuple(citations),
        uncited_jobs=tuple(sorted(jobs.keys() - {c.job for c in citations})),
    )


class JobTrace(CIReview):
    format: Literal["scopeproof-job-trace-v1"] = "scopeproof-job-trace-v1"
    checked_at: datetime
    row: int = Field(ge=1, le=100)
    run_id: int = Field(gt=0, lt=2**63)
    job: int = Field(gt=0, lt=2**63)
    attempt: int | None = Field(gt=0, lt=2**31)
    latest: int = Field(gt=0, lt=2**31)
    skipped: bool
    execution: tuple[str, ...] = Field(max_length=512)
    skip_only: tuple[str, ...] = Field(max_length=512)
    listing: RunPreview = Field(exclude=True, repr=False)
    guidance: str = (
        "The job link has no attempt number. Only the public job can supply it. The run's "
        "latest attempt may cover different tests. Check the checkout, report and assignment "
        "separately. Nothing was attributed, verified or changed."
    )

    @computed_field
    @property
    def later_attempts(self) -> int | None:
        return self.latest - self.attempt if self.attempt is not None else None


def unnumbered_jobs(manifest: CIStatusManifest, head: str) -> dict[int, tuple[int, int]]:
    """Limit public reads to direct, unambiguous job links on the selected head."""
    rows = {}
    for n, row in enumerate(manifest.runs, 1):
        if row.head_sha != head or source_link_warning(row):
            continue
        source = github_actions_identity(row.source_url, include_subpaths=True, run_id=row.run_id)
        if (
            not source or source[2] is not None
            or source[0].casefold() != manifest.repository.casefold()
        ):
            continue
        job = github_actions_job_id(urlsplit(row.source_url).path)
        if job and max(len(source[1]), len(job)) <= 19 and max(int(source[1]), int(job)) < 2**63:
            rows[n] = int(source[1]), int(job)
    return rows


def trace_job(
    sources: Mapping[str, ReviewState], reports: Mapping[str, Sequence[bytes]], key: str,
    row: int, *, prior: RunPreview | None = None, transport: httpx.BaseTransport | None = None,
) -> JobTrace:
    states = _checked(sources)
    entry = next((r for r in ci_queue(states, reports).reviews if r.review_id == key), None)
    if not entry or type(row) is not int:
        raise ValueError("Choose a saved review and a job row from its current report.")
    manifest = load_ci_status_manifest(reports[key][-1])
    link = unnumbered_jobs(manifest, entry.head_sha).get(row)
    if not link:
        raise ValueError("Choose a direct job link without an attempt on the reviewed head.")
    run_id, job_id = link
    client = _PublicReader(states[key].review, transport)
    with client._client:
        earlier = None
        if prior:
            earlier = next((r for r in prior.runs if r.id == run_id), None)
            if not earlier and run_id in prior.page_ids:
                raise ValueError("The run was excluded from this PR. Check the source.")
            client.check_repositories(prior.checked_repository_id, prior.checked_head_repository_id)
            if earlier:
                client.check_repositories(
                    earlier.checked_repository_id, earlier.checked_head_repository_id,
                )
                client.check_run_repositories(earlier)
        client.check_source()
        root = f"/actions/runs/{run_id}"
        run = _RunMetadata.model_validate(client.metadata(root))
        if run.id != run_id or not client.matches(run) or (earlier and (
            earlier.run_attempt > run.run_attempt
            or any(getattr(earlier, k) not in (None, getattr(run, k))
                   for k in ("workflow_id", "run_number", "event"))
        )):
            raise ValueError("The linked run could not be matched to the public PR.")
        client.check_run_repositories(run)
        job = WorkflowJob.model_validate(client.metadata(f"/actions/jobs/{job_id}"))
        expected = f"https://api.github.com/repos/{run.repository.full_name}{root}"
        if (
            job.id != job_id or job.run_id != run_id or job.head_sha != run.head_sha
            or (job.run_attempt is not None and job.run_attempt > run.run_attempt)
            or (job.run_url is not None and job.run_url.casefold() != expected.casefold())
        ):
            raise ValueError("The cited job could not be matched to its run and commit.")
        client.check_source()
        checked = client.bind_run(run)
    now = datetime.now(UTC)
    execution, skip_only = _claims(manifest, manifest.runs[row - 1])
    return JobTrace(
        **entry.model_dump(), checked_at=now, row=row, run_id=run_id, job=job_id,
        attempt=job.run_attempt, latest=run.run_attempt, skipped=job.was_skipped,
        execution=tuple(execution), skip_only=tuple(skip_only),
        listing=RunPreview(
            retrieved_at=now, runs=(checked,), incomplete=True, cited_run_id=run_id, cited_at=now,
            checked_repository_id=checked.checked_repository_id,
            checked_head_repository_id=checked.checked_head_repository_id,
            page_ids=prior.page_ids if prior else (),
        ),
    )
