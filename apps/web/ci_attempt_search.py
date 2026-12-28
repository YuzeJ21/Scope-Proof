"""Inspect explicit run observations independently of the effective test result."""

from __future__ import annotations

import json
from collections import defaultdict
from hashlib import sha256
from typing import TYPE_CHECKING

import streamlit as st

from apps.web.ci_note import (
    CHECKED_REPORT_GUIDANCE,
    actions_link_column,
    cross_input_conflicts,
    decision_input_fingerprint,
    input_labels,
)
from scopeproof_core.reviews.ci_status import CI_STATUS_LABELS, ci_test_ids_text
from scopeproof_core.schemas.models import HumanDecision, ReviewBundle

if TYPE_CHECKING:
    from apps.web.ci_comparison import CIStatusView

_UNIQUE_LINKS = "Mappings only in this input"
_ACCEPTED = {
    HumanDecision.ACCEPTED, HumanDecision.ACCEPTED_EXCEPTION, HumanDecision.MANUALLY_VERIFIED,
}


def _other_conflict_rows(
    view: CIStatusView, labels: tuple[str, ...], selected: str, tests: set[str],
) -> None:
    """Show the other file's citations for just the conflicting tests in this selection."""
    index = 1 if selected == "Previous" else 0
    source = view.inputs[index]
    side = "current" if index else "previous"
    positions = {
        run: (n, commit) for n, (run, commit, _, _) in enumerate(source.runs, 1)
    }
    show_reports = bool(source.checked_reports) and not view.source_check_pending
    rows = []
    for item in view.disagreements:
        if item.side != side or item.test_id not in tests:
            continue
        number, commit = positions[item.run_id]
        rows.append({
            "Test ID": item.test_id, "Other input": labels[index],
            "Requirements in other input": ", ".join(item.criterion_ids),
            "Reported result": CI_STATUS_LABELS[item.outcome], "Report row": number,
            "Run ID": item.run_id, **actions_link_column(item.source_url),
            **(source.report_columns(item.run_id) if show_reports else {}),
            "Reported commit": commit, "Source": item.source_url,
        })
    st.text(f"{labels[index]} input SHA-256 · {source.digest}")
    st.caption(
        "Passes and failures for the same test IDs in the other input. "
        "Check its requirement links separately. Report rows restart at 1 in each file."
    )
    if show_reports:
        st.caption(CHECKED_REPORT_GUIDANCE)
    st.dataframe(rows, hide_index=True)


def _show_test_ids(test_ids: list[str], side: str) -> None:
    if not test_ids:
        return
    with st.expander(f"Test IDs for follow-up · {len(set(test_ids))}"):
        st.caption(
            f"{side} input · Each matching ID appears once, even across requirements. "
            "Copy these IDs for local lookup. Your runner may use different names. "
            "Check the original cases and tested commit before rerunning."
        )
        st.code(ci_test_ids_text(test_ids), language=None)


def render_attempt_search(
    bundle: ReviewBundle, view: CIStatusView, context: str, *, allow_trace: bool,
) -> str | None:
    """Filter one input and optionally carry one visible ID into the next decision draft."""
    if not view.inputs or not st.toggle(
        "Find requirements with failed or skipped attempts, conflicts, "
        "missing results or changed mappings",
        key=f"ci_find_{context}",
        help="Include skips even when another report supplied a pass. With two inputs, "
        "compare requirement links independently of results.",
    ):
        return
    labels = input_labels(view.inputs, pending_rerun=view.pending_rerun)
    side = labels[-1]
    if len(labels) > 1:
        side = st.selectbox("Input to inspect", labels[::-1], key=f"ci_side_{context}")
    source = view.inputs[labels.index(side)]
    if view.source_check_pending:
        st.warning("Source check incomplete. Only the saved manifest results appear here.")
    if view.pending_rerun:
        st.caption("Only saved results are included. The pending rerun is excluded.")
    if view.previous_warning:
        st.warning(view.previous_warning)
    left, right = st.columns(2)
    scope = left.selectbox(
        "Recorded decisions to inspect",
        ("All requirements", "Accepted or verified", "Awaiting decision"),
        key=f"ci_scope_{context}",
        help="Accepted or verified includes accepted exceptions and manual verifications.",
    )
    options = [
        "Failures or skips", "Failures", "Skips", "Skips with a pass",
        "Conflicting outcomes", "No result on this commit",
    ]
    if len(labels) == 2:
        options.append(_UNIQUE_LINKS)
    outcome = right.selectbox(
        "Attempt outcome to inspect", options, key=f"ci_outcome_{context}",
    )
    query = st.text_input(
        "Filter by requirement or test ID", key=f"ci_id_filter_{context}", max_chars=160,
        placeholder="AC-02 or part of a test ID",
        help="Matches literal, case-sensitive text in an ID. Clear to show all matching rows.",
    ).strip()
    head = bundle.review.head_sha
    missing = outcome == "No result on this commit"
    st.text(f"{side} input SHA-256 · {source.digest}")
    st.caption(
        "Only reports for the reviewed commit count. Each row number cites the "
        "selected input in file order. Skips and omissions supply no pass or failure. "
        "Inspecting results cannot change a decision or verify execution."
    )
    compare_links = outcome == _UNIQUE_LINKS
    other_links = defaultdict(dict)
    if compare_links:
        other_index = 1 - labels.index(side)
        other = labels[other_index]
        counterpart = view.inputs[other_index]
        st.text(f"{other} input SHA-256 · {counterpart.digest}")
        st.caption(
            f"Showing links in {side} that are absent from {other}. Positions count from 1 "
            "within each requirement. Reordering alone keeps a link intact. "
            "A mapping alone cannot establish execution."
        )
        for row in counterpart.criteria:
            for position, test in enumerate(row.tests, 1):
                other_links[test.test_id][row.criterion_id] = position

    observations = defaultdict(list)
    elsewhere = defaultdict(list)
    for number, (_, commit, _, outcomes) in enumerate(source.runs, 1):
        if commit == head:
            for test_id, result in json.loads(outcomes).items():
                observations[test_id, result].append(number)
        elif missing:
            for test_id, result in json.loads(outcomes).items():
                elsewhere[test_id].append((number, CI_STATUS_LABELS[result]))

    on_head = {test_id for test_id, _ in observations}
    decisions = {r.criterion_id: r.decision for r in bundle.resolutions}
    displayed = {r.criterion_id: r.decision for r in view.reviews}
    wording = {c.criterion_id: c.text for c in bundle.criteria}
    conflicts = cross_input_conflicts(view)
    matches = []
    cited = set()
    test_ids = []

    def numbers(rows: list[int]) -> str:
        return ", ".join(f"#{n}" for n in rows) or "—"

    for criterion in source.criteria:
        cid = criterion.criterion_id
        if scope == "Accepted or verified" and decisions.get(cid) not in _ACCEPTED:
            continue
        if scope == "Awaiting decision" and cid in decisions:
            continue
        if missing:
            # A targeted rerun can omit a case reported by another job on this head.
            # Explicit skips are observations and have a separate filter.
            for test in criterion.tests or (None,):
                if test and test.test_id in on_head:
                    continue
                if query not in cid and (not test or query not in test.test_id):
                    continue
                excluded = elsewhere.get(test.test_id, ()) if test else ()
                if test:
                    test_ids.append(test.test_id)
                    cited.update(n for n, _ in excluded)
                matches.append({
                    "Requirement": cid, "Recorded decision": displayed[cid],
                    "Missing on this commit": test.test_id if test else "No test mapped",
                    "Other commits only": " · ".join(f"#{n} {value}" for n, value in excluded)
                    or "—",
                    "Why": test.reason if test else "No saved test link for this requirement.",
                    "Confirmed wording": wording[cid],
                })
            continue
        for position, test in enumerate(criterion.tests, 1):
            tid = test.test_id
            if query not in cid and query not in tid:
                continue
            failed = observations[tid, "failed"]
            skipped = observations[tid, "skipped"]
            passed = observations[tid, "passed"]
            if not {
                _UNIQUE_LINKS: compare_links and cid not in other_links[tid],
                "Failures or skips": failed or skipped, "Failures": failed,
                "Skips": skipped, "Skips with a pass": skipped and passed,
                "Conflicting outcomes": (passed and failed) or (
                    tid in conflicts and (passed or failed)
                ),
            }[outcome]:
                continue
            mapping = {}
            if compare_links:
                mapping = {
                    "Mapping position": f"{cid} #{position}",
                    f"Links in {other}": ", ".join(
                        f"{key} #{number}" for key, number in other_links[tid].items()
                    ) or "Not mapped",
                    "Why": test.reason,
                }
            matches.append({
                "Requirement": cid, "Recorded decision": displayed[cid], "Test ID": tid,
                **mapping,
                "Test result in this input": CI_STATUS_LABELS[test.status],
                "Failed rows": numbers(failed), "Skipped rows": numbers(skipped),
                "Passed rows": numbers(passed), "Conflict across inputs": tid in conflicts,
                "Confirmed wording": wording[cid],
            })
            test_ids.append(tid)
            cited.update(failed + skipped + passed)
    disputed = set()
    if missing:
        if not matches:
            st.caption("No missing results in this selection. Inspect skips separately.")
            return
        st.caption(
            "No matching report on this commit. Check missing links or obtain the exact build "
            "result. A result on another commit cannot fill this gap."
        )
    else:
        if not matches:
            st.caption(
                "No mappings unique to this input in this selection." if compare_links else
                "No matching observations here. Missing tests can still need review."
            )
            return
        disputed = {row["Test ID"] for row in matches if row["Conflict across inputs"]}
        if disputed:
            st.caption("Some reports conflict across inputs. Compare both sides before deciding.")
        st.text(
            f"Requirements · {len({row['Requirement'] for row in matches})}   "
            f"Distinct tests · {len({row['Test ID'] for row in matches})}   "
            f"Report rows · {len(cited)}"
        )
    st.dataframe(matches, hide_index=True)
    _show_test_ids(test_ids, side)
    requested = None
    if allow_trace and test_ids and not view.source_check_pending:
        identity = json.dumps((
            context, decision_input_fingerprint(view), side, scope, outcome, query,
        ))
        choices = list(dict.fromkeys(test_ids))
        selection = st.selectbox(
            "Test to trace in the next decision draft", choices, index=None,
            key=f"ci_next_trace_{sha256(identity.encode()).hexdigest()}",
            placeholder="Optional · Choose a test before opening a note",
            help="Use Add final acceptance note to inspect this test across all supplied inputs. "
            "The selection does not add text or record a decision.",
        )
        if selection in choices:
            requested = selection
    if not cited:
        return requested
    if missing:
        st.caption(
            f"Excluded reports from other commits. None verifies the reviewed commit {head}."
        )
    row_label = "Excluded report row" if missing else "Cited report row"
    show_reports = bool(source.checked_reports) and not view.source_check_pending
    if show_reports:
        st.caption(CHECKED_REPORT_GUIDANCE)
    st.dataframe([
        {
            row_label: n, "Run ID": run, **actions_link_column(url),
            **(source.report_columns(run) if show_reports else {}),
            "Reported commit": commit, "Source": url,
        }
        for n, (run, commit, url, _) in enumerate(source.runs, 1) if n in cited
    ], hide_index=True)
    if outcome == "Conflicting outcomes" and disputed:
        _other_conflict_rows(view, labels, side, disputed)
    return requested
