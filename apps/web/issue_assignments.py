"""Inspect what a shared issue still needs outside one blank worksheet ZIP."""

from hashlib import sha256
from threading import Event

import streamlit as st

from apps.web.deferred_exports import DeferredExportUnavailable, _leased_download
from scopeproof_core.schemas.models import ReviewState
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.review_handoff import locked_review_handoff
from scopeproof_core.verification.issue_assignments import IssueAssignments


def _download(
    report: IssueAssignments, store: JsonReviewStore, expected: dict[str, str], pin: str,
) -> None:
    try:
        text = report.export() + "\n"
    except ValueError as error:
        st.warning(str(error))
        return
    expired = "Issue assignments expired. Reload the selection and original worksheets."

    def render() -> str:
        try:
            with locked_review_handoff(store, tuple(expected), expected=expected):
                return text
        except (OSError, ValueError):
            raise DeferredExportUnavailable(expired) from None

    lease = st.session_state["issue_assignment_lease"] = Event()
    st.download_button(
        "Download issue assignments", data=_leased_download(render, lease, expired),
        file_name="scopeproof-issue-assignments.json", mime="application/json",
        key=f"issue_assignment_summary_{pin}", on_click="ignore",
        help="Includes all groups, review IDs and statuses. Omits wording and observations.",
    )


def render_issue_assignments(
    report: IssueAssignments, store: JsonReviewStore, expected: dict[str, str],
    sources: dict[str, ReviewState], selection: str,
) -> tuple[tuple[str, str] | None, list[tuple[str, str]]]:
    if not report.issues:
        st.info("Select the PRs sharing a dated issue with a review from this ZIP.")
        return None, []
    st.caption(report.guidance)
    if report.excluded:
        st.text("Outside the shared issue groups · " + ", ".join(report.excluded))
    pin = sha256((selection + report.model_dump_json()).encode()).hexdigest()
    _download(report, store, expected, pin)
    if report.additional_sha256:
        for n, digest in enumerate((report.issued_sha256, *report.additional_sha256), 1):
            st.text(f"ZIP {n} · SHA-256 {digest}")
    if report.ci_inputs:
        for source in report.ci_inputs:
            if source.file_number is not None:
                status = f"Proposed file {source.file_number} · SHA-256 {source.proposed_sha256}"
                if source.reviewer_selected:
                    status += " · Reviewer selected"
            elif not source.planned_ci:
                status = "No CI planned"
            elif source.missing_originals:
                status = "Missing original CI"
            else:
                status = "No proposed report"
            st.text(
                f"ZIP {source.zip_number} · Sheet {source.sheet_number} · "
                f"{source.review_id} · {status}"
            )
        if any(group.same_build_conflict for group in report.shared_sources):
            st.warning(
                "Opposing results on the same build cite the same source. Check both reports "
                "before relying on either decision."
            )
        if any(group.cross_build_conflict for group in report.shared_sources):
            st.warning(
                "Opposing results across builds cite the same source. Recheck the original "
                "reports before relying on either decision."
            )
        if report.shared_sources:
            st.dataframe([{
                "Shared citation": i, "Kind": group.kind, "Sheet": use.sheet_number,
                "Input": use.role, "Report row": use.report_row,
                "Checks": ", ".join(use.criterion_ids),
                "Opposing on same build": ", ".join(use.same_build_opposed_criteria),
                "Opposing across builds": ", ".join(use.opposed_criteria),
            } for i, group in enumerate(report.shared_sources, 1) for use in group.uses],
                hide_index=True)
    groups = {f"{g.repository} #{g.issue_number}": g for g in report.issues}
    name = st.selectbox("Issue to reconcile", list(groups), key=f"assignment_group_{pin}")
    issue = groups[name]
    builds = {b.review_id: b for b in issue.builds}
    for b in issue.builds:
        st.text(
            f"PR #{b.pr_number} · {b.review_id} · {b.head_sha[:12]} · "
            f"Saved issue revision {b.issue_revision} · Source group {b.source_group}"
        )
    if issue.changed_contexts:
        st.warning(
            "Review changed assignments before preparing more checks for this issue · "
            + ", ".join(issue.changed_contexts)
        )
    wording = {
        (key, c.criterion_id): c.text for key in builds for c in sources[key].bundle.criteria
    }
    options = {}
    rows = []
    eligible = []
    for number, rule in enumerate(issue.rules, 1):
        for check in rule.checks:
            rid, cid = key = (check.review_id, check.criterion_id)
            label = f"Wording {number} · PR #{builds[rid].pr_number} · {rid} · {cid}"
            options[key] = f"{label} · {wording[key][:88]}"
            if check.can_assign:
                eligible.append(key)
            rows.append({
                "Wording": str(number), "PR": str(builds[rid].pr_number),
                "Review": rid, "Check": cid, "In this assignment": check.assignment,
                "ZIPs": ", ".join(map(str, check.zip_numbers)),
                "Response": check.response or "—", "Original check": check.current or "—",
                "Current decision": (
                    check.decision.value.replace("_", " ") if check.decision else "—"
                ),
                "CI follow-up": check.rerun.label() if check.rerun else "—",
                "Different definitions": rule.definitions_differ,
                "Different decisions": rule.decisions_differ,
                "No exact wording in": ", ".join(rule.missing_verbatim),
            })
    if any(len(c.zip_numbers) > 1 for rule in issue.rules for c in rule.checks):
        st.warning(
            "Multiple ZIPs ask for the same check. Inspect each assignment separately. "
            "No response is attributed to an overlapping check here."
        )
    st.dataframe(rows, hide_index=True)
    key = f"{pin}_{name}"
    target = st.selectbox(
        "Shared issue check to open", list(options), index=None, format_func=options.get,
        key=f"open_issue_row_{key}",
    )
    if target:
        st.text(wording[target])
        if st.button("Inspect saved issue check", key=f"inspect_issue_row_{key}_{target}"):
            return target, []
    if not eligible:
        st.caption("No additional checks available to assign for this issue.")
        return None, []
    scope = "all selected ZIPs" if report.additional_sha256 else "this ZIP"
    st.text(f"{len(eligible)} open checks outside {scope} available to assign")
    chosen = st.multiselect(
        "Unassigned checks to prepare", eligible, format_func=options.get,
        key=f"new_issue_checks_{key}",
        help="Prepare a separate blank ZIP. Other returns, CI reports and decisions stay separate.",
    )
    return None, chosen
