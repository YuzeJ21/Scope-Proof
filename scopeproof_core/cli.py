"""Local-first command-line interface over the ScopeProof core engine."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from scopeproof_core.alpha.models import AlphaFrictionStage, AlphaOutcome, ParticipantRole
from scopeproof_core.alpha.rehearsal import initialize_alpha_rehearsal
from scopeproof_core.alpha.rehearsal_storage import JsonAlphaRehearsalStore
from scopeproof_core.alpha.service import (
    initialize_alpha_case,
    public_alpha_summary,
    record_alpha_outcome,
)
from scopeproof_core.alpha.storage import JsonAlphaCaseStore
from scopeproof_core.build_identity import current_core_source_identity
from scopeproof_core.cli_history import register_history_commands
from scopeproof_core.cli_junit_audit import register_junit_audit_commands
from scopeproof_core.cli_transfer import register_transfer_commands
from scopeproof_core.criteria.checklist import preview_checklist
from scopeproof_core.criteria.confirmation import (
    build_criteria_source_provenance,
    pr_description_changed,
    pr_description_revision,
    read_exact_utf8_text,
    validate_criteria_source_confirmation,
)
from scopeproof_core.criteria.document import (
    MAX_CRITERIA_DOCUMENT_BYTES,
    NormalizedCriteriaDocument,
)
from scopeproof_core.criteria.reconciliation import preview_reconciliation
from scopeproof_core.criteria.scope_questions import compare_lines, compare_sources, scope_request
from scopeproof_core.criteria.service import parse_criteria
from scopeproof_core.evals.comparison_runner import run_bundled_comparison_benchmark
from scopeproof_core.evals.metrics import EvidenceQualityMetrics
from scopeproof_core.evals.runner import run_bundled_benchmark
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.github.attempt_check import inspect_selected_attempts
from scopeproof_core.github.client import GitHubClient, GitHubIngestionError, parse_pr_url
from scopeproof_core.github.job_citations import inspect_cited_jobs, trace_job
from scopeproof_core.github.public_sources import check_issue_source, inspect_public_sources
from scopeproof_core.github.run_artifacts import inspect_run_artifacts
from scopeproof_core.importers.ci_artifact import (
    MAX_CI_ARTIFACT_BYTES,
    MAX_JUNIT_RECEIPT_BYTES,
    JUnitPreparationFingerprints,
    inspect_ci_artifact,
    normalize_archive_sha256,
    prepare_junit_with_fingerprints,
)
from scopeproof_core.importers.ci_attempt import parse_ci_attempt
from scopeproof_core.importers.junit import (
    MAX_JUNIT_BYTES,
    JUnitMappingDocument,
    build_junit_evidence_import,
    parse_junit_artifact,
)
from scopeproof_core.importers.junit_draft import new_junit_mapping_draft
from scopeproof_core.reporting.ci_comparison import (
    WorksheetReports,
    WorksheetSourceChecks,
    check_ci_text,
    check_manifest_context,
    decision_ci_positions,
    export_ci_comparison_html,
    manifest_requirement_reviews,
    note_result_warnings,
    requirement_reviews,
    worksheet_ci_rechecks,
)
from scopeproof_core.reporting.ci_snapshot import (
    CIStatusSnapshot,
    build_ci_status_snapshot,
    export_ci_status_snapshot_html,
)
from scopeproof_core.reporting.exporters import (
    export_comparison_json,
    export_comparison_markdown,
    export_csv,
    export_html,
    export_json,
    export_markdown,
)
from scopeproof_core.retrieval.engine import retrieve_evidence_with_diagnostics
from scopeproof_core.reviews.ci_comparison import CIStatusComparison, compare_ci_status
from scopeproof_core.reviews.ci_continuation import (
    MAX_CI_CONTINUATION_BYTES,
    export_ci_continuation,
    load_ci_continuation,
)
from scopeproof_core.reviews.ci_history import missing_actions_attempts, selected_report_manifest
from scopeproof_core.reviews.ci_note import (
    check_decision_history,
    check_decision_note,
    check_retained_decision_note,
    retained_ci_analysis,
)
from scopeproof_core.reviews.ci_preparation import (
    MAX_GUIDED_ATTEMPTS,
    MAX_JOB_SUMMARY_CHARS,
    compare_supplied_links,
)
from scopeproof_core.reviews.ci_report_check import ReportCheck, check_ci_report, report_targets
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    ReportFingerprints,
    changed_links_sha256,
    load_ci_status_manifest,
    saved_test_positions,
)
from scopeproof_core.reviews.comparison import compare_reviews
from scopeproof_core.reviews.decision_inputs import (
    MAX_DECISION_FILES,
    earlier_wording,
    locate_decision_inputs,
)
from scopeproof_core.reviews.junit_lookup import find_titles, junit_name_request
from scopeproof_core.reviews.junit_suggestions import assigned_name_cautions
from scopeproof_core.reviews.lifecycle import (
    acceptance_requires_comment,
    append_external_verification,
    append_file_scope_decision,
    append_junit_evidence_import,
    append_resolution,
    append_runtime_change_request,
    new_review_state,
)
from scopeproof_core.reviews.requirement_links import compare_test_links
from scopeproof_core.reviews.resolution_history import current_change_observation, recheck_cautions
from scopeproof_core.reviews.saved_comparison import SavedComparisonSelection
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    ActionValidationRecord,
    CriteriaSourceProvenance,
    Criterion,
    EvidenceLevel,
    FileScopeDecision,
    HumanDecision,
    JUnitImportMutationMetadata,
    LifecycleMutationMetadata,
    PullRequestSnapshot,
    ResearchContext,
    ResolutionEvent,
    Review,
    ReviewBundle,
    ReviewInputOrigin,
    ReviewState,
    RuntimeEvidence,
    SavedReviewListing,
    normalize_public_https_source_uri,
    require_verified_public_origin,
)
from scopeproof_core.schemas.strict_json import require_unique_json_fields
from scopeproof_core.storage.atomic_files import (
    atomic_create_bytes,
    atomic_create_text,
    atomic_create_text_with_receipt,
    rollback_created_file,
)
from scopeproof_core.storage.ci_queue import ci_queue
from scopeproof_core.storage.decision_history_files import compare_decision_histories
from scopeproof_core.storage.decision_lookup import decision_lookup
from scopeproof_core.storage.discovery import (
    DISCOVERY_PAGE_SIZE,
    discover_saved_review_page,
    review_inbox,
)
from scopeproof_core.storage.evidence_reuse import shared_evidence
from scopeproof_core.storage.handoff_files import compare_handoffs, inspect_handoff_builds
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.reassessment_queue import decision_queue
from scopeproof_core.storage.requirement_trace import compare_selected_checks, trace_requirement
from scopeproof_core.storage.review_handoff import MAX_HANDOFF_BYTES, locked_handoff_sources
from scopeproof_core.storage.shared_issues import issue_rewrites, shared_issues
from scopeproof_core.verification.archive_titles import archive_name_request, search_archive_titles
from scopeproof_core.verification.assignment_changes import compare_progress, compare_responses
from scopeproof_core.verification.assignment_progress import (
    PrivateReturn,
    assignment_progress,
    follow_up_plan,
    inspect_assignment_update,
    resume_assignment,
)
from scopeproof_core.verification.check_ideas import (
    MAX_REPLY_BYTES,
    SENTENCE_FOCUSES,
    WORKSHEET_FOCUSES,
    IdeaRequest,
    check_worksheet,
    manual_worksheet,
    sentence_choices,
)
from scopeproof_core.verification.ci_files import planned_ci_files, restored_ci_files
from scopeproof_core.verification.decision_brief import decision_brief
from scopeproof_core.verification.decision_questions import (
    ASSUMPTIONS,
    QuestionReports,
    challenge_cases,
    challenge_text,
)
from scopeproof_core.verification.handoff_returns import compare_returns, reconcile_returns
from scopeproof_core.verification.interaction_guide import InteractionGuide
from scopeproof_core.verification.interactions import (
    QUESTIONS,
    Pair,
    interaction_menu,
    interaction_request,
)
from scopeproof_core.verification.issue_assignments import compare_issued, plan_unassigned
from scopeproof_core.verification.junit_pack import (
    MAX_PACK_RECEIPT_BYTES,
    check_report_count,
    inspect_received_pack,
    pack_junit_reports,
    restore_junit_pack,
)
from scopeproof_core.verification.plan import (
    VerificationPlan,
    boundary_choices,
    verification_plan,
    verification_plans,
)
from scopeproof_core.verification.reassessment import compare_for_rechecks
from scopeproof_core.verification.recovery import RecoverySource, recovery_checklist
from scopeproof_core.verification.related_checks import related_checks
from scopeproof_core.verification.repeat_build import baseline_failure
from scopeproof_core.verification.replan_returns import return_options
from scopeproof_core.verification.report_candidates import ReportArchive
from scopeproof_core.verification.rule_pairs import RuleComparison, RuleSearch, SentencePair
from scopeproof_core.verification.rule_reports import RuleLookup, search_plan_titles
from scopeproof_core.verification.service import build_findings
from scopeproof_core.verification.session import (
    MAX_CHECKS,
    MAX_SESSION_BYTES,
    ScenarioMenu,
    export_session,
    read_sheet,
    replan_session,
    review_session,
)
from scopeproof_core.verification.session_ideas import SessionIdeaRequest, compare_question
from scopeproof_core.verification.sheet_pack import (
    MAX_PLAN_BYTES,
    SheetPlan,
    compare_sheet_plan,
    rule_sheet_plan,
    sheet_plan,
)
from scopeproof_core.verification.worksheet_archive import (
    MAX_WORKBOOK_BYTES,
    WorksheetArchive,
    returned_files,
)
from scopeproof_core.verification.worksheet_ci import (
    RerunChoice,
    compare_workbook_reruns,
    compare_worksheet_rerun,
    inspect_worksheet_ci,
    reveal_rerun_tests,
    scan_workbook,
    scan_worksheet,
    workbook_inputs,
)
from scopeproof_core.verification.worksheet_retests import plan_retests
from scopeproof_core.version import __version__

_BINARY = getattr(os, "O_BINARY", 0)

EXPORT_RENDERERS = {
    "json": export_json,
    "markdown": export_markdown,
    "csv": export_csv,
    "html": export_html,
}

REPORT_SUFFIX_FORMATS = {
    ".md": "markdown",
    ".json": "json",
    ".csv": "csv",
    ".html": "html",
}

COMPARISON_RENDERERS = {
    "json": export_comparison_json,
    "markdown": export_comparison_markdown,
}


def _report_target(value: str | None):
    if value is None:
        return None
    path = Path(value)
    report_format = REPORT_SUFFIX_FORMATS.get(path.suffix.lower())
    if report_format is None:
        raise ValueError("report path must end in .md, .json, .csv, or .html")
    if path.exists():
        raise FileExistsError(f"report path already exists: {path}")
    return path, EXPORT_RENDERERS[report_format]


def _criteria_from_file(path: Path) -> list[Criterion]:
    return _criteria_from_text(path.read_text(encoding="utf-8"))


def _criteria_from_text(source_text: str) -> list[Criterion]:
    drafts = parse_criteria(source_text)
    if not drafts:
        raise ValueError("requirements file must contain at least one non-empty criterion")
    return [Criterion(criterion_id=draft.criterion_id, text=draft.text) for draft in drafts]


def _criteria_for_args(args: argparse.Namespace, source_text: str) -> list[Criterion]:
    if args.criteria is None:
        return _criteria_from_text(source_text)
    payload = _read_bounded_regular_file(
        Path(args.criteria), max_bytes=MAX_CRITERIA_DOCUMENT_BYTES,
        label="normalized criteria document",
    )
    require_unique_json_fields(payload, artifact="criteria artifact")
    document = NormalizedCriteriaDocument.model_validate_json(payload)
    return document.criteria_for_source(source_text)


def _build_bundle(
    snapshot: PullRequestSnapshot,
    criteria: list[Criterion],
    source_text: str,
    criteria_source_provenance: CriteriaSourceProvenance,
    research_case_id: str | None = None,
    input_origin: ReviewInputOrigin = ReviewInputOrigin.LEGACY_UNKNOWN,
) -> ReviewBundle:
    require_verified_public_origin(snapshot.repository_visibility, input_origin)
    if input_origin is ReviewInputOrigin.LIVE_PUBLIC_GITHUB and pr_description_changed(
        snapshot, criteria_source_provenance.source_uri, criteria_source_provenance.source_revision,
    ):
        raise ValueError(
            "The PR description changed. Review the current requirements and confirm the "
            "criteria with the updated source revision before analysis."
        )
    review = Review(
        repository=snapshot.repository,
        repository_visibility=snapshot.repository_visibility,
        pr_number=snapshot.pr_number,
        base_sha=snapshot.base_sha,
        head_sha=snapshot.head_sha,
        check_state=snapshot.check_state,
        ci_observation=snapshot.ci_observation,
        criteria_confirmed=True,
        criteria_source_provenance=criteria_source_provenance,
        ingestion_state=snapshot.ingestion_state,
        ingestion_warnings=snapshot.warnings,
        skipped_files=snapshot.skipped_files,
        changed_file_inventory=snapshot.scope_inventory(),
        input_origin=input_origin,
        analysis_source_identity=current_core_source_identity(),
    )
    retrieval_result = retrieve_evidence_with_diagnostics(snapshot, criteria)
    evidence = retrieval_result.evidence
    findings = build_findings(criteria, evidence, snapshot.ingestion_state)
    gate = evaluate_gate(review, criteria, findings, [], evidence)
    return ReviewBundle(
        review=review,
        source_text=source_text,
        criteria=criteria,
        evidence=evidence,
        retrieval_diagnostics=retrieval_result.diagnostics,
        findings=findings,
        gate=gate,
        research_context=(
            ResearchContext(
                case_id=research_case_id,
                boundary_note=(
                    "This public engineering research case does not advance Stage 1 "
                    "and is not customer or Alpha validation."
                ),
            )
            if research_case_id is not None
            else None
        ),
    )


def _review(args: argparse.Namespace) -> int:
    report_target = _report_target(args.report)
    storage_dir = Path(args.storage_dir)
    store = JsonReviewStore(storage_dir)
    if report_target is not None:
        store.require_export_destination(report_target[0])
    requirements_path = Path(args.requirements)
    source_text = read_exact_utf8_text(requirements_path)
    criteria = _criteria_for_args(args, source_text)
    provenance = validate_criteria_source_confirmation(
        Path(args.confirmation),
        source_text=source_text,
        criteria=criteria,
    )
    if args.fixture:
        fixture_text = Path(args.fixture).read_text(encoding="utf-8")
        snapshot = PullRequestSnapshot.model_validate_json(fixture_text)
    else:
        snapshot = GitHubClient(token=args.token or None).fetch_pull_request(args.pr)
    bundle = _build_bundle(
        snapshot,
        criteria,
        source_text,
        provenance,
        args.research_case_id,
        (
            ReviewInputOrigin.LOCAL_FIXTURE
            if args.fixture
            else ReviewInputOrigin.LIVE_PUBLIC_GITHUB
        ),
    )
    state = new_review_state(bundle)
    metadata = {
        "review_id": state.review.review_id,
        "verdict": bundle.gate.verdict.value,
        "base_sha": bundle.review.base_sha,
        "head_sha": bundle.review.head_sha,
        "ingestion_state": bundle.review.ingestion_state.value,
        "ingestion_warnings": bundle.review.ingestion_warnings,
        "skipped_files": bundle.review.skipped_files,
        "ci_state": bundle.review.ci_observation.state.value,
        "ci_reason": bundle.review.ci_observation.reason,
        "ci_total_check_runs": bundle.review.ci_observation.total_check_runs,
        "ci_successful_check_runs": bundle.review.ci_observation.successful_check_runs,
        "ci_pending_check_runs": bundle.review.ci_observation.pending_check_runs,
        "ci_failing_check_runs": bundle.review.ci_observation.failing_check_runs,
        "ci_neutral_check_runs": bundle.review.ci_observation.neutral_check_runs,
        "ci_skipped_check_runs": bundle.review.ci_observation.skipped_check_runs,
        "ci_concrete_legacy_status_count": (
            bundle.review.ci_observation.concrete_legacy_status_count
        ),
        "skipped_check_names": bundle.review.ci_observation.skipped_check_names,
        "ci_collection_complete": bundle.review.ci_observation.collection_complete,
        "ci_collection_notes": bundle.review.ci_observation.collection_notes,
        "candidate_evidence": [
            {
                "criterion_id": item.criterion_id,
                "evidence_type": item.evidence_type.value,
                "evidence_level": item.evidence_level.value,
            }
            for item in sorted(
                bundle.evidence,
                key=lambda item: (
                    item.criterion_id,
                    item.evidence_type.value,
                    item.evidence_level.value,
                    item.evidence_id,
                ),
            )
        ],
        "candidate_evidence_proves_correctness": bundle.candidate_evidence_proves_correctness,
        "candidate_evidence_boundary": "Candidate evidence does not prove correctness.",
        "runtime_verification_state": bundle.runtime_verification_state.value,
        "reviewer_decision_state": bundle.reviewer_decision_state.value,
        "gate_reason_codes": bundle.gate.reason_codes,
        "blocking_criteria": bundle.gate.blocking_criteria,
        "criteria_source_provenance": provenance.model_dump(mode="json"),
    }
    if bundle.research_context is not None:
        metadata.update(
            {
                "research_case_id": bundle.research_context.case_id,
                "research_classification": bundle.research_context.classification,
                "stage1_credit": bundle.research_context.stage1_credit,
                "research_boundary_note": bundle.research_context.boundary_note,
            }
        )
    report_receipt = None
    if report_target is not None:
        report_path, renderer = report_target
        report_receipt = atomic_create_text_with_receipt(report_path, renderer(state))
        metadata["report"] = str(report_path)
    try:
        path = store.save(state)
    except BaseException as save_error:
        try:
            committed = store.load(state.review.review_id)
        except BaseException:
            if report_receipt is not None:
                rollback_created_file(report_receipt)
            raise save_error from None
        if committed != state:
            if report_receipt is not None:
                rollback_created_file(report_receipt)
            raise save_error from None
        path = storage_dir / f"{state.review.review_id}.json"
    metadata["record"] = str(path)
    print(json.dumps(metadata, sort_keys=True))
    return 0


def _export(args: argparse.Namespace) -> int:
    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load(args.review_id) as state:
        print(EXPORT_RENDERERS[args.format](state), end="")
    return 0


def _require_saved_fingerprint(state: ReviewState, expected: str | None) -> None:
    if expected is not None and JsonReviewStore.state_fingerprint(state) != expected:
        raise ValueError("Saved review changed. Inspect it again and refresh the fingerprint.")


def _read_idea_reply(source: str, expected: str | None) -> str:
    if expected is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise ValueError("Use the 64 hexadecimal characters from the reply preview.")
    raw = (
        sys.stdin.buffer.read(MAX_REPLY_BYTES + 1) if source == "-"
        else _read_bounded_regular_file(
            Path(source), max_bytes=MAX_REPLY_BYTES, label="Assistant reply",
        )
    )
    if len(raw) > MAX_REPLY_BYTES:
        raise ValueError("Assistant reply exceeds the byte limit")
    if expected is not None and sha256(raw).hexdigest() != expected.lower():
        raise ValueError("Assistant reply changed. Review the numbered questions again.")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Use a UTF-8 JSON assistant reply.") from None


def _plan_ideas(
    plan: VerificationPlan, context: str, raw: str | None, worksheet: int | None,
) -> str:
    if worksheet is not None:
        if raw is None:
            raise ValueError("--worksheet requires --idea-reply.")
        return check_worksheet(plan, context, raw, worksheet)
    request = IdeaRequest.for_plan(plan, context)
    if request is None:
        raise ValueError("This requirement is too long for a single request. Use the full check.")
    if raw is None:
        return request.prompt()
    ideas = request.read(raw)
    if not ideas:
        return plan.text() + "\n\nNo ideas proposed. Use the confirmed wording and check above."
    guidance = request.unquoted_guidance(ideas)
    manual = []
    alternatives = request.other_focus_checks(ideas)
    for check in (*request.manual_checks(ideas), *alternatives):
        if alternatives and check == alternatives[0]:
            manual.append("Other checks for quoted wording")
        flags = f"--focus {check.focus}"
        if check.limit_number:
            flags += f" --limit-number {check.limit_number}"
        elif check.focus != "boundary":
            flags += f" --sentence-number {check.number}"
        manual.append(
            f"Sentence {check.number} · {flags} --expected-check-context {request.context}"
        )
    if manual:
        manual = ["", "For a separate manual check, replace --idea-reply FILE with", *manual]
    return "\n".join([
        plan.text(), "",
        "ScopeProof questions for assistant-selected phrases and topics.",
        "No test ran and no evidence was added.",
        *([guidance] if guidance else []),
        *(f"{i}. {idea.text()}" for i, idea in enumerate(ideas, start=1)),
        *manual,
        "",
        "To pin this reply, replace N with a question number and add",
        f"--worksheet N --expected-reply-sha256 {sha256(raw.encode()).hexdigest()}",
    ])


def _read_saved_comparison(path: str) -> bytes:
    return _read_bounded_regular_file(
        Path(path), max_bytes=MAX_CI_CONTINUATION_BYTES, label="Saved CI comparison",
    )


def _saved_comparison(bundle: ReviewBundle, saved: bytes) -> CIStatusComparison:
    try:
        return load_ci_continuation(bundle, saved)
    except ValueError:
        raise ValueError(
            "Check the saved comparison, review ID, commit and criteria revision."
        ) from None


def _plan_ci(bundle: ReviewBundle, args: argparse.Namespace) -> tuple[tuple[str, ...], str]:
    """Bind each request to the supplied bytes, excluding the details from assistant text."""
    display = args.include_ci_rechecks or (
        not args.idea_request and args.worksheet is None and args.focus is None
    )
    if args.saved_comparison is not None:
        comparison = _saved_comparison(bundle, _read_saved_comparison(args.saved_comparison))
    elif args.manifest is not None:
        manifest, payload = _read_ci_snapshot_manifest(Path(args.manifest))
        if args.previous_manifest is None:
            digest, text = check_manifest_context(
                bundle, manifest, payload, args.criterion if display else None,
                worksheet=args.include_ci_rechecks,
            )
            return (digest,), text
        _, previous = _read_ci_snapshot_manifest(Path(args.previous_manifest))
        comparison = compare_ci_status(bundle, previous, payload)
    else:
        return (), ""
    if args.include_ci_rechecks:
        text = worksheet_ci_rechecks(
            args.criterion,
            ((comparison.previous_sha256, comparison.previous_snapshot.criteria),
             (comparison.current_sha256, comparison.current_snapshot.criteria)),
            comparison.conflicting_observations(), comparison.test_changes(),
            attempts=WorksheetReports.from_snapshots(
                comparison.previous_snapshot, comparison.current_snapshot,
            ),
            sources=WorksheetSourceChecks.for_requirement(
                args.criterion, requirement_reviews(comparison),
                comparison.previous_sha256, comparison.current_sha256,
            ),
        )
    else:
        text = check_ci_text(comparison, args.criterion) if display else ""
    return (comparison.previous_sha256, comparison.current_sha256), text


def _session_ci(
    bundle: ReviewBundle, args: argparse.Namespace,
) -> tuple[
    tuple[str, ...], Callable[[str], str] | None, QuestionReports, tuple[RecoverySource, ...],
]:
    """Validate once for the entire selection. Expose report positions, never case names."""
    if args.previous_manifest and not args.manifest:
        raise ValueError("--previous-manifest requires --manifest.")
    if args.saved_comparison:
        comparison = _saved_comparison(bundle, _read_saved_comparison(args.saved_comparison))
    elif args.manifest:
        manifest, payload = _read_ci_snapshot_manifest(Path(args.manifest))
        if args.previous_manifest:
            _, previous = _read_ci_snapshot_manifest(Path(args.previous_manifest))
            comparison = compare_ci_status(bundle, previous, payload)
        else:
            comparison = None
            current = build_ci_status_snapshot(
                bundle, manifest, manifest_payload=payload, source="local-file",
            )
    else:
        return (), None, QuestionReports(), ()

    if comparison is not None:
        snapshots = (comparison.previous_snapshot, comparison.current_snapshot)
        rows = requirement_reviews(comparison)
        conflicts, changes = comparison.conflicting_observations(), comparison.test_changes()
    else:
        snapshots = (current,)
        rows = manifest_requirement_reviews(
            bundle, current.manifest, current.criteria, manifest_sha256=current.manifest_sha256,
        )
        conflicts, changes = (), ()
    inputs = tuple((s.manifest_sha256, s.criteria) for s in snapshots)
    digests = tuple(s.manifest_sha256 for s in snapshots)
    attempts = WorksheetReports.from_snapshots(*snapshots)
    by_id = {row.criterion_id: row for row in rows}

    def recheck(cid: str) -> str:
        row = by_id[cid]
        details = worksheet_ci_rechecks(
            cid, inputs, conflicts, changes, attempts=attempts,
            sources=WorksheetSourceChecks.for_requirement(cid, rows, *digests),
        )
        return "\n".join((row.input_transition or row.reported_ci, row.evidence, details))

    sources = ()
    if getattr(args, "recovery_plan", False):
        sources = RecoverySource.from_comparison(comparison) if comparison is not None else (
            RecoverySource.capture(
                current.manifest, current.manifest_sha256, current.reviewed_head_sha,
            ),
        )
    return digests, recheck, QuestionReports(
        snapshots[-1].criteria, snapshots[0].criteria if comparison is not None else (), conflicts,
    ), sources


def _plan_session(
    bundle: ReviewBundle, args: argparse.Namespace, digests: tuple[str, ...], reply: str | None,
    *, interaction: InteractionGuide | None = None,
) -> str:
    selected = interaction.checks if interaction else args.criterion
    plain = export_session(
        bundle, args.reviewer, selected, planned_ci=digests, interaction=interaction,
    )
    if not args.idea_request and reply is None:
        return plain
    request = SessionIdeaRequest.from_sheet(read_sheet(plain.encode()))
    if reply is None:
        return request.prompt()
    suggestions = request.read(reply)
    choices = {selected[n - 1]: idea for n, idea in suggestions.items()}
    if not args.use_question:
        plans = verification_plans(bundle)
        return "\n\n".join((
            "Local preview. No check ran. Each extra question is optional.",
            *(compare_question(plans[cid], choices.get(cid)) for cid in selected),
            "Keep the original selection. Add --use-question AC-XX for each question "
            f"you want and --expected-reply-sha256 {sha256(reply.encode()).hexdigest()}",
        ))
    chosen = set(args.use_question)
    if len(chosen) != len(args.use_question) or chosen - choices.keys():
        raise ValueError("Choose each question once from the numbered preview.")
    return export_session(
        bundle, args.reviewer, selected, planned_ci=digests, interaction=interaction,
        extras={cid: choices[cid] for cid in args.use_question},
    )


def _rerun_choices(args: argparse.Namespace) -> tuple[RerunChoice, ...]:
    if not args.rerun_sheet:
        return ()
    if not args.compare_rerun or len(args.rerun_sheet) > len(args.compare_rerun):
        raise ValueError("Choose a worksheet only for an ambiguous --compare-rerun file.")
    try:
        return tuple(
            RerunChoice(file_number=int(n), sheet_number=int(s), preview_sha256=digest)
            for n, s, digest in args.rerun_sheet
        )
    except ValueError:
        raise ValueError("Choose file and worksheet numbers from the current preview.") from None


def _worksheet_ci(args: argparse.Namespace) -> int:
    raw = _read_bounded_regular_file(
        Path(args.worksheet), max_bytes=MAX_WORKBOOK_BYTES, label="Verification worksheet",
    )
    archive = raw.startswith(b"PK")
    routes = _rerun_choices(args)
    if routes and (not archive or args.sheet_number is not None):
        raise ValueError("Use --rerun-sheet for an ambiguous worksheet ZIP batch only.")
    book = WorksheetArchive.read(raw) if archive else WorksheetArchive(sheets=(read_sheet(raw),))
    if not all(sheet.for_reviewer(args.reviewer) for sheet in book.sheets):
        raise ValueError("Use the same reviewer as the original verification session.")
    if len(args.manifest) > 2 * len(book.sheets):
        raise ValueError("Choose up to two original CI files per worksheet.")
    sources = workbook_inputs(book, [
        _read_bounded_regular_file(Path(p), max_bytes=MAX_CI_CONTINUATION_BYTES, label="CI input")
        for p in args.manifest
    ])
    if args.plan_retests or (args.reveal_test_ids is not None and not args.compare_rerun):
        number = args.sheet_number if archive else 1
        if (
            not args.plan_retests or args.compare_rerun or args.scan_workbook
            or args.candidate_zip is not None or (not archive and args.sheet_number is not None)
            or number is None or not 1 <= number <= len(book.sheets)
        ):
            raise ValueError("Use --plan-retests alone with one worksheet. Select a ZIP sheet.")
        selection = plan_retests(
            book.sheets[number - 1], sources.files[number - 1], only=args.criterion,
        )
        _print_check(
            selection.reveal(args.reveal_test_ids) if args.reveal_test_ids is not None
            else selection.preview.model_dump_json(indent=2)
        )
        return 0
    if args.compare_rerun is not None:
        batch = archive and args.sheet_number is None
        number = args.sheet_number if archive else 1
        if (
            args.scan_workbook or args.criterion is not None
            or (args.candidate_zip is not None and args.reveal_test_ids is not None)
            or (not archive and args.sheet_number is not None)
            or len(args.compare_rerun) > (len(book.sheets) if batch else 1)
            or (not batch and not 1 <= number <= len(book.sheets))
        ):
            raise ValueError(
                "Choose one proposal per worksheet. Search a ZIP separately from ID lookup."
            )
        candidates = [
            _read_bounded_regular_file(
                Path(path), max_bytes=MAX_CI_CONTINUATION_BYTES, label="Proposed CI",
            ) for path in args.compare_rerun
        ]
        if args.reveal_test_ids is not None:
            if batch:
                raise ValueError("Choose one ZIP worksheet with --sheet-number to reveal IDs.")
            _print_check(reveal_rerun_tests(
                book.sheets[number - 1], sources.files[number - 1], candidates[0],
                args.reveal_test_ids,
            ))
            return 0
        reports = ReportArchive.read(_read_bounded_regular_file(
            Path(args.candidate_zip), max_bytes=MAX_CI_ARTIFACT_BYTES, label="Candidate ZIP",
        )) if args.candidate_zip is not None else None
        result = (
            compare_workbook_reruns(book, sources, candidates, archive=reports, choices=routes)
            if batch
            else compare_worksheet_rerun(
                book.sheets[number - 1], sources.files[number - 1], candidates[0], archive=reports,
            )
        )
        _print_check(result.model_dump_json(indent=2))
        return 0
    if args.scan_workbook:
        if (
            not archive or not args.candidate_zip or args.criterion is not None
            or args.sheet_number is not None
        ):
            raise ValueError("Use --scan-workbook with a worksheet ZIP and --candidate-zip only.")
        candidate = _read_bounded_regular_file(
            Path(args.candidate_zip), max_bytes=MAX_CI_ARTIFACT_BYTES, label="Candidate ZIP",
        )
        _print_check(scan_workbook(book, sources, candidate).index.model_dump_json(indent=2))
        return 0
    if archive and args.criterion is None and args.sheet_number is None and not args.candidate_zip:
        _print_check(sources.summary.model_dump_json(indent=2))
        return 0
    number = args.sheet_number if archive else 1
    if (
        (args.criterion is None and not args.candidate_zip)
        or number is None or not 1 <= number <= len(book.sheets)
        or (not archive and args.sheet_number is not None)
    ):
        raise ValueError(
            "Choose --criterion or --candidate-zip and, for a ZIP, --sheet-number starting at 1."
        )
    sheet = book.sheets[number - 1]
    reports = sources.files[number - 1]
    candidate = None
    if args.candidate_zip is not None:
        candidate = _read_bounded_regular_file(
            Path(args.candidate_zip), max_bytes=MAX_CI_ARTIFACT_BYTES, label="Candidate ZIP",
        )
        if args.criterion is None:
            _print_check(scan_worksheet(sheet, reports, candidate).model_dump_json(indent=2))
            return 0
    result = inspect_worksheet_ci(sheet, args.criterion, reports, candidate_zip=candidate)
    _print_check(result.model_dump_json(indent=2))
    return 0


def _verification_session(args: argparse.Namespace) -> int:
    pairs = bool(args.pair_request or args.pair or args.pair_reply is not None)
    if pairs and (
        not args.criterion or len(args.criterion) < 2 or (args.pair and len(args.criterion) != 2)
        or ((args.scenario or args.preview_scenarios) and args.use_pair is None)
    ):
        raise ValueError("Select two checks for a manual pair or at least two for suggestions.")
    if (args.use_pair is None) != (args.pair_sha256 is None) or (
        args.use_pair is not None and not (args.pair or args.pair_reply is not None)
    ):
        raise ValueError("Use --use-pair and --pair-sha256 with a manual pair or reply.")
    if pairs and args.use_pair is None and (
        args.idea_request or args.idea_reply is not None or args.recovery_plan
    ):
        raise ValueError("Choose a pair with --use-pair and --pair-sha256 first.")
    pair_reply = (
        _read_idea_reply(args.pair_reply, None) if args.pair_reply is not None else None
    )
    if args.recovery_plan and (
        not args.criterion or not (args.manifest or args.saved_comparison)
        or args.idea_request or args.idea_reply is not None
        or args.preview_scenarios or args.scenario
    ):
        raise ValueError("Use --recovery-plan with selected checks and the original CI inputs.")
    if args.preview_scenarios or args.scenario or args.scenarios_sha256 is not None:
        if not args.criterion or args.idea_request or (args.idea_reply and not args.use_question):
            raise ValueError("Preview cases on selected checks with any questions already chosen.")
        if bool(args.scenario) != (args.scenarios_sha256 is not None):
            raise ValueError("Use --scenario with the digest from --preview-scenarios.")
    if (args.idea_request or args.idea_reply is not None) and not args.criterion:
        raise ValueError("Choose open checks with --criterion before asking for ideas.")
    if args.use_question and not args.expected_reply_sha256:
        raise ValueError("Preview the reply and supply --expected-reply-sha256.")
    if args.expected_reply_sha256 is not None and args.idea_reply is None:
        raise ValueError("--expected-reply-sha256 requires --idea-reply.")
    reply = (
        _read_idea_reply(args.idea_reply, args.expected_reply_sha256)
        if args.idea_reply is not None else None
    )
    if (args.remaining is not None or args.unfinished is not None) and not args.inspect:
        raise ValueError("--remaining and --unfinished require an --inspect preview.")
    if args.repeat_matches is not None and not args.replan:
        raise ValueError("--repeat-matches requires a --replan preview.")
    if (
        args.repeat_check or args.repeat_case or args.repeat_unfinished or args.repeat_as
        or args.repeat_question or args.repeat_interaction is not None
    ) and args.repeat_matches is None:
        raise ValueError("Select repeats with --repeat-matches from a --replan preview.")
    sheet_path = args.replan or args.inspect
    payload = (
        _read_bounded_regular_file(
            Path(sheet_path), max_bytes=MAX_SESSION_BYTES, label="Verification session",
        ) if sheet_path else None
    )
    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load(args.review_id) as state:
        _require_saved_fingerprint(state, args.expected_state_fingerprint)
        if state.bundle is None:
            raise ValueError("Choose a saved review with a confirmed analysis.")
        digests, recheck, reports, sources = _session_ci(state.bundle, args)
        if pairs:
            plain = export_session(state.bundle, args.reviewer, args.criterion, planned_ci=digests)
            sheet = read_sheet(plain.encode())
            if args.pair_request:
                output = interaction_request(sheet).prompt()
            else:
                menu = interaction_menu(
                    sheet, verification_plans(state.bundle), reports.current,
                    manual=Pair(first=1, second=2, focus=args.pair) if args.pair else None,
                    reply=pair_reply,
                )
                if args.use_pair is None:
                    output = menu.model_dump_json(indent=2)
                else:
                    chosen = menu.select(args.use_pair, args.pair_sha256)
                    output = _plan_session(state.bundle, args, digests, reply, interaction=chosen)
        elif args.related:
            plans = verification_plans(state.bundle)
            output = related_checks(plans, reports.current).model_dump_json(indent=2)
        elif payload is None:
            output = _plan_session(state.bundle, args, digests, reply)
        elif args.replan:
            preview = replan_session(state.bundle, args.reviewer, payload, supplied_ci=digests)
            if args.repeat_matches is None:
                output = preview.model_dump_json(indent=2)
            else:
                selected = preview.select_checks(
                    args.repeat_check or (), args.repeat_as, unfinished=args.repeat_unfinished,
                )
                output = preview.fresh_session(
                    state.bundle, args.reviewer, args.repeat_matches, selected,
                    cases=args.repeat_case, questions=args.repeat_question,
                    interaction=args.repeat_interaction,
                )
        else:
            summary = review_session(
                state.bundle, args.reviewer, payload, supplied_ci=digests, recheck=recheck,
            )
            output = (
                summary.export_unfinished(args.unfinished) if args.unfinished is not None
                else summary.export_remaining(args.remaining) if args.remaining is not None
                else summary.model_dump_json(indent=2)
            )
        if args.recovery_plan:
            output = recovery_checklist(
                read_sheet(output.encode()), sources, reports.current, reports.disagreements,
            ).model_dump_json(indent=2)
        if args.preview_scenarios or args.scenario:
            blank = read_sheet(output.encode())
            menu = ScenarioMenu.for_sheet(blank)
            if args.preview_scenarios:
                output = menu.model_dump_json(indent=2)
            else:
                output = export_session(
                    state.bundle, args.reviewer, [c.criterion_id for c in blank.checks],
                    planned_ci=digests, interaction=blank.checks[0].interaction,
                    extras={c.criterion_id: c.extra for c in blank.checks if c.extra},
                    guides=menu.select(args.scenarios_sha256, args.scenario),
                )
    print(output)
    return 0


def _print_check(output: str) -> None:
    if any(c not in "\n\t" and not c.isprintable() for c in output):
        raise ValueError("The check contains characters unsafe to display in a terminal.")
    print(output)


def _explain(args: argparse.Namespace) -> int:
    selected = bool(args.case or args.additional_case)
    cases = args.preview_cases or selected or args.cases_sha256 is not None
    if cases and (
        not args.reviewer.strip() or (not args.challenge and args.challenge_reply is None)
        or selected != (args.cases_sha256 is not None) or (args.preview_cases and selected)
        or (args.additional_case and args.challenge_reply is None)
    ):
        raise ValueError(
            "Choose a reviewer and a manual question or reply. Use --preview-cases first, "
            "then --case or --additional-case with --cases-sha256."
        )
    if (args.challenge_request or args.challenge_reply is not None) and not args.reviewer.strip():
        raise ValueError("Supply --reviewer for a local assistant request or reply.")
    raw = _read_idea_reply(args.challenge_reply, None) if args.challenge_reply is not None else None
    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load(args.review_id) as state:
        _require_saved_fingerprint(state, args.expected_state_fingerprint)
        if not state.bundle:
            raise ValueError("Choose a saved review with a confirmed analysis.")
        digests, recheck, reports, _ = _session_ci(state.bundle, args)
        brief = decision_brief(state.bundle, args.criterion, recheck=recheck)
        output = brief.text()
        if args.challenge or args.challenge_request or raw is not None:
            context = json.dumps([
                "cli", JsonReviewStore.state_fingerprint(state), args.reviewer.strip(), *digests,
            ])
            if cases:
                menu = challenge_cases(
                    state.bundle, args.reviewer, brief, context, planned_ci=digests,
                    manual=args.challenge, reply=raw,
                )
                if args.preview_cases:
                    _print_check(menu.model_dump_json(indent=2))
                else:
                    _print_check(export_session(
                        state.bundle, args.reviewer, [args.criterion], planned_ci=digests,
                        guides=menu.select_cases(
                            args.cases_sha256, args.case, args.additional_case,
                        ),
                    ))
                return 0
            text = challenge_text(
                brief, reports, manual=args.challenge, context=context, reply=raw,
            )
            # A copyable request must never include the local evidence beside it.
            output = text if args.challenge_request else f"{output}\n\n{text}"
    _print_check(output)
    return 0


def _plan_check(args: argparse.Namespace) -> int:
    if args.expected_check_context is not None and args.focus is None:
        raise ValueError("--expected-check-context requires --focus.")
    if args.limit_number is not None and args.focus != "boundary":
        raise ValueError("--limit-number requires --focus boundary.")
    if args.sentence_number is not None and args.focus not in SENTENCE_FOCUSES:
        raise ValueError("--sentence-number requires --focus condition, rate or prohibition.")
    if args.previous_manifest is not None and args.manifest is None:
        raise ValueError("--previous-manifest requires --manifest.")
    if args.include_ci_rechecks:
        if args.worksheet is None and args.focus is None:
            raise ValueError("Choose a worksheet with --focus or --worksheet first.")
        if args.manifest is None and args.saved_comparison is None:
            raise ValueError("--include-ci-rechecks requires a CI input.")
    if args.worksheet is not None and args.idea_reply is None:
        raise ValueError("--worksheet requires --idea-reply.")
    if args.expected_reply_sha256 is not None and args.worksheet is None:
        raise ValueError("--expected-reply-sha256 requires --worksheet.")
    with_ideas = args.idea_request or args.idea_reply is not None
    if with_ideas and not args.reviewer.strip():
        raise ValueError("Supply --reviewer for a local assistant request or reply.")
    # Never wait for piped input while holding a saved-review lock.
    raw = (
        _read_idea_reply(args.idea_reply, args.expected_reply_sha256)
        if args.idea_reply is not None else None
    )
    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load(args.review_id) as state:
        _require_saved_fingerprint(state, args.expected_state_fingerprint)
        plan = verification_plan(state.bundle, args.criterion) if state.bundle else None
        if plan is None:
            raise ValueError("Choose an open criterion in a confirmed, complete current review.")
        digests, ci_text = _plan_ci(state.bundle, args)
        if with_ideas or args.focus is not None:
            context = json.dumps([
                "cli", JsonReviewStore.state_fingerprint(state), args.reviewer.strip(), *digests,
            ])
        if args.focus is not None:
            binding = IdeaRequest.check_context(plan, context)
            if args.expected_check_context is not None and args.expected_check_context != binding:
                raise ValueError(
                    "This choice belongs to a different check. Preview the current requirement, "
                    "reviewer and CI inputs again."
                )
            pin = f"--expected-check-context {binding}"
            output = manual_worksheet(
                plan, args.focus, limit_number=args.limit_number,
                sentence_number=args.sentence_number,
            )
            if args.sentence_number is None and (
                choices := sentence_choices(plan.requirement, args.focus)
            ):
                output += f"\n\nChoose one {args.focus} with --sentence-number N {pin}\n"
                output += "\n".join(f"{n} · {s}" for n, (s, _) in choices.items())
            if args.focus == "boundary" and args.limit_number is None:
                options = boundary_choices(plan.requirement)
                if options:
                    output += f"\n\nChoose one limit with --limit-number N {pin}\n" + "\n".join(
                        f"{n} · {sentence}" for n, (sentence, _) in enumerate(options, 1)
                    )
        elif with_ideas:
            output = _plan_ideas(plan, context, raw, args.worksheet)
        else:
            output = plan.text()
        if ci_text:
            output += "\n\n" + ci_text
        _print_check(output)
    return 0


def _read_ci_snapshot_manifest(path: Path) -> tuple[CIStatusManifest, bytes]:
    payload = _read_bounded_regular_file(
        path, max_bytes=MAX_CI_STATUS_BYTES, label="CI status manifest",
    )
    try:
        manifest = load_ci_status_manifest(payload)
    except ValidationError:
        raise ValueError("CI status manifest does not match the supported format") from None
    return manifest, payload


def _print_ci_note_check(
    state: ReviewState, digests: tuple[str, ...], args: argparse.Namespace,
    *, links_sha256: str | None, source: CIStatusSnapshot | CIStatusComparison,
) -> int:
    # Both snapshot and comparison validation require an exact-commit run in every input.
    checks = ()
    if args.history_position is not None:
        checks = (check_retained_decision_note(
            state, digests, history_position=args.history_position,
            decision_event=args.decision_event, links_sha256=links_sha256,
        ),)
    elif args.all_decisions:
        checks = check_decision_history(
            state, digests, covers_commit=True, links_sha256=links_sha256,
        )
    if not checks:
        checks = (check_decision_note(
            state, digests, covers_commit=True, decision_event=args.decision_event,
            links_sha256=links_sha256,
        ),)
    trace = None
    if args.criterion is not None and checks[0].status == "match":
        trace = decision_ci_positions(
            source, args.criterion, decision_event=args.decision_event,
            historical=args.history_position is not None,
        )
    outcome_warnings = note_result_warnings(source)
    for check in checks:
        print(check.message, *(outcome_warnings if check.status == "match" else ()))
    if trace:
        print(trace)
    # A superseded match cannot override the latest decision.
    return int(checks[0].status != "match")


def _read_link_sources(args: argparse.Namespace) -> tuple[tuple[bytes, ...], bytes | None]:
    if not args.link_report and not args.mapping_template:
        return (), None
    if args.command == "ci-snapshot" and args.format == "comparison-json":
        raise ValueError("Reattached link sources cannot be stored in comparison JSON.")
    if len(args.link_report) > MAX_GUIDED_ATTEMPTS or len(args.mapping_template) > 1:
        raise ValueError(
            f"Supply up to {MAX_GUIDED_ATTEMPTS} link reports and one mapping template."
        )
    reports = tuple(
        _read_bounded_regular_file(
            Path(path), max_bytes=MAX_CI_STATUS_BYTES, label="CI link report",
        ) for path in args.link_report
    )
    template = None
    if args.mapping_template:
        template = _read_bounded_regular_file(
            Path(args.mapping_template[0]), max_bytes=MAX_CI_STATUS_BYTES,
            label="CI mapping template",
        )
    return reports, template


def _check_run_reports(
    args: argparse.Namespace, bundle: ReviewBundle, manifest: CIStatusManifest, digest: str,
    previous: CIStatusManifest | None,
) -> ReportFingerprints | None:
    if args.command != "ci-snapshot" or not args.run_report:
        return None
    if args.format == "comparison-json":
        raise ValueError("Report fingerprints require HTML output.")
    paths = dict(args.run_report)
    if len(paths) != len(args.run_report) or len(paths) > MAX_GUIDED_ATTEMPTS:
        raise ValueError(f"Supply up to {MAX_GUIDED_ATTEMPTS} distinct run reports.")
    reports = []
    for run in manifest.runs:
        if (path := paths.pop(run.run_id, None)) is None:
            continue
        raw = _read_bounded_regular_file(
            Path(path), max_bytes=MAX_CI_STATUS_BYTES, label="CI report",
        )
        result = check_ci_report(bundle, manifest, run.run_id, raw, previous=previous)
        if not result.matches:
            raise ValueError(result.summary)
        reports.append(result.fingerprint())
    if paths:
        raise ValueError("Choose run IDs from the current manifest.")
    return ReportFingerprints(manifest_sha256=digest, reports=tuple(reports))


def _list_ci_runs(
    bundle: ReviewBundle, manifest: CIStatusManifest, previous: CIStatusManifest | None,
    criterion: str | None, *, select_previous: bool, missing_attempts: bool,
) -> int:
    if criterion is not None and criterion not in {c.criterion_id for c in bundle.criteria}:
        raise ValueError("Choose a confirmed requirement ID from this review.")
    targets = report_targets(bundle, manifest, previous=previous, select_previous=select_previous)
    if criterion:
        targets = tuple(row for row in targets if criterion in row.criteria)
    label = "Previous" if select_previous else "Current"
    print(f"{label} input · Reviewed commit · {bundle.review.head_sha}")
    print("No report checked. Counts include skips. Listing runs cannot verify execution "
          "or grant acceptance.")
    if missing_attempts:
        selected = selected_report_manifest(manifest, previous, select_previous=select_previous)
        gaps = missing_actions_attempts(selected, bundle.review.head_sha)
        matches = [gap for gap in gaps if not criterion or criterion in gap.reported_criteria]
        if not matches:
            print("No numbered GitHub Actions gaps found for this selection. Coverage is unknown.")
        for gap in matches:
            print(gap.describe())
            print("  Requirements reported elsewhere in the run · "
                  + (", ".join(gap.reported_criteria) or "None"))
        if matches:
            print("Check the missing jobs and tested commits. No result or mapping is inferred.")
        return 0
    if not targets:
        print("No supplied runs report results for this selection.")
    for row in targets:
        print(f"Run ID · {row.run_id}")
        print(f"  Reported commit · {row.head_sha}")
        if row.github_link:
            print(f"  GitHub Actions link · {row.github_link}")
        print(f"  Tests · {row.test_count} · Requirements · {', '.join(row.criteria) or 'None'}")
        print(f"  {row.problem or 'Choose a report for check-ci-report with this --run-id.'}")
    return 0


def _print_junit_wording(
    bundle: ReviewBundle, manifest: CIStatusManifest, report: ReportCheck,
) -> None:
    """Print only saved mapping positions and fixed reasons for the selected report."""
    if not report.matches or not report.junit_name_sha256:
        print("Wording check skipped. It requires a matching JUnit report with readable names.")
        print(report.boundary)
        return
    mapping = manifest.expected_tests
    cautions = assigned_name_cautions(
        bundle, mapping, named_ids=frozenset(report.junit_name_sha256),
        variants=report.junit_variants, title_lengths=report.junit_title_lengths,
        title_operators=report.junit_title_operators, include_related_ids=False,
        uncertain_parameters=report.junit_uncertain_parameters,
    )
    positions = saved_test_positions(mapping)
    print(
        f"JUnit name hints available for {len(report.junit_name_sha256)} of "
        f"{report.saved_count} tests. Review the assertions separately."
    )
    if not cautions:
        print("No wording warning identified. Some titles may lack comparable wording.")
    for row in cautions:
        position = positions[row.test_id][row.criterion_id]
        print(f"{row.criterion_id} #{position} · {row.reason}")
    print("Wording cannot confirm test links, job or commit. Execution was not verified.")


def _ci_inputs(args: argparse.Namespace) -> int:
    """Validate the same bounded inputs and exact review for export or local note checks."""
    check_only = args.command != "ci-snapshot"
    check_report = args.command == "check-ci-report"
    if not check_only:
        output = Path(args.output)
        suffix = ".json" if args.format == "comparison-json" else ".html"
        if output.suffix.lower() != suffix:
            raise ValueError(f"CI snapshot output must end in {suffix}")
    if check_report:
        receipt = None
        if args.preparation_receipt is not None:
            receipt = _read_preparation_receipt(args.preparation_receipt)
        job_summary = None
        if args.job_summary is not None:
            raw = _read_bounded_regular_file(
                Path(args.job_summary), max_bytes=4 * MAX_JOB_SUMMARY_CHARS,
                label="GitHub job summary",
            )
            try:
                job_summary = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError("Supply a UTF-8 GitHub job summary.") from None
        supplied_report = _read_bounded_regular_file(
            Path(args.report), label="CI report",
            max_bytes=MAX_CI_ARTIFACT_BYTES if args.member is not None else MAX_CI_STATUS_BYTES,
        )
    elif args.command != "list-ci-runs":
        reports, template = _read_link_sources(args)

    if args.saved_comparison is not None:
        if args.manifest is not None or args.previous_manifest is not None:
            raise ValueError("Choose a saved comparison or the original manifests separately.")
        saved = _read_saved_comparison(args.saved_comparison)
    else:
        if args.manifest is None:
            raise ValueError("Supply a CI manifest or --saved-comparison.")
        if not check_only and args.previous_manifest is None and args.format != "html":
            raise ValueError("This format requires two manifests or a saved comparison.")
        saved = None
        manifest, payload = _read_ci_snapshot_manifest(Path(args.manifest))
        if args.previous_manifest is not None:
            _, previous_payload = _read_ci_snapshot_manifest(Path(args.previous_manifest))

    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load(args.review_id) as state:
        bundle = state.bundle
        if args.command == "check-ci-note":
            if args.review_id != state.review.review_id:
                raise ValueError("Saved filename and review identity differ.")
            _require_saved_fingerprint(state, args.expected_state_fingerprint)
            if (
                (args.history_position is not None or args.criterion is not None)
                and (args.decision_event is None or not args.expected_state_fingerprint)
            ):
                raise ValueError(
                    "Retained or criterion checks require --decision-event and "
                    "--expected-state-fingerprint from decision-history."
                )
            if args.history_position is not None:
                bundle = retained_ci_analysis(state, args.history_position, args.decision_event)
        if bundle is None:
            raise ValueError("CI snapshot requires an active analysis in the saved review")

        comparison = None
        if saved is not None:
            comparison = _saved_comparison(bundle, saved)
        elif args.previous_manifest is not None:
            comparison = compare_ci_status(bundle, previous_payload, payload)
        else:
            snapshot = build_ci_status_snapshot(
                bundle, manifest, manifest_payload=payload, source="local-file",
            )
        previous = comparison.previous_manifest if comparison else None
        if args.command == "list-ci-runs":
            return _list_ci_runs(
                bundle, comparison.current_manifest if comparison else manifest,
                previous, args.criterion, select_previous=args.input == "previous",
                missing_attempts=args.missing_attempts,
            )
        if check_report:
            current = comparison.current_manifest if comparison else manifest
            result = check_ci_report(
                bundle, current,
                args.run_id, supplied_report, expected_sha256=args.report_sha256, previous=previous,
                select_previous=args.input == "previous",
                job_summary=job_summary, rebuild_report=args.rebuild_report,
                preparation_receipt=receipt,
                member=args.member, expected_archive_sha256=args.archive_sha256,
                opaque_ids=args.opaque_ids, expected_original_xml_sha256=args.original_xml_sha256,
            )
            if comparison:
                print(f"{args.input.title()} input · Reviewed commit · {state.review.head_sha}")
            print(result.summary)
            if result.archive_sha256:
                print(f"Archive SHA-256 · {result.archive_sha256}")
            if result.original_xml_sha256:
                print(f"Original XML SHA-256 · {result.original_xml_sha256}")
            print(f"Report SHA-256 · {result.sha256}")
            if result.differences:
                print("Saved mapping positions · Saved run → Attached report")
                for row in result.differences:
                    case = f" · XML case #{row.xml_case}" if row.xml_case else ""
                    print(f"{row.mapping_label} · {row.saved_label} → {row.supplied_label}{case}")
            if args.check_junit_wording:
                selected = selected_report_manifest(
                    current, previous, select_previous=args.input == "previous",
                )
                _print_junit_wording(bundle, selected, result)
            else:
                print(result.boundary)
            return int(not result.matches)

        fingerprints = _check_run_reports(
            args, bundle, comparison.current_manifest if comparison else manifest,
            comparison.current_sha256 if comparison else snapshot.manifest_sha256,
            previous=previous,
        )
        audit = None
        if reports or template is not None:
            try:
                audit = compare_supplied_links(
                    bundle, comparison.current_payload if comparison else payload,
                    reports, mapping_source=template, report_fingerprints=fingerprints,
                )
            except ValidationError:
                raise ValueError("Check the supplied link reports and mapping template.") from None

        if check_only:
            digests = (
                (comparison.previous_sha256, comparison.current_sha256)
                if comparison else (snapshot.manifest_sha256,)
            )
            return _print_ci_note_check(
                state, digests, args,
                links_sha256=changed_links_sha256(audit.changes) if audit else None,
                source=comparison if comparison else snapshot,
            )
        if comparison is None:
            report = export_ci_status_snapshot_html(
                snapshot, mapping_audit=audit, report_fingerprints=fingerprints,
            )
        elif args.format == "comparison-json":
            store.require_export_destination(output)
            report = export_ci_continuation(comparison)
        else:
            report = export_ci_comparison_html(
                comparison, group_by_requirement=args.format == "grouped-html", mapping_audit=audit,
                report_fingerprints=fingerprints,
            )
        atomic_create_text(output, report)
        if (reports or template is not None) and audit is None:
            print("No link differences in the supplied sources. Execution was not verified.")
    return 0


def _inbox(args: argparse.Namespace) -> int:
    store = JsonReviewStore(Path(args.storage_dir))
    page = discover_saved_review_page(
        store, page_index=0 if args.page is None else args.page - 1, selection=args.selection,
    )
    print(review_inbox(page, args.query).model_dump_json(indent=2))
    return 0


def _combined_worksheet_reply(args: argparse.Namespace) -> str | None:
    """Read one bounded reply outside the review lock. Route questions after validation."""
    if (
        not args.plan_checks or args.idea_request is not None or args.idea_reply
        or args.from_assignment is not None or (args.from_returns and not args.repeat_on)
        or not 2 <= len(args.batch_ideas) <= DISCOVERY_PAGE_SIZE
        or len(set(args.batch_ideas)) != len(args.batch_ideas)
        or set(args.batch_ideas) - set(args.review_ids)
    ):
        raise ValueError("Repeat --batch-ideas for separate worksheets in a new plan.")
    if not args.use_question and (args.sheet_zip is not None or args.preview_scenarios
                                  or args.scenario):
        raise ValueError("Choose questions before previewing cases or exporting the combined plan.")
    if args.batch_reply is None:
        if args.use_question:
            raise ValueError("Supply --batch-reply before selecting suggestions.")
        return None
    pins = {digest for _, _, digest in args.use_question}
    if len(pins) > 1:
        raise ValueError("Select questions from the same combined reply.")
    return _read_idea_reply(args.batch_reply, next(iter(pins), None))


def _worksheet_replies(args: argparse.Namespace) -> dict[str, tuple[str, list[str]]]:
    """Bound local reads before acquiring any review lock, including standard input."""
    if not (args.idea_request is not None or args.idea_reply or args.use_question):
        return {}
    if not args.plan_checks:
        raise ValueError("Use worksheet questions with --plan-checks.")
    if args.idea_request is not None:
        if args.idea_reply or args.use_question or args.sheet_zip is not None:
            raise ValueError("Request one worksheet separately before choosing questions.")
        return {}
    if not args.use_question and args.sheet_zip is not None:
        raise ValueError("Preview the reply before assigning questions.")
    files = dict(args.idea_reply)
    if (
        len(files) != len(args.idea_reply) or len(files) > DISCOVERY_PAGE_SIZE
        or files.keys() - set(args.review_ids) or list(files.values()).count("-") > 1
    ):
        raise ValueError("Supply one local reply per selected worksheet.")
    pins = {}
    requested = {key: [] for key in files}
    for key, cid, digest in args.use_question:
        if key not in files or pins.setdefault(key, digest) != digest:
            raise ValueError("Choose questions from the same previewed reply for each worksheet.")
        requested[key].append(cid)
    if args.use_question and files.keys() != pins.keys():
        raise ValueError("Select a question for each supplied reply.")
    return {
        key: (_read_idea_reply(path, pins.get(key)), requested[key]) for key, path in files.items()
    }


def _worksheet_pair_replies(args: argparse.Namespace) -> dict[str, str]:
    if not (args.pair_request is not None or args.pair_reply or args.use_pair):
        return {}
    files = dict(args.pair_reply)
    chosen = {key for key, _, _ in args.use_pair}
    if (
        not args.plan_checks or args.from_assignment is not None
        or (args.from_returns and not args.repeat_on)
        or (args.pair_request is not None and files)
        or files.keys() - set(args.review_ids) or len(files) != len(args.pair_reply)
        or len(files) > DISCOVERY_PAGE_SIZE or "-" in files.values()
        or len(chosen) != len(args.use_pair) or (chosen and chosen != files.keys())
        or any(n not in {"1", "2", "3", "4", "5"} for _, n, _ in args.use_pair)
    ):
        raise ValueError("Use one pair reply file and one previewed choice per worksheet.")
    if not chosen and (
        len(files) > 1 or args.check_together or args.sheet_zip is not None or args.output
        or args.idea_request is not None or args.idea_reply or args.batch_ideas or args.use_question
        or args.preview_scenarios is not None or args.scenario or args.repeat_instructions
        or args.candidate_zip is not None
    ):
        raise ValueError("Request or preview one pair reply on the original blank plan first.")
    return {key: _read_idea_reply(path, None) for key, path in files.items()}


def _output_plan(plan: SheetPlan | PrivateReturn, args: argparse.Namespace) -> None:
    if isinstance(plan, SheetPlan) and args.candidate_zip is not None:
        payload = _read_bounded_regular_file(
            Path(args.candidate_zip), max_bytes=MAX_CI_ARTIFACT_BYTES, label="Candidate ZIP",
        )
        if plan.rule:
            lookup = RuleLookup.for_plan(plan, payload)
        else:
            archive = ReportArchive.read(payload)
            search = search_plan_titles(plan, archive)
            if not args.title_sentence:
                _print_check(search.model_dump_json(indent=2))
                return
            rid, cid, number = args.title_sentence
            if not re.fullmatch(r"[1-9][0-9]{0,2}", number):
                raise ValueError("Choose a listed sentence number.")
            lookup = search.lookup(archive, rid, cid, int(number))
        if args.name_request:
            _print_check(lookup.request().prompt())
        else:
            reply = _read_idea_reply(args.name_reply, None) if args.name_reply is not None else None
            _print_check(lookup.search(term=args.term, reply=reply).model_dump_json())
        return
    if args.sheet_zip is None:
        _print_check(plan.model_dump_json(indent=2))
        return
    destination = Path(args.output)
    if destination.suffix.lower() != ".zip":
        raise ValueError("Choose a new .zip file for the selected worksheets.")
    atomic_create_bytes(destination, plan.archive(args.sheet_zip))


def _locate_decision_ci(args: argparse.Namespace) -> int:
    search = args.find_earlier is not None
    if search and (
        not args.criterion or args.inputs or args.previous_options or args.revision_check
        or args.also_review
    ):
        raise ValueError("Find earlier wording separately with --criterion and --find-earlier.")
    if not search and (args.rule_request or args.rule_reply is not None or args.reviewer):
        raise ValueError("Use the local assistant options only with --find-earlier.")
    if (args.rule_request or args.rule_reply is not None) and not args.reviewer.strip():
        raise ValueError("Provide --reviewer for the local wording exchange.")
    reply = _read_idea_reply(args.rule_reply, None) if args.rule_reply is not None else None
    if len(args.inputs) > MAX_DECISION_FILES:
        raise ValueError("Choose up to ten manifests or saved comparisons.")
    files = tuple(
        _read_bounded_regular_file(
            Path(name), max_bytes=MAX_CI_CONTINUATION_BYTES, label="Decision CI input",
        ) for name in args.inputs
    )
    checks = []
    for revision, cid in args.revision_check or ():
        if not re.fullmatch(r"0|[1-9][0-9]{0,9}", revision):
            raise ValueError("Choose a recorded revision number.")
        checks.append((int(revision), cid))
    store = JsonReviewStore(Path(args.storage_dir))
    if args.also_review:
        ids = (args.review_id, *args.also_review)
        with locked_handoff_sources(store, ids) as (_, sources):
            _require_saved_fingerprint(sources[args.review_id], args.expected_state_fingerprint)
            lookup = decision_lookup(
                sources, files, args.review_id, criterion_id=args.criterion,
                previous_options=args.previous_options, revision_checks=tuple(checks),
            )
            _print_check(lookup.export().rstrip("\n"))
        return 0
    with store.locked_load(args.review_id) as state:
        if state.review.review_id != args.review_id:
            raise ValueError("Choose the original saved review.")
        _require_saved_fingerprint(state, args.expected_state_fingerprint)
        if search:
            rules = earlier_wording(state, args.criterion, args.find_earlier, args.reviewer)
            if args.rule_request:
                _print_check(rules.prompt())
                return 0
            suggested = rules.read(reply) if reply is not None else ()
            lines = ["Private reading leads only. Review the complete definitions independently."]
            for pointer, reason in rules.leads(suggested).items():
                cid = rules.ids[pointer.requirement - 1]
                follow = (
                    "Already in the same-ID trace." if cid == args.criterion
                    else f"--revision-check {args.find_earlier} {cid}"
                )
                lines.append(f"{rules.describe(pointer, reason)}\n{follow}")
            if len(lines) == 1:
                lines.append("No leads. Inspect earlier IDs manually with --previous-options.")
            _print_check("\n\n".join(lines))
            return 0
        result = locate_decision_inputs(
            state, files, criterion_id=args.criterion, previous_options=args.previous_options,
            revision_checks=tuple(checks),
        )
        _print_check(result.export().rstrip("\n"))
    return 0


def _compare_decision_histories(args: argparse.Namespace) -> int:
    def read(path: str) -> bytes:
        return _read_bounded_regular_file(
            Path(path), max_bytes=MAX_HANDOFF_BYTES, label="Decision history",
        )

    result = compare_decision_histories(read(args.file_a), read(args.file_b))
    _print_check(result.export().rstrip("\n"))
    return 0


def _compare_handoffs(args: argparse.Namespace) -> int:
    def read(path: str) -> bytes:
        return _read_bounded_regular_file(
            Path(path), max_bytes=MAX_HANDOFF_BYTES, label="Review handoff",
        )

    a, b = read(args.file_a), read(args.file_b)
    report = (
        inspect_handoff_builds(a, b, *args.inspect_builds) if args.inspect_builds
        else compare_handoffs(a, b)
    )
    _print_check(report.export().rstrip("\n"))
    return 0


def _handoff(args: argparse.Namespace) -> int:
    routes = _rerun_choices(args)
    rule_zip = args.candidate_zip is not None and args.plan_side is not None
    plan_zip = args.candidate_zip is not None and args.plan_checks
    if args.candidate_zip is not None and not (
        args.check_run or args.triage_ci or rule_zip or plan_zip
    ):
        raise ValueError(
            "Use --candidate-zip with --check-run, --triage-ci, --plan-checks or --plan-side."
        )
    if args.title_sentence and not plan_zip:
        raise ValueError("Choose --title-sentence with --plan-checks and --candidate-zip.")
    if plan_zip and (
        args.updated_return or args.resume_unfinished or args.preview_scenarios or args.idea_request
        or (args.from_returns and not args.repeat_on)
        or ((args.batch_ideas or args.idea_reply) and not args.use_question)
    ):
        raise ValueError("Inspect titles with a selected blank worksheet plan separately.")
    if (
        args.term is not None or args.name_request or args.name_reply is not None
    ) and not (rule_zip or args.title_sentence):
        raise ValueError("Choose --title-sentence or --plan-side with --candidate-zip.")
    if (rule_zip or plan_zip) and (args.sheet_zip is not None or args.output is not None):
        raise ValueError("Inspect names separately. Omit --candidate-zip when issuing checks.")
    if args.plan_side and not args.rule_pair:
        raise ValueError("Choose both sentences with --rule-pair before selecting a side.")
    suggest_rules = args.rule_request or args.rule_reply is not None
    if args.find_rules is not None and (not args.trace or not args.find_rules):
        raise ValueError("Use --find-rules with --trace and another selected build.")
    if args.test_links and not args.compare_checks:
        raise ValueError("Use --test-links with --compare-checks and two selected requirements.")
    if args.rule_pair and not args.compare_checks:
        raise ValueError("Use sentence positions only with --compare-checks.")
    if suggest_rules and not (args.compare_checks or args.find_rules or args.issue_rewrites):
        raise ValueError("Choose --compare-checks, --issue-rewrites or --trace with --find-rules.")
    if (suggest_rules or args.plan_side) and not (args.reviewer and args.reviewer.strip()):
        raise ValueError("Choose the reviewer for this local sentence comparison.")
    rule_reply = _read_idea_reply(args.rule_reply, None) if args.rule_reply is not None else None
    if (args.inspect_conflicts or args.keep_earlier) and args.updated_return is None:
        raise ValueError("Choose --updated-return before reviewing response conflicts.")
    if args.inspect_conflicts and (args.keep_earlier or args.sheet_zip is not None):
        raise ValueError("Inspect response conflicts separately before choosing what to keep.")
    if args.updated_return is not None and (
        args.from_assignment is None or not args.received or args.resume_unfinished or args.choose
    ):
        raise ValueError("Use --updated-return with --from-assignment and --received separately.")
    if args.check_together and (
        not args.plan_checks or args.from_assignment is not None
        or (args.from_returns and not args.repeat_on)
    ):
        raise ValueError("Use --check-together with a new worksheet plan.")
    if args.repeat_instructions and (
        not args.repeat_on or args.idea_request is not None or args.preview_scenarios is not None
        or ((args.batch_ideas or args.idea_reply) and not args.use_question)
    ):
        raise ValueError("Choose --repeat-instructions with --repeat-on in the final sheet plan.")
    if args.resume_unfinished and args.from_assignment is None:
        raise ValueError("Use --resume-unfinished with --plan-checks and --from-assignment.")
    if args.from_assignment is not None and (
        not args.plan_checks or args.from_ci or args.from_reassessment or args.from_returns
        or args.idea_request is not None or args.idea_reply or args.use_question
        or args.preview_scenarios is not None or args.scenario
    ):
        raise ValueError("Use --from-assignment with --plan-checks and the original checks.")
    preview_cases = args.preview_scenarios is not None
    if (preview_cases or args.scenario) and (
        not args.plan_checks or args.idea_request is not None
        or (args.idea_reply and not args.use_question)
        or (args.from_returns and not args.repeat_on)
        or (preview_cases and (args.scenario or args.sheet_zip is not None))
    ):
        raise ValueError("Preview scenarios on a selected worksheet plan before export.")
    earlier = ()
    if args.from_returns:
        if (
            not args.plan_checks or args.from_ci or args.from_reassessment
            or len(args.from_returns) > DISCOVERY_PAGE_SIZE
        ):
            raise ValueError("Use --from-returns with --plan-checks and up to ten earlier sheets.")
        if not args.repeat_on and (
            args.choose or args.unfinished_only or args.sheet_zip or args.plan_ci
            or args.idea_request or args.idea_reply or args.use_question
        ):
            raise ValueError("Choose a file and target with --repeat-on before planning checks.")
        limit = MAX_WORKBOOK_BYTES if len(args.from_returns) == 1 else MAX_SESSION_BYTES
        earlier = returned_files([
            _read_bounded_regular_file(Path(name), max_bytes=limit, label="Earlier worksheet")
            for name in args.from_returns
        ])
    elif args.repeat_on or args.unfinished_only:
        raise ValueError("Use --repeat-on or --unfinished-only with --from-returns.")
    pair_replies = _worksheet_pair_replies(args)
    combined_reply = None
    if args.batch_ideas or args.batch_reply is not None:
        combined_reply = _combined_worksheet_reply(args)
        replies = {}
    else:
        replies = _worksheet_replies(args)
    if args.recheck_link and (not args.from_reassessment or args.from_assignment is not None):
        raise ValueError("Select a baseline and target with --from-reassessment for each link.")
    if args.from_reassessment and (not args.plan_checks or args.from_ci):
        raise ValueError("Use --from-reassessment with --plan-checks separately from --from-ci.")
    if args.from_ci and not args.plan_checks:
        raise ValueError("Use --from-ci only with --plan-checks.")
    tracking = args.track_worksheets is not None or args.from_assignment is not None
    if args.also_issued and (
        not args.issue_assignments or len(args.also_issued) >= DISCOVERY_PAGE_SIZE
    ):
        raise ValueError("Add up to nine ZIPs with --issue-assignments.")
    if args.issue_assignments and (
        not tracking or args.updated_return is not None or args.resume_unfinished
        or args.compare_progress is not None or args.trace_reassessment is not None
    ):
        raise ValueError(
            "Use --issue-assignments with --track-worksheets or --from-assignment separately."
        )
    if args.trace_reassessment is not None and args.track_worksheets is None:
        raise ValueError("Compare --trace-reassessment with the original --track-worksheets ZIP.")
    trace_plan = _read_bounded_regular_file(
        Path(args.trace_reassessment), max_bytes=MAX_PLAN_BYTES, label="Reassessment plan",
    ) if args.trace_reassessment is not None else None
    earlier_responses = ()
    if args.earlier_response:
        if (
            args.track_worksheets is None or not args.received or args.compare_progress
            or args.trace_reassessment or args.issue_assignments or args.compare_rerun
            or len(args.earlier_response) > DISCOVERY_PAGE_SIZE
        ):
            raise ValueError(
                "Compare earlier responses separately with --track-worksheets and --received."
            )
        limit = MAX_WORKBOOK_BYTES if len(args.earlier_response) == 1 else MAX_SESSION_BYTES
        earlier_responses = returned_files([
            _read_bounded_regular_file(Path(p), max_bytes=limit, label="Earlier response")
            for p in args.earlier_response
        ])
    if args.compare_progress is not None and args.track_worksheets is None:
        raise ValueError("Use --compare-progress with --track-worksheets and the original ZIP.")
    prior_progress = _read_bounded_regular_file(
        Path(args.compare_progress), max_bytes=MAX_HANDOFF_BYTES, label="Assignment progress",
    ) if args.compare_progress is not None else None
    if args.received and not tracking:
        raise ValueError("Use --received with --track-worksheets or --from-assignment.")
    needs_reviewer = (
        args.return_sheet or args.plan_checks or tracking or suggest_rules or args.plan_side
    )
    if bool(needs_reviewer) != bool(args.reviewer and args.reviewer.strip()):
        raise ValueError("Use --reviewer with --return-sheet, --plan-checks or --track-worksheets.")
    receipt = None
    if args.worksheet_plan is not None:
        if (
            not args.return_sheet or args.choose or args.sheet_zip is not None or args.manifest
            or args.combine_returns is not None or args.compare_returns
        ):
            raise ValueError("Compare --worksheet-plan with --return-sheet files separately.")
        if (args.missing_zip is None) != (args.output is None):
            raise ValueError("Use --missing-zip PREVIEW_SHA256 with --output FILE.zip.")
        receipt = _read_bounded_regular_file(
            Path(args.worksheet_plan), max_bytes=MAX_PLAN_BYTES, label="Worksheet plan",
        )
    else:
        if args.missing_zip is not None:
            raise ValueError("Use --missing-zip only with --worksheet-plan.")
        if not args.plan_checks and (
            args.choose or (not args.plan_side and (args.sheet_zip is not None or args.output))
        ):
            raise ValueError("Choose --plan-checks before preparing blank worksheets.")
        if (args.sheet_zip is None) != (args.output is None):
            raise ValueError("Use --sheet-zip PREVIEW_SHA256 with --output FILE.zip.")
    if len(args.return_sheet or args.received or ()) > DISCOVERY_PAGE_SIZE:
        raise ValueError(f"Supply up to {DISCOVERY_PAGE_SIZE} returned sheets.")
    if args.compare_returns:
        if len(args.review_ids) != 1 or len(args.return_sheet or ()) < 2 or args.combine_returns:
            raise ValueError("Compare overlapping sheets separately for one saved review.")
        if (args.repeat_overlap is None) != (args.overlap_sha256 is None):
            raise ValueError("Use --repeat-overlap with the digest from --compare-returns.")
    elif args.repeat_overlap is not None or args.overlap_sha256 is not None:
        raise ValueError("Choose a check from --compare-returns.")
    if args.combine_returns is not None and (
        len(args.review_ids) != 1 or len(args.return_sheet or ()) < 2
    ):
        raise ValueError("Select one review and at least two sheets to combine.")
    planning_uploads: dict[str, list[bytes]] = {}
    if args.plan_ci:
        if (
            not any((
                args.plan_checks, args.triage_ci, args.check_attempts, args.check_run,
                args.check_jobs, args.trace_job, args.shared_issues,
            ))
            or len(args.plan_ci) > 2 * DISCOVERY_PAGE_SIZE
        ):
            raise ValueError(
                "Use --plan-ci with --plan-checks, --triage-ci, --shared-issues, "
                "--check-run, --check-jobs, --trace-job or --check-attempts."
            )
        for key, name in args.plan_ci:
            files = planning_uploads.setdefault(key, [])
            if key not in args.review_ids or len(files) >= 2:
                raise ValueError("Choose up to two CI manifests for each selected review.")
            files.append(_read_bounded_regular_file(
                Path(name), max_bytes=MAX_CI_CONTINUATION_BYTES, label="CI input",
            ))
    issued = _read_bounded_regular_file(
        Path(args.track_worksheets if args.track_worksheets is not None else args.from_assignment),
        max_bytes=MAX_WORKBOOK_BYTES, label="Issued worksheets",
    ) if tracking else None
    other_zips = []
    if args.also_issued:
        remaining = MAX_WORKBOOK_BYTES - len(issued)
        for name in args.also_issued:
            raw = _read_bounded_regular_file(
                Path(name), max_bytes=remaining, label="Additional assignment",
            )
            other_zips.append(raw)
            remaining -= len(raw)
    updated = returned_files([_read_bounded_regular_file(
        Path(args.updated_return), max_bytes=MAX_WORKBOOK_BYTES, label="Updated return",
    )]) if args.updated_return is not None else ()
    responses = args.return_sheet or args.received or ()
    sheet_limit = MAX_WORKBOOK_BYTES if len(responses) == 1 else MAX_SESSION_BYTES
    sheets = returned_files([
        _read_bounded_regular_file(Path(name), max_bytes=sheet_limit, label="Return sheet")
        for name in responses
    ])
    if args.compare_rerun:
        if args.track_worksheets is None or not args.manifest:
            raise ValueError("Use --compare-rerun with --track-worksheets and --manifest.")
        if len(args.compare_rerun) > len(args.review_ids) or len(args.manifest) > 2 * len(
            args.review_ids
        ):
            raise ValueError("Use up to two original files and one proposal per saved review.")
    elif (tracking and args.manifest) or len(args.manifest or ()) > 2 * len(sheets):
        raise ValueError("Supply --manifest with --return-sheet, up to two inputs per sheet.")
    return_uploads = [
        _read_bounded_regular_file(
            Path(name), max_bytes=MAX_CI_CONTINUATION_BYTES, label="CI input",
        )
        for name in args.manifest or ()
    ]
    proposals = [
        _read_bounded_regular_file(
            Path(name), max_bytes=MAX_CI_CONTINUATION_BYTES, label="Proposed CI",
        )
        for name in args.compare_rerun or ()
    ]
    prior_file = args.reconcile_handoff if args.reconcile_handoff is not None else args.check
    previous = _read_bounded_regular_file(
        Path(prior_file), max_bytes=MAX_HANDOFF_BYTES, label="Review handoff",
    ) if prior_file is not None else None
    store = JsonReviewStore(Path(args.storage_dir))
    if (
        args.check_public or args.check_issue_source is not None
        or args.check_attempts or args.check_run or args.check_jobs or args.trace_job
    ):
        with locked_handoff_sources(store, args.review_ids) as (packet, sources):
            expected = {r.review_id: r.state_fingerprint for r in packet.records}
        if args.check_run:
            candidate = _read_bounded_regular_file(
                Path(args.candidate_zip), max_bytes=MAX_CI_ARTIFACT_BYTES, label="Candidate ZIP",
            ) if args.candidate_zip is not None else None
            report = inspect_run_artifacts(
                sources, planned_ci_files(sources, planning_uploads), *args.check_run,
                candidate_zip=candidate,
            )
        elif args.trace_job:
            rid, number = args.trace_job
            if not re.fullmatch(r"[1-9][0-9]{0,2}", number):
                raise ValueError("Choose a job row from the current CI input.")
            report = trace_job(
                sources, planned_ci_files(sources, planning_uploads), rid, int(number),
            )
        elif args.check_jobs:
            rid, run, number = args.check_jobs
            if not re.fullmatch(r"[1-9][0-9]{0,5}", number):
                raise ValueError("Choose a numbered attempt from the selected CI input.")
            report = inspect_cited_jobs(
                sources, planned_ci_files(sources, planning_uploads), rid, run, int(number),
            )
        elif args.check_attempts:
            report = inspect_selected_attempts(sources, planned_ci_files(sources, planning_uploads))
        elif args.check_public:
            report = inspect_public_sources(sources)
        else:
            report = check_issue_source(sources, args.check_issue_source)
        with locked_handoff_sources(store, args.review_ids, expected=expected):
            _print_check(report.model_dump_json(indent=2))
        return 0
    with locked_handoff_sources(store, args.review_ids) as (packet, sources):
        planning_inputs = planned_ci_files(sources, planning_uploads)
        if earlier_responses:
            result = compare_responses(sources, args.reviewer, issued, earlier_responses, sheets)
            _print_check(result.export())
            return 0
        if args.track_worksheets is not None:
            progress = assignment_progress(
                sources, args.reviewer, issued, sheets,
                manifests=() if other_zips else return_uploads,
                reruns=() if other_zips else proposals, reassessment_plan=trace_plan,
                choices=() if other_zips else routes,
            )
            if args.issue_assignments:
                _print_check(compare_issued(
                    sources, args.reviewer, issued, sheets, progress, other_zips,
                    manifests=return_uploads if other_zips else (),
                    reruns=proposals if other_zips else (), choices=routes if other_zips else (),
                ).export())
                return 0
            report = (
                compare_progress(progress, prior_progress) if prior_progress is not None
                else progress
            )
            _print_check(report.model_dump_json(indent=2))
            return 0
        manifests = restored_ci_files(sources, sheets, return_uploads)
        if args.triage_ci:
            archive = ReportArchive.read(_read_bounded_regular_file(
                Path(args.candidate_zip), max_bytes=MAX_CI_ARTIFACT_BYTES, label="Candidate ZIP",
            )) if args.candidate_zip is not None else None
            queue = ci_queue(sources, planning_inputs, archive=archive)
            _print_check(queue.model_dump_json(indent=2))
        elif args.plan_checks:
            choices = [(key, cid) for key, cid in args.choose]
            origins = {}
            if earlier:
                menu = return_options(sources, args.reviewer, earlier)
                if not args.repeat_on:
                    _print_check(menu.model_dump_json(indent=2))
                    return 0
                choices, origins = menu.select(
                    [(int(n), key) for n, key in args.repeat_on], choices,
                    unfinished=args.unfinished_only,
                )
            if args.from_ci:
                options = ci_queue(sources, planning_inputs).worksheet_options()
                if not options:
                    raise ValueError("No open CI follow-ups. Inspect saved decisions separately.")
                if any(cid not in options.get(key, ()) for key, cid in choices):
                    raise ValueError("Choose eligible checks from the current CI queue.")
                if not choices:
                    if any(len(checks) > MAX_CHECKS for checks in options.values()):
                        raise ValueError(f"Use --choose to select up to {MAX_CHECKS} per review.")
                    choices = [(key, cid) for key, checks in options.items() for cid in checks]
                planning_inputs = {key: planning_inputs[key] for key, _ in choices}
            if args.updated_return is not None:
                inspection = inspect_assignment_update(
                    sources, args.reviewer, issued, sheets, updated, manifests=planning_inputs,
                )
                if args.inspect_conflicts:
                    _print_check(inspection.model_dump_json(indent=2))
                    return 0
                retained = [(rid, cid, pin) for rid, cid, pin in args.keep_earlier]
                _output_plan(inspection.confirm(retained), args)
                return 0
            if args.resume_unfinished:
                resume = resume_assignment(
                    sources, args.reviewer, issued, sheets, choices=choices,
                    manifests=planning_inputs,
                )
                _output_plan(resume, args)
                return 0
            if args.issue_assignments:
                plan = plan_unassigned(
                    sources, args.reviewer, issued, sheets, choices, manifests=planning_inputs,
                    others=other_zips,
                )
                _output_plan(plan, args)
                return 0
            if issued is not None:
                plan = follow_up_plan(
                    sources, args.reviewer, issued, sheets, choices=choices,
                    manifests=planning_inputs,
                )
            else:
                plan = sheet_plan(
                    sources, args.reviewer, choices, manifests=planning_inputs,
                    reassessments=[(a, b) for a, b in args.from_reassessment], origins=origins,
                    recheck_links=[(key, old, new) for key, old, new in args.recheck_link],
                )
            if args.pair_request is not None:
                _print_check(plan.pair_request(args.pair_request).prompt())
                return 0
            if pair_replies and not args.use_pair:
                key, raw = next(iter(pair_replies.items()))
                _print_check(plan.pair_menu(sources, key, raw).model_dump_json(indent=2))
                return 0
            selections = list(args.check_together)
            for key, number, digest in args.use_pair:
                pairs = plan.pair_menu(sources, key, pair_replies[key])
                choice = pairs.select(int(number), digest)
                selections.append((key, *choice.checks, choice.focus))
            plan = plan.with_interactions(sources, args.reviewer, selections)
            if args.idea_request is not None:
                _print_check(plan.idea_request(args.idea_request).prompt())
                return 0
            if args.batch_ideas and combined_reply is None:
                request = plan.batch_idea_request(args.batch_ideas)
                _print_check(request.prompt(independent=True))
                return 0
            if (replies or combined_reply is not None) and not args.use_question:
                lines = ["Local preview only. No checks ran. Each question is optional."]
                combined_ideas = (
                    plan.read_batch_ideas(args.batch_ideas, combined_reply)
                    if combined_reply is not None else {}
                )
                for key in args.batch_ideas or replies:
                    if combined_reply is not None:
                        raw = combined_reply
                        ideas = {cid: v for (rid, cid), v in combined_ideas.items() if rid == key}
                    else:
                        raw = replies[key][0]
                        ideas = plan.read_ideas(key, raw)
                    row = next(s for s in plan.sheets if s.review_id == key)
                    current = verification_plans(sources[key].bundle)
                    lines.append(f"Worksheet {key}")
                    lines.extend(compare_question(current[cid], ideas.get(cid))
                                 for cid in row.criteria)
                    lines.append(
                        f"Select with --use-question {key} AC_ID {sha256(raw.encode()).hexdigest()}"
                    )
                _print_check("\n\n".join(lines))
                return 0
            if combined_reply is not None:
                plan = plan.with_batch_questions(
                    sources, args.reviewer, args.batch_ideas, combined_reply,
                    [(key, cid) for key, cid, _ in args.use_question],
                )
            else:
                plan = plan.with_questions(sources, args.reviewer, replies)
            if args.preview_scenarios is not None:
                _print_check(plan.scenario_menu(args.preview_scenarios).model_dump_json(indent=2))
                return 0
            plan = plan.with_scenarios(sources, args.reviewer, args.scenario)
            if earlier and args.repeat_instructions:
                plan = plan.with_return_instructions(
                    sources, args.reviewer, menu, args.repeat_instructions,
                )
            _output_plan(plan, args)
        elif args.issue_rewrites:
            search, _ = issue_rewrites(packet, sources, *args.issue_rewrites, args.reviewer or "")
            if args.rule_request:
                _print_check(search.prompt())
                return 0
            hints = search.read(rule_reply) if rule_reply is not None else ()
            lines = [
                "Private leads from other PRs missing this exact wording. Inspect each saved "
                "check independently. These suggestions do not establish a match or coverage."
            ]
            for pointer, reason in search.leads(hints).items():
                lines.append(search.describe(pointer, reason))
            if len(lines) == 1:
                lines.append("No leads. Review the confirmed requirements manually.")
            _print_check("\n\n".join(lines))
        elif args.shared_issues:
            issues = shared_issues(packet, sources)
            if planning_inputs:
                issues = issues.with_ci(sources, planning_inputs)
            _print_check(issues.export())
        elif args.shared_evidence:
            _print_check(shared_evidence(packet, sources).export())
        elif args.compare_checks:
            pair = compare_selected_checks(packet, sources, *args.compare_checks)
            if args.test_links:
                a, cid, b, other = args.compare_checks
                left, right = [
                    _read_bounded_regular_file(
                        Path(file), max_bytes=MAX_CI_STATUS_BYTES, label="CI manifest",
                    ) for file in args.test_links
                ]
                links = compare_test_links(
                    sources[a].bundle, cid, left, sources[b].bundle, other, right,
                )
                _print_check(links.export().rstrip("\n"))
                return 0
            if args.plan_side:
                first, second = args.rule_pair
                plan = rule_sheet_plan(
                    sources, args.reviewer, pair,
                    SentencePair(anchor=first, other=second), args.plan_side,
                )
                _output_plan(plan, args)
                return 0
            if not suggest_rules and not args.rule_pair:
                _print_check(pair.export())
                return 0
            first = pair.anchor.local.requirement
            second = pair.other.local.requirement
            rules = RuleComparison.for_selection(
                first, second, selection=sha256(pair.export().encode()).hexdigest(),
                reviewer=args.reviewer or "",
            )
            if args.rule_request:
                _print_check(rules.prompt())
            elif rule_reply is not None:
                hints = rules.read(rule_reply)
                lines = [rules.label(hint) for hint in hints]
                lines.append("Choose --rule-pair ANCHOR OTHER to inspect any pair yourself.")
                _print_check("\n\n".join(lines))
            else:
                a, b = args.rule_pair
                _print_check(rules.guide(SentencePair(anchor=a, other=b), first, second))
        elif args.trace:
            trace = trace_requirement(packet, sources, *args.trace)
            if not args.find_rules:
                _print_check(trace.export())
                return 0
            anchor, cid = args.trace
            other = args.find_rules
            if other == anchor or other not in {r.review_id for r in trace.builds}:
                raise ValueError("Choose a different selected build of this PR and input origin.")
            search = RuleSearch.for_build(
                next(c.text for c in sources[anchor].bundle.criteria if c.criterion_id == cid),
                {c.criterion_id: c.text for c in sources[other].bundle.criteria},
                selection=sha256(trace.export().encode()).hexdigest(), other=other,
                reviewer=args.reviewer or "",
            )
            if args.rule_request:
                _print_check(search.prompt())
                return 0
            hints = search.read(rule_reply) if rule_reply is not None else ()
            lines = ["Private reading leads only. Compare both requirements independently."]
            for pointer, reason in search.leads(hints).items():
                target = search.ids[pointer.requirement - 1]
                lines.append(
                    search.describe(pointer, reason)
                    + f"\n--compare-checks {anchor} {cid} {other} {target} "
                    f"--rule-pair {pointer.anchor} {pointer.other}"
                )
            if len(lines) == 1:
                lines.append("No leads. Inspect the complete confirmed wording on both builds.")
            _print_check("\n\n".join(lines))
        elif args.reassess:
            _print_check(decision_queue(packet, sources).export())
        elif args.compare_returns:
            overlap = compare_returns(
                sources[args.review_ids[0]], args.reviewer, sheets, manifests=manifests,
            )
            if args.repeat_overlap is not None:
                print(overlap.repeat(args.repeat_overlap, args.overlap_sha256))
            else:
                print(overlap.model_dump_json(indent=2))
        elif receipt is not None:
            comparison = compare_sheet_plan(sources, args.reviewer, receipt, sheets)
            if args.missing_zip is None:
                _print_check(comparison.model_dump_json(indent=2))
            else:
                destination = Path(args.output)
                if destination.suffix.lower() != ".zip":
                    raise ValueError("Choose a new .zip file for missing worksheets.")
                atomic_create_bytes(destination, comparison.missing_archive(args.missing_zip))
        elif sheets:
            summary = reconcile_returns(sources, args.reviewer, sheets, manifests=manifests)
            if args.combine_returns is not None:
                print(summary.reviews[0].export_combined(args.combine_returns))
            else:
                print(summary.model_dump_json(indent=2))
        elif previous is None:
            print(packet.export(), end="")
        elif args.reconcile_handoff is not None:
            print(packet.reconcile(previous).export(), end="")
        else:
            print(packet.compare(previous).model_dump_json(indent=2))
    return 0


def _list(args: argparse.Namespace) -> int:
    storage_dir = Path(args.storage_dir)
    listing = SavedReviewListing(
        review_ids=JsonReviewStore(storage_dir).list_review_ids(),
        storage_dir=str(storage_dir),
    )
    print(listing.model_dump_json())
    return 0


def _delete(args: argparse.Namespace) -> int:
    storage_dir = Path(args.storage_dir)
    JsonReviewStore(storage_dir).delete(args.review_id)
    print(
        json.dumps(
            {"deleted_review_id": args.review_id, "storage_dir": str(storage_dir)},
            sort_keys=True,
        )
    )
    return 0


def _read_optional_comment(path: str | None) -> str:
    """Read a human-authored note without interpreting its contents."""

    return "" if path is None else Path(path).read_text(encoding="utf-8")


def _mutation_metadata(
    state: ReviewState, path: Path, event_id: str
) -> LifecycleMutationMetadata:
    """Return deterministic metadata for one persisted lifecycle mutation."""

    if state.bundle is None:
        raise ValueError("Run a confirmed analysis before recording a lifecycle event")
    return LifecycleMutationMetadata(
        review_id=state.review.review_id,
        record=str(path),
        head_sha=state.review.head_sha,
        event_id=event_id,
        verdict=state.bundle.gate.verdict,
        gate_reason_codes=state.bundle.gate.reason_codes,
    )


def _require_review_context(state: ReviewState, args: argparse.Namespace) -> None:
    """Check the record under the same lock as the requested change."""
    _require_saved_fingerprint(state, args.expected_state_fingerprint)
    active_revision = state.criteria_revision.number
    if args.criteria_revision != active_revision:
        raise ValueError(
            "The saved criteria revision differs from the requested revision. "
            f"Reopen the review and supply --criteria-revision {active_revision}."
        )


def _resolve(args: argparse.Namespace) -> int:
    """Append one validated human criterion resolution to a saved review."""

    store = JsonReviewStore(Path(args.storage_dir))
    decision = HumanDecision(args.decision)
    comment = _read_optional_comment(args.comment_file)
    event = ResolutionEvent(
        criterion_id=args.criterion_id,
        decision=decision,
        comment=comment,
        evidence_url=args.evidence_url,
        reviewer=args.reviewer.strip(),
    )

    def transition(state: ReviewState) -> ReviewState:
        _require_review_context(state, args)
        if state.bundle is None:
            raise ValueError("Run a confirmed analysis before recording a resolution")
        criterion_by_id = {
            criterion.criterion_id: criterion for criterion in state.bundle.criteria
        }
        finding_by_id = {
            finding.criterion_id: finding for finding in state.bundle.findings
        }
        criterion = criterion_by_id.get(args.criterion_id)
        finding = finding_by_id.get(args.criterion_id)
        if criterion is None or finding is None:
            raise ValueError("resolution must reference a criterion in the active review")
        if acceptance_requires_comment(
            decision,
            finding.evidence_level,
            criterion.required_evidence_level,
        ) and not comment.strip():
            raise ValueError(
                "a reviewer comment is required when accepting below the required evidence level"
            )
        return append_resolution(state, event)

    updated, path = store.mutate(args.review_id, transition)
    print(_mutation_metadata(updated, path, event.event_id).model_dump_json())
    return 0


def _verify_runtime(args: argparse.Namespace) -> int:
    """Atomically record human-supplied runtime evidence and its decision."""

    store = JsonReviewStore(Path(args.storage_dir))
    if (args.setup_from is not None or args.expected_setup_fingerprint is not None) and not (
        args.reuse_setup and args.setup_from and args.expected_setup_fingerprint
    ):
        raise ValueError(
            "Supply --setup-from and --expected-setup-fingerprint together with --reuse-setup."
        )
    if args.reuse_setup:
        if args.scenario is not None or args.environment is not None:
            raise ValueError("cannot combine --reuse-setup with --scenario or --environment")
        if not args.expected_state_fingerprint:
            raise ValueError("--reuse-setup requires --expected-state-fingerprint from history")
    elif args.scenario is None or args.environment is None:
        raise ValueError("supply both --scenario and --environment or use --reuse-setup")
    runtime_id = str(uuid4())
    reviewer = args.reviewer.strip()
    level = EvidenceLevel(args.level)
    comment = Path(args.comment_file).read_text(encoding="utf-8")
    cautions: list[str] = []

    def transition(state: ReviewState, baseline: ReviewState | None = None) -> ReviewState:
        _require_review_context(state, args)
        if baseline is not None:
            selection = SavedComparisonSelection(
                current_review_id=args.review_id, baseline_review_id=args.setup_from,
                current_fingerprint=args.expected_state_fingerprint,
                baseline_fingerprint=args.expected_setup_fingerprint,
            )
            prior = baseline_failure(state, baseline, selection, args.criterion_id)
        else:
            prior = state.bundle and current_change_observation(state.bundle, args.criterion_id)
        scenario, environment = args.scenario, args.environment
        if args.reuse_setup:
            if prior is None:
                raise ValueError("no observation linked to a current change request here")
            scenario, environment = prior.scenario, prior.environment
        evidence = RuntimeEvidence(
            runtime_evidence_id=runtime_id,
            repository=state.review.repository,
            pr_number=state.review.pr_number,
            head_sha=state.review.head_sha,
            criterion_id=args.criterion_id,
            artifact_reference=args.artifact_reference,
            scenario=scenario,
            environment=environment,
            result=args.result,
            reviewer=reviewer,
            evidence_level=level,
            limitations=args.limitation,
        )
        if prior is not None:
            cautions.extend(recheck_cautions(
                prior, artifact_reference=evidence.artifact_reference,
                scenario=evidence.scenario, environment=evidence.environment,
            ))
        if args.request_changes:
            return append_runtime_change_request(state, evidence, comment=comment)
        event = ResolutionEvent(
            criterion_id=args.criterion_id, decision=HumanDecision.MANUALLY_VERIFIED,
            comment=comment, claimed_evidence_level=level, runtime_evidence_id=runtime_id,
            reviewer=reviewer,
        )
        return append_external_verification(state, evidence, event)

    if args.setup_from is not None:
        updated, path = store.mutate_with_baseline(args.review_id, args.setup_from, transition)
    else:
        updated, path = store.mutate(args.review_id, transition)
    event_id = updated.resolution_events[-1].event_id
    print(_mutation_metadata(updated, path, event_id).model_dump_json())
    for caution in cautions:
        print(caution, file=sys.stderr)
    return 0


def _scope_file(args: argparse.Namespace) -> int:
    """Record one explicit changed-file scope decision on a saved exact-head review."""
    store = JsonReviewStore(Path(args.storage_dir))
    note = Path(args.comment_file).read_text(encoding="utf-8")
    event_id = str(uuid4())

    def transition(state: ReviewState) -> ReviewState:
        _require_review_context(state, args)
        decision = FileScopeDecision(
            event_id=event_id,
            review_id=state.review.review_id,
            path=args.path,
            head_sha=args.head_sha,
            criteria_revision_number=state.criteria_revision.number,
            normalized_criteria_sha256=(
                state.review.criteria_source_provenance.normalized_criteria_sha256
                if state.review.criteria_source_provenance else ""
            ),
            disposition=args.disposition,
            criterion_id=args.criterion_id,
            note=note,
            reviewer=args.reviewer,
        )
        return append_file_scope_decision(state, decision)

    updated, path = store.mutate(args.review_id, transition)
    print(_mutation_metadata(updated, path, event_id).model_dump_json())
    return 0


def _final_acceptance(args: argparse.Namespace) -> int:
    """Append a validated final-acceptance or revocation event."""

    store = JsonReviewStore(Path(args.storage_dir))
    event = ResolutionEvent(
        final_acceptance=args.accept,
        comment=_read_optional_comment(args.comment_file),
        reviewer=args.reviewer.strip(),
    )

    def transition(state: ReviewState) -> ReviewState:
        _require_review_context(state, args)
        if not args.accept and not state.review.final_acceptance:
            raise ValueError("There is no active final acceptance to revoke in this revision.")
        return append_resolution(state, event)

    updated, path = store.mutate(args.review_id, transition)
    print(_mutation_metadata(updated, path, event.event_id).model_dump_json())
    return 0


def _compare(args: argparse.Namespace) -> int:
    """Compare two validated saved review bundles without carrying decisions forward."""

    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load_many(
        (args.previous_review_id, args.current_review_id)
    ) as (previous, current):
        if previous.bundle is None or current.bundle is None:
            raise ValueError("comparison requires an active analysis in both saved reviews")
        if args.format == "rechecks":
            rendered = compare_for_rechecks(
                previous.bundle, current.bundle,
            ).model_dump_json(indent=2)
        else:
            comparison = compare_reviews(previous.bundle, current.bundle)
            rendered = COMPARISON_RENDERERS[args.format](comparison)
        if args.output is None:
            print(rendered, end="")
        else:
            output_path = Path(args.output)
            if output_path.exists():
                raise FileExistsError(f"comparison output already exists: {output_path}")
            store.require_export_destination(output_path)
            if not output_path.parent.is_dir():
                raise FileNotFoundError(
                    f"comparison output directory does not exist: {output_path.parent}"
                )
            atomic_create_text(output_path, rendered)
    return 0


def _read_bounded_regular_file(
    path: Path, *, max_bytes: int, label: str
) -> bytes:
    """Read one regular local file without buffering beyond its explicit budget."""

    flags = os.O_RDONLY | _BINARY
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"{label} must be a regular file")
        if metadata.st_size > max_bytes:
            raise ValueError(f"{label} exceeds the byte limit")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        artifact_bytes = b"".join(chunks)
        if len(artifact_bytes) > max_bytes:
            raise ValueError(f"{label} exceeds the byte limit")
        return artifact_bytes
    finally:
        os.close(descriptor)


def _read_bounded_junit_artifact(path: Path) -> bytes:
    return _read_bounded_regular_file(
        path,
        max_bytes=MAX_JUNIT_BYTES,
        label="JUnit artifact",
    )


def _read_preparation_receipt(path: str) -> bytes:
    return _read_bounded_regular_file(
        Path(path), max_bytes=MAX_JUNIT_RECEIPT_BYTES, label="JUnit preparation receipt",
    )


def _read_ci_archive(args: argparse.Namespace) -> bytes:
    """Check the optional digest against the exact bytes used for this command."""
    expected = args.archive_sha256
    if expected is not None:
        expected = normalize_archive_sha256(expected)
    data = _read_bounded_regular_file(
        Path(args.artifact), max_bytes=MAX_CI_ARTIFACT_BYTES, label="CI artifact",
    )
    if expected is not None and sha256(data).hexdigest() != expected:
        raise ValueError("The archive SHA-256 does not match. Recheck the original download.")
    return data


def _inspect_ci_artifact(args: argparse.Namespace) -> int:
    raw = _read_ci_archive(args)
    original = args.original_xml_sha256
    if args.preparation_receipt is not None:
        receipt = JUnitPreparationFingerprints.from_receipt(
            _read_preparation_receipt(args.preparation_receipt),
        )
        if receipt.archive_sha256 and receipt.archive_sha256 != sha256(raw).hexdigest():
            raise ValueError("This ZIP differs from the archive in the preparation receipt.")
        original = receipt.original_xml_sha256
    preview = inspect_ci_artifact(
        raw, expected_original_xml_sha256=original, expected_report_sha256=args.report_sha256,
    )
    print(preview.model_dump_json(indent=2, exclude_none=True))
    return 0


def _inspect_junit_pack(args: argparse.Namespace) -> int:
    raw = _read_bounded_regular_file(
        Path(args.receipt), max_bytes=MAX_PACK_RECEIPT_BYTES, label="JUnit pack receipt",
    )
    archive = ReportArchive.read(_read_bounded_regular_file(
        Path(args.archive), max_bytes=MAX_CI_ARTIFACT_BYTES, label="Received report ZIP",
    ))
    print(inspect_received_pack(archive, raw).model_dump_json(indent=2))
    return 0


def _pack_junit_reports(args: argparse.Namespace) -> int:
    check_report_count(len(args.reports))
    destination = Path(args.output if args.output is not None else args.check)
    if destination.suffix.lower() != ".zip":
        raise ValueError("Choose a report-only ZIP.")
    remaining = MAX_CI_ARTIFACT_BYTES
    files = []
    for n, name in enumerate(args.reports, 1):
        raw = _read_bounded_regular_file(
            Path(name), max_bytes=min(remaining, MAX_CI_STATUS_BYTES), label=f"Report {n}",
        )
        remaining -= len(raw)
        files.append(raw)
    if args.receipt is not None:
        receipt = _read_bounded_regular_file(
            Path(args.receipt), max_bytes=MAX_PACK_RECEIPT_BYTES, label="JUnit pack receipt",
        )
        result, _ = restore_junit_pack(files, receipt, opaque_ids=args.opaque_ids)
    else:
        result = pack_junit_reports(files, opaque_ids=args.opaque_ids)
    if args.output is not None:
        atomic_create_bytes(destination, result.payload)
    else:
        existing = _read_bounded_regular_file(
            destination, max_bytes=MAX_CI_ARTIFACT_BYTES, label="Prepared ZIP",
        )
        if existing != result.payload:
            raise ValueError("The prepared ZIP differs. Check report order, inputs and ID mode.")
    print(result.model_dump_json(indent=2))
    return 0


def _prepare_junit_report(args: argparse.Namespace) -> int:
    output = Path(args.output)
    if output.suffix.casefold() != ".xml":
        raise ValueError("Choose a new .xml file for the JUnit report.")
    if args.member is not None:
        raw = _read_ci_archive(args)
    else:
        if args.archive_sha256 is not None:
            raise ValueError("Choose an exact ZIP member with --member to check an archive digest.")
        raw = _read_bounded_regular_file(
            Path(args.artifact), max_bytes=MAX_CI_STATUS_BYTES, label="JUnit report",
        )
    report, fingerprints = prepare_junit_with_fingerprints(
        raw, member=args.member, opaque_ids=args.opaque_ids,
        expected_original_xml_sha256=args.original_xml_sha256,
    )
    if args.pytest_exit_code is not None:
        totals = parse_junit_artifact(report.encode()).totals
        if bool(totals.failures or totals.errors) != (args.pytest_exit_code == "1"):
            raise ValueError(
                "The pytest exit code disagrees with the JUnit failures and errors. "
                "Check that the report covers the same test invocation."
            )
    atomic_create_text(output, report)
    if args.show_fingerprints:
        print(fingerprints.model_dump_json(indent=2))
    return 0


def _find_junit(args: argparse.Namespace) -> int:
    if not args.reviewer.strip() or not args.importer.strip():
        raise ValueError("Supply the reviewer and importer for this report.")
    actor = json.dumps(("cli", args.reviewer.strip(), args.importer.strip()))
    reply = _read_idea_reply(args.name_reply, None) if args.name_reply is not None else None
    store = JsonReviewStore(Path(args.storage_dir))
    if args.archive:
        archive = ReportArchive.read(_read_ci_archive(args))
        with store.locked_load(args.review_id) as state:
            if args.name_request:
                print(archive_name_request(archive, state, args.criterion_id, actor).prompt())
            else:
                result = search_archive_titles(
                    archive, state, args.criterion_id, actor, term=args.term, reply=reply,
                )
                print(result.model_dump_json())
        return 0
    if args.archive_sha256 is not None:
        raise ValueError("Use --archive-sha256 only with --archive.")
    payload = _read_bounded_junit_artifact(Path(args.artifact))
    parsed = parse_junit_artifact(payload)
    attempt = parse_ci_attempt(payload)
    with store.locked_load(args.review_id) as state:
        draft = new_junit_mapping_draft(state, payload)
        if args.name_request:
            print(junit_name_request(state, draft, args.criterion_id, actor).prompt())
        else:
            result = find_titles(
                state, draft, args.criterion_id, actor, parsed, attempt,
                term=args.term, reply=reply,
            )
            print(result.model_dump_json(indent=2))
    return 0


def _inspect_junit(args: argparse.Namespace) -> int:
    """Print a sanitized bytes-only JUnit projection without persistence."""

    parsed = parse_junit_artifact(_read_bounded_junit_artifact(Path(args.artifact)))
    print(parsed.model_dump_json(indent=2))
    return 0


def _import_junit(args: argparse.Namespace) -> int:
    """Atomically append one validated external test-result import."""

    mapping_bytes = _read_bounded_regular_file(
        Path(args.mapping),
        max_bytes=MAX_JUNIT_BYTES,
        label="JUnit mapping",
    )
    try:
        require_unique_json_fields(mapping_bytes, artifact="JUnit mapping document")
        mapping = JUnitMappingDocument.model_validate_json(mapping_bytes)
    except ValueError:
        raise ValueError("JUnit mapping document is invalid") from None
    artifact_bytes = _read_bounded_junit_artifact(Path(args.artifact))
    if sha256(artifact_bytes).hexdigest() != mapping.artifact_sha256:
        raise ValueError("JUnit mapping digest does not match the selected artifact")
    store = JsonReviewStore(Path(args.storage_dir))
    imported = None

    def transition(state: ReviewState) -> ReviewState:
        nonlocal imported
        _require_review_context(state, args)
        imported = build_junit_evidence_import(
            state,
            artifact_bytes,
            mapping.selections,
            importer=args.importer,
            limitations=args.limitation,
        )
        return append_junit_evidence_import(state, imported)

    updated, path = store.mutate(args.review_id, transition)
    if imported is None or updated.bundle is None:
        raise ValueError("JUnit import transition did not produce an active record")
    metadata = JUnitImportMutationMetadata(
        review_id=updated.review.review_id,
        record=str(path),
        head_sha=updated.review.head_sha,
        import_id=imported.import_id,
        artifact_sha256=imported.artifact_sha256,
        mapped_criterion_ids=sorted(
            mapping.criterion_id for mapping in imported.criterion_mappings
        ),
        totals=imported.totals,
        evidence_boundary="externally_supplied_non_gating",
        verdict=updated.bundle.gate.verdict,
    )
    print(metadata.model_dump_json())
    return 0


def _validate_action_evidence(args: argparse.Namespace) -> int:
    """Validate owner-supplied external Action evidence without contacting GitHub."""

    payload = Path(args.record).read_text(encoding="utf-8")
    require_unique_json_fields(payload, artifact="Action evidence record")
    record = ActionValidationRecord.model_validate_json(payload)
    print(json.dumps(record.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


def _validate_requirements_confirmation(args: argparse.Namespace) -> int:
    """Validate a hash-bound Action requirements confirmation without networking."""

    source_text = read_exact_utf8_text(Path(args.requirements))
    confirmation = validate_criteria_source_confirmation(
        Path(args.confirmation), source_text=source_text,
        criteria=_criteria_for_args(args, source_text),
    )
    print(json.dumps(confirmation.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


def _prepare_requirements_confirmation(args: argparse.Namespace) -> int:
    """Write one owner-attested, hash-bound confirmation without networking."""

    requirements_path = Path(args.requirements)
    source_text = read_exact_utf8_text(requirements_path)
    criteria = _criteria_for_args(args, source_text)
    source_uri = normalize_public_https_source_uri(args.source_uri)
    revision = args.source_revision
    if args.pr_description_file is not None:
        owner, repo, number = parse_pr_url(source_uri)
        canonical = f"https://github.com/{owner}/{repo}/pull/{number}"
        if (
            number < 1 or source_uri.rstrip("/") != canonical
            or not re.fullmatch(GITHUB_REPOSITORY_PATTERN, f"{owner}/{repo}")
        ):
            raise ValueError("Use the GitHub PR URL for the original description.")
        raw = _read_bounded_regular_file(
            Path(args.pr_description_file), max_bytes=MAX_CRITERIA_DOCUMENT_BYTES,
            label="PR description",
        )
        try:
            description = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("PR description must use UTF-8.") from None
        if not description.strip():
            raise ValueError("PR description must contain text.")
        source_uri = canonical
        revision = pr_description_revision(description)
    confirmation = build_criteria_source_provenance(
        source_uri=source_uri,
        source_revision=revision,
        source_text=source_text,
        criteria=criteria,
        confirmed_by=args.confirmed_by,
        confirmed_at=datetime.now(UTC),
    )
    output_path = Path(args.output)
    atomic_create_text_with_receipt(output_path, confirmation.model_dump_json(indent=2) + "\n")
    print(
        json.dumps(
            {
                "confirmation": str(output_path),
                "source_text_sha256": confirmation.source_text_sha256,
                "normalized_criteria_sha256": (
                    confirmation.normalized_criteria_sha256
                ),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _checklist_text(path: str) -> str:
    return _read_bounded_regular_file(
        Path(path), max_bytes=MAX_CRITERIA_DOCUMENT_BYTES, label="Checklist source",
    ).decode("utf-8")


def _preview_checklist(args: argparse.Namespace) -> int:
    preview = preview_checklist(_checklist_text(args.requirements))
    if args.compare_source is not None:
        if args.against or args.consider_line:
            raise ValueError("Choose --compare-source separately from local line questions.")
        other = preview_checklist(_checklist_text(args.compare_source))
        _print_check(compare_sources(preview, other).model_dump_json(indent=2))
    elif args.idea_request:
        _print_check(scope_request(preview, args.against, args.consider_line).prompt())
    elif args.compare_lines or args.idea_reply is not None:
        reply = _read_idea_reply(args.idea_reply, None) if args.idea_reply is not None else None
        report = compare_lines(
            preview, against=args.against, selected=args.consider_line, reply=reply,
        )
        _print_check(report.model_dump_json(indent=2))
    elif args.against or args.consider_line:
        raise ValueError("Choose --idea-request or --idea-reply to compare a selection.")
    else:
        _print_check(preview.model_dump_json(indent=2))
    return 0


def _reconcile_checklist(args: argparse.Namespace) -> int:
    if (args.apply is None) != (args.output is None):
        raise ValueError("Preview first, then use --apply PREVIEW_SHA256 with --output.")
    earlier, updated = _checklist_text(args.requirements), _checklist_text(args.updated)
    preview = preview_reconciliation(
        earlier, updated, _criteria_for_args(args, earlier), include_lines=args.include_line,
    )
    if args.apply is None:
        if args.retire:
            raise ValueError("Review unmatched items first. Use --retire only with --apply.")
        _print_check(preview.model_dump_json(indent=2))
        return 0
    if preview.preview_sha256 != args.apply:
        raise ValueError("This preview no longer matches the sources or edits. Preview again.")
    return _write_criteria_draft(updated, preview.prepare(args.retire), Path(args.output))


def _prepare_criteria(args: argparse.Namespace) -> int:
    """Create an editable unconfirmed intent document, without actor attestation."""

    if args.checklist_sha256 is not None:
        source_text = _checklist_text(args.requirements)
        criteria = preview_checklist(source_text).prepare(args.checklist_sha256, args.include_line)
    else:
        if args.include_line:
            raise ValueError("Choose lines from preview-checklist with --checklist-sha256.")
        source_text = read_exact_utf8_text(Path(args.requirements))
        criteria = _criteria_from_text(source_text)
    return _write_criteria_draft(source_text, criteria, Path(args.output))


class _DraftReceipt(BaseModel, extra="forbid"):
    criteria_document: str
    confirmed: Literal[False] = False


def _write_criteria_draft(source_text: str, criteria: list[Criterion], output: Path) -> int:
    document = NormalizedCriteriaDocument(
        schema_version=1, source_text_sha256=sha256(source_text.encode("utf-8")).hexdigest(),
        criteria=criteria,
    )
    rendered = document.model_dump_json(indent=2) + "\n"
    if len(rendered.encode("utf-8")) > MAX_CRITERIA_DOCUMENT_BYTES:
        raise ValueError("normalized criteria document exceeds the byte limit")
    atomic_create_text_with_receipt(output, rendered)
    print(_DraftReceipt(criteria_document=str(output)).model_dump_json(indent=2))
    return 0


def _alpha_init(args: argparse.Namespace) -> int:
    """Create a local, validated record for one genuine public-alpha case."""
    requirements_path = Path(args.requirements)
    source_text = read_exact_utf8_text(requirements_path)
    criteria = _criteria_from_text(source_text)
    provenance = validate_criteria_source_confirmation(
        Path(args.confirmation),
        source_text=source_text,
        criteria=criteria,
    )
    snapshot = GitHubClient(token=args.token or None).fetch_pull_request(args.pr)
    record = initialize_alpha_case(
        public_pr_url=args.pr,
        requirements_source_url=args.requirements_source,
        participant_role=ParticipantRole(args.participant_role),
        source_owner_confirmed=args.source_owner_confirmed,
        no_confidential_information=args.confirmed_no_confidential_information,
        confirmed_criteria=[criterion.text for criterion in criteria],
        confirmed_criterion_snapshot=criteria,
        criteria_source_provenance=provenance,
        repository_visibility=snapshot.repository_visibility,
    )
    path = JsonAlphaCaseStore(Path(args.storage_dir)).save(record)
    payload = record.model_dump(mode="json")
    payload["record"] = str(path)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def _alpha_outcome(args: argparse.Namespace) -> int:
    """Complete one local alpha case with a bounded, validated outcome."""
    store = JsonAlphaCaseStore(Path(args.storage_dir))
    record = store.load(args.case_id)
    review_state = JsonReviewStore(Path(args.review_storage_dir)).load(args.review_id)
    notes = None
    if args.notes_file:
        notes = Path(args.notes_file).read_text(encoding="utf-8")
    updated = record_alpha_outcome(
        record,
        review_state=review_state,
        outcome=AlphaOutcome(args.result),
        friction_stage=(
            AlphaFrictionStage(args.friction_stage) if args.friction_stage else None
        ),
        outcome_notes=notes,
        report_consent=args.report_consent,
        quote_consent=args.quote_consent,
    )
    store.update(updated)
    print(updated.model_dump_json(indent=2))
    return 0


def _alpha_show(args: argparse.Namespace) -> int:
    """Show a full local case or its reduced consent-gated public summary."""
    record = JsonAlphaCaseStore(Path(args.storage_dir)).load(args.case_id)
    output = public_alpha_summary(record) if args.public_summary else record
    print(json.dumps(output.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


def _owner_rehearsal_init(args: argparse.Namespace) -> int:
    """Create a deterministic local owner rehearsal excluded from genuine alpha."""
    requirements_path = Path(args.requirements)
    criteria = _criteria_from_file(requirements_path)
    record = initialize_alpha_rehearsal(
        public_pr_url=args.pr,
        requirements_source_url=args.requirements_source,
        criteria_authority=args.criteria_authority,
        source_owner_confirmed=args.source_owner_confirmed,
        no_confidential_information=args.confirmed_no_confidential_information,
        confirmed_criteria=[criterion.text for criterion in criteria],
    )
    path = JsonAlphaRehearsalStore(Path(args.storage_dir)).save(record)
    payload = record.model_dump(mode="json")
    payload["record"] = str(path)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def _owner_rehearsal_show(args: argparse.Namespace) -> int:
    """Show one local owner rehearsal and its fixed exclusion boundary."""
    record = JsonAlphaRehearsalStore(Path(args.storage_dir)).load(args.rehearsal_id)
    print(json.dumps(record.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


def _add_fingerprint_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--expected-state-fingerprint", help="Require this state_fingerprint from history",
    )


def _add_review_context_arguments(parser: argparse.ArgumentParser) -> None:
    _add_fingerprint_argument(parser)
    parser.add_argument(
        "--criteria-revision",
        type=int,
        default=1,
        help="Expected saved criteria revision from scopeproof history. Defaults to 1.",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scopeproof", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    register_history_commands(commands)
    register_transfer_commands(commands)
    register_junit_audit_commands(commands)
    review = commands.add_parser("review", help="Review a public PR or local fixture")
    source = review.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", help="Path to a PR-shaped local fixture JSON")
    source.add_argument("--pr", help="Public GitHub pull request URL")
    review.add_argument(
        "--requirements", required=True, help="One user-confirmed criterion per line"
    )
    review.add_argument("--criteria", help="Optional source-bound normalized criteria JSON")
    review.add_argument(
        "--confirmation",
        required=True,
        help="Typed criteria-source confirmation JSON for the exact requirements snapshot",
    )
    review.add_argument("--storage-dir", default=".scopeproof/reviews")
    review.add_argument("--token", help="Optional GitHub token; never persisted or printed")
    review.add_argument(
        "--research-case-id",
        help="Fixed public engineering research case ID; never grants Stage 1 credit",
    )
    review.add_argument(
        "--report", help="Write .md, .json, .csv, or .html without overwriting an existing file"
    )
    review.set_defaults(handler=_review)
    export = commands.add_parser("export", help="Render a saved local review")
    export.add_argument("review_id")
    export.add_argument("--storage-dir", default=".scopeproof/reviews")
    export.add_argument("--format", choices=["json", "markdown", "csv", "html"], default="json")
    export.set_defaults(handler=_export)

    worksheet_ci = commands.add_parser(
        "worksheet-ci", help="Inspect CI gaps in an offline ZIP or a specific worksheet check",
    )
    worksheet_ci.add_argument("worksheet")
    worksheet_ci.add_argument("--reviewer", required=True)
    worksheet_ci.add_argument("--criterion")
    worksheet_ci.add_argument("--sheet-number", type=int, help="Worksheet position in a ZIP")
    worksheet_ci.add_argument("--manifest", action="append", required=True, metavar="FILE")
    worksheet_ci.add_argument(
        "--compare-rerun", metavar="FILE", action="append",
        help="Compare a manifest or continued pair. Repeat for different worksheets in a ZIP.",
    )
    worksheet_ci.add_argument(
        "--candidate-zip", metavar="FILE",
        help="Search without importing. Omit --criterion to compare all checks on one worksheet.",
    )
    worksheet_ci.add_argument(
        "--scan-workbook", action="store_true",
        help="Index one candidate ZIP against each worksheet with its original CI files.",
    )
    worksheet_ci.add_argument(
        "--plan-retests", action="store_true",
        help="Group tests needing investigation on one worksheet. Test IDs stay hidden.",
    )
    worksheet_ci.add_argument(
        "--reveal-test-ids", metavar="PREVIEW_SHA256",
        help="Show IDs from one --plan-retests or --compare-rerun next_retests preview.",
    )
    worksheet_ci.set_defaults(handler=_worksheet_ci)
    session = commands.add_parser(
        "verification-session", help="Take open checks offline or inspect a returned JSON sheet",
    )
    session.add_argument("review_id")
    session.add_argument("--storage-dir", default=".scopeproof/reviews")
    session.add_argument("--reviewer", required=True, help="Same reviewer on export and return")
    _add_fingerprint_argument(session)
    session_mode = session.add_mutually_exclusive_group(required=True)
    session_mode.add_argument(
        "--criterion", action="append", help="Repeat for each open check to include",
    )
    session_mode.add_argument(
        "--related", action="store_true", help="Find open checks with shared citations",
    )
    session_mode.add_argument("--inspect", metavar="FILE", help="Reconcile without saving results")
    subset = session.add_mutually_exclusive_group()
    subset.add_argument(
        "--unfinished", metavar="PREVIEW_SHA256",
        help="Export only unfinished checks from --inspect, including their private partial drafts",
    )
    subset.add_argument(
        "--remaining", metavar="PREVIEW_SHA256",
        help="Export unchanged checks including private observation drafts from --inspect",
    )
    session_mode.add_argument(
        "--replan", metavar="FILE", help="Compare an earlier worksheet with the current PR review",
    )
    session.add_argument(
        "--repeat-matches", metavar="PREVIEW_SHA256",
        help="Create blank current checks for the matching rows in a --replan preview",
    )
    repeat_subset = session.add_mutually_exclusive_group()
    repeat_subset.add_argument(
        "--repeat-check", action="append", metavar="ID",
        help="Limit --repeat-matches to selected matching open checks. Repeat per ID.",
    )
    repeat_subset.add_argument(
        "--repeat-unfinished", action="store_true",
        help="Limit --repeat-matches to checks with missing observation fields.",
    )
    session.add_argument(
        "--repeat-as", action="append", nargs=2, default=[], metavar=("EARLIER_ID", "CURRENT_ID"),
        help="Select a blank current check listed under the earlier ID in same_wording.",
    )
    session.add_argument(
        "--repeat-question", action="append", default=[], metavar="ID",
        help="Recreate a listed optional question on a matching check. Repeat per ID.",
    )
    session.add_argument(
        "--repeat-interaction", type=int, metavar="N",
        help="Recreate a listed interaction (starting at 1) with exactly its two checks in order.",
    )
    session.add_argument(
        "--repeat-case", action="append", default=[], metavar="ID.N",
        help="Regenerate one case listed in repeatable_cases. Repeat per case.",
    )
    session_ci = session.add_mutually_exclusive_group()
    session_ci.add_argument("--manifest", metavar="FILE", help="Current CI input")
    session_ci.add_argument("--saved-comparison", metavar="FILE", help="Saved CI comparison")
    session.add_argument("--previous-manifest", metavar="FILE", help="Original CI input")
    pairs = session.add_mutually_exclusive_group()
    pairs.add_argument("--pair", choices=QUESTIONS, help="Compare two open checks in order")
    pairs.add_argument("--pair-request", action="store_true", help="Preview a pairing request")
    pairs.add_argument("--pair-reply", metavar="FILE", help="Review proposed pairs locally")
    session.add_argument("--use-pair", type=int, help="Export two blank checks from pair N")
    session.add_argument("--pair-sha256", help="Fingerprint from the interaction preview")
    ideas = session.add_mutually_exclusive_group()
    ideas.add_argument("--idea-request", action="store_true", help="Preview a local AI request")
    ideas.add_argument("--idea-reply", metavar="FILE", help="Inspect suggested questions locally")
    session.add_argument("--expected-reply-sha256", help="Fingerprint from the question preview")
    session.add_argument(
        "--use-question", action="append", metavar="ID",
        help="Include the optional question for this criterion. Repeat for other selections.",
    )
    scenarios = session.add_mutually_exclusive_group()
    scenarios.add_argument(
        "--preview-scenarios", action="store_true", help="Show optional cases for selected checks",
    )
    scenarios.add_argument(
        "--scenario", action="append", metavar="KEY",
        help="Include this case guide. Repeat as needed.",
    )
    session.add_argument("--scenarios-sha256", help="Digest from --preview-scenarios")
    session.add_argument(
        "--recovery-plan", action="store_true",
        help="Locate missing Actions attempts and potential earlier reports for selected checks",
    )
    session.set_defaults(handler=_verification_session)

    explain = commands.add_parser(
        "explain", help="Inspect the evidence and gaps behind one requirement without deciding",
    )
    explain.add_argument("review_id")
    explain.add_argument("--criterion", required=True, help="Current criterion ID, e.g. AC-01")
    explain.add_argument("--storage-dir", default=".scopeproof/reviews")
    _add_fingerprint_argument(explain)
    ci = explain.add_mutually_exclusive_group()
    ci.add_argument("--manifest", metavar="FILE", help="Current CI manifest")
    ci.add_argument("--saved-comparison", metavar="FILE", help="Saved pair of CI inputs")
    explain.add_argument("--previous-manifest", metavar="FILE", help="Earlier input for --manifest")
    explain.add_argument("--reviewer", default="", help="Reviewer for local assistant prompts")
    questions = explain.add_mutually_exclusive_group()
    questions.add_argument("--challenge", choices=ASSUMPTIONS, help="Question the evidence locally")
    questions.add_argument(
        "--challenge-request", action="store_true",
        help="Show only a local assistant prompt with the current requirement. No model call.",
    )
    questions.add_argument(
        "--challenge-reply", metavar="FILE",
        help="Inspect questions from a local JSON reply, up to 8 KiB. Use - for stdin.",
    )
    explain.add_argument(
        "--preview-cases", action="store_true",
        help="List unrun local cases for a manual challenge or a reviewed reply.",
    )
    explain.add_argument(
        "--case", action="append", default=[], metavar="ID.N",
        help="Create a blank worksheet for the selected cases. Repeat per case.",
    )
    explain.add_argument(
        "--additional-case", action="append", default=[], metavar="ID.N",
        help="Choose a local case outside the reply from additional_options. Repeat per case.",
    )
    explain.add_argument("--cases-sha256", help="Digest from --preview-cases")
    explain.set_defaults(handler=_explain)

    plan = commands.add_parser(
        "plan-check", help="Show one proposed check without running tests or recording results",
    )
    plan.add_argument("review_id")
    plan.add_argument("--criterion", required=True, help="Open criterion ID, e.g. AC-01")
    plan.add_argument("--storage-dir", default=".scopeproof/reviews")
    _add_fingerprint_argument(plan)
    ci = plan.add_mutually_exclusive_group()
    ci.add_argument("--manifest", metavar="FILE", help="Current CI manifest for this check")
    plan.add_argument("--previous-manifest", metavar="FILE", help="Earlier input for --manifest")
    ci.add_argument(
        "--saved-comparison", metavar="FILE",
        help="Inspect a saved CI pair for this check. Binds local ideas to both input hashes.",
    )
    plan.add_argument(
        "--include-ci-rechecks", action="store_true",
        help="Add input hashes and mapped result positions to a local worksheet only.",
    )
    plan.add_argument("--reviewer", default="", help="Local identity for test ideas")
    plan.add_argument(
        "--expected-check-context", metavar="SHA256",
        help="Use --focus only with the previewed review, criterion, reviewer and CI inputs.",
    )
    ideas = plan.add_mutually_exclusive_group()
    ideas.add_argument(
        "--focus", choices=WORKSHEET_FOCUSES,
        help="Prepare a blank worksheet for the whole requirement without an assistant.",
    )
    plan.add_argument(
        "--sentence-number", type=int, metavar="N",
        help="Choose a sentence listed by --focus condition, rate or prohibition.",
    )
    plan.add_argument(
        "--limit-number", type=int, metavar="N",
        help="Choose one numbered limit listed by --focus boundary.",
    )
    ideas.add_argument(
        "--idea-request", action="store_true",
        help="Preview a local assistant request with this requirement. No model is called.",
    )
    ideas.add_argument(
        "--idea-reply", metavar="FILE",
        help="Validate a local JSON reply (8 KiB max). Use - for standard input.",
    )
    plan.add_argument(
        "--worksheet", type=int, metavar="N",
        help="Show an unrun worksheet for question N in --idea-reply, starting at 1.",
    )
    plan.add_argument(
        "--expected-reply-sha256", metavar="SHA256",
        help="Require the exact previewed reply bytes when selecting a worksheet.",
    )
    plan.set_defaults(handler=_plan_check)

    ci_snapshot = commands.add_parser(
        "ci-snapshot", help="Export externally supplied CI status for one saved review",
    )
    check_note = commands.add_parser(
        "check-ci-note", help="Compare local CI inputs with the latest final decision note",
        description="Check editable fingerprints only. Exit 0 for a match, 1 for a difference "
        "or unavailable reference, and 2 for invalid inputs. No review or report is written.",
    )
    selection = check_note.add_mutually_exclusive_group()
    selection.add_argument(
        "--all-decisions", action="store_true",
        help="Check every final decision in this revision, latest first. "
        "Only the latest check determines the exit code.",
    )
    selection.add_argument(
        "--decision-event", type=int,
        help="Final event number from decision-history. Defaults to the latest active decision.",
    )
    check_note.add_argument(
        "--criterion", help="Show mapped positions and report rows for one pinned matching event.",
    )
    check_note.add_argument(
        "--history-position", type=int,
        help="Check only this retained revision with its event number and saved-state fingerprint.",
    )
    check_note.add_argument(
        "--expected-state-fingerprint",
        help="Refuse changes since decision-history. Required for a historical check.",
    )
    check_report = commands.add_parser(
        "check-ci-report", help="Compare one local report with a selected saved run",
        description="Check normalized results and an optional prior report SHA-256. "
        "Exit 0 for agreement, 1 for a difference and 2 for invalid inputs. "
        "This does not verify execution or update the review.",
    )
    check_report.add_argument("--run-id", required=True, help="Exact run ID in the selected input")
    check_report.add_argument(
        "--report", required=True, help="JUnit XML, single-run JSON or report-only ZIP",
    )
    check_report.add_argument("--member", help="Exact XML or JSON path inside a ZIP")
    check_report.add_argument(
        "--job-summary", help="UTF-8 file with the five GitHub summary fields for this JUnit ZIP",
    )
    check_report.add_argument("--archive-sha256", help="Original ZIP digest from the CI provider")
    rebuild = check_report.add_mutually_exclusive_group()
    rebuild.add_argument(
        "--preparation-receipt",
        help="Rebuild and compare all digests using prepare-junit-report --show-fingerprints JSON",
    )
    rebuild.add_argument(
        "--rebuild-report", action="store_true",
        help="Reproduce prepare-junit-report in memory, retaining the original test names",
    )
    rebuild.add_argument(
        "--opaque-ids", action="store_true",
        help="Rebuild opaque XML in memory from the original JUnit input before comparison",
    )
    check_report.add_argument(
        "--original-xml-sha256", help="Prior original XML digest when rebuilding a JUnit report",
    )
    check_report.add_argument("--report-sha256", help="Prior report digest from prepared HTML")
    check_report.add_argument(
        "--check-junit-wording", action="store_true",
        help="Flag conflicting JUnit names by saved mapping position. Exit status is unchanged.",
    )
    list_runs = commands.add_parser(
        "list-ci-runs", help="Find saved run IDs and source issues before attaching reports",
        description="List the selected input by requirement and reported commit. "
        "This command does not read report files, verify execution or change a review.",
    )
    list_runs.add_argument("--criterion", help="Only runs reporting a test mapped to this ID")
    list_runs.add_argument(
        "--missing-attempts", action="store_true",
        help="Show gaps in numbered GitHub Actions reports on this head without fetching data",
    )
    for command in (list_runs, check_report):
        command.add_argument(
            "--input", choices=("previous", "current"), default="current",
            help="Which comparison input to inspect. Defaults to current.",
        )
    for ci_command in (ci_snapshot, check_note, check_report, list_runs):
        ci_command.add_argument("review_id")
        ci_command.add_argument("manifest", nargs="?", help="Local CI manifest JSON, up to 1 MiB")
        ci_command.add_argument(
            "--saved-comparison", help="Reopen a saved comparison file for this exact review",
        )
        ci_command.add_argument("--storage-dir", default=".scopeproof/reviews")
        ci_command.set_defaults(handler=_ci_inputs)
        ci_command.add_argument(
            "--previous-manifest",
            help="Compare an earlier supplied local manifest for the same review and exact commit",
        )
    for ci_command in (ci_snapshot, check_note):
        ci_command.add_argument(
            "--link-report", action="append", default=[], metavar="PATH",
            help="Compare links from a matching single-run JSON report. "
                 f"Repeat for up to {MAX_GUIDED_ATTEMPTS} reports.",
        )
        ci_command.add_argument(
            "--mapping-template", action="append", default=[], metavar="PATH",
            help="Compare links from one compatible manifest. Its results are ignored.",
        )
    ci_snapshot.add_argument(
        "--run-report", nargs=2, action="append", metavar=("RUN_ID", "PATH"),
        help="Include a matching XML or JSON report fingerprint in HTML. "
             f"Repeat for up to {MAX_GUIDED_ATTEMPTS} current runs.",
    )
    ci_snapshot.add_argument(
        "--format", choices=("html", "grouped-html", "comparison-json"), default="html",
        help="For comparisons, group HTML by requirement or save the pair to reopen later",
    )
    ci_snapshot.add_argument(
        "--output", required=True, help="New .html file, or .json for comparison-json",
    )
    list_reviews = commands.add_parser("list", help="List safe local saved review IDs")
    list_reviews.add_argument("--storage-dir", default=".scopeproof/reviews")
    list_reviews.set_defaults(handler=_list)

    inbox = commands.add_parser(
        "inbox", help="Prioritize a page of local saved reviews without fetching live evidence",
    )
    inbox.add_argument("--storage-dir", default=".scopeproof/reviews")
    window = inbox.add_mutually_exclusive_group()
    window.add_argument("--page", type=int, help="One-based page of up to 10 records (default 1)")
    window.add_argument(
        "--review-id", dest="selection", action="append", metavar="ID",
        help="Only load these saved reviews across pages (repeat for up to 10 IDs)",
    )
    inbox.add_argument("--query", default="", help="Filter this page by PR URL, ID, head or repo")
    inbox.set_defaults(handler=_inbox)

    files = commands.add_parser(
        "compare-handoffs", help="Compare two review handoff files without local records",
    )
    files.add_argument("file_a", metavar="A.json")
    files.add_argument("file_b", metavar="B.json")
    files.add_argument(
        "--inspect-builds", nargs=2, metavar=("ID_A", "ID_B"),
        help="Inspect decisions and outstanding checks separately for two builds of one PR",
    )
    files.set_defaults(handler=_compare_handoffs)

    histories = commands.add_parser(
        "compare-decision-histories", help="Compare complete saved decision histories offline",
    )
    histories.add_argument("file_a", metavar="A.json")
    histories.add_argument("file_b", metavar="B.json")
    histories.set_defaults(handler=_compare_decision_histories)

    locate = commands.add_parser(
        "locate-decision-ci", help="Match supplied CI files against saved final decisions",
    )
    locate.add_argument("review_id")
    locate.add_argument(
        "inputs", nargs="*", metavar="FILE",
        help="Up to ten files in any order. Omit to trace a current criterion before recovery.",
    )
    locate.add_argument(
        "--find-earlier", type=int, metavar="REVISION",
        help="Search one earlier revision privately for sentences related to --criterion.",
    )
    locate.add_argument("--reviewer", default="", help="Bind the optional local wording exchange")
    rewrite = locate.add_mutually_exclusive_group()
    rewrite.add_argument("--rule-request", action="store_true", help="Print wording for local use")
    rewrite.add_argument("--rule-reply", metavar="FILE", help="Inspect local sentence pointers")
    locate.add_argument("--storage-dir", default=".scopeproof/reviews")
    locate.add_argument("--criterion", help="Trace one criterion in the first saved review")
    locate.add_argument(
        "--also-review", action="append", metavar="REVIEW_ID",
        help="Find citations to the same files across up to nine additional saved reviews. "
        "Trace options and any expected fingerprint apply to the first review only.",
    )
    locate.add_argument(
        "--previous-options", action="store_true",
        help="List other IDs at earlier final decisions relative to the current --criterion.",
    )
    locate.add_argument(
        "--revision-check", nargs=2, metavar=("REVISION", "ID"), action="append",
        help="Compare another recorded ID alongside --criterion, once per retained revision.",
    )
    _add_fingerprint_argument(locate)
    locate.set_defaults(handler=_locate_decision_ci)

    handoff = commands.add_parser(
        "handoff", help="Hand off follow-ups across selected local reviews or compare a prior file",
    )
    handoff.add_argument("review_ids", nargs="+", help="Explicit saved review IDs, up to 10")
    handoff.add_argument("--storage-dir", default=".scopeproof/reviews")
    mode = handoff.add_mutually_exclusive_group()
    mode.add_argument("--check", help="Compare a previous JSON handoff with these saved IDs")
    mode.add_argument(
        "--reconcile-handoff", metavar="FILE",
        help="Compare overlapping selections and list possible builds without opening omitted IDs",
    )
    mode.add_argument(
        "--check-issue-source", metavar="REVIEW_ID",
        help="Check the public issue cited by this selected PR against all matching reviews",
    )
    mode.add_argument(
        "--check-public", action="store_true",
        help="Read public PR metadata once for eligible live GitHub reviews in this selection",
    )
    mode.add_argument(
        "--issue-rewrites", nargs=2, metavar=("REVIEW", "AC_ID"),
        help="Look for rewrites on other PRs citing the same issue. Includes private wording.",
    )
    mode.add_argument(
        "--shared-issues", action="store_true",
        help="Compare confirmed wording and decisions across PRs with optional --plan-ci files",
    )
    mode.add_argument(
        "--shared-evidence", action="store_true",
        help="Locate matching observation references and active JUnit files across saved builds",
    )
    mode.add_argument(
        "--compare-checks", nargs=4, metavar=("REVIEW", "AC_ID", "OTHER", "OTHER_AC_ID"),
        help="Compare citations for two explicitly selected requirements on the same PR",
    )
    handoff.add_argument(
        "--plan-side", choices=("anchor", "other"),
        help="Prepare a blank worksheet for this side of --rule-pair with --reviewer",
    )
    handoff.add_argument(
        "--find-rules", metavar="OTHER_REVIEW",
        help="Look for the rule across another build with --trace. Includes private wording.",
    )
    comparison_rules = handoff.add_mutually_exclusive_group()
    comparison_rules.add_argument(
        "--test-links", nargs=2, metavar=("A.json", "B.json"),
        help="Compare one CI manifest per requirement in --compare-checks order",
    )
    comparison_rules.add_argument(
        "--rule-pair", nargs=2, type=int, metavar=("ANCHOR", "OTHER"),
        help="Show local verification questions for two numbered sentences in --compare-checks",
    )
    comparison_rules.add_argument(
        "--rule-request", action="store_true",
        help="Prepare an optional local request with only selected wording and a context digest",
    )
    comparison_rules.add_argument(
        "--rule-reply", metavar="FILE",
        help="Check optional local sentence pointers against --compare-checks and --reviewer",
    )
    mode.add_argument(
        "--trace", nargs=2, metavar=("ANCHOR_ID", "AC_ID"),
        help="Follow a requirement across selected saved analyses of one PR",
    )
    mode.add_argument(
        "--reassess", action="store_true",
        help="Find recorded decisions affected by other selected snapshots of the same PR",
    )
    mode.add_argument(
        "--track-worksheets", metavar="ISSUED_ZIP",
        help="Compare an original blank ZIP with saved decisions and optional responses",
    )
    handoff.add_argument(
        "--also-issued", action="append", default=[], metavar="ZIP",
        help="With --issue-assignments, include another blank ZIP, up to ten sheets total",
    )
    handoff.add_argument(
        "--issue-assignments", action="store_true",
        help="Compare shared issue checks with --track-worksheets or explicitly choose "
        "open checks outside --from-assignment",
    )
    handoff.add_argument(
        "--from-assignment", metavar="ISSUED_ZIP",
        help="With --plan-checks, prepare only missing checks still open after saved decisions",
    )
    handoff.add_argument(
        "--updated-return", metavar="FILE",
        help="Compare a resumed return ZIP or JSON with earlier responses on the same assignment.",
    )
    handoff.add_argument(
        "--inspect-conflicts", action="store_true",
        help="List changed fields in a resumed return without printing private observations.",
    )
    handoff.add_argument(
        "--keep-earlier", nargs=3, action="append", default=[],
        metavar=("REVIEW_ID", "AC_ID", "CONFLICT_SHA256"),
        help="Retain the whole earlier answer. Repeat once for each reviewed conflict.",
    )
    handoff.add_argument(
        "--resume-unfinished", action="store_true",
        help="With --from-assignment, include private incomplete drafts in a working return ZIP.",
    )
    handoff.add_argument(
        "--trace-reassessment", metavar="PLAN.json",
        help="With --track-worksheets, group assigned checks by earlier decision. Read only.",
    )
    handoff.add_argument(
        "--compare-progress", metavar="FILE",
        help="Compare the earlier --track-worksheets output for this same blank ZIP.",
    )
    handoff.add_argument(
        "--earlier-response", action="append", metavar="FILE",
        help="Compare earlier sheets or a return ZIP with --received for the same assignment.",
    )
    handoff.add_argument(
        "--received", action="append", metavar="FILE",
        help="Supply individual returns or a return ZIP for tracking or follow-up",
    )
    mode.add_argument(
        "--return-sheet", action="append", metavar="FILE",
        help="Inspect separate returned JSON sheets or a single ScopeProof return ZIP.",
    )
    mode.add_argument(
        "--trace-job", nargs=2, metavar=("REVIEW_ID", "ROW"),
        help="Look up an Actions job with no cited attempt using its current input row",
    )
    mode.add_argument(
        "--check-jobs", nargs=3, metavar=("REVIEW_ID", "RUN_ID", "ATTEMPT"),
        help="Compare numbered job citations with up to 20 public jobs for the exact attempt",
    )
    mode.add_argument(
        "--check-run", nargs=2, metavar=("REVIEW_ID", "RUN_ID"),
        help="Check one numbered run from current --plan-ci inputs and its first 20 artifacts",
    )
    handoff.add_argument(
        "--candidate-zip", metavar="FILE",
        help="Search mapped tests with --triage-ci, compare bytes with --check-run "
             "or inspect titles for --plan-checks or --plan-side",
    )
    handoff.add_argument(
        "--title-sentence", nargs=3, metavar=("REVIEW_ID", "AC_ID", "NUMBER"),
        help="Inspect JUnit positions for one sentence in a worksheet plan with --candidate-zip",
    )
    names = handoff.add_mutually_exclusive_group()
    names.add_argument("--term", help="Find a specific identifier in the rule ZIP")
    names.add_argument("--name-request", action="store_true", help="Preview a local name request")
    names.add_argument("--name-reply", metavar="FILE", help="Search suggested names in the ZIP")
    mode.add_argument(
        "--check-attempts", action="store_true",
        help="Check public Actions metadata for numbered runs in current --plan-ci inputs",
    )
    mode.add_argument(
        "--triage-ci", action="store_true",
        help="Find decisions and evidence gaps to revisit using --plan-ci REVIEW_ID MANIFEST",
    )
    mode.add_argument(
        "--plan-checks", action="store_true", help="Preview separate blank worksheets",
    )
    handoff.add_argument(
        "--choose", nargs=2, action="append", default=[], metavar=("REVIEW_ID", "AC_ID"),
        help="Include a check in the worksheet for this review. Repeat for each check.",
    )
    handoff.add_argument(
        "--preview-scenarios", metavar="REVIEW_ID",
        help="Show optional local scenario guides for one selected worksheet",
    )
    handoff.add_argument(
        "--scenario", nargs=3, action="append", default=[],
        metavar=("REVIEW_ID", "AC_ID.N", "MENU_SHA256"),
        help="Include a previewed guide on this worksheet. Repeat for additional scenarios.",
    )
    handoff.add_argument(
        "--batch-ideas", action="append", default=[], metavar="REVIEW_ID",
        help="Repeat for each worksheet to include in one offline question request.",
    )
    handoff.add_argument(
        "--batch-reply", metavar="FILE",
        help="Inspect one local reply for the same ordered --batch-ideas selection.",
    )
    handoff.add_argument(
        "--idea-request", metavar="REVIEW_ID",
        help="Preview a local assistant request for one worksheet in --plan-checks",
    )
    handoff.add_argument(
        "--idea-reply", nargs=2, action="append", default=[], metavar=("REVIEW_ID", "FILE"),
        help="Inspect local suggestions against one worksheet. Repeat for other worksheets.",
    )
    handoff.add_argument(
        "--use-question", nargs=3, action="append", default=[],
        metavar=("REVIEW_ID", "AC_ID", "REPLY_SHA256"),
        help="Include this optional question from a previewed reply in --plan-checks",
    )
    handoff.add_argument(
        "--from-returns", action="append", metavar="FILE",
        help="With --plan-checks, compare earlier JSON sheets or a return ZIP with selected builds",
    )
    handoff.add_argument(
        "--repeat-on", nargs=2, action="append", default=[], metavar=("FILE_NUMBER", "TARGET"),
        help="Repeat matching checks from this earlier file. Use --choose for changed wording.",
    )
    handoff.add_argument(
        "--repeat-instructions", action="append", default=[], metavar="TARGET",
        help="Regenerate eligible questions, cases and complete pairs for this --repeat-on target.",
    )
    handoff.add_argument(
        "--unfinished-only", action="store_true",
        help="With --repeat-on, propose only matching checks with unfinished observations",
    )
    handoff.add_argument(
        "--pair-request", metavar="REVIEW",
        help="Print a wording-only interaction request for one worksheet on the blank plan",
    )
    handoff.add_argument(
        "--pair-reply", nargs=2, action="append", default=[], metavar=("REVIEW", "FILE"),
        help="Preview a local pair suggestion file before selecting an interaction",
    )
    handoff.add_argument(
        "--use-pair", nargs=3, action="append", default=[],
        metavar=("REVIEW", "NUMBER", "PREVIEW_SHA256"),
        help="Select one previewed interaction per reply. Repeat with another worksheet.",
    )
    handoff.add_argument(
        "--check-together", nargs=4, action="append", default=[],
        metavar=("REVIEW", "FIRST", "SECOND", "FOCUS"),
        help="Plan an ordered pair of selected checks. Choose overlap, order or exception. "
             "Repeat for another worksheet.",
    )
    handoff.add_argument(
        "--recheck-link", nargs=3, action="append", default=[],
        metavar=("TARGET", "BASELINE_AC", "TARGET_AC"),
        help="With --from-reassessment, select one rewritten open check for an earlier "
             "decision. Repeat for split or combined requirements.",
    )
    handoff.add_argument(
        "--from-reassessment", nargs=2, action="append", default=[],
        metavar=("BASELINE", "TARGET"),
        help="With --plan-checks, assign open checks affected by prior decisions. "
             "Repeat per target and narrow with --choose TARGET AC_ID.",
    )
    handoff.add_argument(
        "--from-ci", action="store_true",
        help="With --plan-checks, propose open CI follow-ups. Narrow with --choose.",
    )
    handoff.add_argument(
        "--plan-ci", nargs=2, action="append", metavar=("REVIEW_ID", "FILE"),
        help="Use one saved CI comparison or up to two original manifests (previous, current) "
             "per review. Keep the files for --manifest on return.",
    )
    handoff.add_argument("--sheet-zip", metavar="PREVIEW_SHA256", help="Use this exact selection")
    handoff.add_argument(
        "--worksheet-plan", metavar="PLAN.json",
        help="Compare returned checks against the original --plan-checks preview",
    )
    handoff.add_argument(
        "--missing-zip", metavar="PREVIEW_SHA256",
        help="Only reissue checks absent from all files compared with --worksheet-plan",
    )
    handoff.add_argument("--output", metavar="FILE.zip", help="Create a private worksheet archive")
    handoff.add_argument("--reviewer", help="Decision reviewer for planning or inspecting sheets")
    handoff.add_argument(
        "--compare-returns", action="store_true",
        help="List repeated checks and differing observation fields without their values",
    )
    handoff.add_argument("--repeat-overlap", metavar="ID", help="Export one blank recheck")
    handoff.add_argument("--overlap-sha256", help="Digest from --compare-returns")
    handoff.add_argument(
        "--combine-returns", metavar="PREVIEW_SHA256",
        help="Export one private return including notes from disjoint sheets for one review",
    )
    handoff.add_argument(
        "--manifest", action="append", metavar="FILE",
        help="Match original manifests or a saved comparison to returned or issued worksheets",
    )
    handoff.add_argument(
        "--compare-rerun", action="append", metavar="FILE",
        help="Compare one proposed CI file per issued review with --track-worksheets "
             "and original --manifest inputs. Does not attach evidence.",
    )
    for command in (worksheet_ci, handoff):
        command.add_argument(
            "--rerun-sheet", nargs=3, action="append", metavar=("FILE_NO", "SHEET_NO", "PREVIEW"),
            help="Assign each ambiguous proposal to one matching worksheet in the current batch.",
        )
    handoff.set_defaults(handler=_handoff)
    delete = commands.add_parser("delete", help="Delete one saved local review")
    delete.add_argument("review_id")
    delete.add_argument("--storage-dir", default=".scopeproof/reviews")
    delete.set_defaults(handler=_delete)
    resolve = commands.add_parser("resolve", help="Record one human criterion decision")
    resolve.add_argument("review_id")
    _add_review_context_arguments(resolve)
    resolve.add_argument("--criterion-id", required=True)
    resolve.add_argument(
        "--decision",
        required=True,
        choices=[
            decision.value
            for decision in HumanDecision
            if decision is not HumanDecision.MANUALLY_VERIFIED
        ],
    )
    resolve.add_argument("--reviewer", required=True)
    resolve.add_argument("--comment-file")
    resolve.add_argument("--evidence-url")
    resolve.add_argument("--storage-dir", default=".scopeproof/reviews")
    resolve.set_defaults(handler=_resolve)
    scope_file = commands.add_parser(
        "scope-file", help="Record a reviewer decision for one uncited changed file"
    )
    scope_file.add_argument("review_id")
    _add_review_context_arguments(scope_file)
    scope_file.add_argument("--head-sha", required=True)
    scope_file.add_argument("--path", required=True)
    scope_file.add_argument(
        "--disposition", required=True,
        choices=["outside_confirmed_criteria", "within_confirmed_criteria"],
    )
    scope_file.add_argument("--criterion-id")
    scope_file.add_argument("--reviewer", required=True)
    scope_file.add_argument("--comment-file", required=True)
    scope_file.add_argument("--storage-dir", default=".scopeproof/reviews")
    scope_file.set_defaults(handler=_scope_file)
    verify_runtime = commands.add_parser(
        "verify-runtime",
        help="Record an external observation with manual verification or a change request",
    )
    verify_runtime.add_argument("review_id")
    verify_runtime.add_argument("--criterion-id", required=True)
    _add_review_context_arguments(verify_runtime)
    verify_runtime.add_argument(
        "--level",
        required=True,
        choices=[EvidenceLevel.E3.value, EvidenceLevel.E4.value],
    )
    verify_runtime.add_argument(
        "--request-changes", action="store_true",
        help="Record a blocking change request with an E3 observation instead of verification.",
    )
    verify_runtime.add_argument("--reviewer", required=True)
    verify_runtime.add_argument("--artifact-reference", required=True)
    verify_runtime.add_argument("--scenario", help="Required unless using --reuse-setup")
    verify_runtime.add_argument("--environment", help="Required unless using --reuse-setup")
    verify_runtime.add_argument(
        "--reuse-setup", action="store_true",
        help="Reuse only the scenario and environment from this criterion's open failed check. "
             "Requires --expected-state-fingerprint from history.",
    )
    verify_runtime.add_argument(
        "--setup-from", metavar="BASELINE_ID",
        help="With --reuse-setup, use the open failure on another commit of this PR. "
             "Inspect both builds first. Supply a new result and artifact for the target.",
    )
    verify_runtime.add_argument(
        "--expected-setup-fingerprint", help="State fingerprint from history for --setup-from.",
    )
    verify_runtime.add_argument("--result", required=True)
    verify_runtime.add_argument("--comment-file", required=True)
    verify_runtime.add_argument("--limitation", action="append", default=[])
    verify_runtime.add_argument("--storage-dir", default=".scopeproof/reviews")
    verify_runtime.set_defaults(handler=_verify_runtime)
    final_acceptance = commands.add_parser(
        "final-acceptance",
        help="Record or revoke final human acceptance",
    )
    final_acceptance.add_argument("review_id")
    _add_review_context_arguments(final_acceptance)
    final_action = final_acceptance.add_mutually_exclusive_group(required=True)
    final_action.add_argument("--accept", action="store_true", dest="accept")
    final_action.add_argument("--revoke", action="store_false", dest="accept")
    final_acceptance.add_argument("--reviewer", required=True)
    final_acceptance.add_argument("--comment-file")
    final_acceptance.add_argument("--storage-dir", default=".scopeproof/reviews")
    final_acceptance.set_defaults(handler=_final_acceptance)
    compare = commands.add_parser("compare", help="Compare two saved review heads")
    compare.add_argument("previous_review_id")
    compare.add_argument("current_review_id")
    compare.add_argument(
        "--format", choices=sorted([*COMPARISON_RENDERERS, "rechecks"]), default="json",
        help="Use rechecks to identify current checks affected by the selected comparison",
    )
    compare.add_argument("--output")
    compare.add_argument("--storage-dir", default=".scopeproof/reviews")
    compare.set_defaults(handler=_compare)
    inspect_archive = commands.add_parser(
        "inspect-ci-artifact",
        help="List candidate report paths and the SHA-256 of a bounded local ZIP",
        description=(
            "Validate a local report-only ZIP up to 4 MiB without extraction. "
            "Lists candidate paths only. Reports, commits and test execution remain unchecked."
        ),
    )
    inspect_archive.add_argument("artifact", help="Local CI artifact ZIP")
    inspect_archive.add_argument("--archive-sha256", help="Require this exact ZIP digest")
    file_digest = inspect_archive.add_mutually_exclusive_group()
    file_digest.add_argument(
        "--original-xml-sha256", help="List only XML candidates matching this original file digest",
    )
    file_digest.add_argument(
        "--report-sha256", help="Find exact XML or JSON bytes by the report digest from HTML",
    )
    file_digest.add_argument(
        "--preparation-receipt", metavar="JSON",
        help="Find the original XML and check any ZIP hash in a local JUnit receipt",
    )
    inspect_archive.set_defaults(handler=_inspect_ci_artifact)
    delivered = commands.add_parser(
        "inspect-junit-pack", help="Compare a received ZIP and pack receipt without original XML",
    )
    delivered.add_argument("archive", metavar="REPORTS.zip")
    delivered.add_argument("--receipt", metavar="FILE", required=True)
    delivered.set_defaults(handler=_inspect_junit_pack)
    pack = commands.add_parser(
        "pack-junit-reports",
        help="Prepare or reproduce a small report-only ZIP from separate JUnit XML files",
    )
    pack.add_argument(
        "reports", nargs="+", metavar="XML",
        help="Up to 32 ordinary JUnit files in member order, 1 MiB each and 4 MiB total",
    )
    pack.add_argument(
        "--opaque-ids", action="store_true",
        help="Pseudonymize all cases. Otherwise review names before sharing.",
    )
    pack.add_argument(
        "--receipt", metavar="FILE",
        help="Match all original XML hashes in any order and reproduce this exact pack receipt",
    )
    destination = pack.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output", help="New report-only ZIP")
    destination.add_argument("--check", help="Compare prepared bytes with an existing ZIP")
    pack.set_defaults(handler=_pack_junit_reports)
    prepare_junit = commands.add_parser(
        "prepare-junit-report",
        help="Strip JUnit diagnostics for a report-only artifact without running tests",
        description=(
            "Prepare one JUnit report up to 1 MiB with 1 to 512 unique cases. "
            "Use public-safe test, class, suite and package names. "
            "File-dependent IDs require --opaque-ids."
        ),
    )
    prepare_junit.add_argument("artifact", help="Local JUnit XML file or report-only ZIP")
    prepare_junit.add_argument(
        "--member", help="Exact XML path in a report-only ZIP up to 4 MiB. No extraction.",
    )
    prepare_junit.add_argument(
        "--opaque-ids", action="store_true",
        help="Replace all names with stable pseudonyms. Reconfirm mappings using the original.",
    )
    prepare_junit.add_argument(
        "--archive-sha256", help="Require this exact ZIP digest when selecting --member",
    )
    prepare_junit.add_argument(
        "--original-xml-sha256", help="Require this XML digest before any report preparation",
    )
    prepare_junit.add_argument(
        "--show-fingerprints", action="store_true",
        help="Print JSON hashes of the original XML, prepared report and optional ZIP",
    )
    prepare_junit.add_argument(
        "--pytest-exit-code", choices=("0", "1"),
        help="Require no JUnit failures or errors for pytest 0, or at least one for pytest 1.",
    )
    prepare_junit.add_argument("--output", required=True, help="New .xml file")
    prepare_junit.set_defaults(handler=_prepare_junit_report)
    find_junit = commands.add_parser(
        "find-junit", help="Search JUnit titles for a requirement without assigning cases",
    )
    find_junit.add_argument("review_id")
    find_junit.add_argument("artifact", help="Local JUnit XML or report ZIP with --archive")
    find_junit.add_argument("--archive", action="store_true", help="Search all eligible ZIP titles")
    find_junit.add_argument("--archive-sha256", help="Require this exact ZIP digest")
    find_junit.add_argument("--criterion-id", required=True)
    find_junit.add_argument("--reviewer", required=True)
    find_junit.add_argument("--importer", required=True)
    find_junit.add_argument("--storage-dir", default=".scopeproof/reviews")
    mode = find_junit.add_mutually_exclusive_group(required=True)
    mode.add_argument("--term", help="Lowercase identifier such as idempotency_key")
    mode.add_argument("--name-request", action="store_true", help="Preview a private local prompt")
    mode.add_argument("--name-reply", metavar="FILE", help="Inspect grounded search names locally")
    find_junit.set_defaults(handler=_find_junit)
    inspect_junit = commands.add_parser(
        "inspect-junit",
        help="Inspect bounded local JUnit XML without saving or executing it",
    )
    inspect_junit.add_argument("artifact", help="Explicit local JUnit XML file")
    inspect_junit.set_defaults(handler=_inspect_junit)
    import_junit = commands.add_parser(
        "import-junit",
        help="Append mapped external JUnit results to one exact-head saved review",
    )
    import_junit.add_argument("review_id")
    _add_review_context_arguments(import_junit)
    import_junit.add_argument("artifact", help="Explicit local JUnit XML file")
    import_junit.add_argument("--mapping", required=True, help="Strict mapping JSON file")
    import_junit.add_argument("--importer", required=True, help="Asserted importer identity")
    import_junit.add_argument("--limitation", action="append", default=[])
    import_junit.add_argument("--storage-dir", default=".scopeproof/reviews")
    import_junit.set_defaults(handler=_import_junit)
    benchmark = commands.add_parser("benchmark", help="Run every labelled local benchmark case")
    benchmark.set_defaults(handler=lambda _: _benchmark())
    comparison_benchmark = commands.add_parser(
        "comparison-benchmark",
        help="Run the constructed re-review evidence-integrity benchmark",
    )
    comparison_benchmark.set_defaults(handler=lambda _: _comparison_benchmark())
    action_evidence = commands.add_parser(
        "validate-action-evidence",
        help="Validate an owner-supplied external Action evidence record without networking",
    )
    action_evidence.add_argument("record", help="Path to action-validation JSON")
    action_evidence.set_defaults(handler=_validate_action_evidence)
    requirements_confirmation = commands.add_parser(
        "validate-requirements-confirmation",
        help="Validate a hash-bound Action requirements confirmation without networking",
    )
    requirements_confirmation.add_argument("--requirements", required=True)
    requirements_confirmation.add_argument(
        "--criteria", help="Optional source-bound normalized criteria JSON"
    )
    requirements_confirmation.add_argument("--confirmation", required=True)
    requirements_confirmation.set_defaults(handler=_validate_requirements_confirmation)
    prepare_confirmation = commands.add_parser(
        "prepare-requirements-confirmation",
        help=(
            "Create a no-network hash-bound confirmation after human criteria review"
        ),
    )
    prepare_confirmation.add_argument("--requirements", required=True)
    prepare_confirmation.add_argument(
        "--criteria",
        help="Optional source-bound normalized criteria JSON; inspect before attesting",
    )
    prepare_confirmation.add_argument("--source-uri", required=True)
    revision_source = prepare_confirmation.add_mutually_exclusive_group()
    revision_source.add_argument("--source-revision")
    revision_source.add_argument(
        "--pr-description-file",
        help="Fingerprint the original UTF-8 PR description (up to 1 MiB) for a GitHub PR URL",
    )
    prepare_confirmation.add_argument(
        "--confirmed-by",
        required=True,
        help="Human owner or authorized role explicitly attesting the criteria",
    )
    prepare_confirmation.add_argument("--output", required=True)
    prepare_confirmation.set_defaults(handler=_prepare_requirements_confirmation)
    preview = commands.add_parser(
        "preview-checklist", help="Inspect an unconfirmed checklist and lines outside the list",
    )
    preview.add_argument("--requirements", required=True)
    comparison = preview.add_mutually_exclusive_group()
    comparison.add_argument("--compare-lines", action="store_true", help="Find possible omissions")
    comparison.add_argument(
        "--compare-source", metavar="FILE",
        help="Compare two checklists with source line numbers before choosing one for a draft.",
    )
    comparison.add_argument("--idea-request", action="store_true", help="Show a local AI request")
    comparison.add_argument("--idea-reply", metavar="FILE", help="Inspect a local reply or -")
    preview.add_argument(
        "--against", action="append", default=[], metavar="ID",
        help="Compare this listed item. Repeat for up to ten active items in the chosen order.",
    )
    preview.add_argument(
        "--consider-line", type=int, action="append", default=[], metavar="N",
        help="Compare this additional source line. Repeat for up to 20 lines.",
    )
    preview.set_defaults(handler=_preview_checklist)
    reconcile = commands.add_parser(
        "reconcile-checklist", help="Preview exact matches and additions in a revised checklist",
    )
    reconcile.add_argument("--requirements", required=True, help="Earlier requirements file")
    reconcile.add_argument("--criteria", required=True, help="Edited draft for the earlier source")
    reconcile.add_argument("--updated", required=True, help="Updated requirements file")
    reconcile.add_argument("--apply", metavar="PREVIEW_SHA256", help="Use this exact preview")
    reconcile.add_argument(
        "--retire", action="append", default=[], metavar="ID",
        help="Omit this unmatched earlier criterion from the new draft. Repeat for each ID.",
    )
    reconcile.add_argument(
        "--include-line", type=int, action="append", default=[], metavar="N",
        help="Add a surrounding source line from the updated ticket. Repeat for each line.",
    )
    reconcile.add_argument("--output", help="Create an unconfirmed draft with --apply")
    reconcile.set_defaults(handler=_reconcile_checklist)
    prepare_criteria = commands.add_parser(
        "prepare-criteria", help="Create an editable unconfirmed criteria draft without networking"
    )
    prepare_criteria.add_argument("--requirements", required=True)
    prepare_criteria.add_argument("--output", required=True)
    prepare_criteria.add_argument(
        "--checklist-sha256", help="Prepare the listed criteria from this preview-checklist source",
    )
    prepare_criteria.add_argument(
        "--include-line", type=int, action="append", default=[], metavar="N",
        help="Also include a line from other_lines. Repeat for each selection.",
    )
    prepare_criteria.set_defaults(handler=_prepare_criteria)
    alpha = commands.add_parser(
        "alpha", help="Capture truthful local evidence from genuine public-alpha use"
    )
    alpha_commands = alpha.add_subparsers(dest="alpha_command", required=True)
    alpha_init = alpha_commands.add_parser(
        "init", help="Initialize a source-owner-confirmed public-alpha case"
    )
    alpha_init.add_argument("--pr", required=True, help="Public GitHub pull request URL")
    alpha_init.add_argument(
        "--requirements-source",
        required=True,
        help="Public HTTPS URL containing the owner-confirmed requirements",
    )
    alpha_init.add_argument(
        "--participant-role",
        required=True,
        choices=[role.value for role in ParticipantRole],
    )
    alpha_init.add_argument(
        "--requirements", required=True, help="One confirmed criterion per line"
    )
    alpha_init.add_argument(
        "--confirmation",
        required=True,
        help="Typed criteria-source confirmation JSON for the exact requirements snapshot",
    )
    alpha_init.add_argument(
        "--source-owner-confirmed",
        action="store_true",
        required=True,
        help="Confirm authority to approve the linked requirements",
    )
    alpha_init.add_argument(
        "--confirmed-no-confidential-information",
        action="store_true",
        required=True,
        help="Confirm the case contains no private or confidential information",
    )
    alpha_init.add_argument("--storage-dir", default=".scopeproof/alpha-cases")
    alpha_init.add_argument(
        "--token", help="Optional GitHub token; never persisted or printed"
    )
    alpha_init.set_defaults(handler=_alpha_init)
    alpha_outcome = alpha_commands.add_parser(
        "outcome", help="Record one bounded alpha outcome"
    )
    alpha_outcome.add_argument("case_id")
    alpha_outcome.add_argument("--review-id", required=True)
    alpha_outcome.add_argument("--review-storage-dir", default=".scopeproof/reviews")
    alpha_outcome.add_argument(
        "--result", required=True, choices=[outcome.value for outcome in AlphaOutcome]
    )
    alpha_outcome.add_argument("--notes-file")
    alpha_outcome.add_argument(
        "--friction-stage", choices=[stage.value for stage in AlphaFrictionStage]
    )
    alpha_outcome.add_argument("--report-consent", action="store_true")
    alpha_outcome.add_argument("--quote-consent", action="store_true")
    alpha_outcome.add_argument("--storage-dir", default=".scopeproof/alpha-cases")
    alpha_outcome.set_defaults(handler=_alpha_outcome)
    alpha_show = alpha_commands.add_parser(
        "show", help="Show a local alpha record or consent-gated public summary"
    )
    alpha_show.add_argument("case_id")
    alpha_show.add_argument("--public-summary", action="store_true")
    alpha_show.add_argument("--storage-dir", default=".scopeproof/alpha-cases")
    alpha_show.set_defaults(handler=_alpha_show)
    owner_rehearsal = commands.add_parser(
        "owner-rehearsal",
        help="Exercise local owner intake without creating a genuine alpha case",
    )
    owner_rehearsal_commands = owner_rehearsal.add_subparsers(
        dest="owner_rehearsal_command", required=True
    )
    owner_rehearsal_init = owner_rehearsal_commands.add_parser(
        "init", help="Create a local owner rehearsal permanently excluded from Stage 1"
    )
    owner_rehearsal_init.add_argument(
        "--pr", required=True, help="Public GitHub pull request URL"
    )
    owner_rehearsal_init.add_argument(
        "--requirements-source",
        required=True,
        help="Public-shaped HTTPS URL containing the owner-approved requirements",
    )
    owner_rehearsal_init.add_argument(
        "--criteria-authority",
        required=True,
        help="Statement identifying authority for the confirmed criteria",
    )
    owner_rehearsal_init.add_argument(
        "--requirements", required=True, help="One confirmed criterion per line"
    )
    owner_rehearsal_init.add_argument(
        "--source-owner-confirmed",
        action="store_true",
        required=True,
        help="Confirm authority to approve the linked requirements",
    )
    owner_rehearsal_init.add_argument(
        "--confirmed-no-confidential-information",
        action="store_true",
        required=True,
        help="Confirm the rehearsal contains no private or confidential information",
    )
    owner_rehearsal_init.add_argument(
        "--storage-dir", default=".scopeproof/alpha-rehearsals"
    )
    owner_rehearsal_init.set_defaults(handler=_owner_rehearsal_init)
    owner_rehearsal_show = owner_rehearsal_commands.add_parser(
        "show", help="Show one local owner rehearsal"
    )
    owner_rehearsal_show.add_argument("rehearsal_id")
    owner_rehearsal_show.add_argument(
        "--storage-dir", default=".scopeproof/alpha-rehearsals"
    )
    owner_rehearsal_show.set_defaults(handler=_owner_rehearsal_show)
    return parser


def _benchmark() -> int:
    result = run_bundled_benchmark()
    payload = result.model_dump(mode="json")
    payload["evidence_quality_metrics"] = EvidenceQualityMetrics.from_benchmark(result).model_dump(
        mode="json"
    )
    print(json.dumps(payload, indent=2, sort_keys=True))
    return int(
        bool(
            result.must_have_false_ready
            or result.uncited_file_false_ready
            or result.false_blocker
            or result.mismatches
            or result.unexecuted_declared_categories
        )
    )


def _comparison_benchmark() -> int:
    result = run_bundled_comparison_benchmark()
    print(json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True))
    return int(bool(result.mismatches or result.executed_case_count == 0))


def main(argv: list[str] | None = None) -> int:
    """Run a ScopeProof command and return a shell-safe status code."""
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (GitHubIngestionError, OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
