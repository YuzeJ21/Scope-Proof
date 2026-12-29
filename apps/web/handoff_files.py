"""Two-file inspection, available without a saved review directory."""

from threading import Event

import streamlit as st

from apps.web.deferred_exports import _leased_download
from scopeproof_core.storage.decision_history_files import (
    RecordedAction,
    compare_decision_histories,
)
from scopeproof_core.storage.handoff_files import (
    FileBuild,
    FileCheck,
    FileRecordChange,
    InspectedBuild,
    compare_handoffs,
    inspect_handoff_builds,
)
from scopeproof_core.storage.review_handoff import ReportIssue

_STATUS = {
    "changed": "Record changed", "scope_changed": "Check scope separately",
    "only_a": "Only in A", "only_b": "Only in B", "identical": "Identical summary",
}


def _reports(rows: tuple[ReportIssue, ...]) -> str:
    if not rows:
        return "No JUnit warnings listed"
    failures = sum(r.failures for r in rows)
    errors = sum(r.errors for r in rows)
    skips = sum(r.skipped for r in rows)
    line = f"{len(rows)} JUnit entries · {failures} failures · {errors} errors · {skips} skipped"
    if any(r.check_assertions or r.counts_differ for r in rows):
        line += " · Inspect totals and assertions"
    return line


def _build(label: str, build: FileBuild | None) -> None:
    if not build:
        st.text(f"{label} · Review absent from this file")
        return
    accepted = "Final acceptance recorded" if build.recorded_final_acceptance else (
        "No final acceptance recorded"
    )
    st.text(
        f"{label} · {build.repository} #{build.pr_number} · Revision {build.revision}\n"
        f"{build.head_sha or 'Full commit unavailable'} · {build.input_origin.value}\n"
        f"{accepted} · Checks {build.saved_check_state.value} · {build.caution_count} cautions\n"
        f"Unassigned · {_reports(build.unassigned_reports)}"
    )
    if build.prerequisites:
        blockers = ", ".join(p.value.replace("_", " ") for p in build.prerequisites)
        st.text("Prerequisites · " + blockers)


def _check(row: FileCheck) -> str:
    decision = row.decision.value.replace("_", " ") if row.decision else "No decision"
    return (
        f"{decision} · {row.required_level.value} · {row.follow_up_count} follow-ups · "
        + _reports(row.report_issues)
    )


def _label(row: FileRecordChange) -> str:
    title = f"{row.review_id} · {_STATUS[row.status]}"
    if row.a and row.b and row.a.recorded_final_acceptance != row.b.recorded_final_acceptance:
        title += " · Final acceptance differs"
    return title


def _inspect(row: FileRecordChange, token: str) -> None:
    if row.scope_changes:
        labels = ", ".join(k.replace("_", " ") for k in row.scope_changes)
        st.warning(f"Review these scopes independently. Checks were left unpaired · {labels}")
    if row.changed_fields:
        st.text("Changed · " + ", ".join(f.replace("_", " ") for f in row.changed_fields))
    elif row.status == "changed":
        st.info("The fingerprint changed. Reopen both original records to inspect the difference.")
    for column, name, build in zip(st.columns(2), ("A", "B"), (row.a, row.b), strict=True):
        with column:
            _build(name, build)
    start = 0
    if len(row.checks) > 10:
        page = st.selectbox(
            "Changed checks page", range(1, (len(row.checks) + 9) // 10 + 1),
            key=f"file_changes_{token}_{row.review_id}",
        )
        start = 10 * (page - 1)
    for change in row.checks[start:start + 10]:
        st.text(
            f"{row.review_id} · {change.criterion_id}"
            + (" · Follow-ups changed" if change.follow_up_changed else "")
            + (" · JUnit warnings changed" if change.reports_changed else "")
            + f"\nA · {_check(change.a)}\nB · {_check(change.b)}"
        )


def _action(row: RecordedAction) -> str:
    return (
        f"Event {row.event_number} · revision {row.revision} · {row.criterion_id or 'Final'} · "
        f"{row.action.replace('_', ' ')} · {row.status.value.replace('_', ' ')} · "
        f"{row.recorded_at.isoformat()}"
    )


def _page(label: str, token: str, rows: list[str]) -> None:
    if not rows:
        return
    start = 0
    if len(rows) > 10:
        page = st.selectbox(
            f"{label} page", range(1, (len(rows) + 9) // 10 + 1), key=f"{label}_{token}",
        )
        start = (page - 1) * 10
    st.text(f"{label} ({len(rows)})\n" + "\n".join(rows[start:start + 10]))


def _history_files() -> None:
    if not st.toggle(
        "Compare two decision histories", key="compare_history_files",
        help="Use All events in Resolution history or the unfiltered decision-history command.",
    ):
        return
    st.caption("Choose two complete JSON histories for one review, up to 1 MiB each.")
    uploads = [
        st.file_uploader(
            f"Decision history {side}", type=["json"], max_upload_size=1,
            key=f"decision_history_{side.lower()}",
        ) for side in ("A", "B")
    ]
    if any(f is None for f in uploads):
        return
    try:
        result = compare_decision_histories(uploads[0].getvalue(), uploads[1].getvalue())
        raw = result.export()
    except ValueError as error:
        st.warning(str(error))
        return
    st.caption(result.guidance)
    token = result.a.sha256 + result.b.sha256
    description = {
        "additional_in_a": "Additional events in A",
        "additional_in_b": "Additional events in B",
        "same_event_sequence": "Same recorded sequence",
        "divergent": "Sequences diverge. Inspect both lists independently.",
    }[result.relationship]
    st.text(f"{result.review_id} · {description} · Matching initial events {result.matching_start}")
    if result.a.state_fingerprint != result.b.state_fingerprint:
        st.info("The saved records differ. These files only describe decision history.")
    for name, side in (("A", result.a), ("B", result.b)):
        final = _action(side.last_final) if side.last_final else "No final event in this revision"
        confirmed = "confirmed" if side.confirmed else "unconfirmed"
        st.text(
            f"{name} · {side.total_events} events · Revision {side.revision} ({confirmed})\n"
            f"Last final action · {final}\nSaved fingerprint · {side.state_fingerprint}"
        )
        _page(f"{name} after matching events", token, [_action(r) for r in side.remainder])
    _page("Changed context for matching events", token, [
        f"Event {c.event_number} · revision {c.revision} · {c.criterion_id or 'Final'} · "
        f"A {c.a_status.value} · B {c.b_status.value}"
        + (" · Retained position changed" if c.retention_changed else "")
        + (" · Inspect original checks" if c.checks_changed else "")
        for c in result.context_changes
    ])
    lease = st.session_state["history_comparison_lease"] = Event()
    st.download_button(
        "Download history comparison",
        _leased_download(lambda: raw, lease, "Comparison expired. Choose both histories again."),
        file_name="scopeproof-decision-comparison.json", mime="application/json",
        key=f"history_diff_{token}", on_click="ignore",
    )


def _build_checks(label: str, side: InspectedBuild, token: str) -> None:
    _build(f"{label} · {side.review_id}", side)
    if not side.criteria_confirmed or not side.has_active_analysis:
        st.warning("Checks unavailable. Confirm criteria and inspect an active analysis.")
        return
    if not side.checks:
        st.text(f"{label} · No checks listed in this summary")
        return
    st.text(
        f"{label} · {sum(c.decision is None for c in side.checks)} without decisions · "
        f"{sum(bool(c.follow_up_count) for c in side.checks)} with follow-ups · "
        f"{sum(bool(c.report_issues) for c in side.checks)} with JUnit warnings"
    )
    for title, decided in (("Recorded decisions", True), ("Awaiting decisions", False)):
        _page(f"{label} · {title}", token, [
            f"{label} · {c.criterion_id} · {_check(c)}" for c in side.checks
            if (c.decision is not None) == decided
        ])


def render_handoff_files() -> None:
    _history_files()
    if not st.toggle(
        "Compare two review handoff files", key="compare_handoff_files",
        help="Use two exported JSON summaries. No local reviews are required.",
    ):
        return
    st.caption("Choose two review handoffs up to 1 MiB each. This view cannot import decisions.")
    uploads = [
        st.file_uploader(
            f"Review handoff {side}", type=["json"], max_upload_size=1,
            key=f"handoff_file_{side.lower()}",
        ) for side in ("A", "B")
    ]
    if any(f is None for f in uploads):
        return
    try:
        a, b = (file.getvalue() for file in uploads)
        result = compare_handoffs(a, b)
    except ValueError as error:
        st.warning(str(error))
        return
    st.caption(result.guidance)
    token = result.a_sha256 + result.b_sha256
    records = {r.review_id: r for r in result.records}
    ids = sorted(records, key=lambda k: list(_STATUS).index(records[k].status))
    st.text(" · ".join(
        f"{title} {count}" for status, title in _STATUS.items()
        if (count := sum(r.status == status for r in result.records))
    ))
    pairs = {}
    for first, second in result.build_pairs():
        source = records[first].a
        target = records[second].b
        pairs[first, second] = (
            f"{source.repository} #{source.pr_number} · A {first} "
            f"({(source.head_sha or 'unknown')[:10]}) · B {second} "
            f"({(target.head_sha or 'unknown')[:10]})"
        )
    selected = None
    if pairs:
        selected = st.selectbox(
            "Inspect builds for the same PR", list(pairs), index=None, format_func=pairs.get,
            placeholder="Optional · Choose one record from each file", key=f"file_pair_{token}",
        )
    try:
        if selected:
            pair = inspect_handoff_builds(a, b, *selected)
            raw = pair.export()
        else:
            raw = result.export()
    except ValueError as error:
        st.warning(str(error))
        return
    lease = st.session_state["file_comparison_lease"] = Event()
    if selected:
        st.caption(pair.guidance)
        if pair.scope_changes:
            st.text("Scope differs · " + ", ".join(f.replace("_", " ") for f in pair.scope_changes))
        pair_key = f"{token}_{list(pairs).index(selected)}"
        for name, side in (("A", pair.a), ("B", pair.b)):
            _build_checks(name, side, pair_key)
        st.download_button(
            "Download build inspection",
            _leased_download(lambda: raw, lease, "Inspection expired. Choose both builds again."),
            file_name="scopeproof-handoff-builds.json", mime="application/json",
            key=f"file_builds_{pair_key}", on_click="ignore",
        )
        return
    key = st.selectbox(
        "Review in file comparison", ids, format_func=lambda k: _label(records[k]),
        key=f"file_record_{token}",
    )
    _inspect(records[key], token)
    st.download_button(
        "Download file comparison",
        data=_leased_download(lambda: raw, lease, "Comparison expired. Choose both files again."),
        file_name="scopeproof-handoff-files.json", mime="application/json",
        key=f"file_diff_{token}", on_click="ignore",
        help="All selected records, file digests, PR IDs, reported decisions and issue counts.",
    )
