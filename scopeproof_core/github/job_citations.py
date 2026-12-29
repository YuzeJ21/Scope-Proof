"""Compare cited execution claims with the public job list for one saved attempt."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field

from scopeproof_core.github.discovery import RunPreview, _read_attempt
from scopeproof_core.github.public_sources import _checked
from scopeproof_core.reviews.ci_history import numbered_attempt
from scopeproof_core.reviews.ci_status import (
    CIStatusManifest,
    CIStatusRun,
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
            executed = {test for test, value in row.outcomes.items() if value != "skipped"}
            execution, skip_only = [], []
            for cid, tests in sorted(manifest.expected_tests.items()):
                if not executed.isdisjoint(tests):
                    execution.append(cid)
                elif not row.outcomes.keys().isdisjoint(tests):
                    skip_only.append(cid)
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
