"""A private, read-only retrieval list for checks selected for offline verification."""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from scopeproof_core.reviews.ci_comparison import CIStatusComparison, ConflictingObservation
from scopeproof_core.reviews.ci_history import (
    ActionsGap,
    ActionsJob,
    attempt_source_key,
    missing_actions_attempts,
    missing_attempt_results,
    numbered_attempt,
)
from scopeproof_core.reviews.ci_status import (
    MAX_TESTS_PER_CRITERION,
    CIStatusManifest,
    CriterionCIStatus,
    github_actions_identity,
)
from scopeproof_core.schemas.models import ReviewBundle
from scopeproof_core.verification.session import VerificationSheet, session_context


@dataclass(frozen=True)
class _Citation:
    row: int
    run: str
    attempt: int
    linked: frozenset[str]


@dataclass(frozen=True)
class RecoverySource:
    """Discard URLs, labels and test names before matching across the two inputs."""

    digest: str
    repository: str
    pr_number: int
    head: str
    criteria_sha256: str
    gaps: tuple[ActionsGap, ...]
    citations: tuple[_Citation, ...]
    previous_digest: str | None = None
    losses: tuple[LostObservation, ...] = ()

    @classmethod
    def from_comparison(cls, comparison: CIStatusComparison) -> tuple[RecoverySource, ...]:
        """Resolve test positions while both validated manifests are available."""
        return cls.from_pair(
            comparison.previous_manifest, comparison.current_manifest,
            comparison.previous_sha256, comparison.current_sha256,
            comparison.bundle.review.head_sha,
        )

    @classmethod
    def from_pair(
        cls, previous: CIStatusManifest, current: CIStatusManifest,
        before: str, after: str, head: str,
    ) -> tuple[RecoverySource, ...]:
        """Resolve positions on validated inputs without needing access to saved decisions."""
        earlier = cls.capture(previous, before, head)
        latest = cls.capture(current, after, head)
        losses = []
        for loss in missing_attempt_results(previous, current, head):
            run = previous.runs[loss.previous_row - 1]
            source = github_actions_identity(
                run.source_url, include_subpaths=True, run_id=run.run_id,
            )
            key = attempt_source_key(run)
            for cid, tests in previous.expected_tests.items():
                if loss.missing_tests.isdisjoint(tests):
                    continue
                losses.append(LostObservation(
                    criterion_id=cid, previous_row=loss.previous_row,
                    previous_tests=tuple(
                        i for i, test in enumerate(tests, 1) if test in loss.missing_tests
                    ),
                    current_rows=loss.current_rows,
                    workflow_run=source[1] if source else None,
                    attempt=source[2] if source else None,
                    job=key.job_id if source and isinstance(key, ActionsJob) else None,
                    reason="Only skipped" if loss.skip_only else "No longer reported",
                ))
        return earlier, replace(latest, previous_digest=earlier.digest, losses=tuple(losses))

    @classmethod
    def capture(cls, manifest: CIStatusManifest, digest: str, head: str) -> RecoverySource:
        rows = []
        linked: dict[str, set[str]] = {}
        for cid, names in manifest.expected_tests.items():
            for test in names:
                linked.setdefault(test, set()).add(cid)
        for n, r in enumerate(manifest.runs, 1):
            if r.head_sha != head or not (identity := numbered_attempt(r)):
                continue
            (provider, run_id), number = identity
            if provider == "github.com:443/actions":
                rows.append(_Citation(
                    n, run_id, number,
                    frozenset(cid for test in r.outcomes for cid in linked.get(test, ())),
                ))
        return cls(
            digest, manifest.repository, manifest.pr_number, head, manifest.criteria_sha256,
            missing_actions_attempts(manifest, head), tuple(rows),
        )


_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class _Entry(BaseModel, strict=True, extra="forbid", frozen=True):
    pass


class PreviousLead(_Entry):
    report_row: int = Field(gt=0, le=100)
    attempt: int = Field(gt=0)
    linked_checks: tuple[str, ...]


class MissingAttempts(_Entry):
    workflow_run: str = Field(pattern=r"^[1-9][0-9]*$")
    first: int = Field(gt=0)
    last: int = Field(gt=0)
    affected: tuple[str, ...] = Field(min_length=1)
    current_rows: tuple[int, ...] = Field(min_length=1)
    previous_leads: tuple[PreviousLead, ...]


_Row = Annotated[int, Field(ge=1, le=100)]
_Position = Annotated[int, Field(ge=1, le=MAX_TESTS_PER_CRITERION)]
_Number = Annotated[str, Field(pattern=r"^[1-9][0-9]*$")]


class LostObservation(_Entry):
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    previous_row: _Row
    previous_tests: tuple[_Position, ...] = Field(min_length=1)
    current_rows: tuple[_Row, ...]
    workflow_run: _Number | None
    attempt: int | None = Field(gt=0)
    job: _Number | None
    reason: Literal["No longer reported", "Only skipped"]

    def line(self) -> str:
        details = [self.criterion_id, self.reason, f"Previous report {self.previous_row}"]
        if self.workflow_run:
            details.append(f"Run {self.workflow_run}")
        if self.attempt:
            details.append(f"Attempt {self.attempt}")
        if self.job:
            details.append(f"Job {self.job}")
        details.append("Earlier test positions " + ", ".join(map(str, self.previous_tests)))
        current = ", ".join(map(str, self.current_rows)) or "No matching rows"
        details.append(f"Current reports · {current}")
        return " · ".join(details)


class RecoveryChecklist(_Entry):
    schema_version: Literal["scopeproof-ci-recovery-v1", "scopeproof-ci-recovery-v2"]
    verification_context_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    repository: str
    pr_number: int = Field(gt=0)
    reviewed_head: str
    revision: int
    manifest_sha256: tuple[_Digest, ...] = Field(min_length=1, max_length=2)
    selected: tuple[str, ...] = Field(min_length=1)
    current_follow_up: tuple[str, ...]
    missing_attempts: tuple[MissingAttempts, ...]
    lost_observations: tuple[LostObservation, ...] = Field(default=(), exclude_if=lambda v: not v)
    guidance: str = (
        "Check missing attempts and lost observations. For two files, fingerprints are previous "
        "then current. Check the original job, tested commit, assignments and report bytes. "
        "Previous rows are leads only. No result or mapping is inferred for a missing attempt. "
        "For lost observations, use test positions in the previous requirement mapping. "
        "A short or empty list cannot establish complete evidence."
    )

    @model_validator(mode="after")
    def require_comparison(self) -> RecoveryChecklist:
        if bool(self.lost_observations) != (self.schema_version == "scopeproof-ci-recovery-v2"):
            raise ValueError("Checklist version does not match the observation history.")
        if self.lost_observations and (
            len(self.manifest_sha256) != 2
            or any(item.criterion_id not in self.selected for item in self.lost_observations)
        ):
            raise ValueError("Lost observations require selected checks and both inputs.")
        return self

    def attempt_choices(self) -> dict[tuple[str, int, int], tuple[str, ...]]:
        """Keep ranges compact even when the input jumps many attempt numbers."""
        choices: dict[tuple[str, int, int], list[str]] = {}
        for gap in self.missing_attempts:
            choices[gap.workflow_run, gap.first, gap.last] = list(gap.affected)
        for item in self.lost_observations:
            if item.workflow_run and item.attempt:
                key = item.workflow_run, item.attempt, item.attempt
                choices.setdefault(key, []).append(item.criterion_id)
        return {
            (run, first, last): tuple(dict.fromkeys(ids))
            for (run, first, last), ids in choices.items()
            if len(run) <= 19 and int(run) < 2**63 and first <= last < 2**31
        }

    def require_attempt(
        self, bundle: ReviewBundle, reviewer: str, run_id: str, attempt: int,
    ) -> None:
        context = session_context(bundle, reviewer)
        digest = sha256(context.model_dump_json().encode()).hexdigest()
        if (
            self.verification_context_sha256 != digest
            or self.repository != context.repository or self.pr_number != context.pr_number
            or self.reviewed_head != context.head_sha or self.revision != context.revision
            or type(attempt) is not int or not any(
                run_id == run and first <= attempt <= last
                for run, first, last in self.attempt_choices()
            )
        ):
            raise ValueError("Choose a cited attempt on the current recovery checklist.")

    def lines(self) -> tuple[str, ...]:
        lines = [*self.current_follow_up]
        if self.lost_observations:
            lines.append(
                "Compare the earlier test positions with the original job report and current "
                "rows. A pass elsewhere cannot account for a missing execution."
            )
            lines.extend(loss.line() for loss in self.lost_observations)
        for gap in self.missing_attempts:
            span = str(gap.first) if gap.first == gap.last else f"{gap.first} through {gap.last}"
            lines.append(
                f"Run {gap.workflow_run} · Missing {span} · {', '.join(gap.affected)} · "
                f"Current report rows {', '.join(map(str, gap.current_rows))}"
            )
            for lead in gap.previous_leads:
                linked = ", ".join(lead.linked_checks) or "No selected check linked in this row"
                lines.append(
                    f"Previous report {lead.report_row} · attempt {lead.attempt} · {linked}"
                )
        return tuple(lines)


def recovery_checklist(
    sheet: VerificationSheet, sources: tuple[RecoverySource, ...],
    current: tuple[CriterionCIStatus, ...], conflicts: tuple[ConflictingObservation, ...],
    *, only: str | None = None,
) -> RecoveryChecklist:
    context = sheet.context
    if not sources or tuple(s.digest for s in sources) != sheet.planned_ci or any(
        s.repository.casefold() != context.repository.casefold()
        or s.pr_number != context.pr_number or s.head != context.head_sha
        or s.criteria_sha256 != context.criteria_sha256 for s in sources
    ):
        raise ValueError("Supply the original CI inputs for the selected review.")
    selected = tuple(c.criterion_id for c in sheet.checks)
    if only is not None:
        if only not in selected:
            raise ValueError("Choose a check included in this worksheet.")
        selected = (only,)
    by_id = {r.criterion_id: r.tests for r in current}
    disputed = {cid for conflict in conflicts for cid in conflict.criterion_ids}
    follow_up = []
    for cid in selected:
        if cid not in by_id:
            raise ValueError("Select checks from the current CI context.")
        if not by_id[cid]:
            follow_up.append(f"{cid} · No mapped tests. Confirm the intended tests.")
        if cid in disputed:
            follow_up.append(f"{cid} · Conflicting outcomes. Inspect both inputs.")
        for n, test in enumerate(by_id[cid], 1):
            if test.status != "passed":
                why = test.status
                if test.status == "unknown":
                    why = "conflicting reports" if test.run_ids else "missing current result"
                follow_up.append(f"{cid} · Current test {n} · {why}")
    previous = sources[0].citations if len(sources) == 2 else ()
    latest = sources[-1]
    if latest.previous_digest != (sources[0].digest if len(sources) == 2 else None):
        raise ValueError("Restore both original CI inputs in order.")
    losses = tuple(item for item in latest.losses if item.criterion_id in selected)
    gaps = []
    for gap in latest.gaps:
        affected = tuple(cid for cid in selected if cid in gap.reported_criteria)
        if not affected:
            continue
        gaps.append(MissingAttempts(
            workflow_run=gap.run_id, first=gap.first, last=gap.last, affected=affected,
            current_rows=tuple(c.row for c in latest.citations if c.run == gap.run_id),
            previous_leads=tuple(PreviousLead(
                report_row=c.row, attempt=c.attempt,
                linked_checks=tuple(cid for cid in selected if cid in c.linked),
            ) for c in previous if c.run == gap.run_id and gap.first <= c.attempt <= gap.last),
        ))
    return RecoveryChecklist(
        schema_version="scopeproof-ci-recovery-v2" if losses else "scopeproof-ci-recovery-v1",
        lost_observations=losses,
        verification_context_sha256=sha256(context.model_dump_json().encode()).hexdigest(),
        repository=context.repository, pr_number=context.pr_number, reviewed_head=context.head_sha,
        revision=context.revision, manifest_sha256=sheet.planned_ci, selected=selected,
        current_follow_up=tuple(follow_up), missing_attempts=tuple(gaps),
    )
