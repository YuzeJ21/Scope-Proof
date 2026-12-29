"""On-demand metadata for one cited run. Compare a report ZIP without sending it anywhere."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field

from scopeproof_core.github.attempt_check import AttemptLead, _lead
from scopeproof_core.github.client import GitHubIngestionError
from scopeproof_core.github.discovery import (
    _PAGE,
    ArtifactPage,
    RunPreview,
    _ArtifactResponse,
    _PublicReader,
    _RunMetadata,
)
from scopeproof_core.github.public_sources import _checked
from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
from scopeproof_core.reviews.ci_history import (
    ActionsGap,
    SavedActionsRun,
    missing_actions_attempts,
    saved_actions_runs,
)
from scopeproof_core.reviews.ci_status import load_ci_status_manifest
from scopeproof_core.schemas.models import Review, ReviewState
from scopeproof_core.storage.ci_queue import CIReview, ci_queue
from scopeproof_core.verification.report_candidates import ReportArchive, ReportScan, scan_parsed

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Id = Annotated[int, Field(gt=0, le=2**63 - 1)]


class ArtifactLead(BaseModel, strict=True, frozen=True, extra="forbid"):
    artifact_id: _Id
    size_bytes: int = Field(ge=0)
    expired: bool
    exceeds_zip_limit: bool
    sha256: _Digest | None
    attempt_hint: int | None = Field(gt=0)
    conflicting_hint: bool
    mentions_head: bool
    mentions_merge: bool


class ArchiveComparison(BaseModel, strict=True, frozen=True, extra="forbid"):
    archive_sha256: _Digest
    matching_ids: tuple[_Id, ...]
    expired_ids: tuple[_Id, ...]
    size_conflicts: tuple[_Id, ...]
    scan: ReportScan | None


class CitedArtifacts(CIReview):
    format: Literal["scopeproof-cited-artifacts-v1"] = "scopeproof-cited-artifacts-v1"
    checked_at: datetime
    run: AttemptLead
    missing: tuple[ActionsGap, ...]
    test_merge_sha: str | None = Field(pattern=r"^[0-9a-f]{40}$")
    total_artifacts: int = Field(ge=0)
    partial: bool
    artifacts: tuple[ArtifactLead, ...] = Field(max_length=_PAGE)
    candidate: ArchiveComparison | None = Field(default=None, exclude_if=lambda v: v is None)
    listing: RunPreview | None = Field(default=None, exclude=True, repr=False)
    guidance: str = (
        "The ZIP search covers all current mappings, including checks absent from the saved "
        "run. Artifacts belong to the whole run. Attempt and commit hints come from names only. "
        "Matching bytes do not identify the job, attempt or checkout. Check the original test "
        "output and mappings. The listed head and possible test merge are distinct. No result "
        "was imported and no decision changed."
    )

    def compare(self, files: Sequence[bytes], payload: bytes) -> "CitedArtifacts":
        return self._compare(files, ReportArchive.read(payload), len(payload))

    def _compare(
        self, files: Sequence[bytes], archive: ReportArchive, size: int,
    ) -> "CitedArtifacts":
        if self.inputs != tuple(sha256(raw).hexdigest() for raw in files):
            raise ValueError("Check this run again with the selected CI inputs.")
        same = [a for a in self.artifacts if a.sha256 == archive.digest]
        matches = tuple(
            a.artifact_id for a in same if not a.expired and a.size_bytes == size
        )
        scan = None
        if matches:
            # A rerun or parallel job may cover checks absent from the saved attempt.
            current = load_ci_status_manifest(files[-1])
            previous = load_ci_status_manifest(files[0]) if len(files) == 2 else None
            scan = scan_parsed(
                archive, tuple(sorted(current.expected_tests)), self.head_sha, current, previous,
            )
        candidate = ArchiveComparison(
            archive_sha256=archive.digest, matching_ids=matches, scan=scan,
            expired_ids=tuple(a.artifact_id for a in same if a.expired),
            size_conflicts=tuple(a.artifact_id for a in same if a.size_bytes != size),
        )
        return CitedArtifacts(
            **self.model_dump(exclude={"candidate"}), listing=self.listing, candidate=candidate,
        )


def _read(
    review: Review, cited: SavedActionsRun, prior: RunPreview | None,
    transport: httpx.BaseTransport | None,
) -> tuple[RunPreview, ArtifactPage, str | None]:
    """One bounded request group. A run excluded on a checked page cannot bypass its filter."""
    if len(cited.run_id) > 19 or int(cited.run_id) >= 2**63 or cited.latest_saved >= 2**31:
        raise ValueError("Choose a supported numbered Actions run.")
    run_id = int(cited.run_id)
    root = f"/actions/runs/{run_id}"
    client = _PublicReader(review, transport)
    with client._client:
        earlier = None
        if prior:
            earlier = next((r for r in prior.runs if r.id == run_id), None)
            if earlier is None and not prior.outside_page(cited):
                raise ValueError("The checked page excluded this run. Review the PR association.")
            client.check_repositories(prior.checked_repository_id, prior.checked_head_repository_id)
            if earlier:
                client.check_repositories(
                    earlier.checked_repository_id, earlier.checked_head_repository_id,
                )
                client.check_run_repositories(earlier)
        before = client.check_source()
        observed = _RunMetadata.model_validate(client.metadata(root))
        if (
            observed.id != run_id or not client.matches(observed)
            or observed.run_attempt < cited.latest_saved
            or (earlier and (
                observed.run_attempt < earlier.run_attempt
                or any(
                    getattr(earlier, field) not in (None, getattr(observed, field))
                    for field in ("workflow_id", "run_number", "event")
                )
            ))
        ):
            raise GitHubIngestionError("The cited run does not match this review and history.")
        client.check_run_repositories(observed)
        files = _ArtifactResponse.model_validate(client.metadata(
            f"{root}/artifacts", per_page=str(_PAGE),
        ))
        after = client.check_source()
        run = client.bind_run(observed)
        if not files.matches_run(run):
            raise GitHubIngestionError("The artifact listing conflicts with this run.")
    now = datetime.now(UTC)
    listing = RunPreview(
        retrieved_at=now, runs=(run,), incomplete=True, cited_run_id=run.id, cited_at=now,
        page_ids=prior.page_ids if prior else (),
        checked_repository_id=run.checked_repository_id,
        checked_head_repository_id=run.checked_head_repository_id,
    )
    return listing, files, after if before == after else None


def inspect_run_artifacts(
    sources: Mapping[str, ReviewState], reports: Mapping[str, Sequence[bytes]],
    key: str, run_id: str, *, prior: RunPreview | None = None,
    candidate_zip: bytes | None = None, transport: httpx.BaseTransport | None = None,
) -> CitedArtifacts:
    states = _checked(sources)
    queue = ci_queue(states, reports)
    entry = next((r for r in queue.reviews if r.review_id == key), None)
    if not entry:
        raise ValueError("Choose a review with current CI inputs.")
    manifest = load_ci_status_manifest(reports[key][-1])
    citation = next((
        r for r in saved_actions_runs(manifest, entry.head_sha) if r.run_id == run_id
    ), None)
    if not citation:
        raise ValueError("Choose a numbered run cited on this head in the current input.")
    archive = ReportArchive.read(candidate_zip) if candidate_zip is not None else None
    listing, page, merge = _read(states[key].review, citation, prior, transport)
    observed, = listing.runs
    artifacts = []
    for row in page.artifacts:
        hint = row.junit_attempt_hint
        conflict = bool(hint and (hint[0] != observed.id or hint[1] > observed.run_attempt))
        artifacts.append(ArtifactLead(
            artifact_id=row.id, size_bytes=row.size_in_bytes, expired=row.expired,
            exceeds_zip_limit=row.size_in_bytes > MAX_CI_ARTIFACT_BYTES, sha256=row.sha256,
            attempt_hint=hint[1] if hint and not conflict else None, conflicting_hint=conflict,
            mentions_head=row.mentions_commit(entry.head_sha),
            mentions_merge=row.mentions_commit(merge),
        ))
    report = CitedArtifacts(
        **entry.model_dump(), checked_at=listing.retrieved_at, run=_lead(citation, listing),
        missing=tuple(
            gap for gap in missing_actions_attempts(manifest, entry.head_sha)
            if gap.run_id == run_id
        ),
        test_merge_sha=merge, total_artifacts=page.total_count, artifacts=tuple(artifacts),
        partial=page.total_count > len(artifacts), listing=listing,
    )
    if candidate_zip is not None and archive is not None:
        return report._compare(reports[key], archive, len(candidate_zip))
    return report
