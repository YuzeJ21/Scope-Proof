"""Render one validated review bundle into consistent report formats."""

from __future__ import annotations

import csv
import html
import io
import json
import string
from collections import Counter

from scopeproof_core.gates.evaluator import unresolved_changed_file_paths
from scopeproof_core.gates.guidance import gate_guidance
from scopeproof_core.gates.validation import (
    validated_review_bundle,
    validated_review_state,
)
from scopeproof_core.presentation import (
    FINAL_ACCEPTANCE_BLOCKER_GUIDANCE,
    candidate_selection_text,
    comparison_candidate_label,
    criterion_coverage_rows,
    evidence_status_text,
    linked_verification_level,
    review_status_label,
    verification_level_label,
)
from scopeproof_core.reporting.references import (
    is_linkable_artifact_reference,
    render_artifact_reference_markdown,
)
from scopeproof_core.reviews.comparison import (
    CITED_LEVEL_GUIDE,
    GATE_REASON_COMPARISON_BOUNDARY,
    GATE_REASON_COMPARISON_UNAVAILABLE,
    EvidenceReference,
    ReviewComparison,
)
from scopeproof_core.reviews.decision_context_comparison import (
    DECISION_CONTEXT_COMPARISON_BOUNDARY,
    DecisionContextComparison,
)
from scopeproof_core.reviews.final_acceptance_comparison import (
    FINAL_ACCEPTANCE_COMPARISON_BOUNDARY,
    FinalAcceptanceComparison,
)
from scopeproof_core.reviews.junit_audit import (
    cross_import_outcomes,
    effective_junit_mappings,
    junit_correction_fields,
    junit_import_status,
    junit_import_withdrawal_event,
    junit_mapping_correction_events,
    junit_mapping_criterion_ids,
    junit_withdrawal_fields,
    mixed_junit_labels,
    unassigned_junit_cases,
)
from scopeproof_core.reviews.lifecycle import (
    FinalAcceptanceBlocker,
    ResolutionEventStatus,
    _validated_final_acceptance_blockers,
    below_required_manual_verification_ids,
    resolution_event_statuses,
)
from scopeproof_core.reviews.reference_audit import reference_status
from scopeproof_core.reviews.related_source import (
    AutomaticLineGaps,
    automatic_implementation_gaps,
    automatic_test_gaps,
    uncited_identifiers,
)
from scopeproof_core.reviews.resolution_history import (
    LEGACY_RUNTIME_LINK,
    RESOLUTION_HISTORY_BOUNDARY,
    RESOLUTION_HISTORY_EMPTY,
    acceptance_order_warning,
    current_recheck_warnings,
    resolution_history_rows,
)
from scopeproof_core.reviews.selected_reference_comparison import (
    SELECTED_REFERENCE_COMPARISON_BOUNDARY,
    SelectedReferenceComparison,
)
from scopeproof_core.reviews.selected_references import REVIEWER_SELECTED_REFERENCE_BOUNDARY
from scopeproof_core.schemas.models import (
    JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION,
    CriteriaSourceProvenance,
    CriterionRetrievalDiagnostic,
    EvidenceItem,
    EvidenceLevel,
    HumanDecision,
    JUnitCaseResult,
    JUnitCaseStatus,
    JUnitCriterionMapping,
    JUnitEvidenceImport,
    ReviewBundle,
    ReviewerSelectedReference,
    ReviewState,
)
from scopeproof_core.verification.plan import current_decision_cautions, verification_plans

ExportableReview = ReviewBundle | ReviewState

_REQUIREMENT_LEVEL_GUIDE = (
    f"{CITED_LEVEL_GUIDE} E3 requires recorded runtime verification. "
    "E4 requires explicit human acceptance for the reviewed commit."
)


def _criterion_levels(required: EvidenceLevel, candidate: EvidenceLevel) -> str:
    return f"Required evidence · {required.value} | Candidate level · {candidate.value}"


def _analysis_source_text(bundle: ReviewBundle) -> str:
    identity = bundle.review.analysis_source_identity
    return f"{identity.scheme}:{identity.sha256}" if identity else "Not captured"


_ENGINE_BOUNDARY = (
    "Analysis source records the observed core Python files, not dependencies, UI, "
    "or an execution attestation; validation uses the installed policy."
)

_MARKDOWN_PUNCTUATION = frozenset(set(string.punctuation) - {"&", ";"})
_SPREADSHEET_FORMULA_PREFIXES = frozenset(("=", "+", "-", "@", "\t", "\r"))
_RETRIEVAL_BOUNDARY = (
    "Search diagnostics explain retrieval; they are not evidence that the criterion "
    "is satisfied or missing from the repository."
)
_RETRIEVAL_FALLBACK = "Retrieval diagnostics were not recorded for this review."
_EXPORT_PROVENANCE_REQUIRED = "criteria source provenance is required for export"
_RESOLUTION_HISTORY_UNAVAILABLE = (
    "Full resolution history is unavailable for this analysis-only report."
)


def _escape_markdown_text(value: str) -> str:
    """Keep untrusted text readable without activating Markdown or raw HTML."""
    normalized = value.replace("\r", " ").replace("\n", " ")
    escaped = html.escape(normalized, quote=False)
    return "".join(
        f"\\{character}" if character in _MARKDOWN_PUNCTUATION else character
        for character in escaped
    )


def _render_markdown_code(value: str) -> str:
    """Render untrusted repository text as inert HTML code within Markdown."""
    normalized = value.replace("\r", " ").replace("\n", " ")
    return f"<code>{html.escape(normalized, quote=True)}</code>"


def _history_note_block(label: str, value: str) -> str | None:
    """Keep editable CI paragraphs intact when copying a recorded note from the report."""
    if label == "Reviewer note" and ("\n" in value or "\r" in value):
        return f"<pre><code>{html.escape(value)}</code></pre>"
    return None


def _resolution_history_markdown(state: ReviewState | None) -> list[str]:
    lines = ["## Resolution History", ""]
    if state is None:
        return [*lines, _RESOLUTION_HISTORY_UNAVAILABLE, ""]
    if not state.resolution_events:
        return [*lines, RESOLUTION_HISTORY_EMPTY, ""]
    lines.extend([
        RESOLUTION_HISTORY_BOUNDARY, "",
        f"Active criteria revision: {state.criteria_revision.number}", "",
    ])
    for position, _, fields in resolution_history_rows(state):
        lines.append(f"### Event {position}")
        lines.append("")
        for label, value in fields:
            if block := _history_note_block(label, value):
                lines.extend([f"- **{label}:**", "", block, ""])
            else:
                lines.append(f"- **{label}:** {_escape_markdown_text(value)}")
        lines.append("")
    return lines


def _current_decision_links(state: ReviewState | None) -> dict[str | None, str]:
    """Use only generated positions as anchors. Recorded IDs and notes stay inert."""
    if not state:
        return {}
    events = state.resolution_events
    statuses = resolution_event_statuses(events, state.criteria_revision.number)
    return {
        event.criterion_id: f' · <a href="#resolution-event-{i}">View event {i}</a>'
        for i, event in enumerate(events, 1) if statuses[i - 1] is ResolutionEventStatus.CURRENT
    }


def _resolution_history_html(state: ReviewState | None) -> list[str]:
    lines = ["<h2>Resolution History</h2>"]
    if state is None:
        return [*lines, f"<p>{_RESOLUTION_HISTORY_UNAVAILABLE}</p>"]
    if not state.resolution_events:
        return [*lines, f"<p>{RESOLUTION_HISTORY_EMPTY}</p>"]
    lines.extend([
        f"<p>{RESOLUTION_HISTORY_BOUNDARY}</p>",
        f"<p>Active criteria revision: {state.criteria_revision.number}</p>",
    ])
    for position, _, fields in resolution_history_rows(state):
        lines.append(f'<h3 id="resolution-event-{position}">Event {position}</h3><dl>')
        for label, value in fields:
            content = _history_note_block(label, value) or f"<code>{html.escape(value)}</code>"
            lines.append(f"<dt>{label}</dt><dd>{content}</dd>")
        lines.append("</dl>")
    return lines


def _csv_text(value: str) -> str:
    """Prevent spreadsheet software from interpreting exported text as a formula."""
    candidate = value.lstrip(" ")
    if candidate and candidate[0] in _SPREADSHEET_FORMULA_PREFIXES:
        return f"'{value}"
    return value


def _scope_summary(bundle: ReviewBundle) -> tuple[str, list[str], list[str]]:
    """Return auditable scope facts shared by the human-readable exports."""
    inventory = bundle.review.changed_file_inventory
    if inventory is None:
        return "unknown legacy inventory", [], []
    unresolved = unresolved_changed_file_paths(
        bundle.review, bundle.findings, bundle.evidence, bundle.file_scope_decisions
    )
    return "verified", sorted(item.path for item in inventory.files), sorted(unresolved or [])


def _validated_exportable(value: ExportableReview) -> ExportableReview:
    """Revalidate mutable model input before rendering an export artifact."""
    if isinstance(value, ReviewState):
        validated = ReviewState.model_validate(value.model_dump(mode="python"))
        if validated.review.criteria_source_provenance is None:
            raise ValueError(_EXPORT_PROVENANCE_REQUIRED)
        return validated_review_state(validated)
    validated = ReviewBundle.model_validate(value.model_dump(mode="python"))
    if validated.review.criteria_source_provenance is None:
        raise ValueError(_EXPORT_PROVENANCE_REQUIRED)
    return validated_review_bundle(validated)


def _bundle_and_state(value: ExportableReview) -> tuple[ReviewBundle, ReviewState | None]:
    value = _validated_exportable(value)
    if isinstance(value, ReviewState):
        if value.bundle is None:
            raise ValueError("A confirmed analysis is required before exporting a review state")
        return value.bundle, value
    return value, None


def _criteria_source_provenance(bundle: ReviewBundle) -> CriteriaSourceProvenance:
    """Return the provenance already required at the shared export boundary."""
    provenance = bundle.review.criteria_source_provenance
    if provenance is None:  # Defensive: callers should enter through _validated_exportable.
        raise ValueError(_EXPORT_PROVENANCE_REQUIRED)
    return provenance


def _final_acceptance_handoff(
    bundle: ReviewBundle, state: ReviewState | None,
) -> tuple[str, str, list[str]]:
    """Describe new acceptance on the validated snapshot used for a full report."""
    if state is None:
        return "Review status", "", []
    blockers = _validated_final_acceptance_blockers(state)
    already_recorded = FinalAcceptanceBlocker.ALREADY_RECORDED in blockers
    below_required = below_required_manual_verification_ids(bundle)
    reconfirmation_required = (
        "runtime_verification_reconfirmation_required" in bundle.gate.reason_codes
    )
    if already_recorded and not (below_required or reconfirmation_required):
        return "Review status", "", []
    if not blockers:
        return "Review status", "Final Acceptance Guidance", [
            "Record final acceptance after reviewing every criterion and its evidence.",
        ]
    messages = [
        FINAL_ACCEPTANCE_BLOCKER_GUIDANCE[blocker]
        for blocker in blockers
        if blocker not in {
            FinalAcceptanceBlocker.ALREADY_RECORDED,
            FinalAcceptanceBlocker.BELOW_REQUIRED_MANUAL_VERIFICATION,
        }
    ]
    if below_required:
        required = {
            item.criterion_id: item.required_evidence_level.value for item in bundle.criteria
        }
        recorded = {item.criterion_id: item.claimed_evidence_level for item in bundle.resolutions}
        for criterion_id in below_required:
            level = recorded[criterion_id]
            assert level is not None
            messages.append(
                f"{criterion_id} records {level.value} verification and requires "
                f"{required[criterion_id]}."
            )
        messages.append(
            "Before new final acceptance, record verification at the required level or "
            "record an explicit reviewer decision with the applicable rationale."
        )
    if already_recorded:
        messages.insert(0, "Revoke recorded final acceptance before replacing manual verification.")
        if reconfirmation_required:
            messages.append(
                FINAL_ACCEPTANCE_BLOCKER_GUIDANCE[FinalAcceptanceBlocker.UNLINKED_MANUAL_VERIFICATION]
            )
    heading = "Final Acceptance Guidance" if already_recorded else "Final Acceptance Prerequisites"
    status_label = (
        "Recorded review status"
        if below_required or (already_recorded and reconfirmation_required)
        else "Review status"
    )
    return status_label, heading, messages


def _provenance_timestamp(provenance: CriteriaSourceProvenance) -> str:
    return provenance.model_dump(mode="json")["confirmed_at"]


def _retrieval_outcome_label(diagnostic: CriterionRetrievalDiagnostic) -> str:
    return diagnostic.outcome.value.replace("_", " ").title()


def _retrieval_diagnostic_markdown(
    uncited: tuple[str, ...],
    code_gaps: AutomaticLineGaps,
    test_gaps: AutomaticLineGaps,
    diagnostic: CriterionRetrievalDiagnostic | None,
) -> list[str]:
    if diagnostic is None:
        return ["", "**How ScopeProof searched:**", _RETRIEVAL_FALLBACK]
    searched_paths = (
        ", ".join(_render_markdown_code(path) for path in diagnostic.searched_paths) or "None"
    )
    missing = ", ".join(_render_markdown_code(name) for name in uncited)
    code = ", ".join(_render_markdown_code(name) for name in code_gaps.absent)
    support = ", ".join(_render_markdown_code(name) for name in code_gaps.support_matches)
    code_comments = ", ".join(_render_markdown_code(name) for name in code_gaps.comments_only)
    absent = ", ".join(_render_markdown_code(name) for name in test_gaps.absent)
    comments = ", ".join(_render_markdown_code(name) for name in test_gaps.comments_only)
    return [
        "",
        "**How ScopeProof searched:**",
        f"- Outcome: {_retrieval_outcome_label(diagnostic)}",
        "- Searched terms: "
        + (", ".join(_render_markdown_code(term) for term in diagnostic.searched_terms) or "None"),
        "- Exact identifiers: "
        + (
            ", ".join(
                _render_markdown_code(identifier) for identifier in diagnostic.exact_identifiers
            )
            or "None"
        ),
        *([f"- Uncited in automatic candidate lines: {missing}"] if missing else []),
        *([f"- Check implementation outside support files · {support}"] if support else []),
        *([f"- Exact names absent from automatic implementation lines · {code}"] if code else []),
        *(
            [f"- Implementation matches only in comments · {code_comments}"]
            if code_comments else []
        ),
        *([f"- Exact names absent from automatic test lines · {absent}"] if absent else []),
        *(
            [f"- Test matches only in comments · {comments}"]
            if comments else []
        ),
        *(
            ["- Check test titles or disabled declarations · " + ", ".join(
                _render_markdown_code(name) for name in test_gaps.test_declarations
            )] if test_gaps.test_declarations else []
        ),
        f"- Searched paths: {searched_paths}",
        "- Searched evidence types: "
        + (
            ", ".join(
                _escape_markdown_text(item.value) for item in diagnostic.searched_evidence_types
            )
            or "None"
        ),
        (
            "- Counts: "
            f"{diagnostic.inspectable_line_count} inspectable lines; "
            f"{diagnostic.exact_identifier_match_line_count} exact-identifier matches; "
            f"{diagnostic.term_overlap_line_count} term-overlap lines; "
            f"{diagnostic.below_threshold_line_count} below threshold; "
            f"{diagnostic.accepted_candidate_count} accepted candidates."
        ),
        f"- Candidate selection: {candidate_selection_text(diagnostic)}",
        _RETRIEVAL_BOUNDARY,
    ]


def _retrieval_diagnostic_html(
    uncited: tuple[str, ...],
    code_gaps: AutomaticLineGaps,
    test_gaps: AutomaticLineGaps,
    criterion_id: str,
    diagnostic: CriterionRetrievalDiagnostic | None,
) -> str:
    heading = f"<h3>{html.escape(criterion_id)} — How ScopeProof searched</h3>"
    if diagnostic is None:
        return heading + f"<p>{html.escape(_RETRIEVAL_FALLBACK)}</p>"
    searched_paths = (
        ", ".join(f"<code>{html.escape(path)}</code>" for path in diagnostic.searched_paths)
        or "None"
    )
    searched_terms = (
        ", ".join(f"<code>{html.escape(term)}</code>" for term in diagnostic.searched_terms)
        or "None"
    )
    exact_identifiers = (
        ", ".join(
            f"<code>{html.escape(identifier)}</code>" for identifier in diagnostic.exact_identifiers
        )
        or "None"
    )
    evidence_types = (
        ", ".join(html.escape(item.value) for item in diagnostic.searched_evidence_types) or "None"
    )
    missing = ", ".join(f"<code>{html.escape(name)}</code>" for name in uncited)
    code = ", ".join(f"<code>{html.escape(name)}</code>" for name in code_gaps.absent)
    support = ", ".join(
        f"<code>{html.escape(name)}</code>" for name in code_gaps.support_matches
    )
    code_comments = ", ".join(
        f"<code>{html.escape(name)}</code>" for name in code_gaps.comments_only
    )
    absent = ", ".join(f"<code>{html.escape(name)}</code>" for name in test_gaps.absent)
    comments = ", ".join(
        f"<code>{html.escape(name)}</code>" for name in test_gaps.comments_only
    )
    return "".join(
        [
            heading,
            "<ul>",
            f"<li>Outcome: {html.escape(_retrieval_outcome_label(diagnostic))}</li>",
            f"<li>Searched terms: {searched_terms}</li>",
            f"<li>Exact identifiers: {exact_identifiers}</li>",
            f"<li>Uncited in automatic candidate lines: {missing}</li>" if missing else "",
            f"<li>Check implementation outside support files · {support}</li>" if support else "",
            f"<li>Exact names absent from automatic implementation lines · {code}</li>"
            if code else "",
            "<li>Implementation matches only in comments · "
            f"{code_comments}</li>"
            if code_comments else "",
            f"<li>Exact names absent from automatic test lines · {absent}</li>" if absent else "",
            f"<li>Test matches only in comments · {comments}</li>"
            if comments else "",
            "<li>Check test titles or disabled declarations · " + ", ".join(
                f"<code>{html.escape(name)}</code>" for name in test_gaps.test_declarations
            ) + "</li>" if test_gaps.test_declarations else "",
            f"<li>Searched paths: {searched_paths}</li>",
            f"<li>Searched evidence types: {evidence_types}</li>",
            "<li>Counts: "
            f"{diagnostic.inspectable_line_count} inspectable lines; "
            f"{diagnostic.exact_identifier_match_line_count} exact-identifier matches; "
            f"{diagnostic.term_overlap_line_count} term-overlap lines; "
            f"{diagnostic.below_threshold_line_count} below threshold; "
            f"{diagnostic.accepted_candidate_count} accepted candidates.</li>",
            f"<li>Candidate selection: {html.escape(candidate_selection_text(diagnostic))}</li>",
            "</ul>",
            f'<p class="note">{html.escape(_RETRIEVAL_BOUNDARY)}</p>',
        ]
    )


def _junit_mapping_cases(
    evidence_import: JUnitEvidenceImport, criterion_id: str, mappings
) -> list[JUnitCaseResult]:
    mapped_ids = {
        case_id
        for mapping in mappings
        if mapping.criterion_id == criterion_id
        for case_id in mapping.test_case_ids
    }
    return [item for item in evidence_import.test_cases if item.test_case_id in mapped_ids]


def _mapped_case_fields(case: JUnitCaseResult) -> tuple[str, ...]:
    fields = (case.test_case_id, case.status.value)
    if case.zero_assertions_reported:
        fields += ("Reported zero assertions",)
    fields += (case.suite_name,)
    if case.class_name:
        fields += (case.class_name,)
    return (*fields, case.test_name)


def _cross_import_lines(bundle: ReviewBundle) -> list[str]:
    groups = cross_import_outcomes(bundle)
    if not groups:
        return []
    return [
        "Different results across active JUnit imports",
        "Compare the original reports and configurations. Matching suite, class and test "
        "labels cannot establish retries. Each case ID belongs to its own import.",
        *(
            f"Group {i} · {row.import_id} · {row.case_id} · {row.status.value} · "
            f"{row.criterion_id or 'Unassigned'}"
            + (" · Reported zero assertions" if row.zero_assertions_reported else "")
            for i, group in enumerate(groups, 1) for row in group
        ),
    ]


def _mixed_label_lines(
    report: JUnitEvidenceImport, mappings: list[JUnitCriterionMapping], *, withdrawn: bool,
) -> list[str]:
    groups = mixed_junit_labels(report.test_cases)
    if not groups:
        return []
    links = {key: m.criterion_id for m in mappings for key in m.test_case_ids}
    title = (
        "Repeated labels at withdrawal" if withdrawn else "Repeated labels with different results"
    )
    return [
        f"{title} · Check the original cases. Matching names alone cannot establish retries.",
        *(
            f"Group {number} · {case.test_case_id} · {case.status.value} · "
            f"{links.get(case.test_case_id, 'Unassigned')}"
            + (" · Reported zero assertions" if case.zero_assertions_reported else "")
            for number, group in enumerate(groups, 1) for case in group
        ),
    ]


def _unassigned_junit_lines(
    report: JUnitEvidenceImport, mappings: list[JUnitCriterionMapping], *, withdrawn: bool,
) -> list[str]:
    """Expose gaps by stable case ID without introducing new test names into the handoff."""
    cases = unassigned_junit_cases(report, mappings)
    if not cases:
        return []
    counts = Counter(case.status for case in cases)
    label = "Unassigned at withdrawal" if withdrawn else "Unassigned cases"
    errors = counts[JUnitCaseStatus.ERROR]
    return [
        f"{label} · {counts[JUnitCaseStatus.PASSED]} passed · "
        f"{counts[JUnitCaseStatus.FAILURE]} failed · {errors} error{'' if errors == 1 else 's'} · "
        f"{counts[JUnitCaseStatus.SKIPPED]} skipped",
        *(f"{case.test_case_id} · {case.status.value}" for case in cases
          if case.status != JUnitCaseStatus.PASSED),
        *(f"{case.test_case_id} · passed · Reported zero assertions" for case in cases
          if case.zero_assertions_reported),
    ]


def _junit_import_markdown(bundle: ReviewBundle) -> list[str]:
    lines = [
        "## Imported External Test Results",
        "",
        JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION,
        "",
    ]
    if not bundle.junit_evidence_imports:
        return [*lines, "No external JUnit results were imported.", ""]
    if across := _cross_import_lines(bundle):
        lines.extend([f"### {across[0]}", "", across[1], ""])
        lines.extend("- " + _render_markdown_code(row) for row in across[2:])
        lines.append("")
    for evidence_import in bundle.junit_evidence_imports:
        corrections = junit_mapping_correction_events(bundle, evidence_import.import_id)
        lines.extend(
            [
                f"### Import {_render_markdown_code(evidence_import.import_id)}",
                "",
                "- Import status: " + _render_markdown_code(
                    junit_import_status(bundle, evidence_import.import_id).title(),
                ),
                f"- Artifact SHA-256: {_render_markdown_code(evidence_import.artifact_sha256)}",
                f"- Bound head: {_render_markdown_code(evidence_import.head_sha)}",
                f"- Asserted importer: {_render_markdown_code(evidence_import.imported_by)}",
                "- Computed totals: "
                f"{evidence_import.totals.total} total; "
                f"{evidence_import.totals.passed} passed; "
                f"{evidence_import.totals.failures} failed; "
                f"{evidence_import.totals.errors} errors; "
                f"{evidence_import.totals.skipped} skipped.",
                "- Original mappings (retained):" if corrections else "- Explicit mappings:",
            ]
        )
        cases_by_id = {item.test_case_id: item for item in evidence_import.test_cases}
        groups = [evidence_import.criterion_mappings]
        if corrections:
            groups.append(effective_junit_mappings(bundle, evidence_import.import_id))
        for index, mappings in enumerate(groups):
            if index:
                lines.append("- Current effective mappings:")
            render = _escape_markdown_text if corrections else _render_markdown_code
            for mapping in mappings:
                lines.append(f"  - Criterion {render(mapping.criterion_id)}")
                for case_id in mapping.test_case_ids:
                    case = cases_by_id[case_id]
                    lines.append(
                        "    - " + " · ".join(render(v) for v in _mapped_case_fields(case))
                    )
        for correction in corrections:
            lines.extend(f"- {label}: {_escape_markdown_text(value)}"
                         for label, value in junit_correction_fields(correction))
        event = junit_import_withdrawal_event(bundle, evidence_import.import_id)
        unassigned = _unassigned_junit_lines(
            evidence_import, groups[-1], withdrawn=event is not None,
        )
        mixed = _mixed_label_lines(evidence_import, groups[-1], withdrawn=event is not None)
        for section in (unassigned, mixed):
            for index, entry in enumerate(section):
                lines.append(("- " if not index else "  - ") + _render_markdown_code(entry))
        if event is not None:
            lines.extend(f"- {label}: {_escape_markdown_text(value)}"
                         for label, value in junit_withdrawal_fields(event))
        if evidence_import.parser_warnings:
            lines.append("- Parser warnings:")
            lines.extend(
                f"  - {_render_markdown_code(item)}" for item in evidence_import.parser_warnings
            )
        lines.append("- Limitations:")
        lines.extend(f"  - {_render_markdown_code(item)}" for item in evidence_import.limitations)
        lines.append("")
    return lines


def _junit_import_html(bundle: ReviewBundle) -> list[str]:
    lines = [
        "<h2>Imported external test results</h2>",
        f'<p class="note">{html.escape(JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION)}</p>',
    ]
    if not bundle.junit_evidence_imports:
        return [*lines, "<p>No external JUnit results were imported.</p>"]
    if across := _cross_import_lines(bundle):
        lines.extend([
            f"<h3>{html.escape(across[0])}</h3>", f"<p>{html.escape(across[1])}</p>", "<ul>",
        ])
        lines.extend(f"<li><code>{html.escape(row)}</code></li>" for row in across[2:])
        lines.append("</ul>")
    for evidence_import in bundle.junit_evidence_imports:
        corrections = junit_mapping_correction_events(bundle, evidence_import.import_id)
        cases_by_id = {item.test_case_id: item for item in evidence_import.test_cases}
        lines.extend(
            [
                f"<h3>Import <code>{html.escape(evidence_import.import_id)}</code></h3>",
                "<ul>",
                "<li>Import status: <code>"
                + junit_import_status(bundle, evidence_import.import_id).title() + "</code></li>",
                "<li>Artifact SHA-256: "
                f"<code>{html.escape(evidence_import.artifact_sha256)}</code></li>",
                f"<li>Bound head: <code>{html.escape(evidence_import.head_sha)}</code></li>",
                "<li>Asserted importer: "
                f"<code>{html.escape(evidence_import.imported_by)}</code></li>",
                "<li>Original mappings (retained):<ul>"
                if corrections else "<li>Explicit mappings:<ul>",
            ]
        )
        groups = [evidence_import.criterion_mappings]
        if corrections:
            groups.append(effective_junit_mappings(bundle, evidence_import.import_id))
        for index, mappings in enumerate(groups):
            if index:
                lines.append("<li>Current effective mappings:<ul>")
            for mapping in mappings:
                lines.append(f"<li>Criterion <code>{html.escape(mapping.criterion_id)}</code><ul>")
                for case_id in mapping.test_case_ids:
                    case = cases_by_id[case_id]
                    lines.append("<li>" + " · ".join(
                        f"<code>{html.escape(v)}</code>" for v in _mapped_case_fields(case)
                    ) + "</li>")
                lines.append("</ul></li>")
            lines.append("</ul></li>")
        for correction in corrections:
            lines.extend(f"<li>{label}: <code>{html.escape(value)}</code></li>"
                         for label, value in junit_correction_fields(correction))
        event = junit_import_withdrawal_event(bundle, evidence_import.import_id)
        unassigned = _unassigned_junit_lines(
            evidence_import, groups[-1], withdrawn=event is not None,
        )
        mixed = _mixed_label_lines(evidence_import, groups[-1], withdrawn=event is not None)
        for section in (unassigned, mixed):
            if not section:
                continue
            lines.append(f"<li>{html.escape(section[0])}")
            if len(section) > 1:
                lines.append("<ul>")
                lines.extend(f"<li><code>{html.escape(row)}</code></li>" for row in section[1:])
                lines.append("</ul>")
            lines.append("</li>")
        if event is not None:
            lines.extend(f"<li>{label}: <code>{html.escape(value)}</code></li>"
                         for label, value in junit_withdrawal_fields(event))
        if evidence_import.parser_warnings:
            lines.extend(
                [
                    "<li>Parser warnings:<ul>",
                    *[
                        f"<li><code>{html.escape(item)}</code></li>"
                        for item in evidence_import.parser_warnings
                    ],
                    "</ul></li>",
                ]
            )
        lines.extend(
            [
                "<li>Limitations:<ul>",
                *[
                    f"<li><code>{html.escape(item)}</code></li>"
                    for item in evidence_import.limitations
                ],
                "</ul></li>",
                "</ul>",
            ]
        )
    return lines


def _selected_reference_record_markdown(
    items: list[ReviewerSelectedReference], *, references=None, events=None
) -> list[str]:
    lines: list[str] = []
    for item in items:
        fields = {
            "Status": reference_status(references or items, events, item.reference_id).title()
            if events is not None
            else "Lifecycle context unavailable",
            "Reference ID": item.reference_id,
            "Review ID": item.review_id,
            "Repository / PR": f"{item.repository} / #{item.pr_number}",
            "Criterion / revision": f"{item.criterion_id} / {item.criteria_revision_number}",
            "Confirmed criteria digest": item.confirmed_criteria_sha256,
            "Criteria source": item.criteria_source_provenance.source_uri,
            "Criteria source provenance": item.criteria_source_provenance.model_dump_json(),
            "Head": item.head_sha,
            "Location": f"{item.file_path}:{item.line_number}",
            "Source scope": item.source_scope.value,
            "Static type / level": f"{item.evidence_type.value} / {item.evidence_level.value}",
            "Selected by": item.reviewer,
            "Selected at": item.selected_at.isoformat(),
            "Rationale": item.rationale,
            "Excerpt SHA256": item.excerpt_sha256,
        }
        lines.extend(
            f"- **{name}:** {_render_markdown_code(value)}" for name, value in fields.items()
        )
        lines.extend(
            [
                f"- **Source:** {render_artifact_reference_markdown(item.permalink)}",
                f"- **Exact source line:** {_render_markdown_code(item.excerpt)}",
                "",
            ]
        )
    return lines


def _reference_events_markdown(events) -> list[str]:
    if events is None:
        return ["Lifecycle context unavailable in this older comparison.", ""]
    lines = []
    for event in events:
        lines.extend(
            [
                f"### Audit event · {event.action.title()}",
                "",
                f"- **Event ID:** {_render_markdown_code(event.event_id)}",
                f"- **Reference ID:** {_render_markdown_code(event.reference_id)}",
                "- **Replacement ID:** "
                f"{_render_markdown_code(event.replacement_reference_id or '(none)')}",
                f"- **Asserted actor:** {_render_markdown_code(event.reviewer)}",
                f"- **Reason:** {_render_markdown_code(event.reason)}",
                f"- **Recorded at:** {_render_markdown_code(event.occurred_at.isoformat())}",
                "",
            ]
        )
    return lines


def _selected_reference_markdown(bundle: ReviewBundle) -> list[str]:
    if not bundle.reviewer_selected_references:
        return []
    return [
        "## Reviewer-selected references",
        "",
        REVIEWER_SELECTED_REFERENCE_BOUNDARY,
        "",
        f"Active references: {len(bundle.active_reviewer_selected_reference_ids)}",
        "",
        *_selected_reference_record_markdown(
            bundle.reviewer_selected_references, events=bundle.selected_reference_events
        ),
        *_reference_events_markdown(bundle.selected_reference_events),
    ]


def _selected_reference_comparison_markdown(
    context: SelectedReferenceComparison | None,
) -> list[str]:
    lines = [
        "## Reviewer-selected Reference Comparison",
        "",
        SELECTED_REFERENCE_COMPARISON_BOUNDARY,
        "",
    ]
    if context is None:
        return [*lines, "Selected-reference context was not included in this older comparison.", ""]
    counts = context.change_counts
    lines.extend(
        [
            f"- Identical record: {counts.identical_record}",
            f"- Only previous: {counts.only_previous}",
            f"- Only current: {counts.only_current}",
            "",
        ]
    )
    lines.extend(["Original-record presence counts do not imply the same active status.", ""])
    changed = context.lifecycle_changed_reference_ids
    if changed is not None:
        lines.extend([f"Lifecycle changes on shared original records: {len(changed)}", ""])
    if not context.previous and not context.current:
        lines.extend(["No selected references recorded in either analysis.", ""])
    for change in context.record_changes:
        lines.extend([f"### {change.kind.replace('_', ' ').title()}", ""])
        for side, label, reference in (
            ("previous", "Previous selected reference", change.previous),
            ("current", "Current selected reference", change.current),
        ):
            if reference is not None:
                lines.extend(
                    [
                        f"**{label}**",
                        "",
                        *_selected_reference_record_markdown(
                            [reference],
                            references=getattr(context, side),
                            events=getattr(context, f"{side}_reference_events"),
                        ),
                    ]
                )
    for side in ("previous", "current"):
        active = getattr(context, f"{side}_active_reference_ids")
        lines.extend(
            [
                f"### {side.title()} reference audit",
                "",
                f"Active references: {len(active)}"
                if active is not None
                else "Active references: unknown",
                "",
                *_reference_events_markdown(getattr(context, f"{side}_reference_events")),
            ]
        )
    return lines


def _selected_reference_html(bundle: ReviewBundle) -> list[str]:
    if not bundle.reviewer_selected_references:
        return []
    lines = [
        "<h2>Reviewer-selected references</h2>",
        f"<p>{html.escape(REVIEWER_SELECTED_REFERENCE_BOUNDARY)}</p>",
        f"<p>Active references: {len(bundle.active_reviewer_selected_reference_ids)}</p>",
    ]
    for item in bundle.reviewer_selected_references:
        fields = {
            "Status": reference_status(
                bundle.reviewer_selected_references,
                bundle.selected_reference_events,
                item.reference_id,
            ).title(),
            "Reference ID": item.reference_id,
            "Review ID": item.review_id,
            "Repository / PR": f"{item.repository} / #{item.pr_number}",
            "Criterion / revision": f"{item.criterion_id} / {item.criteria_revision_number}",
            "Confirmed criteria digest": item.confirmed_criteria_sha256,
            "Criteria source": item.criteria_source_provenance.source_uri,
            "Head": item.head_sha,
            "Location": f"{item.file_path}:{item.line_number}",
            "Source scope": item.source_scope.value,
            "Static type / level": f"{item.evidence_type.value} / {item.evidence_level.value}",
            "Selected by": item.reviewer,
            "Selected at": item.selected_at.isoformat(),
            "Rationale": item.rationale,
            "Excerpt SHA256": item.excerpt_sha256,
        }
        lines.append("<dl>")
        lines.extend(
            f"<dt>{html.escape(name)}</dt><dd><code>{html.escape(value)}</code></dd>"
            for name, value in fields.items()
        )
        lines.extend(
            [
                "</dl>",
                _render_artifact_reference_html(item.permalink),
                f"<pre><code>{html.escape(item.excerpt)}</code></pre>",
            ]
        )
    for event in bundle.selected_reference_events:
        lines.append(f"<h3>Audit event · {event.action.title()}</h3><dl>")
        for name, value in {
            "Event ID": event.event_id,
            "Reference ID": event.reference_id,
            "Replacement ID": event.replacement_reference_id or "(none)",
            "Asserted actor": event.reviewer,
            "Reason": event.reason,
            "Recorded at": event.occurred_at.isoformat(),
        }.items():
            lines.append(f"<dt>{html.escape(name)}</dt><dd><code>{html.escape(value)}</code></dd>")
        lines.append("</dl>")
    return lines


def export_json(bundle: ExportableReview) -> str:
    """Return canonical, diff-friendly JSON without adapter state or credentials."""
    payload = _validated_exportable(bundle).model_dump(mode="json")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _validated_comparison(comparison: ReviewComparison) -> ReviewComparison:
    """Revalidate mutable comparison input before rendering an export artifact."""

    return ReviewComparison.model_validate(
        comparison.model_dump(mode="python", exclude_computed_fields=True, warnings=False)
    )


def export_comparison_json(comparison: ReviewComparison) -> str:
    """Return canonical JSON for a validated re-review comparison."""

    payload = _validated_comparison(comparison).model_dump(mode="json")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _comparison_reference_markdown(
    label: str, reference: EvidenceReference, *, show_context: bool,
) -> list[str]:
    location = f"{_escape_markdown_text(reference.file_path)}:L{reference.line_start}"
    if is_linkable_artifact_reference(reference.permalink):
        destination = html.escape(reference.permalink, quote=True)
        rendered_location = f"[{location}](<{destination}>)"
    else:
        rendered_location = f"{location} — permalink: {_escape_markdown_text(reference.permalink)}"
    lines = [
        f"- **{label}:** {rendered_location}",
        f"  - {comparison_candidate_label(reference)}",
        f"  - Evidence ID: {_render_markdown_code(reference.evidence_id)}",
        f"  - Commit: {_render_markdown_code(reference.commit_sha)}",
    ]
    excerpt = reference.excerpt
    if excerpt != " ".join(excerpt.split()):
        lines.extend([
            "  - Excerpt", "", f"<pre><code>{html.escape(excerpt)}</code></pre>", "",
        ])
    else:
        lines.append(f"  - Excerpt: {_render_markdown_code(excerpt)}")
    if show_context:
        if reference.context_excerpt is None:
            lines.append("  - No surrounding context was recorded.")
        else:
            # Inline code folds whitespace and can hide an indentation-only change.
            context = html.escape(reference.context_excerpt)
            lines.extend([
                "  - Recorded source context", "", f"<pre><code>{context}</code></pre>", "",
            ])
    return lines


def _comparison_file_scope_markdown(comparison: ReviewComparison) -> list[str]:
    lines = [
        "## Changed-file Scope Comparison", "",
        "Inventory metadata does not establish file-content equality, source deletion, "
        "criterion satisfaction or acceptance. No prior scope decision is carried forward.", "",
    ]
    scope = comparison.file_scope
    if scope is None:
        return [*lines, "Scope context is unknown in this older comparison.", ""]
    changes = scope.inventory_changes
    if changes is None:
        lines.extend(["Inventory differences are unknown because an inventory is unavailable.", ""])
    elif not changes:
        lines.extend(["No recorded inventory metadata differences.", ""])
    for change in changes or []:
        lines.append(
            f"- {_render_markdown_code(change.path)}: "
            f"{_escape_markdown_text(change.kind.replace('_', ' '))}"
        )
        for label, item in (("Previous", change.previous), ("Current", change.current)):
            if item is not None:
                lines.append(
                    f"  - {label} status: {_render_markdown_code(item.status)}; "
                    f"previous path: {_render_markdown_code(item.previous_path or 'Not recorded')}"
                )
    lines.append("")
    for label, snapshot in (("Previous", scope.previous), ("Current", scope.current)):
        lines.extend([
            f"### {label} Scope", "",
            f"- Head: {_render_markdown_code(snapshot.head_sha)}",
            f"- Ingestion: {_render_markdown_code(snapshot.ingestion_state.value)}",
        ])
        if snapshot.inventory is None:
            lines.append("- Inventory: unknown")
        elif not snapshot.inventory.files:
            lines.append("- Known empty inventory")
        else:
            lines.append("- Known inspected inventory (recorded metadata only):")
            for item in snapshot.inventory.files:
                lines.append(
                    f"  - {_render_markdown_code(item.path)}; "
                    f"status: {_render_markdown_code(item.status)}; previous path: "
                    f"{_render_markdown_code(item.previous_path or 'Not recorded')}"
                )
        unresolved = snapshot.unresolved_paths
        lines.append(
            "- Unresolved inspected paths: " + (
                "unknown" if unresolved is None else
                ", ".join(_render_markdown_code(path) for path in unresolved) or "none"
            )
        )
        for path in snapshot.skipped_files:
            lines.append(f"- Skipped, uninspected path: {_render_markdown_code(path)}")
        for warning in snapshot.ingestion_warnings:
            lines.append(f"- Ingestion limitation: {_escape_markdown_text(warning)}")
        for decision in snapshot.latest_decisions:
            lines.extend([
                f"- Scope decision for {_render_markdown_code(decision.path)}: "
                f"{_render_markdown_code(decision.disposition)}",
                f"  - Reviewer: {_escape_markdown_text(decision.reviewer)}; "
                f"recorded: {_render_markdown_code(decision.timestamp.isoformat())}",
                f"  - Event: {_render_markdown_code(decision.event_id)}; "
                f"criteria revision: {decision.criteria_revision_number}",
                "  - Criterion: "
                f"{_render_markdown_code(decision.criterion_id or 'Not applicable')}",
                f"  - Explanation: {_escape_markdown_text(decision.note)}",
            ])
        lines.append("")
    needs_review = scope.previously_decided_paths_now_unresolved
    if needs_review:
        lines.extend([
            "Previously decided paths now unresolved: "
            + ", ".join(_render_markdown_code(path) for path in needs_review) + ".",
            "",
        ])
    lines.extend([
        "Unresolved inspected files need explicit current-head scope review. A within-criteria "
        "decision still needs a candidate citation. Skipped files remain uninspected; "
        "an empty unresolved list does not establish complete ingestion or acceptance.", "",
    ])
    return lines


def _decision_context_comparison_markdown(
    context: DecisionContextComparison | None,
) -> list[str]:
    lines = [
        "## Recorded decision and runtime context", "",
        DECISION_CONTEXT_COMPARISON_BOUNDARY, "",
        "Latest criterion decisions and retained runtime records only; review-level final "
        "acceptance and full decision-event history are outside this section.", "",
    ]
    if context is None:
        return [*lines, "Decision context was not included in this older comparison.", ""]
    changes = context.record_changes
    if not changes:
        lines.extend([
            "No criterion decisions or runtime observations recorded on either side.", "",
        ])
    else:
        lines.extend([
            "Changed recorded context: "
            f"{sum(row.kind == 'recorded_context_changed' for row in changes)}. "
            "These distinctions compare complete recorded facts, not behavior.", "",
        ])
    for change in changes:
        for note in change.context_differences():
            lines.append("- " + _render_markdown_code(f"{change.criterion_id} · {note}"))
    if lines[-1]:
        lines.append("")
    for side in ("previous", "current"):
        snapshot = getattr(context, side)
        provenance = snapshot.criteria_source_provenance
        lines.extend([
            f"### {side.title()} decision context", "",
            f"- Repository: {_render_markdown_code(snapshot.repository)}; PR #{snapshot.pr_number}",
            f"- Review ID: {_render_markdown_code(snapshot.review_id)}",
            f"- Head: {_render_markdown_code(snapshot.head_sha)}",
            f"- Criteria revision: {snapshot.criteria_revision_number}",
            f"- Recorded input origin: {_render_markdown_code(snapshot.input_origin.value)}",
            f"- Criteria source: {_render_markdown_code(provenance.source_uri)}",
            "- Criteria source revision: "
            f"{_render_markdown_code(provenance.source_revision or 'Not recorded')}",
            f"- Source-text digest: {_render_markdown_code(provenance.source_text_sha256)}",
            "- Normalized criteria digest: "
            f"{_render_markdown_code(provenance.normalized_criteria_sha256)}",
            f"- Criteria confirmed by: {_escape_markdown_text(provenance.confirmed_by)}",
            "- Criteria confirmed at: "
            f"{_render_markdown_code(provenance.confirmed_at.isoformat())}",
            "",
        ])
        for change in changes:
            row = getattr(change, side)
            if row is None:
                continue
            lines.extend([
                f"#### {_escape_markdown_text(row.criterion_id)}", "",
                f"- Record distinction: {change.kind.replace('_', ' ')}",
            ])
            resolution = row.resolution
            if resolution is None:
                lines.append("- No criterion decision recorded in this snapshot.")
            else:
                level = (
                    resolution.claimed_evidence_level.value
                    if resolution.claimed_evidence_level else "Not claimed"
                )
                reference = (
                    render_artifact_reference_markdown(resolution.evidence_url)
                    if resolution.evidence_url else "Not recorded"
                )
                lines.extend([
                    f"- Recorded decision: {_render_markdown_code(resolution.decision.value)}",
                    f"- Decision note: {_escape_markdown_text(resolution.comment)}",
                    f"- Asserted decision reviewer: {_escape_markdown_text(resolution.reviewer)}",
                    "- Decision recorded at: "
                    f"{_render_markdown_code(resolution.timestamp.isoformat())}",
                    f"- Claimed decision evidence level: {_render_markdown_code(level)}",
                    f"- Decision evidence reference: {reference}",
                    "- Decision runtime ID: "
                    f"{_render_markdown_code(resolution.observation_id or 'Not recorded')}",
                ])
            link = {
                "linked": "Explicit runtime ID link",
                "legacy_unlinked": "Legacy unlinked; relationship to an observation unknown",
                "no_link": "No explicit runtime ID link",
            }[row.runtime_link_status]
            lines.extend([f"- Runtime relationship: {link}", ""])
            if not row.runtime_evidence:
                lines.extend(["No runtime observations recorded for this criterion.", ""])
            for item in row.runtime_evidence:
                pr_number = str(item.pr_number) if item.pr_number else "Not recorded"
                lines.extend([
                    "**Retained recorded runtime observation**", "",
                    "- Runtime ID: "
                    f"{_render_markdown_code(item.runtime_evidence_id or 'Legacy unlinked')}",
                    "- Bound repository: "
                    f"{_render_markdown_code(item.repository or 'Not recorded')}",
                    f"- Bound PR: {_render_markdown_code(pr_number)}",
                    f"- Bound head: {_render_markdown_code(item.head_sha or 'Not recorded')}",
                    "- Artifact reference: "
                    f"{render_artifact_reference_markdown(item.artifact_reference)}",
                    f"- Recorded scenario: {_escape_markdown_text(item.scenario)}",
                    f"- Recorded environment: {_escape_markdown_text(item.environment)}",
                    f"- Recorded result: {_escape_markdown_text(item.result)}",
                    f"- Asserted observation reviewer: {_escape_markdown_text(item.reviewer)}",
                    "- Recorded evidence level: "
                    f"{_render_markdown_code(item.evidence_level.value)}",
                    "- Observation recorded at: "
                    f"{_render_markdown_code(item.timestamp.isoformat())}",
                    "- Recorded limitations:",
                ])
                lines.extend(
                    [f"  - {_escape_markdown_text(value)}" for value in item.limitations]
                    or ["  - None recorded (not a completeness claim)."]
                )
                lines.append("")
    return lines


def _final_acceptance_comparison_markdown(
    context: FinalAcceptanceComparison | None,
) -> list[str]:
    lines = ["## Recorded final acceptance", "", FINAL_ACCEPTANCE_COMPARISON_BOUNDARY, ""]
    if context is None:
        return [*lines, "Recorded final acceptance was not included in this older comparison.", ""]
    lines.extend([
        f"Recorded value changed: {'Yes' if context.recorded_value_changed else 'No'}", "",
        "Event attribution, actor, timestamp, rationale and event association are unavailable "
        "in analysis snapshots. No does not establish revocation or that acceptance never "
        "happened.",
        "",
    ])
    for side in ("previous", "current"):
        snapshot = getattr(context, side)
        value = "Yes" if snapshot.recorded_final_acceptance else "No"
        lines.extend([
            f"### {side.title()} recorded final acceptance", "",
            f"Recorded final acceptance: {value}", "",
            f"- Repository: {_render_markdown_code(snapshot.repository)}; PR #{snapshot.pr_number}",
            f"- Review ID: {_render_markdown_code(snapshot.review_id)}",
            f"- Head: {_render_markdown_code(snapshot.head_sha)}",
            f"- Criteria revision: {snapshot.criteria_revision_number}",
            f"- Recorded input origin: {_render_markdown_code(snapshot.input_origin.value)}",
            "- Normalized criteria digest: "
            f"{_render_markdown_code(snapshot.normalized_criteria_sha256)}",
            "- Criterion IDs: " + ", ".join(
                _render_markdown_code(item) for item in snapshot.criterion_ids
            ),
            "",
        ])
    return lines


def export_comparison_markdown(comparison: ReviewComparison) -> str:
    """Render an inspectable, evidence-bound re-review comparison."""

    comparison = _validated_comparison(comparison)
    counts = comparison.evidence_change_counts
    scope = comparison.file_scope
    base_notice = []
    if scope and scope.base_changed:
        base_notice = [
            "**PR base changed.** Recheck the diff and prior decisions against the current base.",
            f"**Previous base** {_render_markdown_code(scope.previous.base_sha)}",
            f"**Current base** {_render_markdown_code(scope.current.base_sha)}",
            "",
        ]
    lines = [
        "# ScopeProof Re-review Comparison",
        "",
        *base_notice,
        f"**Previous head:** {_render_markdown_code(comparison.previous_head_sha)}",
        f"**Current head:** {_render_markdown_code(comparison.current_head_sha)}",
        f"**Previous review status:** {_render_markdown_code(comparison.previous_gate.value)}",
        f"**Current review status:** {_render_markdown_code(comparison.current_gate.value)}",
        "",
        (
            "> ScopeProof compares auditable candidate references. Candidate comparison does not "
            "prove criterion satisfaction. "
            "Recorded reviewer-selected context is compared separately when available."
        ),
        "",
        "## Gate Reasons",
        "",
    ]
    reasons = comparison.gate_reason_comparison
    if reasons is None:
        lines.append(GATE_REASON_COMPARISON_UNAVAILABLE)
    else:
        lines.extend([GATE_REASON_COMPARISON_BOUNDARY, ""])
        for label, codes in reasons.reason_groups():
            values = ", ".join(_render_markdown_code(code) for code in codes) or "None"
            lines.append(f"- **{label}:** {values}")
    lines.extend([
        "",
        "## Evidence Change Counts",
        "",
        f"- Modified: {counts.modified}",
        f"- Relocated: {counts.relocated}",
        f"- Added: {counts.added}",
        f"- Removed: {counts.removed}",
        f"- Unchanged: {counts.unchanged}",
        "",
    ])
    if levels := comparison.cited_level_changes():
        lines.extend(
            f"- {_escape_markdown_text(cid)} · Cited static evidence · {delta}"
            for cid, delta in levels.items()
        )
        lines.extend(["", CITED_LEVEL_GUIDE, ""])
    lines.extend(_comparison_file_scope_markdown(comparison))
    lines.extend(_selected_reference_comparison_markdown(comparison.selected_reference_comparison))
    lines.extend(_decision_context_comparison_markdown(comparison.decision_context_comparison))
    lines.extend(_final_acceptance_comparison_markdown(comparison.final_acceptance_comparison))
    lines.extend(["## Evidence Changes", ""])
    for change in comparison.evidence_changes:
        kind = change.kind.value.replace("_", " ").title()
        lines.extend(
            [
                f"### {_escape_markdown_text(change.criterion_id)} — {kind}",
                "",
                f"**Reason:** {_escape_markdown_text(change.reason)}",
            ]
        )
        citation_change = change.finding_citation_change(comparison.file_scope)
        if citation_change:
            lines.append(f"- {citation_change}.")
        for label, candidate in (
            ("Previous candidate", change.previous), ("Current candidate", change.current),
        ):
            if candidate is not None:
                lines.extend(_comparison_reference_markdown(
                    label, candidate, show_context=change.context_changed,
                ))
        if change.kind.value != "unchanged" or citation_change:
            lines.append("- Review the current evidence before recording a new decision.")
        lines.append("")

    lines.extend(
        [
            "## Imported External Test Result Changes",
            "",
            JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION,
            "",
        ]
    )
    if summary := comparison.junit_count_warning_summary():
        lines.extend([f"**{summary}**", ""])
    if not comparison.junit_import_changes:
        lines.extend(["No imported JUnit context was present in either review.", ""])
    for change in comparison.junit_import_changes:
        lines.extend(
            [
                "### "
                f"{_render_markdown_code(change.artifact_sha256)} — "
                f"{_escape_markdown_text(change.kind.value.replace('_', ' ').title())}",
                "",
            ]
        )
        if details := change.result_comparison_lines():
            lines.extend([f"**{details[0]}**", ""])
            lines.extend(f"- {detail}" for detail in details[1:])
            lines.append("")
        transitions = change.active_mapping_changes()
        if transitions is None:
            lines.extend(["Cannot compare active mappings without import status.", ""])
        elif transitions:
            lines.extend(["**Active JUnit mapping changes · Previous → Current**", ""])
            for transition in transitions:
                lines.append(
                    f"- {_render_markdown_code(transition.previous)} → "
                    f"{_render_markdown_code(transition.current)} · "
                    + ", ".join(_render_markdown_code(case) for case in transition.case_ids)
                    + f" · {transition.result_label()}"
                )
            lines.append("")
        for label, reference in (
            ("Previous import", change.previous),
            ("Current import", change.current),
        ):
            if reference is None:
                continue
            lines.extend(
                [
                    f"- **{label}:** {_render_markdown_code(reference.import_id)}",
                    f"  - Bound head: {_render_markdown_code(reference.head_sha)}",
                    "  - Sanitized context digest: "
                    f"{_render_markdown_code(reference.context_sha256)}",
                    f"  - Asserted importer: {_render_markdown_code(reference.asserted_importer)}",
                ]
            )
            status = reference.status.title() if reference.status else "Status unavailable"
            lines.append(f"  - Import status: {_render_markdown_code(status)}")
            lines.extend(f"  - {label}" for label in reference.parser_warning_labels())
            if reference.withdrawal_event is not None:
                lines.extend(
                    f"  - {field}: {_escape_markdown_text(value)}"
                    for field, value in junit_withdrawal_fields(reference.withdrawal_event)
                )
            for correction in reference.mapping_correction_events:
                lines.extend(f"  - {field}: {_escape_markdown_text(value)}"
                             for field, value in junit_correction_fields(correction))
            if reference.mapping_correction_events:
                lines.append("  - Original mappings (retained):")
                for mapping in reference.original_mappings or []:
                    lines.append("    - " + _escape_markdown_text(mapping.criterion_id) + ": "
                                 + ", ".join(_escape_markdown_text(x)
                                             for x in mapping.test_case_ids))
                lines.append("  - Current effective mappings:")
            else:
                lines.append("  - Explicit mappings:")
            for mapping in reference.mappings:
                lines.append(
                    f"    - {_render_markdown_code(mapping.criterion_id)}: "
                    + ", ".join(_render_markdown_code(case_id) for case_id in mapping.test_case_ids)
                )
        lines.append("")

    if comparison.changed_finding_statuses:
        lines.extend(["## Changed Criterion Findings", ""])
        for change in comparison.changed_finding_statuses:
            previous = change.previous_status.value if change.previous_status else "none"
            current = change.current_status.value if change.current_status else "none"
            lines.append(
                f"- {_escape_markdown_text(change.criterion_id)}: "
                f"{_render_markdown_code(previous)} → {_render_markdown_code(current)}"
            )
        lines.append("")
    if comparison.changed_human_resolutions:
        lines.extend(["## Changed Reviewer Decisions", ""])
        for change in comparison.changed_human_resolutions:
            previous = change.previous_decision.value if change.previous_decision else "none"
            current = change.current_decision.value if change.current_decision else "none"
            lines.append(
                f"- {_escape_markdown_text(change.criterion_id)}: "
                f"{_render_markdown_code(previous)} → {_render_markdown_code(current)}"
            )
        lines.append("")
    rechecks = comparison.decision_recheck_reasons()
    if rechecks:
        lines.extend(["## Prior Decisions Requiring Review", ""])
        junit_links = comparison.junit_link_summaries()
        scope = comparison.file_scope
        file_links = scope.changed_criterion_links() if scope else {}
        for cid, labels in rechecks.items():
            reasons = labels + junit_links.get(cid, ())
            lines.append(f"- {_escape_markdown_text(cid)} · {' · '.join(reasons)}")
            for label, paths in file_links.get(cid, {}).items():
                lines.append(f"  - {label} · " + ", ".join(map(_render_markdown_code, paths)))
        lines.append("")
    if comparison.reference_recheck_ids():
        lines.extend([
            "Check the original selection and audit history in **Reviewer-selected Reference "
            "Comparison**. These references provide context. The recorded gate and decisions "
            "are unchanged.", "",
        ])
    if comparison.runtime_recheck_ids() or comparison.decision_reference_recheck_ids():
        lines.extend([
            "Check the observations and decision links in **Recorded decision and runtime "
            "context**. A change there leaves recorded decisions and gates unchanged.", "",
        ])
    if comparison.criteria_requiring_decision_review:
        lines.extend([
            "ScopeProof does not carry a prior decision forward automatically. Review "
            "the current evidence and imported context, then record a new decision.", "",
        ])
    lines.extend(
        [
            "## Comparison Boundary",
            "",
            (
                "This report describes deterministic automatic candidate changes and separate "
                "recorded selected-reference context when available. It does not carry forward "
                "a prior human decision or replace review of the current head."
            ),
            "",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def export_markdown(bundle: ExportableReview) -> str:
    """Return a PR-comment-friendly report with evidence and limitations."""
    return _review_markdown(bundle, historical=False)


def _review_markdown(bundle: ExportableReview, *, historical: bool) -> str:
    bundle, state = _bundle_and_state(bundle)
    plans = {} if historical else verification_plans(bundle)
    marked = {} if historical else current_decision_cautions(bundle)
    provenance = _criteria_source_provenance(bundle)
    finding_by_id = {finding.criterion_id: finding for finding in bundle.findings}
    resolution_by_id = {resolution.criterion_id: resolution for resolution in bundle.resolutions}
    linked_runtime_ids = {
        resolution.runtime_evidence_id
        for resolution in bundle.resolutions
        if resolution.decision is HumanDecision.MANUALLY_VERIFIED
        and resolution.runtime_evidence_id is not None
    }
    evidence_by_id = {item.evidence_id: item for item in bundle.evidence}
    diagnostic_by_id = {
        diagnostic.criterion_id: diagnostic for diagnostic in bundle.retrieval_diagnostics
    }
    review_status = review_status_label(bundle.gate.verdict)
    revision = state.criteria_revision.number if state else bundle.criteria_revision_number
    status_label, acceptance_heading, acceptance_messages = _final_acceptance_handoff(bundle, state)
    coverage_by_id = {row.criterion_id: row for row in criterion_coverage_rows(bundle)}
    review_created_at = bundle.review.model_dump(mode="json")["created_at"]
    if historical:
        title = "## Historical acceptance-review details"
        status_label = "Historical review status (installed policy)"
        action_label = "Recorded recommendation"
        unlinked_label = "Not linked to a manual resolution in this revision"
    else:
        title = "# ScopeProof Acceptance Review"
        action_label = "Recommended action"
        unlinked_label = "Not linked to a current manual resolution"
    lines = [
        title,
        "",
        f"**{status_label}:** {review_status}",
        *(
            [f"**Recorded final acceptance:** {'Yes' if bundle.review.final_acceptance else 'No'}"]
            if state is not None
            else []
        ),
        *([_escape_markdown_text(warning)] if (warning := acceptance_order_warning(state)) else []),
        *(_escape_markdown_text(note) for note in current_recheck_warnings(
            None if historical else state,
        )),
        f"**Review ID:** {_render_markdown_code(bundle.review.review_id)}",
        f"**Repository:** {_render_markdown_code(bundle.review.repository)}",
        "**Repository visibility:** "
        f"{_render_markdown_code(bundle.review.repository_visibility.value)}",
        f"**Pull request:** #{bundle.review.pr_number}",
        f"**Base SHA:** {_render_markdown_code(bundle.review.base_sha)}",
        f"**Head SHA:** {_render_markdown_code(bundle.review.head_sha)}",
        f"**Review created:** {_render_markdown_code(review_created_at)}",
        f"**Tool version:** {_render_markdown_code(bundle.review.tool_version)}",
        f"**Ruleset:** {_render_markdown_code(bundle.review.ruleset_version)}",
        f"**Analysis core source:** {_render_markdown_code(_analysis_source_text(bundle))}",
        _ENGINE_BOUNDARY,
        f"**Ingestion state:** {_render_markdown_code(bundle.review.ingestion_state.value)}",
        f"**Observed CI:** {bundle.review.ci_observation.state.value}",
        f"**Observed CI reason:** {_escape_markdown_text(bundle.review.ci_observation.reason)}",
        "**Observed CI check runs:** "
        f"{bundle.review.ci_observation.total_check_runs} total; "
        f"{bundle.review.ci_observation.successful_check_runs} successful; "
        f"{bundle.review.ci_observation.pending_check_runs} pending; "
        f"{bundle.review.ci_observation.failing_check_runs} failing; "
        f"{bundle.review.ci_observation.neutral_check_runs} neutral; "
        f"{bundle.review.ci_observation.skipped_check_runs} skipped; "
        f"{bundle.review.ci_observation.concrete_legacy_status_count} concrete legacy statuses.",
        "**CI collection completeness:** "
        f"{'complete' if bundle.review.ci_observation.collection_complete else 'incomplete'}",
        *(
            [
                "**CI collection diagnostics:**",
                *[
                    f"  - {_escape_markdown_text(note)}"
                    for note in bundle.review.ci_observation.collection_notes
                ],
            ]
            if bundle.review.ci_observation.collection_notes
            else []
        ),
        *(
            [
                "**Skipped CI checks:** "
                + ", ".join(
                    _escape_markdown_text(name)
                    for name in bundle.review.ci_observation.skipped_check_names
                )
            ]
            if bundle.review.ci_observation.skipped_check_names
            else []
        ),
        f"**Criteria revision: {revision}**",
        "",
        (
            "> ScopeProof surfaces auditable candidate evidence. "
            "It does not replace QA or prove correctness."
        ),
        "",
        "## Criteria Source",
        "",
        "| Field | Confirmed snapshot |",
        "|---|---|",
        f"| Source reference | {_escape_markdown_text(provenance.source_uri)} |",
        "| Revision | "
        + (
            _escape_markdown_text(provenance.source_revision)
            if provenance.source_revision is not None
            else "Not supplied"
        )
        + " |",
        f"| Source-text SHA-256 | {_render_markdown_code(provenance.source_text_sha256)} |",
        "| Normalized-criteria SHA-256 | "
        f"{_render_markdown_code(provenance.normalized_criteria_sha256)} |",
        f"| Confirmed by | {_escape_markdown_text(provenance.confirmed_by)} |",
        f"| Confirmed at (UTC) | {_render_markdown_code(_provenance_timestamp(provenance))} |",
        "",
        *(
            [
                "## Research Boundary",
                "",
                f"**Case ID:** {_render_markdown_code(bundle.research_context.case_id)}",
                "**Classification:** public engineering research",
                "**Stage 1 credit:** 0 (permanently excluded)",
                _escape_markdown_text(bundle.research_context.boundary_note),
                "",
            ]
            if bundle.research_context is not None
            else []
        ),
        *(
            [
                "## Ingestion Limitations",
                "",
                *[
                    f"- {_render_markdown_code(warning)}"
                    for warning in bundle.review.ingestion_warnings
                ],
                *(
                    [
                        "",
                        "**Skipped changed files (not inspected):**",
                        *[
                            f"- {_render_markdown_code(path)}"
                            for path in bundle.review.skipped_files
                        ],
                    ]
                    if bundle.review.skipped_files
                    else []
                ),
                "",
            ]
            if bundle.review.ingestion_warnings or bundle.review.skipped_files
            else []
        ),
        "## Confirmed Requirements Source",
        "",
        *[f"> {_escape_markdown_text(line)}" for line in (bundle.source_text.splitlines() or [""])],
        "",
        "## Evidence Matrix",
        "",
        _REQUIREMENT_LEVEL_GUIDE,
        "",
        (
            "| Criterion | Source | Priority | Evidence status | Evidence types | "
            "Reviewer decision | Confidence | Count | Concern |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for criterion in bundle.criteria:
        finding = finding_by_id[criterion.criterion_id]
        row = coverage_by_id[criterion.criterion_id]
        criterion_label = _escape_markdown_text(f"{criterion.criterion_id}: {criterion.text}")
        concern = _escape_markdown_text(finding.reason)
        lines.append(
            f"| {criterion_label} | "
            f"{row.source} | {row.priority} | "
            f"{evidence_status_text(row.evidence_status)} | "
            f"{', '.join(row.evidence_types) or 'None'} | {row.reviewer_decision} | "
            f"{finding.confidence_band.value} | {row.candidate_count} | {concern} |"
        )

    lines.extend(["", "## Criterion Details", ""])
    for criterion in bundle.criteria:
        finding = finding_by_id[criterion.criterion_id]
        coverage = coverage_by_id[criterion.criterion_id]
        lines.extend(
            [
                f"### {_escape_markdown_text(f'{criterion.criterion_id} — {criterion.text}')}",
                "",
                _criterion_levels(criterion.required_evidence_level, finding.evidence_level),
                "",
                f"**Evidence status:** {evidence_status_text(coverage.evidence_status)}",
                f"**Reason:** {_escape_markdown_text(finding.reason)}",
            ]
        )
        lines.extend(_retrieval_diagnostic_markdown(
            uncited_identifiers(bundle, criterion.criterion_id),
            automatic_implementation_gaps(bundle, criterion.criterion_id),
            automatic_test_gaps(bundle, criterion.criterion_id),
            diagnostic_by_id.get(criterion.criterion_id),
        ))
        if finding.contradictions:
            lines.extend([
                "", "**Recorded contradictions**",
                *[f"- {_escape_markdown_text(item)}" for item in finding.contradictions],
            ])
        if finding.missing_evidence:
            lines.extend(
                [
                    "",
                    "**Missing evidence:**",
                    *[f"- {_escape_markdown_text(item)}" for item in finding.missing_evidence],
                ]
            )
        candidates = [evidence_by_id[item_id] for item_id in finding.evidence_ids]
        if candidates:
            lines.extend(["", "**Candidate evidence:**"])
            for candidate in candidates:
                candidate_label = (
                    f"{_escape_markdown_text(candidate.file_path)}:L{candidate.line_start}"
                )
                if is_linkable_artifact_reference(candidate.permalink):
                    destination = html.escape(candidate.permalink, quote=True)
                    candidate_reference = f"[{candidate_label}](<{destination}>)"
                else:
                    candidate_reference = (
                        f"{candidate_label} — permalink: "
                        f"{_escape_markdown_text(candidate.permalink)}"
                    )
                lines.append(
                    f"- {candidate_reference} — {_escape_markdown_text(candidate.relevance_reason)}"
                )
                lines.append(f"  - Type and level: {_candidate_evidence_label(candidate)}")
                lines.append(f"  - Excerpt: {_render_markdown_code(candidate.excerpt)}")
                if candidate.context_excerpt:
                    lines.append(f"  - Context: {_render_markdown_code(candidate.context_excerpt)}")
                for limitation in candidate.limitations:
                    lines.append(f"  - Limitation: {_escape_markdown_text(limitation)}")
        resolution = resolution_by_id.get(criterion.criterion_id)
        if resolution:
            lines.extend(
                [
                    "",
                    f"**Reviewer decision:** {coverage.reviewer_decision}",
                    "**Reviewer note:** "
                    f"{_escape_markdown_text(resolution.comment or 'No note provided')}",
                ]
            )
            if resolution.change_observation_id:
                lines.append(
                    "**Change request observation:** "
                    + _render_markdown_code(resolution.change_observation_id)
                )
            if resolution.decision is HumanDecision.MANUALLY_VERIFIED:
                lines.append(
                    "**Manual resolution link:** "
                    + (
                        _render_markdown_code(resolution.runtime_evidence_id)
                        if resolution.runtime_evidence_id is not None
                        else LEGACY_RUNTIME_LINK
                    )
                )
                if historical:
                    level = verification_level_label(
                        linked_verification_level(resolution), criterion.required_evidence_level,
                    )
                    lines.append(f"**Recorded verification:** {level or 'No linked verification'}")
        lines.extend(
            [
                "",
                f"**{action_label}:** {_escape_markdown_text(finding.recommended_action)}",
                "",
            ]
        )

        if plan := plans.get(criterion.criterion_id):
            lines.extend([f"**{plan.title}**", ""])
            lines.extend(f"- {_escape_markdown_text(step)}" for step in plan.instructions())
            lines.append("")
        elif checks := marked.get(criterion.criterion_id):
            lines.extend(["**Test markers on current sources**", ""])
            lines.extend(f"- {_escape_markdown_text(check)}" for check in checks)
            lines.append("")

    lines.extend(_selected_reference_markdown(bundle))
    lines.extend(_junit_import_markdown(bundle))
    lines.extend(
        [
            "## Runtime Verification Boundary",
            "",
            (
                "Manual runtime evidence is recorded separately below. Observed CI and static "
                "candidates do not establish runtime verification."
                if bundle.runtime_evidence
                else "No manual runtime verification was recorded. Observed CI and static "
                "candidates do not establish runtime verification."
            ),
            "",
        ]
    )
    if bundle.runtime_evidence:
        lines.extend(["## Manual Runtime Evidence", ""])
        for item in bundle.runtime_evidence:
            if item.runtime_evidence_id is None:
                identity_lines = [
                    f"  - Runtime identity: {LEGACY_RUNTIME_LINK}",
                    f"  - Manual resolution link: {LEGACY_RUNTIME_LINK}",
                ]
            else:
                decision = resolution_by_id.get(item.criterion_id)
                change = decision and item.runtime_evidence_id == decision.change_observation_id
                label = "Change request observation" if change else "Manual resolution link"
                identity_lines = [
                    f"  - Runtime evidence ID: {_render_markdown_code(item.runtime_evidence_id)}",
                    "  - Repository / PR: "
                    f"{_render_markdown_code(item.repository or '')} / #{item.pr_number}",
                    f"  - Bound head: {_render_markdown_code(item.head_sha or '')}",
                    f"  - {label}: "
                    + (
                        _render_markdown_code(item.runtime_evidence_id)
                        if change or item.runtime_evidence_id in linked_runtime_ids
                        else unlinked_label
                    ),
                ]
            lines.extend(
                [
                    f"- **{_escape_markdown_text(item.criterion_id)}** — "
                    f"{render_artifact_reference_markdown(item.artifact_reference)}",
                    *identity_lines,
                    f"  - Scenario: {_escape_markdown_text(item.scenario)}",
                    f"  - Environment: {_escape_markdown_text(item.environment)}; "
                    f"result: {_escape_markdown_text(item.result)}; "
                    f"reviewer: {_escape_markdown_text(item.reviewer)}; "
                    f"level: {_escape_markdown_text(item.evidence_level.value)}",
                    f"  - Recorded at: {_render_markdown_code(item.timestamp.isoformat())}",
                    "  - Limitations: "
                    f"{_escape_markdown_text(', '.join(item.limitations) or 'None recorded')}",
                ]
            )
        lines.append("")

    if bundle.gate.reason_codes:
        lines.extend(
            [
                "## Review Status Reasons",
                "",
                *[f"- {_render_markdown_code(code)}" for code in bundle.gate.reason_codes],
                "",
            ]
        )
    guidance = [] if historical else gate_guidance(
        bundle.gate, include_final_acceptance=state is None,
    )
    if guidance:
        lines.extend(
            [
                "## What To Do Next",
                "",
                *[f"- {_escape_markdown_text(message)}" for message in guidance],
                "",
            ]
        )
    if acceptance_messages:
        lines.extend([
            f"## {acceptance_heading}",
            "",
            *[f"- {_escape_markdown_text(message)}" for message in acceptance_messages],
            "",
        ])
    lines.extend(_resolution_history_markdown(state))
    scope_status, changed_paths, unresolved_paths = _scope_summary(bundle)
    lines.extend([
        "## Changed-file Scope",
        "",
        f"**Inventory:** {_render_markdown_code(scope_status)}",
        f"**Inventory head:** {_render_markdown_code(bundle.review.head_sha)}",
        "**Changed paths:** " + (
            ", ".join(_render_markdown_code(path) for path in changed_paths) or "None recorded"
        ),
        "**Unresolved changed paths:** " + (
            ", ".join(_render_markdown_code(path) for path in unresolved_paths)
            or "None recorded"
        ),
        "",
        "### File decision history",
        "",
    ])
    for item in bundle.file_scope_decisions:
        lines.append(
            "- " + _render_markdown_code(item.path) + ": "
            + _render_markdown_code(item.disposition) + " by "
            + _render_markdown_code(item.reviewer) + " at "
            + _render_markdown_code(item.timestamp.isoformat()) + "; review "
            + _render_markdown_code(item.review_id) + "; head "
            + _render_markdown_code(item.head_sha) + "; criteria revision "
            + str(item.criteria_revision_number) + "; digest "
            + _render_markdown_code(item.normalized_criteria_sha256) + "; note: "
            + _escape_markdown_text(item.note)
        )
    if not bundle.file_scope_decisions:
        lines.append("- No file scope decisions recorded.")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _render_artifact_reference_html(value: str) -> str:
    label = html.escape(value)
    if not is_linkable_artifact_reference(value):
        return label
    return f'<a href="{html.escape(value, quote=True)}">{label}</a>'


def _render_candidate_reference_html(item: EvidenceItem) -> str:
    label = f"{html.escape(item.file_path)}:L{item.line_start}"
    if is_linkable_artifact_reference(item.permalink):
        reference = f'<a href="{html.escape(item.permalink, quote=True)}">{label}</a>'
    else:
        reference = f"{label}<br><code>{html.escape(item.permalink)}</code>"
    context = f"<br><pre>{html.escape(item.context_excerpt)}</pre>" if item.context_excerpt else ""
    limitations = "".join(
        f"<br><strong>Limitation:</strong> {html.escape(limitation)}"
        for limitation in item.limitations
    )
    return (
        f"{reference}<br>{html.escape(_candidate_evidence_label(item))}"
        f"<br><code>{html.escape(item.excerpt)}</code>{context}{limitations}"
    )


def _candidate_evidence_label(item: EvidenceItem) -> str:
    """Name static candidate evidence without claiming it was executed."""
    label = f"{item.evidence_type.value.title()} ({item.evidence_level.value}"
    if item.evidence_type.value == "test":
        label += "; test/eval definition shows intent, not execution"
    return label + ")"


def export_csv(bundle: ExportableReview) -> str:
    """Return one flat audit row per criterion."""
    bundle, state = _bundle_and_state(bundle)
    provenance = _criteria_source_provenance(bundle)
    finding_by_id = {finding.criterion_id: finding for finding in bundle.findings}
    resolution_by_id = {resolution.criterion_id: resolution for resolution in bundle.resolutions}
    diagnostic_by_id = {
        diagnostic.criterion_id: diagnostic for diagnostic in bundle.retrieval_diagnostics
    }
    evidence_by_id = {item.evidence_id: item for item in bundle.evidence}

    fieldnames = [
        "review_id",
        "repository",
        "repository_visibility",
        "pr_number",
        "base_sha",
        "head_sha",
        "review_created_at",
        "tool_version",
        "ruleset_version",
        "analysis_core_source",
        "ingestion_state",
        "ingestion_warnings",
        "skipped_files",
        "ci_state",
        "ci_reason",
        "ci_total_check_runs",
        "ci_successful_check_runs",
        "ci_pending_check_runs",
        "ci_failing_check_runs",
        "ci_neutral_check_runs",
        "ci_skipped_check_runs",
        "ci_concrete_legacy_status_count",
        "ci_skipped_check_names",
        "ci_collection_complete",
        "ci_collection_notes",
        "research_case_id",
        "research_classification",
        "stage1_credit",
        "research_boundary_note",
        "candidate_evidence_proves_correctness",
        "runtime_verification_state",
        "reviewer_decision_state",
        "criteria_revision",
        "changed_file_inventory_state",
        "changed_file_inventory_paths",
        "unresolved_changed_paths",
        "file_scope_decisions",
        "criteria_source_uri",
        "criteria_source_revision",
        "criteria_source_text_sha256",
        "criteria_normalized_criteria_sha256",
        "criteria_confirmed_by",
        "criteria_confirmed_at",
        "requirements_source_text",
        "verdict",
        "review_status",
        "recorded_final_acceptance",
        "criterion_id",
        "criterion",
        "criterion_source",
        "priority",
        "status",
        "evidence_status",
        "evidence_level",
        "required_evidence_level",
        "evidence_types",
        "candidate_evidence",
        "confidence_band",
        "evidence_count",
        "concern",
        "evidence_links",
        "retrieval_diagnostic",
        "missing_evidence",
        "human_decision",
        "reviewer_decision",
        "reviewer_comment",
        "recommended_action",
        "runtime_artifacts",
        "runtime_result",
        "runtime_evidence_ids",
        "runtime_repositories",
        "runtime_pr_numbers",
        "runtime_head_shas",
        "manual_runtime_evidence_id",
        "reviewer_selected_references",
        "selected_reference_events",
        "active_reviewer_selected_reference_ids",
        "selected_reference_statuses",
        "reviewer_selected_reference_boundary",
        "junit_artifact_digests",
        "junit_mapped_cases",
        "junit_evidence_boundary",
        "junit_importers",
        "junit_parser_warnings",
        "junit_limitations",
    ]
    gate_context = {
        name: json.dumps(values, ensure_ascii=False)
        for name, values in {
            "gate_reason_codes": bundle.gate.reason_codes,
            "gate_blocking_criteria": bundle.gate.blocking_criteria,
            "gate_conditional_criteria": bundle.gate.conditional_criteria,
            "gate_unresolved_criteria": bundle.gate.unresolved_criteria,
            "gate_resolved_exceptions": bundle.gate.resolved_exceptions,
            "gate_guidance": gate_guidance(bundle.gate),
        }.items()
    }
    fieldnames.extend(gate_context)
    fieldnames.extend(("junit_import_audit", "manual_verification_gap"))
    if any(r.change_observation_id for r in bundle.resolutions):
        fieldnames.append("change_observation_id")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\r\n")
    writer.writeheader()
    coverage_by_id = {row.criterion_id: row for row in criterion_coverage_rows(bundle)}
    scope_status, changed_paths, unresolved_paths = _scope_summary(bundle)
    below_required = set(below_required_manual_verification_ids(bundle))
    for criterion in bundle.criteria:
        finding = finding_by_id[criterion.criterion_id]
        candidates = [evidence_by_id[item_id] for item_id in finding.evidence_ids]
        resolution = resolution_by_id.get(criterion.criterion_id)
        manual_verification_gap = None
        if criterion.criterion_id in below_required:
            assert resolution is not None and resolution.claimed_evidence_level is not None
            manual_verification_gap = {
                "recorded_evidence_level": resolution.claimed_evidence_level.value,
                "required_evidence_level": criterion.required_evidence_level.value,
            }
        coverage = coverage_by_id[criterion.criterion_id]
        runtime_items = [
            item for item in bundle.runtime_evidence if item.criterion_id == criterion.criterion_id
        ]
        selected_references = [
            item for item in bundle.reviewer_selected_references
            if item.criterion_id == criterion.criterion_id
        ]
        junit_imports = [
            item
            for item in bundle.junit_evidence_imports
            if any(
                mapping.criterion_id == criterion.criterion_id
                for mapping in effective_junit_mappings(bundle, item.import_id)
            )
        ]
        junit_audit_imports = [
            item for item in bundle.junit_evidence_imports
            if criterion.criterion_id in junit_mapping_criterion_ids(bundle, item.import_id)
        ]
        writer.writerow(
            {
                "review_id": _csv_text(bundle.review.review_id),
                "repository": _csv_text(bundle.review.repository),
                "repository_visibility": bundle.review.repository_visibility.value,
                "pr_number": bundle.review.pr_number,
                "base_sha": _csv_text(bundle.review.base_sha),
                "head_sha": _csv_text(bundle.review.head_sha),
                "review_created_at": bundle.review.model_dump(mode="json")["created_at"],
                "tool_version": _csv_text(bundle.review.tool_version),
                "ruleset_version": _csv_text(bundle.review.ruleset_version),
                "analysis_core_source": _csv_text(_analysis_source_text(bundle)),
                "ingestion_state": bundle.review.ingestion_state.value,
                "ingestion_warnings": json.dumps(
                    bundle.review.ingestion_warnings, ensure_ascii=False
                ),
                "skipped_files": json.dumps(bundle.review.skipped_files, ensure_ascii=False),
                "ci_state": bundle.review.ci_observation.state.value,
                "ci_reason": _csv_text(bundle.review.ci_observation.reason),
                "ci_total_check_runs": bundle.review.ci_observation.total_check_runs,
                "ci_successful_check_runs": bundle.review.ci_observation.successful_check_runs,
                "ci_pending_check_runs": bundle.review.ci_observation.pending_check_runs,
                "ci_failing_check_runs": bundle.review.ci_observation.failing_check_runs,
                "ci_neutral_check_runs": bundle.review.ci_observation.neutral_check_runs,
                "ci_skipped_check_runs": bundle.review.ci_observation.skipped_check_runs,
                "ci_concrete_legacy_status_count": (
                    bundle.review.ci_observation.concrete_legacy_status_count
                ),
                "ci_skipped_check_names": json.dumps(
                    bundle.review.ci_observation.skipped_check_names, ensure_ascii=False
                ),
                "ci_collection_complete": bundle.review.ci_observation.collection_complete,
                "ci_collection_notes": _csv_text(
                    json.dumps(
                        bundle.review.ci_observation.collection_notes,
                        ensure_ascii=False,
                    )
                ),
                "research_case_id": _csv_text(bundle.research_context.case_id)
                if bundle.research_context
                else "",
                "research_classification": bundle.research_context.classification
                if bundle.research_context
                else "",
                "stage1_credit": bundle.research_context.stage1_credit
                if bundle.research_context
                else "",
                "research_boundary_note": _csv_text(bundle.research_context.boundary_note)
                if bundle.research_context
                else "",
                "candidate_evidence_proves_correctness": (
                    bundle.candidate_evidence_proves_correctness
                ),
                "runtime_verification_state": bundle.runtime_verification_state.value,
                "reviewer_decision_state": bundle.reviewer_decision_state.value,
                "criteria_revision": (
                    state.criteria_revision.number if state else bundle.criteria_revision_number
                ),
                "changed_file_inventory_state": scope_status,
                "changed_file_inventory_paths": _csv_text(json.dumps(changed_paths)),
                "unresolved_changed_paths": _csv_text(json.dumps(unresolved_paths)),
                "file_scope_decisions": _csv_text(json.dumps(
                    [item.model_dump(mode="json") for item in bundle.file_scope_decisions],
                    ensure_ascii=False, sort_keys=True,
                )),
                "criteria_source_uri": _csv_text(provenance.source_uri),
                "criteria_source_revision": (
                    _csv_text(provenance.source_revision)
                    if provenance.source_revision is not None
                    else ""
                ),
                "criteria_source_text_sha256": provenance.source_text_sha256,
                "criteria_normalized_criteria_sha256": (provenance.normalized_criteria_sha256),
                "criteria_confirmed_by": _csv_text(provenance.confirmed_by),
                "criteria_confirmed_at": _provenance_timestamp(provenance),
                "requirements_source_text": _csv_text(bundle.source_text),
                "verdict": bundle.gate.verdict.value,
                "review_status": review_status_label(bundle.gate.verdict),
                "recorded_final_acceptance": json.dumps(bundle.review.final_acceptance),
                "criterion_id": _csv_text(criterion.criterion_id),
                "criterion": _csv_text(criterion.text),
                "criterion_source": criterion.criterion_source.value,
                "priority": criterion.priority.value,
                "status": finding.status.value,
                "evidence_status": evidence_status_text(coverage.evidence_status),
                "evidence_level": finding.evidence_level.value,
                "required_evidence_level": criterion.required_evidence_level.value,
                "evidence_types": json.dumps(coverage.evidence_types, ensure_ascii=False),
                "candidate_evidence": json.dumps(
                    [
                        {
                            "evidence_id": item.evidence_id,
                            "type": item.evidence_type.value,
                            "level": item.evidence_level.value,
                            "boundary": _candidate_evidence_label(item),
                        }
                        for item in candidates
                    ],
                    ensure_ascii=False,
                ),
                "confidence_band": finding.confidence_band.value,
                "evidence_count": len(finding.evidence_ids),
                "concern": _csv_text("\n".join([
                    finding.reason,
                    *(f"Recorded contradiction · {item}" for item in finding.contradictions),
                ])),
                "evidence_links": json.dumps(
                    [item.permalink for item in candidates],
                    ensure_ascii=False,
                ),
                "retrieval_diagnostic": json.dumps(
                    (
                        diagnostic_by_id[criterion.criterion_id].model_dump(mode="json")
                        if criterion.criterion_id in diagnostic_by_id
                        else None
                    ),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "missing_evidence": json.dumps(finding.missing_evidence, ensure_ascii=False),
                "human_decision": resolution.decision.value if resolution else "",
                "reviewer_decision": coverage.reviewer_decision,
                "reviewer_comment": _csv_text(resolution.comment) if resolution else "",
                "recommended_action": _csv_text(finding.recommended_action),
                "runtime_artifacts": json.dumps(
                    [item.artifact_reference for item in runtime_items], ensure_ascii=False
                ),
                "runtime_result": json.dumps(
                    [item.result for item in runtime_items], ensure_ascii=False
                ),
                "runtime_evidence_ids": json.dumps(
                    [item.runtime_evidence_id for item in runtime_items],
                    ensure_ascii=False,
                ),
                "runtime_repositories": json.dumps(
                    [item.repository for item in runtime_items], ensure_ascii=False
                ),
                "runtime_pr_numbers": json.dumps(
                    [item.pr_number for item in runtime_items], ensure_ascii=False
                ),
                "runtime_head_shas": json.dumps(
                    [item.head_sha for item in runtime_items], ensure_ascii=False
                ),
                **({"change_observation_id": _csv_text(resolution.change_observation_id)}
                   if resolution and resolution.change_observation_id else {}),
                "manual_runtime_evidence_id": _csv_text(
                    resolution.runtime_evidence_id or LEGACY_RUNTIME_LINK
                )
                if resolution is not None and resolution.decision is HumanDecision.MANUALLY_VERIFIED
                else "",
                "junit_artifact_digests": json.dumps(
                    [item.artifact_sha256 for item in junit_imports],
                    ensure_ascii=False,
                ),
                "junit_mapped_cases": json.dumps(
                    [
                        {
                            "import_id": evidence_import.import_id,
                            "artifact_sha256": evidence_import.artifact_sha256,
                            "imported_by": evidence_import.imported_by,
                            **case.model_dump(
                                mode="json", exclude_none=True,
                                include={
                                    "test_case_id", "status", "suite_name",
                                    "class_name", "test_name", "zero_assertions_reported",
                                },
                            ),
                        }
                        for evidence_import in junit_imports
                        for case in _junit_mapping_cases(
                            evidence_import, criterion.criterion_id,
                            effective_junit_mappings(bundle, evidence_import.import_id),
                        )
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "reviewer_selected_references": json.dumps(
                    [item.model_dump(mode="json") for item in selected_references],
                    ensure_ascii=False, sort_keys=True,
                ),
                "selected_reference_events": json.dumps([
                    event.model_dump(mode="json") for event in bundle.selected_reference_events
                    if event.reference_id in {item.reference_id for item in selected_references}
                ], ensure_ascii=False, sort_keys=True),
                "active_reviewer_selected_reference_ids": json.dumps([
                    item.reference_id for item in selected_references
                    if item.reference_id in bundle.active_reviewer_selected_reference_ids
                ]),
                "selected_reference_statuses": json.dumps({
                    item.reference_id: reference_status(
                        bundle.reviewer_selected_references, bundle.selected_reference_events,
                        item.reference_id,
                    )
                    for item in selected_references
                }, ensure_ascii=False, sort_keys=True),
                "reviewer_selected_reference_boundary": REVIEWER_SELECTED_REFERENCE_BOUNDARY
                if selected_references else "",
                "junit_evidence_boundary": _csv_text(JUNIT_EVIDENCE_BOUNDARY_DESCRIPTION)
                if junit_imports
                else "",
                "junit_importers": json.dumps(
                    [item.imported_by for item in junit_imports],
                    ensure_ascii=False,
                ),
                "junit_parser_warnings": json.dumps(
                    [
                        {
                            "import_id": item.import_id,
                            "artifact_sha256": item.artifact_sha256,
                            "warning": warning,
                        }
                        for item in junit_imports
                        for warning in item.parser_warnings
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "junit_limitations": json.dumps(
                    [
                        {
                            "import_id": item.import_id,
                            "artifact_sha256": item.artifact_sha256,
                            "limitation": limitation,
                        }
                        for item in junit_imports
                        for limitation in item.limitations
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "junit_import_audit": json.dumps([
                    {"import_id": item.import_id, "artifact_sha256": item.artifact_sha256,
                     "status": junit_import_status(bundle, item.import_id),
                     "withdrawal_event": event.model_dump(mode="json") if event else None,
                     **({
                         "original_mappings": [x.model_dump(mode="json")
                                               for x in item.criterion_mappings],
                         "effective_mappings": [x.model_dump(mode="json")
                                                for x in effective_junit_mappings(
                                                    bundle, item.import_id)],
                         "mapping_correction_events": [x.model_dump(mode="json")
                                                       for x in corrections],
                     } if corrections else {})}
                    for item in junit_audit_imports
                    for event in [junit_import_withdrawal_event(bundle, item.import_id)]
                    for corrections in [junit_mapping_correction_events(bundle, item.import_id)]
                ], ensure_ascii=False, sort_keys=True),
                **gate_context,
                "manual_verification_gap": json.dumps(manual_verification_gap),
            }
        )
    return output.getvalue()


def export_html(value: ExportableReview) -> str:
    """Render a self-contained local acceptance report without executable content."""
    bundle, state = _bundle_and_state(value)
    provenance = _criteria_source_provenance(bundle)
    finding_by_id = {finding.criterion_id: finding for finding in bundle.findings}
    evidence_by_id = {item.evidence_id: item for item in bundle.evidence}
    diagnostic_by_id = {
        diagnostic.criterion_id: diagnostic for diagnostic in bundle.retrieval_diagnostics
    }
    coverage_by_id = {row.criterion_id: row for row in criterion_coverage_rows(bundle)}
    plans = verification_plans(bundle)
    marked = current_decision_cautions(bundle)
    rows = []
    diagnostic_sections = []
    decision_links = _current_decision_links(state)
    for criterion in bundle.criteria:
        finding = finding_by_id[criterion.criterion_id]
        coverage = coverage_by_id[criterion.criterion_id]
        evidence = (
            "<br>".join(
                _render_candidate_reference_html(evidence_by_id[item_id])
                for item_id in finding.evidence_ids
            )
            or "No candidate evidence"
        )
        levels = _criterion_levels(criterion.required_evidence_level, finding.evidence_level)
        concern = html.escape(finding.reason)
        if finding.contradictions:
            concern += "<br><strong>Recorded contradictions</strong><ul>" + "".join(
                f"<li>{html.escape(item)}</li>" for item in finding.contradictions
            ) + "</ul>"
        if finding.missing_evidence:
            concern += "<br><strong>Missing evidence</strong><ul>" + "".join(
                f"<li>{html.escape(item)}</li>" for item in finding.missing_evidence
            ) + "</ul>"
        if finding.recommended_action:
            concern += (
                "<br><strong>Recommended action:</strong> "
                f"{html.escape(finding.recommended_action)}"
            )
        if plan := plans.get(criterion.criterion_id):
            steps = "".join(f"<li>{html.escape(step)}</li>" for step in plan.instructions())
            concern += (
                f"<details><summary>{html.escape(plan.title)}</summary><ul>{steps}</ul></details>"
            )
        elif checks := marked.get(criterion.criterion_id):
            items = "".join(f"<li>{html.escape(check)}</li>" for check in checks)
            concern += f"<br><strong>Test markers on current sources</strong><ul>{items}</ul>"
        rows.append(
            "<tr>"
            f"<td>{html.escape(criterion.criterion_id)}</td>"
            f"<td>{html.escape(criterion.text)}<br><strong>{html.escape(levels)}</strong></td>"
            f"<td>{html.escape(coverage.source)}</td>"
            f"<td>{html.escape(coverage.priority)}</td>"
            f"<td>{html.escape(evidence_status_text(coverage.evidence_status))}</td>"
            f"<td>{html.escape(', '.join(coverage.evidence_types) or 'None')}</td>"
            f"<td>{html.escape(coverage.reviewer_decision)}"
            f"{decision_links.get(criterion.criterion_id, '')}</td>"
            f"<td>{html.escape(finding.confidence_band.value)}</td>"
            f"<td>{len(finding.evidence_ids)}</td>"
            f"<td>{concern}</td>"
            f"<td>{evidence}</td>"
            "</tr>"
        )
        diagnostic_sections.append(
            _retrieval_diagnostic_html(
                uncited_identifiers(bundle, criterion.criterion_id),
                automatic_implementation_gaps(bundle, criterion.criterion_id),
                automatic_test_gaps(bundle, criterion.criterion_id),
                criterion.criterion_id,
                diagnostic_by_id.get(criterion.criterion_id),
            )
        )
    revision = state.criteria_revision.number if state else bundle.criteria_revision_number
    review_status = html.escape(review_status_label(bundle.gate.verdict))
    status_label, acceptance_heading, acceptance_messages = _final_acceptance_handoff(bundle, state)
    recorded_acceptance = "Yes" if bundle.review.final_acceptance else "No"
    review_created_at = bundle.review.model_dump(mode="json")["created_at"]
    guidance = gate_guidance(bundle.gate, include_final_acceptance=state is None)
    linked_runtime_ids = {
        resolution.runtime_evidence_id
        for resolution in bundle.resolutions
        if resolution.decision is HumanDecision.MANUALLY_VERIFIED
        and resolution.runtime_evidence_id is not None
    }
    change_observations = {
        r.change_observation_id for r in bundle.resolutions if r.change_observation_id
    }
    manual_resolution_links = [
        "<li>"
        f"{html.escape(resolution.criterion_id)} — "
        "<strong>Manual resolution link:</strong> "
        + (
            f"<code>{html.escape(resolution.runtime_evidence_id)}</code>"
            if resolution.runtime_evidence_id is not None
            else html.escape(LEGACY_RUNTIME_LINK)
        )
        + "</li>"
        for resolution in bundle.resolutions
        if resolution.decision is HumanDecision.MANUALLY_VERIFIED
    ]
    runtime_evidence_items = []
    for item in bundle.runtime_evidence:
        limitation_items = "".join(f"<li>{html.escape(value)}</li>" for value in item.limitations)
        limitations = f"<ul>{limitation_items}</ul>" if limitation_items else " None recorded"
        if item.runtime_evidence_id is None:
            identity = (
                f"<br><strong>Runtime identity:</strong> {html.escape(LEGACY_RUNTIME_LINK)}"
                f"<br><strong>Manual resolution link:</strong> "
                f"{html.escape(LEGACY_RUNTIME_LINK)}"
            )
        else:
            link_label = "Manual resolution link"
            resolution_link = (
                f"<code>{html.escape(item.runtime_evidence_id)}</code>"
                if item.runtime_evidence_id in linked_runtime_ids
                else "Not linked to a current manual resolution"
            )
            if item.runtime_evidence_id in change_observations:
                link_label = "Change request observation"
                resolution_link = f"<code>{html.escape(item.runtime_evidence_id)}</code>"
            identity = (
                "<br><strong>Runtime evidence ID:</strong> "
                f"<code>{html.escape(item.runtime_evidence_id)}</code>"
                "<br><strong>Repository / PR:</strong> "
                f"<code>{html.escape(item.repository or '')}</code> / #{item.pr_number}"
                "<br><strong>Bound head:</strong> "
                f"<code>{html.escape(item.head_sha or '')}</code>"
                f"<br><strong>{link_label}:</strong> {resolution_link}"
            )
        runtime_evidence_items.append(
            "<li>"
            f"{html.escape(item.criterion_id)}: "
            f"{_render_artifact_reference_html(item.artifact_reference)} — "
            f"{html.escape(item.scenario)}; {html.escape(item.environment)}; "
            f"{html.escape(item.result)}; {html.escape(item.reviewer)}; "
            f"{html.escape(item.evidence_level.value)}{identity}"
            f"<br><strong>Recorded at:</strong> <code>{html.escape(item.timestamp.isoformat())}"
            "</code><br><strong>Recorded limitations:</strong>"
            f"{limitations}</li>"
        )
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en"><head><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>ScopeProof Acceptance Review</title>",
            "<style>body{font-family:system-ui;margin:clamp(1rem,4vw,2rem);color:#172033;"
            "overflow-wrap:anywhere}"
            "table{border-collapse:collapse;width:100%}td,th{border:1px solid #cbd5e1;"
            "padding:.55rem;text-align:left}th{background:#eff6ff}.note{color:#475569}"
            "pre{white-space:pre-wrap}.evidence-matrix{overflow-x:auto}"
            ".evidence-matrix table{min-width:64rem}"
            ".evidence-matrix:focus-visible{outline:2px solid #2563eb}</style>",
            "</head><body>",
            "<h1>ScopeProof Acceptance Review</h1>",
            f"<p><strong>{status_label}:</strong> {review_status}</p>",
            f"<p><strong>Recorded final acceptance:</strong> {recorded_acceptance}"
            f"{decision_links.get(None, '')}</p>",
            *([f"<p>{html.escape(warning)}</p>"] if (warning := acceptance_order_warning(state))
              else []),
            *(f"<p>{html.escape(note)}</p>" for note in current_recheck_warnings(state)),
            f"<p>Review ID: <code>{html.escape(bundle.review.review_id)}</code> · "
            f"Repository: <code>{html.escape(bundle.review.repository)}</code> · "
            "Repository visibility: "
            f"<code>{html.escape(bundle.review.repository_visibility.value)}</code> · "
            f"PR #{bundle.review.pr_number} · Base SHA "
            f"<code>{html.escape(bundle.review.base_sha)}</code> · Head SHA "
            f"<code>{html.escape(bundle.review.head_sha)}</code> · "
            f"Review created <code>{html.escape(review_created_at)}</code> · "
            f"Tool <code>{html.escape(bundle.review.tool_version)}</code> · "
            f"Ruleset <code>{html.escape(bundle.review.ruleset_version)}</code> · "
            f"Analysis core source: <code>{html.escape(_analysis_source_text(bundle))}</code> · "
            f"Ingestion <code>{html.escape(bundle.review.ingestion_state.value)}</code> · "
            f"Criteria revision {revision}</p>",
            '<p class="note">ScopeProof surfaces auditable candidate evidence. '
            "It does not replace QA or prove correctness.</p>",
            f'<p class="note">{html.escape(_ENGINE_BOUNDARY)}</p>',
            *(
                [
                    "<h2>Review Status Reasons</h2><ul>",
                    *[
                        f"<li><code>{html.escape(code)}</code></li>"
                        for code in bundle.gate.reason_codes
                    ],
                    "</ul>",
                ]
                if bundle.gate.reason_codes
                else []
            ),
            *(
                [
                    "<h2>What To Do Next</h2><ul>",
                    *[f"<li>{html.escape(message)}</li>" for message in guidance],
                    "</ul>",
                ]
                if guidance
                else []
            ),
            *(
                [
                    f"<h2>{acceptance_heading}</h2><ul>",
                    *[f"<li>{html.escape(message)}</li>" for message in acceptance_messages],
                    "</ul>",
                ]
                if acceptance_messages
                else []
            ),
            "<h2>Criteria Source</h2>",
            '<table aria-label="Criteria Source"><tbody>',
            "<tr><td>Source reference</td><td><code>"
            f"{html.escape(provenance.source_uri)}</code></td></tr>",
            "<tr><td>Revision</td><td>"
            + (
                f"<code>{html.escape(provenance.source_revision)}</code>"
                if provenance.source_revision is not None
                else "Not supplied"
            )
            + "</td></tr>",
            "<tr><td>Source-text SHA-256</td><td><code>"
            f"{html.escape(provenance.source_text_sha256)}</code></td></tr>",
            "<tr><td>Normalized-criteria SHA-256</td><td><code>"
            f"{html.escape(provenance.normalized_criteria_sha256)}</code></td></tr>",
            "<tr><td>Confirmed by</td><td><code>"
            f"{html.escape(provenance.confirmed_by)}</code></td></tr>",
            "<tr><td>Confirmed at (UTC)</td><td><code>"
            f"{html.escape(_provenance_timestamp(provenance))}</code></td></tr>",
            "</tbody></table>",
            "<h2>Observed CI</h2>",
            "<p>Observed CI: <code>"
            f"{html.escape(bundle.review.ci_observation.state.value)}</code><br>"
            f"Reason: {html.escape(bundle.review.ci_observation.reason)}<br>"
            "Check runs: "
            f"{bundle.review.ci_observation.total_check_runs} total; "
            f"{bundle.review.ci_observation.successful_check_runs} successful; "
            f"{bundle.review.ci_observation.pending_check_runs} pending; "
            f"{bundle.review.ci_observation.failing_check_runs} failing; "
            f"{bundle.review.ci_observation.neutral_check_runs} neutral; "
            f"{bundle.review.ci_observation.skipped_check_runs} skipped; "
            f"{bundle.review.ci_observation.concrete_legacy_status_count} "
            "concrete legacy statuses.<br>"
            "Collection: "
            f"{'complete' if bundle.review.ci_observation.collection_complete else 'incomplete'}"
            + (
                "<br>Skipped CI checks: "
                + html.escape(", ".join(bundle.review.ci_observation.skipped_check_names))
                if bundle.review.ci_observation.skipped_check_names
                else ""
            )
            + "</p>",
            *(
                [
                    '<ul aria-label="CI collection diagnostics">',
                    *[
                        f"<li>{html.escape(note)}</li>"
                        for note in bundle.review.ci_observation.collection_notes
                    ],
                    "</ul>",
                ]
                if bundle.review.ci_observation.collection_notes
                else []
            ),
            *(
                [
                    "<h2>Research Boundary</h2>",
                    "<p>Public engineering research<br>"
                    f"Case ID: <code>{html.escape(bundle.research_context.case_id)}</code><br>"
                    "Stage 1 credit: 0 (permanently excluded)<br>"
                    f"{html.escape(bundle.research_context.boundary_note)}</p>",
                ]
                if bundle.research_context is not None
                else []
            ),
            *(
                [
                    "<h2>Ingestion Limitations</h2><ul>",
                    *[
                        f"<li>{html.escape(warning)}</li>"
                        for warning in bundle.review.ingestion_warnings
                    ],
                    *[
                        f"<li>Skipped changed file: <code>{html.escape(path)}</code></li>"
                        for path in bundle.review.skipped_files
                    ],
                    "</ul>",
                ]
                if bundle.review.ingestion_warnings or bundle.review.skipped_files
                else []
            ),
            "<h2>Confirmed Requirements Source</h2>",
            f"<pre>{html.escape(bundle.source_text)}</pre>",
            f"<p>{html.escape(_REQUIREMENT_LEVEL_GUIDE)}</p>",
            '<div class="evidence-matrix" role="region" aria-label="Evidence matrix" tabindex="0">',
            "<table><thead><tr><th>ID</th><th>Criterion</th><th>Source</th><th>Priority</th>"
            "<th>Evidence status</th><th>Evidence types</th><th>Reviewer decision</th>"
            "<th>Confidence</th><th>Count</th><th>Concern</th>"
            "<th>Evidence</th></tr></thead><tbody>",
            *rows,
            "</tbody></table></div>",
            "<h2>Retrieval Diagnostics</h2>",
            *diagnostic_sections,
            *(
                [
                    "<h2>Manual Resolution Links</h2><ul>",
                    *manual_resolution_links,
                    "</ul>",
                ]
                if manual_resolution_links
                else []
            ),
            *(
                [
                    "<h2>Manual Runtime Evidence</h2><ul>",
                    *runtime_evidence_items,
                    "</ul>",
                ]
                if bundle.runtime_evidence
                else []
            ),
            *_resolution_history_html(state),
            *_selected_reference_html(bundle),
            *_junit_import_html(bundle),
            "<h2>Changed-file Scope</h2>",
            "<p>Inventory: <code>"
            + html.escape(_scope_summary(bundle)[0])
            + "</code>; head <code>"
            + html.escape(bundle.review.head_sha)
            + "</code></p>",
            "<p>Changed paths: "
            + (
                ", ".join(html.escape(path) for path in _scope_summary(bundle)[1])
                or "None recorded"
            )
            + "</p>",
            "<p>Unresolved changed paths: "
            + (
                ", ".join(html.escape(path) for path in _scope_summary(bundle)[2])
                or "None recorded"
            )
            + "</p>",
            "<h3>File decision history</h3><ul>",
            *[
                "<li><code>" + html.escape(item.path) + "</code>: "
                + html.escape(item.disposition) + " by " + html.escape(item.reviewer)
                + " at " + html.escape(item.timestamp.isoformat())
                + "; review <code>" + html.escape(item.review_id)
                + "</code>; head <code>" + html.escape(item.head_sha)
                + "</code>; criteria revision " + str(item.criteria_revision_number)
                + "; digest <code>" + html.escape(item.normalized_criteria_sha256)
                + "</code>; note: " + html.escape(item.note) + "</li>"
                for item in bundle.file_scope_decisions
            ],
            *( ["<li>No file scope decisions recorded.</li>"]
               if not bundle.file_scope_decisions else [] ),
            "</ul>",
            "<h2>Runtime Verification Boundary</h2>",
            "<p>"
            + (
                "Manual runtime evidence is recorded separately. Observed CI and static "
                "candidates do not establish runtime verification."
                if bundle.runtime_evidence
                else "No manual runtime verification was recorded. Observed CI and static "
                "candidates do not establish runtime verification."
            )
            + "</p>",
            "</body></html>",
        ]
    )
