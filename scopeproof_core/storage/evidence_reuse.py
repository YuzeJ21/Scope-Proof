"""Surface evidence cited on distinct saved builds without transferring credit."""

import re
from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reviews.junit_audit import active_junit_results
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    HumanDecision,
    LocalReviewId,
    ReviewInputOrigin,
    ReviewState,
)
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES, ReviewHandoff

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Count = Annotated[int, Field(ge=0)]


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class SelectedBuild(_Row):
    review_id: LocalReviewId
    state_fingerprint: _Digest
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    pr_number: int = Field(gt=0)
    head_sha: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    input_origin: ReviewInputOrigin
    revision: int = Field(gt=0)
    recorded_final_acceptance: bool

    @property
    def identity(self) -> tuple[str, int, str]:
        return self.repository.casefold(), self.pr_number, self.head_sha.lower()


class CaseCounts(_Row):
    import_position: int = Field(gt=0)
    passed: _Count
    failures: _Count
    errors: _Count
    skipped: _Count
    counts_differ: bool
    check_assertions: bool


class Citation(_Row):
    review_id: LocalReviewId
    criterion_id: str | None = Field(pattern=r"^AC-\d{2,}$")
    decision: HumanDecision | None
    report: CaseCounts | None = None


class EvidenceMatch(_Row):
    kind: Literal["reference", "junit"]
    result_text_differs: bool | None
    uses: tuple[Citation, ...] = Field(min_length=2)


class SharedEvidence(_Row):
    format: Literal["scopeproof-shared-evidence-v1"] = "scopeproof-shared-evidence-v1"
    builds: tuple[SelectedBuild, ...] = Field(max_length=DISCOVERY_PAGE_SIZE)
    excluded: tuple[LocalReviewId, ...]
    matches: tuple[EvidenceMatch, ...]
    scope: str = (
        "Selected confirmed analyses with full commit IDs only. Compares current linked "
        "observation references and active JUnit file digests within the same input origin. "
        "Report positions count from one including withdrawn imports. Counts use current "
        "assignments. Decisions apply to requirements as a whole. Check each original run "
        "and tested commit separately. Matches cannot establish execution, independence or "
        "acceptance. Temporary inputs and earlier decisions are outside this comparison."
    )

    def export(self) -> str:
        raw = self.model_dump_json(indent=2)
        if len(raw.encode()) + 1 > MAX_HANDOFF_BYTES:
            raise ValueError("Comparison exceeds 1 MiB. Choose fewer saved reviews.")
        return raw


def shared_evidence(packet: ReviewHandoff, sources: Mapping[str, ReviewState]) -> SharedEvidence:
    if set(sources) != {r.review_id for r in packet.records} or any(
        JsonReviewStore.state_fingerprint(sources[r.review_id]) != r.state_fingerprint
        or sources[r.review_id].review.review_id != r.review_id for r in packet.records
    ):
        raise ValueError("Reload the selected reviews before comparing evidence.")
    builds = {}
    excluded = []
    references: dict[tuple[ReviewInputOrigin, str], list[Citation]] = {}
    results: dict[tuple[ReviewInputOrigin, str], set[str]] = {}
    reports: dict[tuple[ReviewInputOrigin, str], list[Citation]] = {}
    for row in sorted(packet.records, key=lambda r: r.review_id):
        key = row.review_id
        bundle = sources[key].bundle
        if not bundle or not row.criteria_confirmed or not re.fullmatch(
            r"[a-fA-F0-9]{40}", row.head_sha,
        ):
            excluded.append(key)
            continue
        builds[key] = SelectedBuild(
            review_id=key, state_fingerprint=row.state_fingerprint, repository=row.repository,
            pr_number=row.pr_number, head_sha=row.head_sha, input_origin=row.input_origin,
            revision=row.criteria_revision_number,
            recorded_final_acceptance=row.recorded_final_acceptance,
        )
        decisions = {r.criterion_id: r.decision for r in bundle.resolutions}
        linked = {r.observation_id: r for r in bundle.resolutions if r.observation_id}
        for item in bundle.runtime_evidence:
            resolution = linked.get(item.runtime_evidence_id)
            if not resolution or not resolution.matches_observation(item) or (
                item.repository, item.pr_number, item.head_sha
            ) != (row.repository, row.pr_number, row.head_sha):
                continue
            if not (reference := item.artifact_reference.strip()):
                continue
            group = (row.input_origin, reference)
            references.setdefault(group, []).append(Citation(
                review_id=key, criterion_id=item.criterion_id, decision=resolution.decision,
            ))
            results.setdefault(group, set()).add(item.result.strip())
        positions = {r.import_id: i for i, r in enumerate(bundle.junit_evidence_imports, 1)}
        for cases in active_junit_results(bundle):
            reports.setdefault((row.input_origin, cases.artifact_sha256), []).append(Citation(
                review_id=key, criterion_id=cases.criterion_id,
                decision=decisions.get(cases.criterion_id),
                report=CaseCounts(
                    import_position=positions[cases.import_id], passed=cases.passed,
                    failures=cases.failures, errors=cases.errors, skipped=cases.skipped,
                    counts_differ=cases.counts_differ,
                    check_assertions=bool(cases.zero_assertion_cases or cases.unknown_zero_case),
                ),
            ))
    matches = []
    for collection in (references, reports):
        for group, uses in collection.items():
            if len({builds[use.review_id].identity for use in uses}) < 2:
                continue
            manual = collection is references
            matches.append(EvidenceMatch(
                kind="reference" if manual else "junit", uses=tuple(uses),
                result_text_differs=len(results[group]) > 1 if manual else None,
            ))
    return SharedEvidence(
        builds=tuple(builds.values()), excluded=tuple(excluded), matches=tuple(matches),
    )
