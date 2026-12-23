"""Self-contained HTML for a read-only comparison of externally supplied CI context."""

from __future__ import annotations

from collections import Counter
from html import escape

from pydantic import BaseModel

from scopeproof_core.presentation import criterion_coverage_rows, review_status_label
from scopeproof_core.reporting.ci_snapshot import CIStatusSnapshot, CIStatusSnapshotCriterion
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
    gaps_by_run_id,
    omitted_later_attempts,
    reused_sources_by_run_id,
    unconfirmed_previous_gaps,
)
from scopeproof_core.reviews.ci_status import CI_STATUS_LABELS, CIStatusRun, CITestStatus
from scopeproof_core.reviews.lifecycle import below_required_manual_verification_ids
from scopeproof_core.schemas.models import HumanDecision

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


def summarize_ci_results(
    rows: tuple[CITestComparison, ...], *, unmapped: tuple[str, ...],
    disagreements: tuple[ConflictingObservation, ...],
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
    if not steps:
        steps.append("Check outstanding review evidence and scope before recording acceptance.")
    # Keep established report bytes for histories without disagreements. A comparison
    # can be disputed even when neither input contains a conflict in isolation.
    conflict_count = f"Conflicts {conflicts}"
    recovery = f'Resolved failures {pairs["failed", "passed"]}'
    if disagreements:
        count = len({item.test_id for item in disagreements})
        conflict_count = f"Current conflicts {conflicts} · Across both inputs {count}"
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


def _test_status(test: CITestStatus | None) -> str:
    if test is None:
        return "Not mapped"
    return f"{CI_STATUS_LABELS[test.status]}<br><small>{escape(test.reason)}</small>"


def _test_sources(test: CITestStatus | None, side: str, numbers: dict[str, int]) -> str:
    if test is None or not test.run_ids:
        return "None supplied"
    return ", ".join(
        f'<a href="#{side}-run-{numbers[run_id]}">{escape(run_id)}</a>'
        for run_id in test.run_ids
    )


def _test_row(row: CITestComparison, numbers: dict[str, int], *, summary: bool) -> str:
    return (
        f'<tr data-test-id="{escape(row.test_id)}"><th scope="row"><code>'
        f"{escape(row.test_id)}</code></th>"
        f"<td>{escape(', '.join(row.previous_criterion_ids)) or 'None'}</td>"
        f"<td>{_test_status(row.previous)}</td>"
        f"<td>{_test_sources(row.previous, 'previous', numbers)}</td>"
        f"<td>{escape(', '.join(row.current_criterion_ids)) or 'None'}</td>"
        f"<td>{_test_status(row.current)}</td>"
        f"<td>{_test_sources(row.current, 'current', numbers)}</td>"
        f"<td>{change_label(row) if summary else _TEST_CHANGES[row.change]}</td></tr>"
    )


def _run_record(run: CIStatusRun | None, side: str, number: int) -> str:
    if run is None:
        return "No supplied record"
    outcomes = "".join(
        f"<li><code>{escape(test_id)}</code>: {CI_STATUS_LABELS[outcome]}</li>"
        for test_id, outcome in sorted(run.outcomes.items())
    )
    return (
        f'<div id="{side}-run-{number}"><p>Reported commit <code>{run.head_sha}</code></p>'
        f'<p><a href="{escape(run.source_url, quote=True)}">{escape(run.source_url)}</a></p>'
        + (f"<ul>{outcomes}</ul>" if outcomes else "<p>No outcome supplied in this run.</p>")
        + "</div>"
    )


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


def _review_action(
    decision: HumanDecision | None, result: CIStatusSnapshotCriterion, gap: bool,
    *, reconfirm: bool,
) -> str:
    if decision is HumanDecision.CHANGE_REQUIRED:
        return "Verify the requested change on this commit before revisiting the decision."
    if decision is HumanDecision.REJECTED_FINDING:
        return "Find alternative evidence and review the rejected finding."
    if decision is HumanDecision.NOT_IN_SCOPE:
        return "Check the recorded scope against the supplied tests."
    if decision is HumanDecision.ACCEPTED_EXCEPTION:
        return "Review the exception against the current test results."
    if reconfirm:
        return "Link a current runtime observation and reconfirm manual verification."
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


def requirement_reviews(comparison: CIStatusComparison) -> tuple[RequirementReview, ...]:
    """Read both sides from the same review-bound comparison."""
    bundle = comparison.bundle
    current = comparison.current_snapshot
    disputed = {cid for item in comparison.conflicting_observations() for cid in item.criterion_ids}
    changes = comparison.test_changes()
    removed = _removed_mappings(changes)
    unanswered = {
        cid for item in changes if item.missing_retest
        for cid in (*item.previous_criterion_ids, *item.current_criterion_ids)
    }
    needs_review = disputed | unanswered | removed.keys()
    history = gaps_by_run_id(current.manifest, current.reviewed_head_sha)
    sources = reused_sources_by_run_id(current.manifest, current.reviewed_head_sha)
    earlier = unconfirmed_previous_gaps(
        comparison.previous_manifest, current.manifest, current.reviewed_head_sha,
    )
    earlier_by_criterion: dict[str, set[str]] = {}
    omitted = omitted_later_attempts(
        comparison.previous_manifest, current.manifest, current.reviewed_head_sha,
    )
    # A pass can supersede a skip in the effective status. Use the omitted
    # report itself to identify just the requirements that lost observations.
    for run in comparison.previous_manifest.runs:
        if run.run_id in omitted:
            for cid, tests in comparison.previous_manifest.expected_tests.items():
                if not run.outcomes.keys().isdisjoint(tests):
                    earlier_by_criterion.setdefault(cid, set()).add(omitted[run.run_id])
    for change in changes:
        if earlier and change.previous:
            notices = {earlier[run] for run in change.previous.run_ids if run in earlier}
            for prior_id in change.previous_criterion_ids:
                earlier_by_criterion.setdefault(prior_id, set()).update(notices)
    below_required = set(below_required_manual_verification_ids(bundle))
    criteria = {c.criterion_id: c for c in bundle.criteria}
    findings = {f.criterion_id: f for f in bundle.findings}
    decisions = {d.criterion_id: d.decision for d in bundle.resolutions}
    labels = {row.criterion_id: row.reviewer_decision for row in criterion_coverage_rows(bundle)}
    rows = []
    for result in current.criteria:
        cid = result.criterion_id
        decision = decisions.get(cid)
        required = criteria[cid].required_evidence_level.value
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
            f" · {finding.evidence_level.value} found · {required} required"
        )
        reconfirm = decision is HumanDecision.MANUALLY_VERIFIED and (
            cid in bundle.gate.unresolved_criteria or cid in below_required
        )
        # Qualify only results citing the incomplete workflow. A missing report
        # cannot tell us which other tests, if any, that attempt ran.
        cited = {run for test in result.tests for run in test.run_ids}
        missing = sorted({history[run] for run in cited if run in history})
        repeated = sorted({sources[run] for run in cited if run in sources})
        previous_only = earlier_by_criterion.get(cid, set()).difference(missing)
        missing.extend(f"Previous · {note}" for note in sorted(previous_only))
        recheck = reconfirm or (
            decision in (HumanDecision.ACCEPTED, HumanDecision.MANUALLY_VERIFIED)
            and (result.status != "passed" or cid in needs_review or bool(missing or repeated))
        )
        action = _review_action(decision, result, gap, reconfirm=reconfirm)
        if missing:
            action = " ".join([*missing, HISTORY_GUIDANCE, action])
        if repeated:
            action = " ".join([*repeated, SOURCE_GUIDANCE, action])
        if cid in disputed:
            reconcile = "Reconcile conflicting results on this commit."
            action = reconcile if not decision and result.status == "unknown" else (
                f"{reconcile} {action}"
            )
        if cid in unanswered:
            action = "Follow up the earlier failure without a current result. " + action
        if cid in removed:
            action = f"Review the removal of {_short_list(tuple(removed[cid]))}. {action}"
        rows.append(RequirementReview(
            criterion_id=cid, decision=labels[cid] if decision else "Awaiting decision",
            gate_effect=effect, evidence=evidence, awaiting=decision is None, recheck=recheck,
            reported_ci=CI_STATUS_LABELS[result.status],
            next_action=action,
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
    for before, after, row in zip(previous.criteria, current.criteria, rows, strict=True):
        parts.extend((
            f'<div id="requirement-{escape(after.criterion_id)}">',
            f"<h3>{escape(after.criterion_id)}</h3>",
            f'<p style="white-space:pre-wrap">{escape(after.criterion_text)}</p>',
            f"<p>Recorded decision · <strong>{escape(row.decision)}</strong> · "
            f"Gate · {escape(row.gate_effect)}</p>",
            f"<p>{escape(row.evidence)}</p>",
            f"<p><strong>Next action</strong> · {escape(row.next_action)}</p>",
        ))
        for label, side, item in (
            ("Previous", "previous", before), ("Current", "current", after),
        ):
            if not item.tests:
                parts.append(f"<p>{label} · Unknown · No mapped tests.</p>")
                continue
            parts.append(f"<p>{label} · {CI_STATUS_LABELS[item.status]}</p><ul>")
            for test in item.tests:
                parts.append(
                    f"<li><code>{escape(test.test_id)}</code> · {_test_status(test)} · "
                    f"{_test_sources(test, side, numbers)}</li>"
                )
            parts.append("</ul>")
        parts.append("</div>")
    return "".join(parts) + "</section>"


def export_ci_comparison_html(
    comparison: CIStatusComparison, *, include_criteria_revision: bool = True,
    include_summary: bool = True, group_by_requirement: bool = False,
) -> str:
    """Render a validated report with an opt-out for pinned legacy report bytes."""
    # Both previously pinned pilot renderers predate the decision summary.
    include_summary = include_summary and include_criteria_revision
    comparison = CIStatusComparison.model_validate(comparison.model_dump(mode="python"))
    previous, current = comparison.previous_snapshot, comparison.current_snapshot
    rows, runs = comparison.test_changes(), comparison.run_changes()
    conflicts = comparison.conflicting_observations() if include_summary else ()
    run_numbers = {run.run_id: number for number, run in enumerate(runs, 1)}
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
    history = comparison_history(
        previous.manifest, current.manifest, review.head_sha,
    ) if include_summary else AttemptHistory()
    follow_up = ["<h3>What to check next</h3>"]
    if history.guidance:
        follow_up.append(f"<p>{escape(history.guidance)}</p>")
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
                f"{_test_sources(row.current, 'current', run_numbers)}</li>"
            )
        follow_up.append("</ul>")
    if unresolved:
        follow_up.append(
            "<p>Inspect the current supplied results and cited runs for "
            + escape(_short_list(unresolved) if include_summary else ", ".join(unresolved))
            + (".</p>" if include_summary else ". Resolve missing mappings separately.</p>")
        )
    elif not (
        history.needs_review or conflicts or missing_retests
        or (include_summary and _removed_mappings(rows))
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
            rows, disagreements=conflicts,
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
            f"<p>{summary.transitions}</p>",
            f"<p>{summary.context}</p>",
            *(
                f"<p><strong>{history_label}</strong> · {escape(note)}</p>"
                for note in history.gaps
            ),
            *(f"<p><strong>Repeated source</strong> · {escape(note)}</p>"
              for note in history.source_warnings),
            "<h3>Saved acceptance record</h3>",
            *decision[1:], *follow_up,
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
        *opening,
        *[f"<dt>{label}</dt><dd><code>{escape(value)}</code></dd>" for label, value in metadata],
        "</dl>" + ("</details>" if include_summary else "")
        + (
            _requirement_handoff(previous, current, run_numbers, requirement_reviews(comparison))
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
        *[_test_row(row, run_numbers, summary=include_summary) for row in rows],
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
            f"<td>{_run_record(run.previous, 'previous', number)}</td>"
            f"<td>{_run_record(run.current, 'current', number)}</td></tr>"
        )
    lines.extend([
        "</tbody></table></div>" + (
            "" if include_summary else "</section><section><h2>Saved acceptance record</h2>"
        ),
        *([] if include_summary else decision),
        "</section></main></body></html>",
    ])
    return "\n".join(lines) + "\n"
