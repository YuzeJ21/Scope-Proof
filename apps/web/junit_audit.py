"""Explicit whole-import withdrawal draft and inert recorded audit presentation."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256

import streamlit as st

from scopeproof_core.reviews.junit_audit import (
    ActiveJUnitResult,
    JUnitCaseReference,
    active_junit_results,
    cross_import_outcomes,
    effective_junit_mappings,
    junit_correction_fields,
    junit_import_status,
    junit_import_withdrawal_event,
    junit_mapping_correction_events,
    junit_withdrawal_fields,
    mixed_junit_labels,
    unassigned_junit_cases,
)
from scopeproof_core.schemas.models import (
    JUnitCaseResult,
    JUnitCaseStatus,
    JUnitCriterionMapping,
    JUnitEvidenceImport,
    ReviewBundle,
    ReviewState,
)
from scopeproof_core.storage.json_store import JsonReviewStore

_KEYS = ("junit_withdrawal_target", "junit_withdrawal_reviewer", "junit_withdrawal_reason")


def junit_case_title(case: JUnitCaseResult) -> str:
    """Disambiguate identical titles with the sanitized class, never as a mapping key."""
    return f"{case.class_name} · {case.test_name}" if case.class_name else case.test_name


def junit_case_label(case: JUnitCaseResult) -> str:
    caution = " · Reported zero assertions" if case.zero_assertions_reported else ""
    return f"{case.test_case_id} · {case.status.value}{caution} · {junit_case_title(case)}"


def junit_result_columns(case: JUnitCaseResult | JUnitCaseReference) -> dict[str, str]:
    result = {"Reported result": case.status.value}
    if case.zero_assertions_reported:
        result["Assertion check"] = "Reported zero assertions"
    return result


def junit_withdrawal_draft_pending() -> bool:
    return any(bool(st.session_state.get(key)) for key in _KEYS)


def clear_junit_withdrawal_draft() -> None:
    st.session_state.pop("junit_withdrawal_preview", None)
    for key in _KEYS:
        st.session_state[key] = None if key == _KEYS[0] else ""


def prepare_junit_withdrawal_context(state: ReviewState | None, criterion_id: str | None) -> None:
    context = (
        (JsonReviewStore.state_fingerprint(state), criterion_id) if state is not None else None
    )
    if st.session_state.get("junit_withdrawal_context") != context:
        clear_junit_withdrawal_draft()
        st.session_state["junit_withdrawal_context"] = context


def junit_result_counts(row: ActiveJUnitResult) -> dict[str, int | str]:
    counts: dict[str, int | str] = {
        "Failures": row.failures, "Errors": row.errors, "Skipped": row.skipped,
        "Passed": row.passed, "First case to inspect": row.first_issue,
    }
    if cases := row.zero_assertion_cases:
        counts["Assertion check"] = f"Zero assertions · {len(cases)} · First case {cases[0]}"
    elif row.unknown_zero_case:
        counts["Assertion check"] = "Report includes a zero-assertion pass · Case unknown"
    return counts


def render_mixed_junit_labels(
    cases: Iterable[JUnitCaseResult], mappings: list[JUnitCriterionMapping],
    *, import_id: str | None = None,
) -> None:
    groups = mixed_junit_labels(cases)
    if not groups:
        return
    links = {key: m.criterion_id for m in mappings for key in m.test_case_ids}
    st.warning(
        "Different results share the same displayed suite, class and test name. "
        "Check the original cases and configurations. A pass cannot clear another result."
    )
    st.dataframe([{
        "Repeated label group": number,
        "Case ID": case.test_case_id,
        **junit_result_columns(case),
        "Requirement" if import_id else "Draft requirement": links.get(
            case.test_case_id, "Unassigned",
        ),
        **({"Import ID": import_id} if import_id else {}),
    } for number, group in enumerate(groups, 1) for case in group], hide_index=True)


def render_cross_import_outcomes(
    bundle: ReviewBundle, *, proposed: JUnitEvidenceImport | None = None,
) -> None:
    groups = cross_import_outcomes(bundle, proposed=proposed)
    if not groups:
        return
    origin = "A proposed and a saved report" if proposed else "Active imports"
    st.warning(
        f"{origin} show different results for the same suite, class and test label. "
        "Check for separate configurations before treating them as retries. "
        "A pass cannot clear another reported result."
    )
    rows = []
    for number, group in enumerate(groups, 1):
        for item in group:
            draft = proposed is not None and item.import_id == proposed.import_id
            rows.append({
                "Comparison group" if proposed else "Cross-import group": number,
                **({"Draft comparison": "Proposed" if draft else "Saved"} if proposed else {}),
                "Import ID": "—" if draft else item.import_id, "Case ID": item.case_id,
                "Requirement": item.criterion_id or "Unassigned",
                **junit_result_columns(item),
            })
    st.dataframe(rows, hide_index=True)


def _inspect_saved_group(
    bundle: ReviewBundle, groups: tuple[ActiveJUnitResult, ...], context: tuple[str, str],
) -> None:
    key = sha256(json.dumps(context).encode()).hexdigest()
    labels = {
        i: f"Group {i} · {row.criterion_id or 'Unassigned'} · {row.import_id}"
        for i, row in enumerate(groups, 1)
    }
    selected = st.selectbox(
        "Inspect saved JUnit cases", list(labels), index=None,
        format_func=labels.__getitem__, key=f"saved_junit_group_{key}",
        placeholder="Choose a requirement and import, or inspect unassigned cases",
    )
    if selected is None:
        return
    row = groups[selected - 1]
    report = next(item for item in bundle.junit_evidence_imports if item.import_id == row.import_id)
    mappings = bundle.effective_junit_mappings[row.import_id]
    if row.criterion_id is None:
        cases = unassigned_junit_cases(report, mappings)
        st.caption("No active requirement assignment for these cases.")
    else:
        criterion = next(item for item in bundle.criteria if item.criterion_id == row.criterion_id)
        st.text(f"{row.criterion_id} · {criterion.text}")
        ids = set(next(m.test_case_ids for m in mappings if m.criterion_id == row.criterion_id))
        cases = [case for case in report.test_cases if case.test_case_id in ids]
    st.text(f"Imported {report.imported_at.isoformat()} · Artifact SHA-256 {row.artifact_sha256}")
    label = (
        "Only cases to inspect" if row.zero_assertion_cases else "Only failures, errors and skips"
    )
    if row.unknown_zero_case:
        st.caption("The report warning does not identify a case. Check the original XML.")
    elif (
        row.passed > len(row.zero_assertion_cases) and (row.first_issue or row.zero_assertion_cases)
        and st.checkbox(label, value=True, key=f"saved_junit_issues_{key}_{selected}")
    ):
        cases = [
            case for case in cases
            if case.status != JUnitCaseStatus.PASSED or case.zero_assertions_reported
        ]
    st.caption("Case IDs belong to this import only. Import time cannot establish execution time.")
    st.dataframe([{
        "Saved case ID": case.test_case_id, **junit_result_columns(case),
        "Suite": case.suite_name, "Class": case.class_name or "—", "Test name": case.test_name,
    } for case in cases], hide_index=True)


@dataclass(frozen=True)
class JUnitFollowUp:
    link: str
    summary: str


def render_saved_junit_results(
    bundle: ReviewBundle, *, context: tuple[str, str],
) -> JUnitFollowUp | None:
    """Keep report-level caveats separate from explicit assignments and gate decisions."""
    groups = active_junit_results(bundle)
    if not groups:
        return None
    active = {row.import_id for row in groups}
    mismatched = {row.import_id for row in groups if row.counts_differ}
    marked = sum(len(row.zero_assertion_cases) for row in groups)
    unknown = {row.import_id for row in groups if row.unknown_zero_case}
    failures = sum(row.failures for row in groups)
    errors = sum(row.errors for row in groups)
    skipped = sum(row.skipped for row in groups)
    with st.expander(
        f"Saved JUnit results · Failures {failures} · Errors {errors} · Skipped {skipped}",
        expanded=bool(failures or errors or skipped or mismatched or marked or unknown),
    ):
        st.caption(
            "Active imports and their latest assignments only. Each row belongs to one "
            "artifact. Unassigned results have no requirement link. These reports do not "
            "establish execution, change the gate or enter the CI fingerprints in a draft."
        )
        if mismatched:
            st.warning(
                "The declared totals differ from the individual case rows in the marked "
                "reports. These counts use the rows. Check the original XML for missing "
                "cases before relying on a pass."
            )
        if marked or unknown:
            st.warning(
                "A passing case reports zero assertions. Check the original test and how the "
                "runner counts assertions. Inspect the marked groups for case IDs when available."
            )
        st.text(f"Reviewed commit · {bundle.review.head_sha}")
        st.dataframe([{
            "Group": i, "Requirement": row.criterion_id or "Unassigned",
            **junit_result_counts(row),
            **({"Report check": "Counts differ" if row.import_id in mismatched else ""}
               if mismatched else {}),
            "Saved JUnit import": row.import_id, "Artifact SHA-256": row.artifact_sha256,
        } for i, row in enumerate(groups, 1)], hide_index=True)
        _inspect_saved_group(bundle, groups, context)
        render_cross_import_outcomes(bundle)
        mappings = bundle.effective_junit_mappings
        for report in bundle.junit_evidence_imports:
            if report.import_id in active:
                render_mixed_junit_labels(
                    report.test_cases, mappings[report.import_id], import_id=report.import_id,
                )
    unassigned = [row for row in groups if row.criterion_id is None and row.first_issue]
    unlinked = sum(len(row.zero_assertion_cases) for row in groups if row.criterion_id is None)
    if not (unassigned or mismatched or unlinked or unknown):
        return None
    details = []
    if mismatched:
        details.append(f"Active JUnit imports with inconsistent totals · {len(mismatched)}")
    if unassigned:
        details.append(
            f"Unassigned cases in active JUnit imports · "
            f"Failures {sum(row.failures for row in unassigned)} · "
            f"Errors {sum(row.errors for row in unassigned)} · "
            f"Skipped {sum(row.skipped for row in unassigned)}"
        )
    if unlinked:
        details.append(f"Unassigned passes reporting zero assertions · {unlinked}")
    if unknown:
        details.append(f"Reports with a zero-assertion warning but no case ID · {len(unknown)}")
    action = (
        "Check JUnit report counts" if mismatched or unknown else "Check unassigned JUnit results"
    )
    return JUnitFollowUp(f"[{action}](#final-review-acceptance)", ". ".join(details))


def render_junit_import_audit(bundle: ReviewBundle, import_id: str) -> None:
    st.caption("Import status")
    st.text(junit_import_status(bundle, import_id).title())
    corrections = junit_mapping_correction_events(bundle, import_id)
    if corrections:
        original = next(x for x in bundle.junit_evidence_imports if x.import_id == import_id)
        st.caption("Original mappings (retained)")
        for mapping in original.criterion_mappings:
            st.text(f"{mapping.criterion_id}: " + ", ".join(mapping.test_case_ids))
        st.caption("Current effective mappings")
        for mapping in effective_junit_mappings(bundle, import_id):
            st.text(f"{mapping.criterion_id}: " + ", ".join(mapping.test_case_ids))
        for event in corrections:
            for label, value in junit_correction_fields(event):
                st.caption(label)
                st.text(value)
    event = junit_import_withdrawal_event(bundle, import_id)
    if event is not None:
        st.caption("Retained original; withdrawn from current imported context.")
        for label, value in junit_withdrawal_fields(event):
            st.caption(label)
            st.text(value)


def render_junit_withdrawal(state: ReviewState, *, disabled: bool) -> dict[str, str] | None:
    """Return explicit request values; parent commits them under the store mutation lock."""
    with st.expander("Withdraw a saved JUnit import", expanded=False, key="junit_withdrawal_panel"):
        st.caption(
            "Whole-import withdrawal retains the original results and every criterion mapping. "
            "It changes no gate or reviewer decision, frees no history slot, and does not permit "
            "reimporting the same artifact. Attribution is asserted, not authenticated."
        )
        active = state.bundle.active_junit_import_ids if state.bundle is not None else []
        target = st.selectbox(
            "Active JUnit import",
            options=active,
            index=None,
            key="junit_withdrawal_target",
            placeholder="Choose one whole import",
        )
        if target is not None:
            item = next(
                item for item in state.bundle.junit_evidence_imports if item.import_id == target
            )
            st.caption("This whole-import action affects every mapped criterion")
            mappings = effective_junit_mappings(state.bundle, item.import_id)
            st.text(", ".join(mapping.criterion_id for mapping in mappings))
        reviewer = st.text_input("Withdrawal reviewer", key="junit_withdrawal_reviewer")
        reason = st.text_area("Withdrawal reason", key="junit_withdrawal_reason")
        if disabled:
            st.info("Clear other drafts and reopen a current saved review before withdrawal.")
        # An old click can arrive together with a target or attribution change.
        # Bind the request to the last enabled preview, including its owning review.
        context = st.session_state.get("junit_withdrawal_context")
        ready = bool(not disabled and context and target and reviewer.strip() and reason.strip())
        shown = st.session_state.pop("junit_withdrawal_preview", None)
        if ready:
            identity = json.dumps((context, target, reviewer, reason)).encode()
            preview = sha256(identity).hexdigest()
            st.session_state["junit_withdrawal_preview"] = preview
        clicked = st.button(
            "Withdraw selected JUnit import", key="withdraw_junit_import", disabled=not ready,
        )
        if clicked and ready:
            if shown != preview:
                st.warning("The selection changed. Check the withdrawal details and try again.")
                return None
            return dict(
                import_id=target,
                reviewer=reviewer,
                reason=reason,
                expected_state_fingerprint=context[0],
            )
    return None
