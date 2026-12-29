"""Local paths are shown only to the person inspecting this ZIP."""

import streamlit as st

from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
from scopeproof_core.schemas.models import ReviewState
from scopeproof_core.verification.archive_titles import archive_name_request, search_archive_titles
from scopeproof_core.verification.check_ideas import MAX_REPLY_BYTES
from scopeproof_core.verification.report_candidates import (
    ReportArchive,
    ReportCandidates,
    ReportScan,
)
from scopeproof_core.verification.rule_reports import RuleLookup, search_plan_titles
from scopeproof_core.verification.sheet_pack import SheetPlan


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


def search_member_titles(
    archive: ReportArchive, state: ReviewState, reviewer: str, selector: str,
    baseline_sha256: str | None,
) -> str | None:
    """A title match can only fill the ordinary member picker after a separate click."""
    if not reviewer.strip():
        st.caption("Enter a reviewer to search case names.")
        return None
    wording = {c.criterion_id: c.text for c in state.bundle.criteria}
    cid = st.selectbox(
        "Search titles for requirement", list(wording), index=None,
        format_func=lambda c: f"{c} · {wording[c][:88]}", key=f"{selector}_name_target",
    )
    if cid is None:
        return None
    key = f"{selector}_names_{cid}"
    st.text(wording[cid])
    term = reply = None
    try:
        if st.toggle("Suggest alternate names locally", key=f"{key}_suggest"):
            request = archive_name_request(archive, state, cid, reviewer, baseline_sha256)
            st.caption(
                "Inspect the wording before copying it to a trusted offline assistant with tools "
                "disabled. Skip sensitive content. ScopeProof sends nothing."
            )
            st.code(request.prompt(), language=None, wrap_lines=True)
            reply = st.text_area(
                "Suggested ZIP search names (JSON)", key=f"{key}_{request.context}",
                max_chars=MAX_REPLY_BYTES,
            )
        else:
            term = st.text_input(
                "Search ZIP titles for", max_chars=80, placeholder="idempotency_key",
                key=f"{key}_term",
            ).strip()
        if not reply and not term:
            return None
        result = search_archive_titles(
            archive, state, cid, reviewer, term=term, reply=reply,
            baseline_sha256=baseline_sha256,
        )
    except ValueError as error:
        st.warning(str(error))
        return None
    st.caption(result.guidance)
    if result.unreadable_members:
        st.text("Unsupported members · " + ", ".join(map(str, result.unreadable_members)))
    if not result.searches:
        st.caption("No suggestions. Try a manual name.")
    shown = set()
    for search in result.searches:
        st.text(search.term + (f" · {search.quote}" if search.quote else ""))
        if not search.matches:
            st.caption("No matching supported titles. A missed name does not rule out a test.")
        for hit in search.matches:
            name = archive.parsed[hit.member - 1][0]
            positions = ", ".join(map(str, hit.positions))
            st.text(
                f"Member {hit.member} · {name} · Cases {positions}"
                + (f" · Same bytes as member {hit.same_bytes_as}" if hit.same_bytes_as else "")
                + (" · Inspect report warnings" if hit.warnings else "")
            )
            if hit.member in shown:
                continue
            shown.add(hit.member)
            if st.button(
                f"Inspect JUnit member {hit.member}", key=f"{key}_inspect_{hit.member}",
                disabled=st.session_state.get(selector) == name,
            ):
                return name
    return None


def _pick_sentence(plan: SheetPlan, archive: ReportArchive, key: str) -> RuleLookup | None:
    index = search_plan_titles(plan, archive)
    st.caption(index.guidance)
    if index.unreadable_members:
        st.text("Unsupported members · " + ", ".join(map(str, index.unreadable_members)))
    if any(row.shared_members for row in index.sentences):
        st.warning("A title matches multiple checks. Verify each PR and mapping independently.")
    if any(row.opposing_members for row in index.sentences):
        st.warning("Some cases report opposing results. Inspect each original execution.")

    def numbers(values: tuple[int, ...]) -> str:
        return ", ".join(map(str, values))

    st.dataframe([{
        "Review": r.review_id, "Check": r.criterion_id, "Sentence": r.sentence,
        "Title members": numbers(r.members) or "No lead",
        "Shared title members": numbers(r.shared_members),
        "Opposing members": numbers(r.opposing_members),
    } for r in index.sentences], hide_index=True)
    labels = [
        f"{r.review_id} · {r.criterion_id} · {r.sentence} · {r.text[:96]}"
        for r in index.sentences
    ]
    pos = st.selectbox(
        "Planned sentence to inspect", range(len(labels)), index=None,
        format_func=labels.__getitem__, key=f"{key}_sentence_{archive.digest}",
    )
    if pos is None:
        return None
    row = index.sentences[pos]
    return index.lookup(archive, row.review_id, row.criterion_id, row.sentence)


def render_rule_reports(plan: SheetPlan, batch: str = "") -> None:
    key = f"rule_reports_{batch}_{plan.preview_sha256}"
    label = "Look for tests for this rule" if plan.rule else "Find tests for selected checks"
    if not st.toggle(label, key=key):
        return
    upload = st.file_uploader(
        "JUnit reports for this rule" if plan.rule else "JUnit ZIP for selected checks",
        type=["zip"], key=f"{key}_zip",
        max_upload_size=MAX_CI_ARTIFACT_BYTES // 2**20,
        help="Local inspection only. Use a report ZIP or pack loose XML with pack-junit-reports.",
    )
    if upload is None:
        return
    try:
        if plan.rule:
            lookup = RuleLookup.for_plan(plan, upload.getvalue())
        else:
            archive = ReportArchive.read(upload.getvalue())
            lookup = _pick_sentence(plan, archive, key)
            if lookup is None:
                return
            key += f"_{lookup.plan_position}"
    except ValueError as error:
        st.warning(str(error))
        return
    st.text(lookup.sentence)
    st.caption(
        "Shows titles sharing at least two distinct words with this sentence. "
        "Search another name to replace these leads. Clear it to restore them."
    )
    key += "_" + lookup.archive.digest
    term = reply = None
    try:
        if st.toggle("Suggest other test names locally", key=f"{key}_suggest"):
            request = lookup.request()
            st.caption(
                "Review the sentence before copying it to a trusted offline assistant with "
                "tools disabled. Skip sensitive wording. Nothing is sent by ScopeProof."
            )
            st.code(request.prompt(), language=None, wrap_lines=True)
            reply = st.text_area(
                "Suggested rule names (JSON)", key=f"{key}_reply", max_chars=MAX_REPLY_BYTES,
            ) or None
        else:
            term = st.text_input(
                "Search by test name", placeholder="export_rows", key=f"{key}_term", max_chars=80,
            ).strip() or None
        result = lookup.search(term=term, reply=reply)
    except ValueError as error:
        st.warning(str(error))
        return

    def numbers(values: tuple[int, ...]) -> str:
        return ", ".join(map(str, values))

    st.caption(f"{result.mode} · {result.guidance}")
    if result.unreadable_members:
        st.text("Unsupported members · " + numbers(result.unreadable_members))
    if not result.matches:
        st.info("No matching supported titles. Check other names and the original test reports.")
        return
    st.dataframe([{
        "Member": str(m.member), "Cases": numbers(m.positions),
        "Opposing results": numbers(m.opposing), "Failures": numbers(m.failures),
        "Skipped": numbers(m.skipped), "Zero assertions": numbers(m.zero_assertions),
        "Same bytes as": str(m.same_bytes_as or ""), "Check warnings": m.warnings,
    } for m in result.matches], hide_index=True)
    by_id = {m.member: m for m in result.matches}
    selected = st.selectbox("Inspect report member", list(by_id), index=None, key=f"{key}_member")
    if selected is not None:
        name, report = lookup.archive.parsed[selected - 1]
        st.text(f"{name} · SHA-256 {report.artifact_sha256}")
        for warning in report.warnings:
            st.text(warning)
        positions = set(by_id[selected].positions)
        for n, (case, status) in enumerate(report.outcomes.items(), 1):
            if n in positions:
                st.text(f"Case {n} · Reported {status} · {case}")
