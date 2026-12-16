"""Self-contained HTML for a read-only comparison of externally supplied CI context."""

from __future__ import annotations

from collections import Counter
from html import escape

from pydantic import BaseModel

from scopeproof_core.presentation import review_status_label
from scopeproof_core.reporting.ci_snapshot import CIStatusSnapshot
from scopeproof_core.reviews.ci_comparison import (
    CI_COMPARISON_BOUNDARY,
    CIStatusComparison,
    CITestComparison,
)
from scopeproof_core.reviews.ci_status import CI_STATUS_LABELS, CIStatusRun, CITestStatus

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


def summarize_ci_results(
    rows: tuple[CITestComparison, ...], *, unmapped: tuple[str, ...],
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
    if conflicts:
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
    if any(row.change == "removed" for row in rows):
        steps.append("Check removed mappings before treating earlier issues as resolved.")
    if not steps:
        steps.append("Check outstanding review evidence and scope before recording acceptance.")
    return CIResultSummary(
        outcomes=(
            f'Failed {current["failed"]} · Passed {current["passed"]} · '
            f'Skipped {current["skipped"]} · Stale {current["stale"]} · '
            f'Unknown {current["unknown"]} (Conflicts {conflicts})'
        ),
        transitions=(
            f'New failures {new_failures} · Resolved failures {pairs["failed", "passed"]} · '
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
            changes.append("Resolved failure")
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


def _requirement_handoff(
    previous: CIStatusSnapshot, current: CIStatusSnapshot, numbers: dict[str, int],
) -> str:
    """Give a recipient the confirmed wording without including a full review record."""
    parts = [
        "<section><h2>Confirmed requirements and supplied results</h2>",
        "<p>Each line compares reported CI statuses. The saved human decision is separate.</p>",
    ]
    for before, after in zip(previous.criteria, current.criteria, strict=True):
        parts.extend((
            f"<h3>{escape(after.criterion_id)}</h3>",
            f'<p style="white-space:pre-wrap">{escape(after.criterion_text)}</p>',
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
    follow_up = ["<h3>What to check next</h3>"]
    if unresolved:
        follow_up.append(
            "<p>Inspect the current supplied results and cited runs for "
            + escape(_short_list(unresolved) if include_summary else ", ".join(unresolved))
            + (".</p>" if include_summary else ". Resolve missing mappings separately.</p>")
        )
    else:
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
            rows, unmapped=tuple(row.criterion_id for row in current.criteria if not row.tests),
        )
        opening = [
            f'<p>{escape(review.repository)} · PR #{review.pr_number} · '
            f'<code>{review.head_sha[:12]}</code></p>',
            '<section class="summary"><h2>Current checks</h2>',
            f"<p><strong>{summary.outcomes}</strong></p>",
            f"<p>{summary.transitions}</p>",
            f"<p>{summary.context}</p>",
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
        + (_requirement_handoff(previous, current, run_numbers) if group_by_requirement else "")
        + "<section><h2>What changed in the supplied context</h2>",
        *([f"<p>{CI_CHANGE_GUIDE}</p>"] if include_summary else []),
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
