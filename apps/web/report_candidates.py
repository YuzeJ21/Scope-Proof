"""Local paths are shown only to the person inspecting this ZIP."""

import streamlit as st

from scopeproof_core.verification.report_candidates import ReportCandidates, ReportScan


def render_scan(
    scan: ReportScan, *, focus: str, key: str, label: str = "Inspect ZIP members for",
) -> str:
    st.caption(scan.guidance)

    def numbers(values: tuple[int, ...]) -> str:
        return ", ".join(map(str, values))

    if len(scan.checks) > 1 or any(
        not h.mapped or h.missing or h.skipped_only
        for c in scan.checks for h in (c.current, c.previous) if h
    ):
        rows = []
        for check in scan.checks:
            for role, hits in (("Current", check.current), ("Previous", check.previous)):
                if hits is None:
                    continue
                rows.append({
                    "Check": check.criterion_id, "Mapping": role,
                    "Tests": str(hits.mapped) if hits.mapped else "No mapping",
                    "ZIP members": numbers(hits.members), "Conflicts": numbers(hits.conflicts),
                    "Opposes original": numbers(hits.opposes_original),
                    "Failures": numbers(hits.failures), "Skip only": numbers(hits.skipped_only),
                    "Missing": numbers(hits.missing),
                    "Different mapping in members": numbers(hits.different_mapping_members),
                })
        st.dataframe(rows, hide_index=True)
    if len(scan.checks) > 1:
        st.caption(
            "Inspecting another requirement here leaves your current check and report "
            "selection unchanged. Blank cells mean no matches for that column."
        )
        ids = list(scan.details)
        focus = st.selectbox(
            label, ids, index=ids.index(focus), key=f"{key}_{scan.archive_sha256}_{focus}",
        )
    detail = scan.details[focus]
    check_hits = next(c for c in scan.checks if c.criterion_id == focus)
    for role, hits in (("Current", check_hits.current), ("Previous", check_hits.previous)):
        if hits and hits.opposes_original:
            st.warning(
                f"{focus} · {role} · ZIP and original file disagree at test positions "
                + numbers(hits.opposes_original) + ". Inspect both sources."
            )
    render_candidates(detail)
    return focus


def render_candidates(view: ReportCandidates) -> None:
    st.caption(view.guidance)
    st.text(f"{view.criterion_id} · ZIP SHA-256 {view.archive_sha256}")
    for label, conflicts in (
        ("Current", view.current_conflicts), ("Previous", view.previous_conflicts),
    ):
        if conflicts:
            st.warning(
                f"Candidate reports disagree · {label} test positions "
                + ", ".join(map(str, conflicts))
                + ". Check for different jobs, attempts and commits before using a result."
            )
    previous = any(row.previous is not None for row in view.reports)
    rows = []
    for entry in view.reports:
        checks = []
        if entry.same_bytes_as:
            checks.append(f"Same bytes as member {entry.same_bytes_as}")
        if entry.mapping_differs:
            checks.append("Different test mapping")
        if entry.check_warnings:
            checks.append("Inspect parser warnings or assertions")
        row = {
            "Member": str(entry.member), "ZIP report": entry.name,
            "Reported context": entry.context, "Check": " · ".join(checks),
        }
        for role, tests in (("Current", entry.current), ("Previous", entry.previous)):
            if role == "Previous" and not previous:
                continue
            for title, field in (
                ("failures", "failed"), ("skips", "skipped"), ("passes", "passed"),
            ):
                row[f"{role} {title}"] = (
                    ", ".join(map(str, getattr(tests, field))) if tests else "Excluded"
                )
        rows.append(row)
    st.dataframe(rows, hide_index=True)
    st.caption(
        "Blank cells mean no exact ID for that outcome. Renamed or pseudonymized tests can "
        "be absent. A JUnit file alone cannot identify a commit or a run."
    )
