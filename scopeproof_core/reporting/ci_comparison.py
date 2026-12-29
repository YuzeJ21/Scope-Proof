"""Self-contained HTML for a read-only comparison of externally supplied CI context."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from hashlib import sha256
from html import escape
from typing import Annotated, Literal

from pydantic import BaseModel, Field, validate_call

from scopeproof_core.presentation import (
    VERIFICATION_LOCK_GUIDANCE,
    criterion_coverage_rows,
    linked_verification_level,
    manual_verification_warnings,
    review_status_label,
    verification_level_label,
    verification_recheck_action,
)
from scopeproof_core.reporting.ci_snapshot import (
    CIStatusSnapshot,
    ZipSourceWarnings,
    build_ci_status_snapshot,
    ci_run_label,
    ci_test_reason,
    format_attempt_outcomes,
    mapping_changes_html,
    report_fingerprints_html,
    supplementary_skip_runs,
)
from scopeproof_core.reviews.ci_comparison import (
    CI_COMPARISON_BOUNDARY,
    CIStatusComparison,
    CITestComparison,
    ConflictingObservation,
)
from scopeproof_core.reviews.ci_history import (
    HISTORY_GUIDANCE,
    SOURCE_GUIDANCE,
    AttemptHistory,
    comparison_history,
    disputed_job_reports,
    gaps_by_run_id,
    github_actions_link_label,
    job_result_notices,
    missing_attempt_results,
    previous_source_notices,
    reused_sources_by_run_id,
    unconfirmed_previous_gaps,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    CIStatusManifest,
    CIStatusRun,
    CITestStatus,
    CriterionCIStatus,
    MappingAudit,
    MappingChange,
    ReportFingerprints,
    identical_reports_by_run,
    outcome_gaps,
    saved_test_positions,
)
from scopeproof_core.reviews.junit_audit import active_junit_results, repeated_label_passes
from scopeproof_core.reviews.lifecycle import below_required_manual_verification_ids
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    EvidenceLevel,
    HumanDecision,
    ReviewBundle,
)
from scopeproof_core.verification.plan import (
    CHANGE_OBSERVATION_GUIDANCE,
    external_verification_steps,
)

_TEST_CHANGES = {
    "added": "New test mapping",
    "removed": "Test no longer mapped",
    "changed": "Changed status, mapping or cited run context",
    "unchanged": "Retained effective result",
}
_RUN_CHANGES = {
    "added": "Introduced in current manifest",
    "removed": "Absent from current manifest",
    "changed": "Changed supplied record",
    "unchanged": "Retained supplied record",
}


class CIResultSummary(BaseModel, frozen=True):
    """Presentation shared by the workbench and the self-contained comparison."""

    outcomes: str
    transitions: str
    context: str
    next_steps: tuple[str, ...]


def _short_list(names: tuple[str, ...]) -> str:
    visible = ", ".join(names[:5])
    return visible if len(names) <= 5 else f"{visible} and {len(names) - 5} more"


def _removed_mappings(rows: tuple[CITestComparison, ...]) -> dict[str, list[str]]:
    """Compare individual links even when a shared test remains mapped elsewhere."""
    removed: dict[str, list[str]] = {}
    for row in rows:
        if row.mapping_changed:
            current = set(row.current_criterion_ids)
            for cid in row.previous_criterion_ids:
                if cid not in current:
                    removed.setdefault(cid, []).append(row.test_id)
    return removed


def removed_mapping_guidance(rows: tuple[CITestComparison, ...]) -> str:
    affected = tuple(sorted(_removed_mappings(rows)))
    return f"Review removed test mappings for {_short_list(affected)}." if affected else ""


def _change_observation_criteria(bundle: ReviewBundle) -> tuple[str, ...]:
    return tuple(sorted(r.criterion_id for r in bundle.resolutions if r.change_observation_id))


def summarize_ci_results(
    rows: tuple[CITestComparison, ...], *, unmapped: tuple[str, ...],
    disagreements: tuple[ConflictingObservation, ...], bundle: ReviewBundle,
    last: Literal["Current", "Baseline"] = "Current",
) -> CIResultSummary:
    current = Counter(row.current.status for row in rows if row.current)
    pairs = Counter(
        (row.previous.status, row.current.status)
        for row in rows if row.previous and row.current
    )
    new_failures = sum(
        count for (before, after), count in pairs.items()
        if before != "failed" and after == "failed"
    )
    conflicts = sum(
        1 for row in rows if row.current and row.current.status == "unknown" and row.current.run_ids
    )
    steps = []
    if any(row.missing_retest for row in rows):
        steps.append(RETEST_GUIDANCE)
    if disagreements:
        steps.append("Reconcile conflicting run reports before relying on these results.")
    if current["failed"]:
        steps.append(
            "Expected and observed values are omitted from the status comparison. "
            "Check the original test output or the cited runs for failed assertions."
        )
    if current["stale"] or current["skipped"] or current["unknown"] > conflicts:
        steps.append("Obtain current results for stale, skipped or missing checks.")
    if unmapped:
        steps.append("Confirm test mappings for " + _short_list(unmapped) + ".")
    if guidance := removed_mapping_guidance(rows):
        steps.append(guidance)
    if affected := _change_observation_criteria(bundle):
        steps.append(f"{_short_list(affected)} · {CHANGE_OBSERVATION_GUIDANCE}")
    if bundle.review.final_acceptance and manual_verification_warnings(bundle):
        steps.append(VERIFICATION_LOCK_GUIDANCE)
    if not steps:
        steps.append(
            "Check whether the recorded acceptance still applies to these results and scope."
            if bundle.review.final_acceptance else
            "Check outstanding review evidence and scope before recording acceptance."
        )
    # Keep established report bytes for histories without disagreements. A comparison
    # can be disputed even when neither input contains a conflict in isolation.
    conflict_count = f"Conflicts {conflicts}"
    recovery = f'Resolved failures {pairs["failed", "passed"]}'
    if disagreements:
        count = len({item.test_id for item in disagreements})
        conflict_count = f"{last} conflicts {conflicts} · Across both inputs {count}"
        recovery = f'Failed to passed {pairs["failed", "passed"]} (unverified)'
    return CIResultSummary(
        outcomes=(
            f'Failed {current["failed"]} · Passed {current["passed"]} · '
            f'Skipped {current["skipped"]} · Stale {current["stale"]} · '
            f'Unknown {current["unknown"]} ({conflict_count})'
        ),
        transitions=(
            f'New failures {new_failures} · {recovery} · '
            f'Retained failures {pairs["failed", "failed"]} · '
            f'Unchanged passes {pairs["passed", "passed"]}'
        ),
        context=(
            f"Outcome changes {sum(row.outcome_changed for row in rows)} · "
            f"Mapping changes {sum(row.mapping_changed for row in rows)} · "
            f"Source changes {sum(row.source_changed for row in rows)} · "
            f"Metadata changes {sum(row.metadata_changed for row in rows)}"
        ),
        next_steps=tuple(steps),
    )


def change_label(row: CITestComparison) -> str:
    if row.change != "changed":
        return _TEST_CHANGES[row.change]
    changes = []
    if row.outcome_changed and row.previous and row.current:
        if row.current.status == "failed":
            changes.append("New failure")
        elif row.previous.status == "failed" and row.current.status == "passed":
            changes.append("Pass after failure · Verify both reports")
        else:
            changes.append("Outcome")
    elif row.assertion_changed:
        changes.append("Run assertion")
    if row.mapping_changed:
        changes.append("Mapping")
    if row.source_changed:
        changes.append("Source")
    if row.metadata_changed:
        changes.append("Commit metadata")
    return " · ".join(changes)


RETEST_GUIDANCE = (
    "Obtain an exact-commit result for each earlier failure missing from the current checks. "
    "A skip, an omission or a removed mapping cannot establish recovery."
)


CONFLICT_GUIDANCE = (
    "The supplied files report both pass and failure for the same test and commit. "
    "Check the cited attempts and original output before relying on a pass. "
    "File order does not establish which result is correct."
)


def _conflict_section(
    conflicts: tuple[ConflictingObservation, ...], numbers: dict[str, int], *, grouped: bool,
) -> str:
    parts = [
        "<h3>Conflicting results on the reviewed commit</h3>",
        f"<p>{CONFLICT_GUIDANCE}</p><ul>",
    ]
    for item in conflicts:
        criteria = ", ".join(
            f'<a href="#requirement-{escape(cid)}">{escape(cid)}</a>' if grouped else escape(cid)
            for cid in item.criterion_ids
        )
        parts.append(
            f"<li><code>{escape(item.test_id)}</code> · {criteria} · "
            f"{item.side.title()} · <strong>{CI_STATUS_LABELS[item.outcome]}</strong> · "
            f'<a href="#{item.side}-run-{numbers[item.run_id]}">{escape(item.run_id)}</a></li>'
        )
    return "".join(parts) + "</ul>"


CI_CHANGE_GUIDE = (
    "Outcomes compare effective statuses for tests mapped in both files. "
    "Only a change from failed to passed counts as resolved. "
    "Source changes cover cited run IDs and URLs. Metadata changes cover revised commits "
    "on shared citations. A test can contribute to several counts."
)


_SUMMARY_STYLE = (
    "h1,h2,h3{line-height:1.25;margin:.65em 0 .3em}p{margin:.55em 0}"
    ".summary{background:#f1f7fb;padding:.75rem 1.1rem;border-left:4px solid #12516c;"
    "margin:1rem 0}.summary h2{margin-top:0}"
    "summary{cursor:pointer;color:#12516c;font-weight:650}"
    "@media(max-width:36rem){main{padding:.8rem}h1{font-size:1.45rem}"
    ".summary{padding:.65rem .85rem}}"
)


def _test_status(test: CITestStatus | None, skips: tuple[str, ...] = ()) -> str:
    if test is None:
        return "Not mapped"
    reason = ci_test_reason(test, {test.test_id: len(skips)}) if skips else test.reason
    return f"{CI_STATUS_LABELS[test.status]}<br><small>{escape(reason)}</small>"


def _test_sources(
    test: CITestStatus | None, side: str, numbers: dict[str, int],
    runs: dict[str, CIStatusRun] | None = None,
) -> str:
    if test is None or not test.run_ids:
        return "None supplied"
    if runs and test.status == "unknown":
        # A shared run ID may have opposite assertions in the two inputs.
        return ", ".join(
            _run_link(key, side, numbers, ci_run_label(test, runs[key])) for key in test.run_ids
        )
    return _run_links(test.run_ids, side, numbers)


def _run_link(key: str, side: str, numbers: dict[str, int], label: str) -> str:
    return f'<a href="#{side}-run-{numbers[key]}">{escape(label)}</a>'


def _run_links(ids: tuple[str, ...], side: str, numbers: dict[str, int]) -> str:
    return ", ".join(_run_link(key, side, numbers, key) for key in ids) or "None supplied"


def _test_row(
    row: CITestComparison, numbers: dict[str, int], *, summary: bool, positions: dict[str, int],
) -> str:
    current = ", ".join(
        f"{cid} #{positions[cid]}" if positions else cid for cid in row.current_criterion_ids
    )
    return (
        f'<tr data-test-id="{escape(row.test_id)}"><th scope="row"><code>'
        f"{escape(row.test_id)}</code></th>"
        f"<td>{escape(', '.join(row.previous_criterion_ids)) or 'None'}</td>"
        f"<td>{_test_status(row.previous)}</td>"
        f"<td>{_test_sources(row.previous, 'previous', numbers)}</td>"
        f"<td>{escape(current) or 'None'}</td>"
        f"<td>{_test_status(row.current)}</td>"
        f"<td>{_test_sources(row.current, 'current', numbers)}</td>"
        f"<td>{change_label(row) if summary else _TEST_CHANGES[row.change]}</td></tr>"
    )


def _run_record(run: CIStatusRun | None, side: str, number: int, *, summary: bool) -> str:
    if run is None:
        return "No supplied record"
    label = github_actions_link_label(run.source_url) if summary else ""
    source = f"<p>GitHub Actions link · {escape(label)}</p>" if label else ""
    outcomes = "".join(
        f"<li><code>{escape(test_id)}</code>: {CI_STATUS_LABELS[outcome]}</li>"
        for test_id, outcome in sorted(run.outcomes.items())
    )
    return (
        f'<div id="{side}-run-{number}"><p>Reported commit <code>{run.head_sha}</code></p>'
        f'{source}<p><a href="{escape(run.source_url, quote=True)}">'
        f"{escape(run.source_url)}</a></p>"
        + (f"<ul>{outcomes}</ul>" if outcomes else "<p>No outcome supplied in this run.</p>")
        + "</div>"
    )


_ReportRows = tuple[Annotated[int, Field(strict=True, ge=1)], ...]


class RequirementReview(BaseModel, frozen=True):
    """Share the recorded decision without copying reviewer names, notes or URLs."""

    criterion_id: str
    decision: str
    gate_effect: str
    reported_ci: str
    evidence: str
    next_action: str
    awaiting: bool
    recheck: bool
    incomplete_history: bool
    reused_source: bool
    mapping_removed: bool
    changed_job_result: bool = False
    previous_source_warning: bool = False
    lost_report_rows: _ReportRows = ()
    zero_assertions: bool = False
    reused_report: bool = False
    archive_check: bool = False
    outstanding_verification: EvidenceLevel | None = None
    previous_ci: str | None = None
    test_changes: str = ""

    @property
    def input_transition(self) -> str:
        if self.previous_ci is None:
            return ""
        return f"Previous input · {self.previous_ci} → Current input · {self.reported_ci}"


def _test_transitions(before: CriterionCIStatus, after: CriterionCIStatus) -> str:
    """Compare only this requirement's mappings, including tests shared with other criteria."""
    def label(test: CITestStatus | None) -> str:
        if test is None:
            return "Not mapped"
        if test.status == "unknown":
            return "Conflicting results" if test.run_ids else "Missing result"
        return CI_STATUS_LABELS[test.status]

    previous = {t.test_id: t for t in before.tests}
    current = {t.test_id: t for t in after.tests}
    changes = []
    for name in sorted(previous.keys() | current.keys()):
        old, new = label(previous.get(name)), label(current.get(name))
        if old != new:
            changes.append(f"{name} · {old} → {new}")
    return _short_list(tuple(changes)) or "Effective results and mappings unchanged."


def _review_action(
    decision: HumanDecision | None, result: CriterionCIStatus, gap: bool,
) -> str:
    if decision is HumanDecision.CHANGE_REQUIRED:
        return "Verify the requested change on this commit before revisiting the decision."
    if decision is HumanDecision.REJECTED_FINDING:
        return "Find alternative evidence and review the rejected finding."
    if decision is HumanDecision.NOT_IN_SCOPE:
        return "Check the recorded scope against the supplied tests."
    if decision is HumanDecision.ACCEPTED_EXCEPTION:
        return "Review the exception against the current test results."
    if result.status == "failed":
        if decision is not None:
            return "Recheck the saved decision against the reported failure."
        return "Inspect the failed checks and their cited attempts before deciding."
    if not result.tests:
        return "Map tests to this requirement or document the missing verification."
    if result.status != "passed":
        return "Obtain the missing, skipped or stale results for this exact commit."
    if decision is None:
        if gap:
            return "Check the passing result against the missing evidence before deciding."
        return "Inspect the evidence and record a decision."
    return "Keep the recorded decision separate from the supplied results."


def _notices_by_criterion(
    manifest: CIStatusManifest, notices: dict[str, str],
) -> dict[str, set[str]]:
    """Trace workflow issues through all explicit observations, including superseded skips."""
    if not notices:
        return {}
    by_test: dict[str, set[str]] = {}
    for run in manifest.runs:
        if run.run_id in notices:
            for test in run.outcomes:
                by_test.setdefault(test, set()).add(notices[run.run_id])
    return {
        cid: {note for test in tests for note in by_test.get(test, ())}
        for cid, tests in manifest.expected_tests.items()
    }


def _link_checks(changes: tuple[MappingChange, ...]) -> dict[str, str]:
    """Explain explicit edits separately from result changes between two manifests."""
    checks: dict[str, dict[str, set[str]]] = {}
    for change in changes:
        for cid in change.affected:
            if cid in change.declared:
                label = "Unlinked failed test" if change.outcome == "failed" else "Unlinked test"
            else:
                label = "New test link"
            checks.setdefault(cid, {}).setdefault(label, set()).add(change.test_id)
    result = {}
    for cid, groups in checks.items():
        if "Unlinked failed test" in groups and "Unlinked test" in groups:
            groups["Unlinked test"] -= groups["Unlinked failed test"]
        result[cid] = " ".join(
            f"{label} · {_short_list(tuple(sorted(tests)))}."
            for label, tests in groups.items() if tests
        )
    return result


def _disputed_reports(
    current: CIStatusSnapshot, reports: ReportFingerprints | None,
    changes: tuple[MappingChange, ...], archive_checks: frozenset[str],
) -> frozenset[str]:
    """Distinct run links alone cannot resolve concerns about the supplied files."""
    if reports is None:
        return archive_checks
    digests = reports.checked_digests(current.manifest, current.manifest_sha256, changes)
    return archive_checks.union(identical_reports_by_run(digests))


def reviewed_attempt_history(
    comparison: CIStatusComparison, *, mapping_changes: tuple[MappingChange, ...] = (),
    report_fingerprints: ReportFingerprints | None = None,
    archive_checks: frozenset[str] = frozenset(),
) -> AttemptHistory:
    current = comparison.current_snapshot
    return comparison_history(
        comparison.previous_manifest, current.manifest, current.reviewed_head_sha,
        disputed_reports=_disputed_reports(
            current, report_fingerprints, mapping_changes, archive_checks,
        ),
    )


def note_result_warnings(source: CIStatusSnapshot | CIStatusComparison) -> tuple[str, ...]:
    """Keep fingerprint matches distinct from evidence quality. Never copy test or run data."""
    if isinstance(source, CIStatusComparison):
        current = source.current_snapshot
        previous = source.previous_manifest
        history = reviewed_attempt_history(source)
        conflict = bool(source.conflicting_observations())
        changes = source.test_changes()
    else:
        current = source
        previous = None
        history = AttemptHistory.for_manifest(current.manifest, current.reviewed_head_sha)
        conflict = any(
            test.status == "unknown" and test.run_ids
            for row in current.criteria for test in row.tests
        )
        changes = ()
    warnings = list(outcome_gaps(
        current.reviewed_head_sha, current.manifest, previous=previous,
    ))
    if conflict:
        warnings.append("Conflicting pass and failure reports for the reviewed commit.")
    if any(row.missing_retest for row in changes):
        warnings.append("Earlier failure without a current pass or failure on this commit.")
    if guidance := removed_mapping_guidance(changes):
        warnings.append(guidance)
    tests = [test for row in current.criteria for test in row.tests]
    if any(test.status == "failed" for test in tests):
        warnings.append("Current input reports failed tests on the reviewed commit.")
    for label, manifest in (("Previous", previous), ("Current", current.manifest)):
        if manifest is None:
            continue
        unmapped = tuple(
            row.criterion_id for row in current.criteria
            if row.criterion_id not in manifest.expected_tests
        )
        if unmapped:
            warnings.append(f"{label} input has no tests mapped to {_short_list(unmapped)}.")
        # Retain skips alongside passes even when the effective status hides them.
        runs = [run for run in manifest.runs if run.head_sha == current.reviewed_head_sha]
        outcomes = {outcome for run in runs for outcome in run.outcomes.values()}
        if not outcomes & {"passed", "failed"}:
            continue  # outcome_gaps already identifies empty and skip-only inputs.
        if "skipped" in outcomes:
            warnings.append(f"{label} input includes explicit skips on the reviewed commit.")
        observed = {name for run in runs for name in run.outcomes}
        if any(
            name not in observed for names in manifest.expected_tests.values() for name in names
        ):
            warnings.append(
                f"{label} input lacks results for some mapped tests on the reviewed commit."
            )
    if history.job_changes:
        warnings.append("Results changed for the same GitHub job.")
    if history.source_warnings or (history.gaps and history.recovery != "filled"):
        warnings.append("Check the cited sources and attempt history.")
    if warnings:
        warnings.append("Inspect the reports before relying on these results.")
    return tuple(warnings)


def requirement_reviews(
    comparison: CIStatusComparison, *, mapping_changes: tuple[MappingChange, ...] = (),
    report_fingerprints: ReportFingerprints | None = None,
    archive_checks: frozenset[str] = frozenset(),
) -> tuple[RequirementReview, ...]:
    """Read both sides from the same review-bound comparison."""
    bundle = comparison.bundle
    current = comparison.current_snapshot
    disputed = {cid for item in comparison.conflicting_observations() for cid in item.criterion_ids}
    changes = comparison.test_changes()
    earlier = unconfirmed_previous_gaps(
        comparison.previous_manifest, current.manifest, current.reviewed_head_sha,
        disputed_reports=_disputed_reports(
            current, report_fingerprints, mapping_changes, archive_checks,
        ),
    )
    earlier_by_criterion = _notices_by_criterion(comparison.previous_manifest, earlier)
    lost_rows: dict[str, set[int]] = {}
    # Another run can still supply a pass. Only flag requirements whose own
    # observations disappeared from the original attempt or identified job.
    for loss in missing_attempt_results(
        comparison.previous_manifest, current.manifest, current.reviewed_head_sha,
    ):
        for cid, tests in comparison.previous_manifest.expected_tests.items():
            if not loss.missing_tests.isdisjoint(tests):
                earlier_by_criterion.setdefault(cid, set()).add(loss.notice)
                lost_rows.setdefault(cid, set()).add(loss.previous_row)
    return _requirement_reviews(
        bundle, current.manifest, current.criteria, changes=changes,
        mapping_changes=mapping_changes, archive_checks=archive_checks,
        report_fingerprints=report_fingerprints, manifest_sha256=current.manifest_sha256,
        previous=comparison.previous_snapshot.criteria,
        prior_manifest=comparison.previous_manifest, lost_rows=lost_rows,
        disputed=disputed, earlier_by_criterion=earlier_by_criterion,
        prior_sources=_notices_by_criterion(
            comparison.previous_manifest,
            reused_sources_by_run_id(comparison.previous_manifest, current.reviewed_head_sha),
        ),
    )


def _lost_rows_notice(positions: _ReportRows) -> str:
    label = "row" if len(positions) == 1 else "rows"
    numbers = ", ".join(f"#{n}" for n in positions)
    return (
        f"Check previous report {label} {numbers}. The current input omits observations "
        "or replaces an execution with a skip for the same attempt or job."
    )


def _decision_source_rows(
    inputs: tuple[CIStatusSnapshot, ...], number: int, criterion_id: str,
) -> list[str]:
    """Show only row positions for explicit observations, including superseded skips."""
    manifest = inputs[number - 1].manifest
    head = inputs[-1].reviewed_head_sha
    previous = inputs[0].manifest if len(inputs) == 2 else None
    sources = reused_sources_by_run_id(
        inputs[-1].manifest, head, previous=previous,
        select_previous=previous is not None and number == 1,
    )
    tests = set(manifest.expected_tests.get(criterion_id, ()))
    rows = {
        run.run_id: f"#{index}" for index, run in enumerate(manifest.runs, 1)
        if run.head_sha == head and not tests.isdisjoint(run.outcomes)
    }
    checks = []
    if previous is not None and number == 1:
        lost = {
            loss.previous_row
            for loss in missing_attempt_results(previous, inputs[-1].manifest, head)
            if not loss.missing_tests.isdisjoint(tests)
        }
        if lost:
            checks.append(_lost_rows_notice(tuple(sorted(lost))))
    for label, notices in (
        ("Check source attribution", sources),
        ("Check attempt history", gaps_by_run_id(manifest, head)),
    ):
        positions = [value for run_id, value in rows.items() if run_id in notices]
        if positions:
            noun = "row" if len(positions) == 1 else "rows"
            checks.append(f"{label} · Report {noun} {', '.join(positions)} in this input.")
    return checks


def dispute_positions(
    criterion_id: str, inputs: Sequence[Sequence[CriterionCIStatus]],
    conflicts: Sequence[ConflictingObservation],
) -> dict[tuple[str, str], str]:
    """Prefer the selected requirement, falling back to a remapped test's actual position."""
    if not conflicts or len(inputs) != 2:
        return {}
    disputed = {(item.side, item.test_id) for item in conflicts}
    positions = {}
    for side, criteria in zip(("previous", "current"), inputs, strict=True):
        for row in criteria:
            for number, test in enumerate(row.tests, 1):
                key = (side, test.test_id)
                if key in disputed and (key not in positions or row.criterion_id == criterion_id):
                    positions[key] = f"{row.criterion_id} #{number}"
    return positions


def _position_disagreement(
    test: CITestStatus, observations: dict[tuple[str, str], str], *, previous: bool, numbered: bool,
) -> str | None:
    """Keep a disputed pass or failure separate from skips, stale and absent results."""
    side, other = ("previous", "current") if previous else ("current", "previous")
    if (side, test.test_id) in observations or (test.status == "unknown" and test.run_ids):
        return "Conflicting results on this commit · Unknown"
    if position := observations.get((other, test.test_id)):
        target = f"input {2 if previous else 1}" if numbered else f"the {other} input"
        return f"See the disagreement in {target} · {position}"
    return None


@validate_call(config={"strict": True, "hide_input_in_errors": True})
def decision_ci_positions(
    source: CIStatusSnapshot | CIStatusComparison, criterion_id: str, *,
    decision_event: Annotated[int, Field(gt=0)], historical: bool,
) -> str:
    """Show numbered attempts for one matching note without copying test names or source URLs."""
    if isinstance(source, CIStatusComparison):
        inputs = (source.previous_snapshot, source.current_snapshot)
        conflicts = dispute_positions(
            criterion_id, [s.criteria for s in inputs], source.conflicting_observations(),
        )
        changes = {row.test_id: row for row in source.test_changes()}
    else:
        inputs = (source,)
        conflicts, changes = {}, {}
    current = inputs[-1]
    positions = {
        name: n for n, name in enumerate(current.manifest.expected_tests.get(criterion_id, ()), 1)
    }
    lines = [
        f"CI positions · {criterion_id} · revision {current.criteria_revision_number} "
        f"· Event {decision_event}",
        "Historical only. The decision-time checkout is unknown." if historical
        else "These are supplied reports for the active revision.",
        f"Analysis commit · {current.reviewed_head_sha}",
        "Test positions and report rows restart in each file. Equal positions can name "
        "different tests. Reported results cannot establish acceptance.",
    ]
    for number, snapshot in enumerate(inputs, 1):
        row = next((c for c in snapshot.criteria if c.criterion_id == criterion_id), None)
        if row is None:
            raise ValueError("Choose a confirmed criterion from the decision revision.")
        lines.append(f"Input {number} of {len(inputs)} · SHA-256 · {snapshot.manifest_sha256}")
        if not row.tests:
            lines.append(f"No tests mapped to {criterion_id}.")
            continue
        lines.extend(_decision_source_rows(inputs, number, criterion_id))
        attempts = format_attempt_outcomes(
            {t.test_id for t in row.tests}, snapshot.reviewed_head_sha,
            [(run.head_sha, run.outcomes) for run in snapshot.manifest.runs],
        )
        for position, test in enumerate(row.tests, 1):
            status = CI_STATUS_LABELS[test.status]
            if test.status == "unknown" and not test.run_ids:
                status = "No result on this commit"
            details = [f"{criterion_id} #{position} · {status}"]
            if dispute := _position_disagreement(
                test, conflicts, previous=number == 1 and len(inputs) == 2, numbered=True,
            ):
                details.append(dispute)
            if number == 1 and len(inputs) == 2:
                if test.test_id in positions:
                    details.append(
                        f"Same identifier in input 2 · {criterion_id} #{positions[test.test_id]}"
                    )
                else:
                    details.append("No longer mapped here")
                if (change := changes.get(test.test_id)) and change.missing_retest:
                    details.append(f"Failure without a retest · {change.missing_retest}")
            lines.extend([" · ".join(details), f"  Report rows · {attempts[test.test_id]}"])
    return "\n".join(lines)


def _check_input_lines(
    label: str, snapshot: CIStatusSnapshot, criterion_id: str,
) -> list[str]:
    """Cite only the selected mappings. Report rows restart for each input."""
    lines = [f"{label} input SHA-256 · {snapshot.manifest_sha256}"]
    row = next(item for item in snapshot.criteria if item.criterion_id == criterion_id)
    if not row.tests:
        return [*lines, f"{label} · No tests mapped to {criterion_id}."]
    runs = snapshot.manifest.runs
    outcomes = format_attempt_outcomes(
        {test.test_id for test in row.tests}, snapshot.reviewed_head_sha,
        [(run.head_sha, run.outcomes) for run in runs],
    )
    for position, test in enumerate(row.tests, 1):
        lines.extend([
            f"{criterion_id} #{position} · {test.test_id} · {CI_STATUS_LABELS[test.status]}",
            f"  {test.reason}", f"  {outcomes[test.test_id]}",
        ])
    for number, run in enumerate(runs, 1):
        job = github_actions_link_label(run.source_url)
        lines.append(f"#{number} · {run.run_id} · Reported commit · {run.head_sha}")
        if job:
            lines.append(f"  GitHub Actions link · {job}")
    return lines


_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_WorksheetInput = tuple[_Digest, Sequence[CriterionCIStatus]]
_Commit = Annotated[str, Field(pattern=EXACT_HEAD_PATTERN)]
_Outcomes = Annotated[dict[str, Literal["passed", "failed", "skipped"]], Field(max_length=512)]


class WorksheetSourceChecks(
    BaseModel, frozen=True, extra="forbid", strict=True, hide_input_in_errors=True,
):
    """Only citation flags, bound to one requirement and the ordered CI inputs."""

    criterion_id: str
    inputs: tuple[_Digest] | tuple[_Digest, _Digest]
    reused_source: bool
    previous_source_warning: bool
    reused_report: bool
    archive_check: bool
    incomplete_history: bool
    changed_job_result: bool
    lost_report_rows: _ReportRows = ()

    @classmethod
    def for_requirement(
        cls, criterion_id: str, reviews: Sequence[RequirementReview], *digests: str,
    ) -> WorksheetSourceChecks:
        relevant = [row for row in reviews if row.criterion_id == criterion_id]
        if len(relevant) != 1:
            raise ValueError("Choose one confirmed requirement for source checks.")
        row = relevant[0]
        return cls(
            criterion_id=criterion_id, inputs=digests,
            reused_source=row.reused_source, reused_report=row.reused_report,
            previous_source_warning=row.previous_source_warning,
            archive_check=row.archive_check, incomplete_history=row.incomplete_history,
            changed_job_result=row.changed_job_result, lost_report_rows=row.lost_report_rows,
        )

    def reminders(self) -> list[str]:
        checks = []
        if self.reused_source:
            checks.append(
                "Repeated source or conflicting citation · Verify the original jobs and commits."
            )
        if self.reused_report:
            checks.append("Identical report bytes · Check the original jobs separately.")
        if self.archive_check:
            checks.append("ZIP source warning · Check the original archive and producing job.")
        if self.incomplete_history:
            checks.append("Incomplete attempt history · Check missing or unconfirmed attempts.")
        if self.changed_job_result:
            checks.append("Changed job result · Compare both reports for the same job.")
        return checks


class WorksheetCautions(
    BaseModel, frozen=True, extra="forbid", strict=True, hide_input_in_errors=True,
):
    """Local flags only. Map each requirement and test together without copying descriptions."""

    manifest_sha256: _Digest
    wording: frozenset[tuple[str, str]]
    markers: frozenset[tuple[str, str]]


class WorksheetReports(
    BaseModel, frozen=True, extra="forbid", strict=True, hide_input_in_errors=True,
):
    """Bind each set of anonymous attempt rows to the input shown in the worksheet."""

    reviewed_head_sha: _Commit
    reports: dict[_Digest, Annotated[tuple[tuple[_Commit, _Outcomes], ...], Field(max_length=100)]]

    @classmethod
    def from_snapshots(cls, *sources: CIStatusSnapshot) -> WorksheetReports:
        if len({s.reviewed_head_sha for s in sources}) != 1:
            raise ValueError("Choose reports for the same reviewed commit.")
        return cls(
            reviewed_head_sha=sources[0].reviewed_head_sha,
            reports={
                s.manifest_sha256: tuple((r.head_sha, r.outcomes) for r in s.manifest.runs)
                for s in sources
            },
        )


@validate_call(config={"strict": True, "hide_input_in_errors": True})
def worksheet_ci_rechecks(
    criterion_id: str, inputs: tuple[_WorksheetInput, ...],
    conflicts: Sequence[ConflictingObservation] = (),
    changes: Sequence[CITestComparison] = (),
    *, report_fingerprints: ReportFingerprints | None = None,
    attempts: WorksheetReports | None = None,
    cautions: WorksheetCautions | None = None,
    sources: WorksheetSourceChecks | None = None,
) -> str:
    """Keep report positions distinct from effective results. Never copy run or test IDs."""
    if attempts and attempts.reports.keys() != {digest for digest, _ in inputs}:
        raise ValueError("Use the reports for these exact worksheet inputs.")
    if len(inputs) not in (1, 2):
        raise ValueError("Choose one CI input or a comparison for the worksheet.")
    if cautions and cautions.manifest_sha256 != inputs[-1][0]:
        raise ValueError("JUnit worksheet cautions must match the current input.")
    zero: set[tuple[str, str]] = set()
    if report_fingerprints is not None:
        if report_fingerprints.manifest_sha256 != inputs[-1][0]:
            raise ValueError("Checked JUnit reports must match the current input.")
        zero = {
            (report.run_id, digest) for report in report_fingerprints.reports
            for digest in report.zero_assertion_digests
        }
    sides = ("Previous", "Current") if len(inputs) == 2 else ("Current",)
    rows = []
    for _, statuses in inputs:
        row = next((r for r in statuses if r.criterion_id == criterion_id), None)
        if row is None:
            raise ValueError("Choose a confirmed requirement in each input.")
        rows.append(row)
    observations = dispute_positions(criterion_id, [rows for _, rows in inputs], conflicts)
    missing = {item.test_id: item.missing_retest for item in changes if item.missing_retest}
    current_positions = {t.test_id: i for i, t in enumerate(rows[-1].tests, 1)}
    previous_tests = {t.test_id for t in rows[0].tests} if len(rows) == 2 else None
    lines = [
        f"CI rechecks · {criterion_id}",
        "Supplied CI. ScopeProof did not run these tests. A pass cannot grant acceptance.",
        "Positions restart in each input. Check the numbered reports and sources separately.",
    ]
    if sources:
        if sources.criterion_id != criterion_id or sources.inputs != tuple(d for d, _ in inputs):
            raise ValueError("Source checks must match the requirement and ordered CI inputs.")
        lines.extend(sources.reminders())
    for side, (digest, _), row in zip(sides, inputs, rows, strict=True):
        lines.append(f"{side} input SHA-256 · {digest}")
        if side == "Previous" and sources and sources.lost_report_rows:
            lines.append(_lost_rows_notice(sources.lost_report_rows))
        if side == "Previous" and sources and sources.previous_source_warning:
            lines.append(
                "Previous input · Check earlier source attribution against the original jobs."
            )
        outcomes = format_attempt_outcomes(
            {t.test_id for t in row.tests}, attempts.reviewed_head_sha, attempts.reports[digest],
        ) if attempts else {}
        if not row.tests:
            lines.append(f"{side} · No tests mapped to {criterion_id}.")
        for position, test in enumerate(row.tests, 1):
            status = CI_STATUS_LABELS[test.status]
            if test.status == "unknown" and not test.run_ids:
                status = "No result on this commit"
            details = [f"{side} · {criterion_id} #{position} · {status}"]
            if dispute := _position_disagreement(
                test, observations, previous=side == "Previous", numbered=False,
            ):
                details.append(dispute)
            # A reported pass can sit alongside a failure on the same commit.
            if zero and side == "Current" and test.status in {"passed", "unknown"}:
                test_digest = sha256(test.test_id.encode()).hexdigest()
                if any((run, test_digest) in zero for run in test.run_ids):
                    details.append(
                        "Reported pass with zero assertions. "
                        "Check how the runner counts assertions."
                    )
            if cautions and side == "Current":
                link = (criterion_id, test.test_id)
                if link in cautions.wording:
                    details.append("Check JUnit wording against the requirement and assertion.")
                if link in cautions.markers:
                    details.append("Check test markers against the original report.")
            if side == "Previous":
                if test.test_id in current_positions:
                    details.append(
                        f"Same identifier in current input · {criterion_id} "
                        f"#{current_positions[test.test_id]}"
                    )
                else:
                    details.append("No longer mapped here")
                if reason := missing.get(test.test_id):
                    details.append(f"Failure without a retest · {reason}")
            elif previous_tests is not None and test.test_id not in previous_tests:
                details.append("Newly mapped here")
            lines.append(" · ".join(details))
            if attempts:
                lines.append(f"  Report rows · {outcomes[test.test_id]}")
    return "\n".join(lines)


def check_manifest_context(
    bundle: ReviewBundle, manifest: CIStatusManifest, payload: bytes, criterion_id: str | None,
    *, worksheet: bool = False,
) -> tuple[str, str]:
    """Validate one input for a check. Only render details for an explicit criterion."""
    snapshot = build_ci_status_snapshot(
        bundle, manifest, manifest_payload=payload, source="local-file",
    )
    if criterion_id is None:
        return snapshot.manifest_sha256, ""
    rows = manifest_requirement_reviews(
        bundle, snapshot.manifest, snapshot.criteria, manifest_sha256=snapshot.manifest_sha256,
    )
    if worksheet:
        return snapshot.manifest_sha256, worksheet_ci_rechecks(
            criterion_id, ((snapshot.manifest_sha256, snapshot.criteria),),
            attempts=WorksheetReports.from_snapshots(snapshot),
            sources=WorksheetSourceChecks.for_requirement(
                criterion_id, rows, snapshot.manifest_sha256,
            ),
        )
    row = next((item for item in rows if item.criterion_id == criterion_id), None)
    if row is None:
        raise ValueError("Choose a confirmed requirement from this snapshot.")
    return snapshot.manifest_sha256, "\n".join([
        f"Supplied CI for {criterion_id}",
        "External reports in file order. ScopeProof did not run or authenticate the tests. "
        "A pass cannot grant acceptance.",
        *outcome_gaps(snapshot.reviewed_head_sha, snapshot.manifest),
        f"Current input · {row.reported_ci}", row.next_action, "",
        *_check_input_lines("Current", snapshot, criterion_id),
    ])


def check_ci_text(comparison: CIStatusComparison, criterion_id: str) -> str:
    """Current and previous supplied observations beside a single open check."""
    row = next(
        (item for item in requirement_reviews(comparison) if item.criterion_id == criterion_id),
        None,
    )
    if row is None:
        raise ValueError("Choose a confirmed requirement from this comparison.")
    lines = [
        f"Supplied CI for {criterion_id}", CI_COMPARISON_BOUNDARY,
        "Report numbers restart in each input. A pass cannot grant acceptance.",
        *outcome_gaps(
            comparison.bundle.review.head_sha, comparison.current_manifest,
            previous=comparison.previous_manifest,
        ),
        row.input_transition, row.next_action,
    ]
    disputed: dict[str, list[str]] = {}
    for item in comparison.conflicting_observations():
        disputed.setdefault(item.test_id, []).append(
            f"{item.side.title()} · {item.run_id} ({CI_STATUS_LABELS[item.outcome]})"
        )
    for change in comparison.test_changes():
        prior = criterion_id in change.previous_criterion_ids
        current = criterion_id in change.current_criterion_ids
        if not (prior or current):
            continue
        if change.test_id in disputed:
            lines.append(f"{change.test_id} · Conflicting results on this commit · Unknown")
            lines.append("  " + " · ".join(disputed[change.test_id]))
        if prior and not current:
            lines.append(f"{change.test_id} · No longer mapped to {criterion_id}.")
        if prior and change.missing_retest:
            lines.append(f"{change.test_id} · Failure without a retest · {change.missing_retest}")
    for side, snapshot in (
        ("Previous", comparison.previous_snapshot), ("Current", comparison.current_snapshot),
    ):
        lines.extend(["", *_check_input_lines(side, snapshot, criterion_id)])
    return "\n".join(lines)


def manifest_requirement_reviews(
    bundle: ReviewBundle, manifest: CIStatusManifest, statuses: Sequence[CriterionCIStatus],
    *, mapping_changes: tuple[MappingChange, ...] = (),
    report_fingerprints: ReportFingerprints | None = None, manifest_sha256: str = "",
    archive_checks: frozenset[str] = frozenset(),
) -> tuple[RequirementReview, ...]:
    """Use the same citation rules for one validated input, with no inferred prior history."""
    disputed = {
        row.criterion_id for row in statuses
        if any(test.status == "unknown" and test.run_ids for test in row.tests)
    }
    return _requirement_reviews(
        bundle, manifest, statuses, changes=(), disputed=disputed, earlier_by_criterion={},
        prior_sources={}, mapping_changes=mapping_changes, archive_checks=archive_checks,
        report_fingerprints=report_fingerprints, manifest_sha256=manifest_sha256,
    )


def _saved_junit_notices(bundle: ReviewBundle) -> dict[str, str]:
    """Cite positions in the saved review without exporting names or counting CI attempts."""
    positions = {r.import_id: n for n, r in enumerate(bundle.junit_evidence_imports, 1)}
    repeated = {
        (cid, case.import_id)
        for cid, cases in repeated_label_passes(bundle).items() for case in cases
    }
    notices: dict[str, list[str]] = {}
    for row in active_junit_results(bundle):
        cid = row.criterion_id
        if cid is None:
            continue
        issues = [
            f"{label} {count}" for label, count in (
                ("Failures", row.failures), ("Errors", row.errors), ("Skipped", row.skipped),
            ) if count
        ]
        if row.counts_differ:
            issues.append("declared totals differ")
        if row.zero_assertion_cases:
            issues.append(f"Passes with zero assertions {len(row.zero_assertion_cases)}")
        elif row.unknown_zero_case:
            issues.append("report includes a zero-assertion pass, case unknown")
        if (cid, row.import_id) in repeated:
            issues.append("repeated label with different outcomes")
        if issues:
            notices.setdefault(cid, []).append(
                f"report {positions[row.import_id]} ({' · '.join(issues)})"
            )
    return {
        cid: f"Saved JUnit · {_short_list(tuple(items))}. "
        "Review these links separately from the supplied CI results."
        for cid, items in notices.items()
    }


def _requirement_reviews(
    bundle: ReviewBundle, manifest: CIStatusManifest, statuses: Sequence[CriterionCIStatus], *,
    changes: tuple[CITestComparison, ...], disputed: set[str],
    mapping_changes: tuple[MappingChange, ...],
    earlier_by_criterion: dict[str, set[str]], prior_sources: dict[str, set[str]],
    report_fingerprints: ReportFingerprints | None, manifest_sha256: str,
    archive_checks: frozenset[str],
    previous: Sequence[CriterionCIStatus] = (), prior_manifest: CIStatusManifest | None = None,
    lost_rows: dict[str, set[int]] | None = None,
) -> tuple[RequirementReview, ...]:
    baseline = {row.criterion_id: row for row in previous}
    removed = _removed_mappings(changes)
    unanswered = {
        cid for item in changes if item.missing_retest
        for cid in (*item.previous_criterion_ids, *item.current_criterion_ids)
    }
    link_checks = _link_checks(mapping_changes)
    head = bundle.review.head_sha
    job_changes = job_result_notices(
        prior_manifest, manifest, head, by_criterion=True,
    ) if prior_manifest else {}
    needs_review = disputed | unanswered | removed.keys() | link_checks.keys() | job_changes.keys()
    history = _notices_by_criterion(manifest, gaps_by_run_id(manifest, head))
    # Trace ZIP checks through all explicit outcomes,
    # including skips omitted from the effective result by another job's pass.
    archives = _notices_by_criterion(manifest, {
        run.run_id: str(n) for n, run in enumerate(manifest.runs, 1)
        if run.run_id in archive_checks and run.head_sha == head
    })
    sources = _notices_by_criterion(
        manifest, reused_sources_by_run_id(manifest, head, previous=prior_manifest),
    )
    reports = _notices_by_criterion(
        manifest, identical_reports_by_run(
            report_fingerprints.checked_digests(manifest, manifest_sha256, mapping_changes),
        ),
    ) if report_fingerprints else {}
    zero = report_fingerprints.zero_assertion_checks(manifest, head) if report_fingerprints else {}
    needs_review.update(zero)
    saved_junit = _saved_junit_notices(bundle)
    below_required = set(below_required_manual_verification_ids(bundle))
    criteria = {c.criterion_id: c for c in bundle.criteria}
    findings = {f.criterion_id: f for f in bundle.findings}
    decisions = {d.criterion_id: d for d in bundle.resolutions}
    labels = {row.criterion_id: row.reviewer_decision for row in criterion_coverage_rows(bundle)}
    rows = []
    for result in statuses:
        cid = result.criterion_id
        resolution = decisions.get(cid)
        decision = resolution.decision if resolution else None
        required = criteria[cid].required_evidence_level
        finding = findings[cid]
        gap = bool(finding.missing_evidence)
        if cid in bundle.gate.blocking_criteria:
            effect = "Blocking"
        elif cid in bundle.gate.conditional_criteria:
            effect = "Conditional"
        elif cid in bundle.gate.unresolved_criteria:
            effect = "Unresolved"
        elif cid in bundle.gate.resolved_exceptions:
            effect = "Scope exception"
        else:
            effect = "No recorded criterion blocker"
        evidence = (
            f"{'Evidence gap' if gap else 'Candidate evidence'} in saved analysis"
            f" · {finding.evidence_level.value} found · {required.value} required"
        )
        # Keep the text in the local review. A passing report cannot resolve it.
        contradictions = len(finding.contradictions)
        if contradictions:
            noun = "contradiction" if contradictions == 1 else "contradictions"
            evidence += f" · {contradictions} recorded {noun}"
        if decision is HumanDecision.MANUALLY_VERIFIED:
            level = verification_level_label(linked_verification_level(resolution), required)
            evidence += (
                f" · Recorded verification level · {level}"
                if level else " · No linked verification"
            )
        reconfirm = decision is HumanDecision.MANUALLY_VERIFIED and (
            cid in bundle.gate.unresolved_criteria or cid in below_required
        )
        # Effective result citations can omit a skip when another job passed.
        missing = sorted(history.get(cid, ()))
        repeated = sorted(sources.get(cid, ()))
        identical = sorted(reports.get(cid, ()))
        archive_rows = sorted(archives.get(cid, ()), key=int)
        previous_only = earlier_by_criterion.get(cid, set()).difference(missing)
        missing.extend(f"Previous · {note}" for note in sorted(previous_only))
        recheck = reconfirm or (
            decision in (
                HumanDecision.ACCEPTED, HumanDecision.ACCEPTED_EXCEPTION,
                HumanDecision.MANUALLY_VERIFIED,
            )
            and (
                result.status != "passed" or cid in needs_review or bool(missing or repeated)
                or bool(identical or archive_rows) or bool(contradictions) or cid in saved_junit
            )
        )
        action = (
            verification_recheck_action(required, final_acceptance=bundle.review.final_acceptance)
            if reconfirm else _review_action(decision, result, gap)
        )
        if resolution and resolution.change_observation_id:
            # Keep a failed check separate from prior acceptances and manual verification.
            action = " ".join((CHANGE_OBSERVATION_GUIDANCE, *external_verification_steps(required)))
        # A replacement pass with disputed provenance or an earlier failure
        # belongs in the reconciliation queue before any external check.
        steps = ()
        if (
            decision is None and gap and result.status == "passed"
            and cid not in needs_review and not (missing or repeated or identical or archive_rows)
        ):
            steps = external_verification_steps(required)
        if steps:
            action = " ".join((action, *steps))
        if cid in disputed:
            reconcile = "Reconcile conflicting results on this commit."
            # A conflict explains Unknown only when every other mapped test passed.
            conflict_only = result.status == "unknown" and result.tests and all(
                test.status == "passed" or (test.status == "unknown" and test.run_ids)
                for test in result.tests
            )
            action = reconcile if not decision and conflict_only else f"{reconcile} {action}"
        if cid in saved_junit:
            action = f"{saved_junit[cid]} {action}"
        if contradictions:
            action = f"Review the recorded {noun} in the saved analysis. {action}"
        if missing:
            action = " ".join([*missing, HISTORY_GUIDANCE, action])
        historical = previous_source_notices(prior_sources.get(cid, ()), repeated)
        if historical:
            action = " ".join([*historical, "Check how the source links changed.", action])
        if repeated:
            action = " ".join([*repeated, SOURCE_GUIDANCE, action])
        if cid in job_changes:
            action = " ".join([*job_changes[cid], action])
        if identical:
            action = " ".join([*identical, action])
        if cid in zero:
            action = (
                f"Reported pass with zero assertions · {_short_list(tuple(zero[cid]))}. "
                f"Inspect the test and how the runner counts assertions. {action}"
            )
        if archive_rows:
            noun = "row" if len(archive_rows) == 1 else "rows"
            action = f"Check the ZIP source for report {noun} {', '.join(archive_rows)}. {action}"
        if cid in unanswered:
            action = "Follow up the earlier failure without a current result. " + action
        if cid in removed:
            action = f"Review the removal of {_short_list(tuple(removed[cid]))}. {action}"
        if cid in link_checks:
            action = f"{link_checks[cid]} Check the original assignments. {action}"
        rows.append(RequirementReview(
            criterion_id=cid, decision=labels[cid] if decision else "Awaiting decision",
            gate_effect=effect, evidence=evidence, awaiting=decision is None, recheck=recheck,
            previous_ci=CI_STATUS_LABELS[baseline[cid].status] if cid in baseline else None,
            reported_ci=CI_STATUS_LABELS[result.status],
            test_changes=_test_transitions(baseline[cid], result) if cid in baseline else "",
            next_action=action, incomplete_history=bool(missing),
            lost_report_rows=tuple(sorted(lost_rows.get(cid, ()))) if lost_rows else (),
            outstanding_verification=required if steps else None,
            reused_source=bool(repeated), previous_source_warning=bool(historical),
            reused_report=bool(identical),
            archive_check=bool(archive_rows), changed_job_result=cid in job_changes,
            mapping_removed=cid in removed, zero_assertions=cid in zero,
        ))
    return tuple(rows)


def _requirement_handoff(
    previous: CIStatusSnapshot, current: CIStatusSnapshot, numbers: dict[str, int],
    rows: tuple[RequirementReview, ...],
) -> str:
    """Give a recipient the confirmed wording without including a full review record."""
    parts = [
        "<section><h2>Confirmed requirements and supplied results</h2>",
        f"<p>{len(rows)} requirements · {sum(r.awaiting for r in rows)} awaiting a decision · "
        f"{sum(r.recheck for r in rows)} prior acceptances or verifications to recheck.</p>",
        "<p>Evidence levels describe the saved analysis. Supplied results do not update "
        "the recorded decision or gate.</p>",
    ]
    if any(row.recheck for row in rows):
        parts.append('<nav aria-label="Decisions to recheck"><strong>Decisions to recheck</strong>')
        parts.append("<ul>")
        parts.extend(
            f'<li><a href="#requirement-{escape(row.criterion_id)}">{escape(row.criterion_id)}</a>'
            f" · {escape(row.decision)}</li>"
            for row in rows if row.recheck
        )
        parts.append("</ul></nav>")
    outstanding = [
        f'<li><a href="#verification-{escape(row.criterion_id)}">{escape(row.criterion_id)}</a>'
        f" · {row.outstanding_verification.value} required</li>"
        for row in rows if row.outstanding_verification is not None
    ]
    if outstanding:
        parts.extend((
            '<nav aria-label="Passing results awaiting external verification">',
            "<strong>Passing results awaiting external verification</strong><ul>",
            *outstanding, "</ul></nav>",
        ))
    previous_runs = {run.run_id: run for run in previous.manifest.runs}
    current_runs = {run.run_id: run for run in current.manifest.runs}
    previous_skips = supplementary_skip_runs(previous.manifest, previous.reviewed_head_sha)
    current_skips = supplementary_skip_runs(current.manifest, current.reviewed_head_sha)
    for before, after, row in zip(previous.criteria, current.criteria, rows, strict=True):
        parts.extend((
            f'<div id="requirement-{escape(after.criterion_id)}">',
            f"<h3>{escape(after.criterion_id)}</h3>",
            f'<p style="white-space:pre-wrap">{escape(after.criterion_text)}</p>',
            f"<p>Recorded decision · <strong>{escape(row.decision)}</strong> · "
            f"Gate · {escape(row.gate_effect)}</p>",
            f"<p>{escape(row.evidence)}</p>",
        ))
        if row.recheck and row.input_transition:
            parts.append(
                f"<p><strong>{escape(row.input_transition)}</strong><br>"
                f"{escape(row.test_changes)}</p>"
            )
        anchor = (
            f' id="verification-{escape(row.criterion_id)}"'
            if row.outstanding_verification is not None else ""
        )
        parts.append(f"<p{anchor}><strong>Next action</strong> · {escape(row.next_action)}</p>")
        for label, side, item, skips, runs in (
            ("Previous", "previous", before, previous_skips, previous_runs),
            ("Current", "current", after, current_skips, current_runs),
        ):
            if not item.tests:
                parts.append(f"<p>{label} · Unknown · No mapped tests.</p>")
                continue
            parts.append(f"<p>{label} · {CI_STATUS_LABELS[item.status]}</p><ul>")
            for test in item.tests:
                extra = skips.get(test.test_id, ())
                skipped = (
                    f"<br>Also skipped in · {_run_links(extra, side, numbers)}" if extra else ""
                )
                parts.append(
                    f"<li><code>{escape(test.test_id)}</code> · {_test_status(test, extra)} · "
                    f"{_test_sources(test, side, numbers, runs)}{skipped}</li>"
                )
            parts.append("</ul>")
        parts.append("</div>")
    return "".join(parts) + "</section>"


def export_ci_comparison_html(
    comparison: CIStatusComparison, *, include_criteria_revision: bool = True,
    include_summary: bool = True, group_by_requirement: bool = False,
    mapping_audit: MappingAudit | None = None,
    report_fingerprints: ReportFingerprints | None = None,
    zip_warnings: ZipSourceWarnings | None = None,
) -> str:
    """Render a validated report with an opt-out for pinned legacy report bytes."""
    # Both previously pinned pilot renderers predate the decision summary.
    include_summary = include_summary and include_criteria_revision
    comparison = CIStatusComparison.model_validate(comparison.model_dump(mode="python"))
    previous, current = comparison.previous_snapshot, comparison.current_snapshot
    link_changes = mapping_audit.checked_changes(
        current.manifest, current.manifest_sha256, {c.criterion_id for c in current.criteria},
    ) if mapping_audit else ()
    rows, runs = comparison.test_changes(), comparison.run_changes()
    conflicts = comparison.conflicting_observations() if include_summary else ()
    run_numbers = {run.run_id: number for number, run in enumerate(runs, 1)}
    positions = saved_test_positions(current.manifest.expected_tests) if report_fingerprints else {}
    changed = sum(row.change != "unchanged" for row in rows)
    review = comparison.bundle.review
    metadata = (
        ("Review ID", review.review_id),
        ("Repository", review.repository),
        ("Pull request", f"#{review.pr_number}"),
        ("Reviewed commit", review.head_sha),
        *(
            (("Confirmed criteria revision", str(current.criteria_revision_number)),)
            if include_criteria_revision else ()
        ),
        ("Confirmed criteria SHA-256", current.criteria_sha256),
        ("Previous supplied manifest SHA-256", comparison.previous_sha256),
        ("Current supplied manifest SHA-256", comparison.current_sha256),
    )
    unresolved = tuple(
        row.test_id for row in rows if row.current and row.current.status != "passed"
    )
    archive_checks = zip_warnings.affected_runs if zip_warnings else frozenset()
    history = reviewed_attempt_history(
        comparison, mapping_changes=link_changes, report_fingerprints=report_fingerprints,
        archive_checks=archive_checks,
    ) if include_summary else AttemptHistory()
    verification = manual_verification_warnings(comparison.bundle) if include_summary else ()
    follow_up = ["<h3>What to check next</h3>"]
    if link_changes:
        follow_up.append(
            '<p><a href="#changed-links">Check assignments that differ from the supplied links</a> '
            'before relying on these results.</p>'
        )
    if history.guidance:
        follow_up.append(f"<p>{escape(history.guidance)}</p>")
    if history.source_warnings and (reports := disputed_job_reports(
        previous.manifest, current.manifest, review.head_sha,
    )):
        follow_up.append("<h3>Reports for disputed GitHub jobs</h3><ul>")
        for report in reports:
            commit = "Reviewed commit" if report.head_sha == review.head_sha else "Other commit"
            target = f"{report.side}-run-{run_numbers[report.run_id]}"
            follow_up.append(
                f'<li>{report.side.title()} · <a href="#{target}">{escape(report.run_id)}</a>'
                f" · {escape(report.link_label)} · {commit} · "
                f"{escape(', '.join(report.criteria)) or 'No mapped results'}</li>"
            )
        follow_up.append("</ul>")
    if conflicts:
        follow_up.append(_conflict_section(conflicts, run_numbers, grouped=group_by_requirement))
    missing_retests = [item for item in rows if item.missing_retest] if include_summary else []
    if missing_retests:
        follow_up.append("<h3>Earlier failures without a current result</h3><ul>")
        for row in missing_retests:
            follow_up.append(
                f"<li><code>{escape(row.test_id)}</code> · "
                f"{escape(', '.join(row.previous_criterion_ids))} · Previous failure · "
                f"{_test_sources(row.previous, 'previous', run_numbers)} · "
                f"Current · {row.missing_retest} · "
                f"{_run_links(row.retest_citations, 'current', run_numbers)}</li>"
            )
        follow_up.append("</ul>")
    if unresolved:
        follow_up.append(
            "<p>Inspect the current supplied results and cited runs for "
            + escape(_short_list(unresolved) if include_summary else ", ".join(unresolved))
            + (".</p>" if include_summary else ". Resolve missing mappings separately.</p>")
        )
    elif not (
        history.needs_review or conflicts or missing_retests or verification or link_changes
        or zip_warnings or (report_fingerprints and report_fingerprints.needs_inspection(
            current.manifest, current.reviewed_head_sha,
        ))
        or (include_summary and (
            _removed_mappings(rows) or _change_observation_criteria(comparison.bundle)
        ))
    ):
        follow_up.append(
            "<p>All mapped current tests report a pass. Check any unmapped criteria and the "
            "saved review's evidence, scope and acceptance requirements separately.</p>"
        )
    decision = [
        "<p>This comparison does not apply these external results to the recorded acceptance gate. "
        "A recorded review status is not a new assessment of the supplied CI context.</p>",
        "<p>Recorded review status (unchanged): <strong>"
        + review_status_label(comparison.bundle.gate.verdict) + "</strong>.</p>",
        "<p>Recorded final acceptance (unchanged): <strong>"
        + ("Yes" if review.final_acceptance else "No") + "</strong>.</p>",
    ]
    opening = [f'<p class="boundary">{CI_COMPARISON_BOUNDARY}</p><dl>']
    if include_summary:
        summary = summarize_ci_results(
            rows, disagreements=conflicts, bundle=comparison.bundle,
            unmapped=tuple(row.criterion_id for row in current.criteria if not row.tests),
        )
        history_label = (
            "Earlier gap filled" if history.recovery == "filled" else "Incomplete attempt history"
        )
        opening = [
            f'<p>{escape(review.repository)} · PR #{review.pr_number} · '
            f'<code>{review.head_sha[:12]}</code></p>',
            '<section class="summary"><h2>Current checks</h2>',
            f"<p><strong>{summary.outcomes}</strong></p>",
            *(f"<p><strong>{escape(gap)}</strong></p>" for gap in outcome_gaps(
                review.head_sha, current.manifest, previous=previous.manifest,
            )),
            f"<p>{summary.transitions}</p>",
            f"<p>{summary.context}</p>",
            *(
                f"<p><strong>{history_label}</strong> · {escape(note)}</p>"
                for note in history.gaps
            ),
            *(f"<p><strong>Repeated source</strong> · {escape(note)}</p>"
              for note in history.source_warnings),
            *(f"<p>{escape(note)}</p>" for note in history.job_changes),
            *(f"<p>{escape(note)}</p>" for note in history.previous_sources),
            "<h3>Saved acceptance record</h3>",
            *decision[1:],
            *(f"<p><strong>Verification needs review</strong> · {escape(w)}</p>"
              for w in verification),
            *follow_up,
            *[f"<p>{escape(step)}</p>" for step in summary.next_steps],
            "</section>",
            f'<p class="boundary">{CI_COMPARISON_BOUNDARY}</p>',
            "<details><summary>Review identity and input fingerprints</summary><dl>",
        ]
    lines = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        "<title>ScopeProof CI Context Comparison</title><style>",
        "*{box-sizing:border-box}body{font:1rem/1.55 system-ui,sans-serif;margin:0;"
        "color:#172b3a;overflow-wrap:anywhere}main{max-width:78rem;margin:auto;padding:1.25rem}"
        "section{margin:2rem 0}h1{line-height:1.2}dt{font-weight:650}dd{margin:0 0 .6rem}"
        "code{overflow-wrap:anywhere}table{width:100%;border-collapse:collapse}"
        "td,th{border:1px solid #abbac4;padding:.5rem;text-align:left;vertical-align:top}"
        ".table-scroll{overflow-x:auto}.test-table{min-width:65rem}.run-table{min-width:52rem}"
        "a{color:#12516c}a:focus-visible,.table-scroll:focus-visible{outline:3px solid #ad4d0a}"
        ".boundary{border:2px solid #a65813;padding:1rem}small{font-size:.85rem}"
        + (_SUMMARY_STYLE if include_summary else "")
        + "</style></head><body><main><h1>ScopeProof CI Context Comparison</h1>",
        *([zip_warnings.html(current, report_fingerprints)] if zip_warnings else []),
        *opening,
        *[f"<dt>{label}</dt><dd><code>{escape(value)}</code></dd>" for label, value in metadata],
        "</dl>" + ("</details>" if include_summary else "")
        + report_fingerprints_html(current, report_fingerprints, link_changes)
        + mapping_changes_html(link_changes)
        + (
            _requirement_handoff(
                previous, current, run_numbers,
                requirement_reviews(
                    comparison, mapping_changes=link_changes,
                    report_fingerprints=report_fingerprints,
                    archive_checks=archive_checks,
                ),
            )
            if group_by_requirement else ""
        )
        + "<section><h2>What changed in the supplied context</h2>",
        *([f"<p>{CI_CHANGE_GUIDE}</p>"] if include_summary and not conflicts else []),
        "<p>Test rows with changed status, mapping or cited context: "
        f"<strong>{changed}</strong>.</p>",
    ]
    if not changed:
        lines.append(
            "<p>No changes to effective test rows. Supplied run records may differ below.</p>"
        )
    lines.extend([
        "<p>A changed row can reflect a mapping or source-record change with the same CI status. "
        "It does not establish a regression or fix. An explicit skip in another run does not erase "
        "an earlier pass or failure for the same reviewed commit "
        "under the existing projection.</p>",
        '<div class="table-scroll" role="region" tabindex="0" aria-label="CI result comparison">',
        '<table class="test-table" aria-label="CI test changes"><thead><tr>',
        '<th scope="col">Expected test</th><th scope="col">Previous criteria</th>',
        '<th scope="col">Previous effective CI</th><th scope="col">Previous sources</th>',
        '<th scope="col">Current criteria</th><th scope="col">Current effective CI</th>',
        '<th scope="col">Current sources</th><th scope="col">Comparison</th>',
        "</tr></thead><tbody>",
        *[_test_row(
            row, run_numbers, summary=include_summary, positions=positions.get(row.test_id, {}),
        ) for row in rows],
        "</tbody></table></div></section><section><h2>Confirmed criteria and mapping gaps</h2><ul>"
        if not group_by_requirement else "</tbody></table></div></section><section>"
        "<h2>Mapping gaps</h2>",
        *([] if group_by_requirement else [
            *(f"<li><code>{escape(row.criterion_id)}</code>: {escape(row.criterion_text)}</li>"
              for row in current.criteria),
            "</ul>",
        ]),
    ])
    for label, snapshot in (("Previous", previous), ("Current", current)):
        unmapped = ", ".join(row.criterion_id for row in snapshot.criteria if not row.tests)
        lines.append(
            f"<p>{label} criteria without a supplied test mapping: {unmapped or 'None'}.</p>"
        )
    if not include_summary:
        lines.extend(follow_up)
    lines.extend([
        "</section><section><h2>Supplied run records</h2>",
        "<p>Introduced and absent refer to these two files, not execution time. A reused run ID "
        "with different reported data is a changed assertion. Each record retains its own "
        "reported commit, reference and outcomes.</p>",
        '<div class="table-scroll" role="region" tabindex="0" aria-label="CI run comparison">',
        '<table class="run-table" aria-label="Supplied CI run records"><thead><tr>',
        '<th scope="col">Run ID</th><th scope="col">Record comparison</th>',
        '<th scope="col">Previous supplied record</th><th scope="col">Current supplied record</th>',
        "</tr></thead><tbody>",
    ])
    for run in runs:
        number = run_numbers[run.run_id]
        lines.append(
            f'<tr><th scope="row"><code>{escape(run.run_id)}</code></th>'
            f"<td>{_RUN_CHANGES[run.change]}</td>"
            f"<td>{_run_record(run.previous, 'previous', number, summary=include_summary)}</td>"
            f"<td>{_run_record(run.current, 'current', number, summary=include_summary)}</td></tr>"
        )
    lines.extend([
        "</tbody></table></div>" + (
            "" if include_summary else "</section><section><h2>Saved acceptance record</h2>"
        ),
        *([] if include_summary else decision),
        "</section></main></body></html>",
    ])
    return "\n".join(lines) + "\n"
