"""Validate the exact original reports once for offline worksheet inspections."""

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256

from scopeproof_core.reviews.ci_comparison import ConflictingObservation, report_conflicts
from scopeproof_core.reviews.ci_history import AttemptSourceKey, attempt_source_key
from scopeproof_core.reviews.ci_shared_sources import ReportSet
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CIStatusRun,
    github_actions_identity,
    load_ci_status_manifest,
    project_ci_statuses,
)
from scopeproof_core.verification.recovery import (
    RecoveryChecklist,
    RecoverySource,
    recovery_checklist,
)
from scopeproof_core.verification.session import VerificationSheet


def worksheet_citation(run: CIStatusRun) -> AttemptSourceKey | tuple[str, str, int | None]:
    """A different anchor on a direct Actions run or attempt is still the same citation."""
    reference = github_actions_identity(run.source_url)
    if reference:
        repo, number, attempt = reference
        return repo.casefold(), number, attempt
    return attempt_source_key(run)


def report_rows_for_test(
    manifest: CIStatusManifest, test: str, head: str,
) -> dict[str, tuple[int, ...]]:
    reports: dict[str, list[int]] = {
        "passed_rows": [], "failed_rows": [], "skipped_rows": [], "other_commit_rows": [],
    }
    for n, run in enumerate(manifest.runs, 1):
        if test in run.outcomes:
            outcome = run.outcomes[test] if run.head_sha == head else "other_commit"
            reports[outcome + "_rows"].append(n)
    return {key: tuple(numbers) for key, numbers in reports.items()}


@dataclass(frozen=True)
class PinnedReports:
    previous: CIStatusManifest | None
    current: CIStatusManifest
    sources: tuple[RecoverySource, ...]
    conflicts: tuple[ConflictingObservation, ...]

    def for_comparison(
        self, sheet: VerificationSheet, number: int, proposed: CIStatusManifest | None = None,
    ) -> ReportSet:
        return ReportSet(
            key=number, head=sheet.context.head_sha, previous=self.previous,
            current=self.current, proposed=proposed,
            selected=frozenset(c.criterion_id for c in sheet.checks),
        )

    def recovery(self, sheet: VerificationSheet, cid: str) -> RecoveryChecklist:
        statuses = project_ci_statuses([cid], sheet.context.head_sha, self.current)
        return recovery_checklist(sheet, self.sources, tuple(statuses), self.conflicts, only=cid)


def matches_sheet(sheet: VerificationSheet, manifest: CIStatusManifest) -> bool:
    context = sheet.context
    return (
        manifest.repository.casefold() == context.repository.casefold()
        and manifest.pr_number == context.pr_number
        and manifest.criteria_sha256 == context.criteria_sha256
        and any(run.head_sha == context.head_sha for run in manifest.runs)
    )


def pinned_reports(sheet: VerificationSheet, payloads: Sequence[bytes]) -> PinnedReports:
    pins = sheet.planned_ci
    if not 1 <= len(payloads) <= 2 or any(len(data) > MAX_CI_STATUS_BYTES for data in payloads):
        raise ValueError("Select one or two original CI files up to 1 MiB each.")
    raw = {sha256(data).hexdigest(): data for data in payloads}
    if len(raw) != len(payloads) or raw.keys() != set(pins):
        raise ValueError("Choose each original CI file exactly once. Check the fingerprints.")
    head = sheet.context.head_sha
    try:
        manifests = [load_ci_status_manifest(raw[digest]) for digest in pins]
        if any(not matches_sheet(sheet, m) for m in manifests):
            raise ValueError
    except ValueError:
        raise ValueError(
            "Check the original manifest format, PR, requirements and commit against the worksheet."
        ) from None
    current = manifests[-1]
    previous = manifests[0] if len(manifests) == 2 else None
    if previous:
        sources = RecoverySource.from_pair(previous, current, pins[0], pins[1], head)
        conflicts = report_conflicts(previous, current, head)
    else:
        sources = (RecoverySource.capture(current, pins[0], head),)
        conflicts = ()
    return PinnedReports(previous, current, sources, conflicts)
