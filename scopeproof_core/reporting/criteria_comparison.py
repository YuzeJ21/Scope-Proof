"""Validated, inert requirements-only handoff; no acceptance report policy changes."""

import json
import re
from textwrap import indent

from scopeproof_core.build_identity import current_core_source_identity
from scopeproof_core.reporting.exporters import _escape_markdown_text
from scopeproof_core.reviews.criteria_comparison import (
    CRITERIA_COMPARISON_BOUNDARY,
    CriteriaRevisionComparison,
    RecordedCriteriaDiff,
    criteria_snapshot_fingerprint,
)
from scopeproof_core.reviews.saved_comparison import SavedRequirementsReport
from scopeproof_core.schemas.models import RULESET_VERSION, EvidenceLevel
from scopeproof_core.verification.plan import changed_requirement_check, requirement_change_cases
from scopeproof_core.version import __version__


def _validated(report: CriteriaRevisionComparison) -> CriteriaRevisionComparison:
    return CriteriaRevisionComparison.model_validate(report.model_dump(mode="python"))


def export_criteria_comparison_json(report: CriteriaRevisionComparison) -> str:
    return json.dumps(_validated(report).model_dump(mode="json"), sort_keys=True,
                      indent=2, ensure_ascii=False) + "\n"


def export_criteria_comparison_markdown(report: CriteriaRevisionComparison) -> str:
    report = _validated(report)
    historical = report.selection.historical
    code = _literal_markdown_code
    lines = [
        "# ScopeProof Criteria Revision Changes", "", f"> {report.boundary}", "",
        f"- Owning saved record: {code(historical.review_id)}",
        f"- Repository: {code(report.selection.repository)}",
        f"- Pull request: {report.selection.pr_number}",
        f"- Retained history position: {historical.history_index + 1}",
        f"- Saved-state fingerprint: {code(historical.state_fingerprint)}",
        f"- Historical analysis fingerprint: {code(historical.analysis_fingerprint)}",
        f"- Previous criteria fingerprint: {code(report.selection.previous_criteria_fingerprint)}",
        f"- Current criteria fingerprint: {code(report.selection.current_criteria_fingerprint)}",
        f"- Validation tool: {code(report.validation_tool_version)}",
        f"- Validation ruleset: {code(report.validation_ruleset_version)}",
        f"- Validation core source: {code(report.validation_source_identity.sha256)}",
    ]
    return "\n".join([*lines, *_requirements_lines(report)])


def _literal_markdown_code(value: str) -> str:
    """Render untrusted recorded values as literal CommonMark code spans."""
    normalized = value.replace("\r", " ").replace("\n", " ")
    delimiter = "`" * (max(map(len, re.findall(r"`+", normalized)), default=0) + 1)
    return f"{delimiter} {normalized} {delimiter}"


def _literal_source_block(source_text: str) -> str:
    """Enclose the saved source without changing its text or line endings."""
    longest_tilde_run = max(map(len, re.findall(r"~+", source_text)), default=0)
    fence = "~" * max(3, longest_tilde_run + 1)
    closing_separator = "" if source_text.endswith(("\r", "\n")) else "\n"
    return f"{fence}\n{source_text}{closing_separator}{fence}"


def export_saved_requirements_markdown(report: SavedRequirementsReport) -> str:
    report = SavedRequirementsReport.model_validate(report.model_dump(mode="python"))
    selection = report.selection
    code = _literal_markdown_code
    location = (
        f"Retained history position {selection.history_index + 1}"
        if selection.history_index is not None else "Active analysis"
    )
    lines = [
        "# ScopeProof Saved Requirements Comparison", "",
        f"> {CRITERIA_COMPARISON_BOUNDARY}", "",
        f"- Repository: {code(report.current.repository)}",
        f"- Pull request: {report.current.pr_number}",
        f"- Baseline saved record: {code(selection.baseline_review_id)}",
        f"- Baseline analysis: {location}",
        f"- Baseline saved-state fingerprint: {code(selection.baseline_fingerprint)}",
        f"- Baseline criteria fingerprint: {code(report.baseline_criteria_fingerprint)}",
        f"- Current saved record: {code(selection.current_review_id)}",
        f"- Current saved-state fingerprint: {code(selection.current_fingerprint)}",
        f"- Current criteria fingerprint: {code(report.current_criteria_fingerprint)}",
        f"- Validation tool: {code(__version__)}",
        f"- Validation ruleset: {code(RULESET_VERSION)}",
        f"- Validation core source: {code(current_core_source_identity().sha256)}",
    ]
    return "\n".join([*lines, *_requirements_lines(report)])


def export_change_worksheet(report: RecordedCriteriaDiff, criterion_id: str) -> str:
    """Generate a local, unrun worksheet from the selected pair, never a supplied delta."""
    report = type(report).model_validate(report.model_dump(mode="python"))
    row = next((c for c in report.criterion_changes if c.criterion_id == criterion_id), None)
    if not row or not row.previous or not row.current or not (
        check := requirement_change_cases(report, row)
    ):
        raise ValueError(
            "Select a confirmed change in count, rate, condition, negation or evidence level."
        )
    lines = [
        f"Unrun change worksheet · {criterion_id}",
        "No test ran. This worksheet records no evidence or acceptance.",
        "Compare the wording first. A recorded commit does not establish the build tested.",
    ]
    for label, snapshot, criterion in (
        ("Earlier", report.previous, row.previous), ("Current", report.current, row.current),
    ):
        lines.extend([
            "", f"{label} · Revision {snapshot.revision_number} · Review {snapshot.review_id}",
            f"Recorded commit · {snapshot.head_sha}",
            f"Criteria SHA-256 · {criteria_snapshot_fingerprint(snapshot)}",
            f"Required evidence · {criterion.required_evidence_level.value}",
            indent(criterion.text, "  "),
        ])
    if check.evidence_only:
        lines.extend(["", check.prompt, "", f"Case 1 · {check.scenarios[0]}"])
        if row.current.required_evidence_level.rank >= EvidenceLevel.E3.rank:
            lines.extend([
                "Inputs and actions  ____", "Expected result  ____", "Tested commit  ____",
                "Environment  ____", "Observed result  ____",
            ])
        else:
            lines.extend(["Reviewed source and commit  ____", "What the source shows  ____"])
        lines.append("Current evidence reference or reason missing  ____")
        return "\n".join(lines) + "\n"
    lines.extend([
        "", check.prompt,
        "Use comparable inputs. Mark impossible cases and explain why. "
        "Record a separate observation for each build you actually check.",
    ])
    for i, scenario in enumerate(check.scenarios, 1):
        lines.extend([
            "", f"Case {i} · {scenario}", "Inputs and actions  ____",
            "Earlier expectation  ____", "Current expectation  ____",
            "Tested commit  ____", "Environment  ____", "Observed result  ____",
            "Evidence reference or reason untested  ____",
        ])
    return "\n".join(lines) + "\n"


def _requirements_lines(report: RecordedCriteriaDiff) -> list[str]:
    code = _literal_markdown_code
    lines = [
        "", "## Recorded changes", "",
        f"- Exact source text changed: {report.source_text_changed}",
        f"- Recorded provenance changed: {report.source_provenance_changed}",
        f"- Relative order of shared criterion IDs changed: {report.criterion_order_changed}", "",
    ]
    for row in report.criterion_changes:
        lines.extend([
            f"### {code(row.criterion_id)}", "",
            f"- Record distinction: {code(row.kind)}",
            f"- Previous position: {row.previous_position}",
            f"- Current position: {row.current_position}",
            "- Changed fields: " + (", ".join(code(field) for field in row.changed_fields)
                                    or "None"), "",
        ])
        if check := changed_requirement_check(report, row):
            lines.extend([f"- {check}", ""])
    for label, snapshot in (("Previous recorded criteria", report.previous),
                            ("Current saved criteria", report.current)):
        lines.extend([
            f"## {label}", "", f"- Saved head context: {code(snapshot.head_sha)}",
            f"- Criteria revision: {snapshot.revision_number}",
            "- Confirmation: " + ("Confirmed (asserted)" if snapshot.confirmed else "Unconfirmed"),
            "", "### Complete source text (line order preserved)", "",
        ])
        lines.append(_literal_source_block(snapshot.source_text))
        lines.extend(["", "### Recorded source provenance", ""])
        if snapshot.source_provenance is None:
            lines.extend(["Not recorded; provenance remains unknown.", ""])
        else:
            for key, value in snapshot.source_provenance.model_dump(mode="json").items():
                lines.append(f"- {code(key)}: {code(str(value))}")
            lines.append("")
        lines.extend(["### Complete ordered criterion records", ""])
        for position, item in enumerate(snapshot.criteria, 1):
            lines.extend([f"#### Position {position}: {code(item.criterion_id)}", ""])
            for key, value in item.model_dump(mode="json").items():
                lines.append(f"- {code(key)}: {code(str(value))}")
            lines.append("")
        if not snapshot.criteria:
            lines.extend(["No criterion records in this saved revision.", ""])
    lines.extend([_escape_markdown_text(
        "Fingerprints check recorded consistency; they do not authenticate an actor or source. "
        "Requirements-only comparison does not relax full acceptance-report export policy."
    ), ""])
    return lines
