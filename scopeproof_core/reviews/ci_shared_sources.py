"""Find repeated source claims without sharing evidence across build boundaries."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from scopeproof_core.reviews.ci_history import ActionsJob, attempt_source_key
from scopeproof_core.reviews.ci_status import CIStatusManifest, CIStatusRun, criteria_by_test
from scopeproof_core.schemas.models import LocalReviewId, ReviewInputOrigin


class _Entry(BaseModel, frozen=True, strict=True, extra="forbid", hide_input_in_errors=True):
    pass


class SourceUse(_Entry):
    review_id: LocalReviewId | None = Field(default=None, exclude_if=lambda v: v is None)
    sheet_number: int | None = Field(default=None, ge=1, le=10, exclude_if=lambda v: v is None)
    role: Literal["previous", "current", "proposed"]
    report_row: int = Field(ge=1, le=100)
    criterion_ids: tuple[str, ...] = Field(min_length=1)
    # Keep cross-build warnings separate, including when a third PR cites this job.
    opposed_criteria: tuple[str, ...] = Field(default=(), exclude_if=lambda ids: not ids)
    same_build_opposed_criteria: tuple[str, ...] = Field(
        default=(), exclude_if=lambda ids: not ids,
    )

    @property
    def conflicts(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.opposed_criteria) | set(self.same_build_opposed_criteria)))

    @model_validator(mode="after")
    def require_one_reference(self) -> "SourceUse":
        if (self.sheet_number is None) == (self.review_id is None):
            raise ValueError("Use either an offline sheet position or a local review.")
        return self


class SharedCISource(_Entry):
    kind: Literal["Actions job", "source link"]
    different_heads: bool
    opposing_results: bool
    uses: tuple[SourceUse, ...] = Field(min_length=2)
    across_builds: bool = Field(default=True, exclude_if=lambda value: value)

    @property
    def same_build_conflict(self) -> bool:
        return any(u.same_build_opposed_criteria for u in self.uses)

    @property
    def cross_build_conflict(self) -> bool:
        return any(u.opposed_criteria for u in self.uses)


@dataclass(frozen=True, repr=False)
class ReportSet:
    """Validated inputs for one saved review or a numbered worksheet in a private ZIP."""

    key: str | int
    head: str
    current: CIStatusManifest
    previous: CIStatusManifest | None = None
    proposed: CIStatusManifest | None = None
    origin: ReviewInputOrigin | None = None
    selected: frozenset[str] | None = None


@dataclass(frozen=True, repr=False)
class _Citation:
    build: tuple[str, int, str]
    key: str | int
    role: Literal["previous", "current", "proposed"]
    row: int
    run: CIStatusRun
    mapping: dict[str, list[str]]


def shared_sources(reports: Sequence[ReportSet]) -> tuple[SharedCISource, ...]:
    """Only compare mapped observations on each stated head. Keep upload identities local."""
    groups = defaultdict(list)
    for entry in reports:
        for role, manifest in (
            ("previous", entry.previous), ("current", entry.current), ("proposed", entry.proposed),
        ):
            if manifest is None:
                continue
            build = (manifest.repository.casefold(), manifest.pr_number, entry.head)
            mapping = criteria_by_test({
                cid: tests for cid, tests in manifest.expected_tests.items()
                if entry.selected is None or cid in entry.selected
            })
            for n, run in enumerate(manifest.runs, 1):
                if run.head_sha == entry.head and not run.outcomes.keys().isdisjoint(mapping):
                    key = (entry.origin, attempt_source_key(run))
                    groups[key].append(_Citation(build, entry.key, role, n, run, mapping))

    shared = []
    for (_, source), citations in groups.items():
        builds = {c.build for c in citations}
        if len({c.key for c in citations}) < 2:
            continue
        across = len(builds) > 1
        observed = defaultdict(lambda: defaultdict(set))
        for c in citations:
            for test, result in c.run.outcomes.items():
                if test in c.mapping:
                    observed[test, result][c.build].add(c.key)
        uses = []
        opposite = {"passed": "failed", "failed": "passed"}
        for c in citations:
            affected, opposed, same = set(), set(), set()
            for test, result in c.run.outcomes.items():
                if test not in c.mapping:
                    continue
                affected.update(c.mapping[test])
                if result in opposite:
                    others = observed.get((test, opposite[result]))
                    if not others:
                        continue
                    if len(others) > 1 or c.build not in others:
                        opposed.update(c.mapping[test])
                    if any(key != c.key for key in others.get(c.build, ())):
                        same.update(c.mapping[test])
            # Agreeing copies and reports from this review alone are not independent evidence.
            if not across:
                if not same:
                    continue
                affected = same
            uses.append(SourceUse(
                review_id=c.key if isinstance(c.key, str) else None,
                sheet_number=c.key if isinstance(c.key, int) else None,
                role=c.role, report_row=c.row,
                criterion_ids=tuple(sorted(affected)), opposed_criteria=tuple(sorted(opposed)),
                same_build_opposed_criteria=tuple(sorted(same)),
            ))
        if not uses:
            continue
        shared.append(SharedCISource(
            kind="Actions job" if isinstance(source, ActionsJob) else "source link",
            different_heads=len({build[2] for build in builds}) > 1,
            opposing_results=any(u.conflicts for u in uses), uses=tuple(uses), across_builds=across,
        ))
    return tuple(shared)
