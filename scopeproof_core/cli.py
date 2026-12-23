"""Local-first command-line interface over the ScopeProof core engine."""

from __future__ import annotations

import argparse
import json
import os
import stat
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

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
from scopeproof_core.criteria.confirmation import (
    build_criteria_source_provenance,
    read_exact_utf8_text,
    validate_criteria_source_confirmation,
)
from scopeproof_core.criteria.document import (
    MAX_CRITERIA_DOCUMENT_BYTES,
    NormalizedCriteriaDocument,
)
from scopeproof_core.criteria.service import parse_criteria
from scopeproof_core.evals.comparison_runner import run_bundled_comparison_benchmark
from scopeproof_core.evals.metrics import EvidenceQualityMetrics
from scopeproof_core.evals.runner import run_bundled_benchmark
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.github.client import GitHubClient, GitHubIngestionError
from scopeproof_core.importers.junit import (
    MAX_JUNIT_BYTES,
    JUnitMappingDocument,
    build_junit_evidence_import,
    parse_junit_artifact,
)
from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reporting.ci_snapshot import (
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
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import (
    MAX_CI_CONTINUATION_BYTES,
    export_ci_continuation,
    load_ci_continuation,
)
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    load_ci_status_manifest,
)
from scopeproof_core.reviews.comparison import compare_reviews
from scopeproof_core.reviews.lifecycle import (
    acceptance_requires_comment,
    append_external_verification,
    append_file_scope_decision,
    append_junit_evidence_import,
    append_resolution,
    new_review_state,
)
from scopeproof_core.schemas.models import (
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
    atomic_create_text,
    atomic_create_text_with_receipt,
    rollback_created_file,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.service import build_findings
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


def _read_ci_snapshot_manifest(path: Path) -> tuple[CIStatusManifest, bytes]:
    payload = _read_bounded_regular_file(
        path, max_bytes=MAX_CI_STATUS_BYTES, label="CI status manifest",
    )
    try:
        manifest = load_ci_status_manifest(payload)
    except ValidationError:
        raise ValueError("CI status manifest does not match the supported format") from None
    return manifest, payload


def _ci_snapshot(args: argparse.Namespace) -> int:
    output = Path(args.output)
    suffix = ".json" if args.format == "comparison-json" else ".html"
    if output.suffix.lower() != suffix:
        raise ValueError(f"CI snapshot output must end in {suffix}")

    if args.saved_comparison is not None:
        if args.manifest is not None or args.previous_manifest is not None:
            raise ValueError("Choose a saved comparison or the original manifests separately.")
        saved = _read_bounded_regular_file(
            Path(args.saved_comparison), max_bytes=MAX_CI_CONTINUATION_BYTES,
            label="Saved CI comparison",
        )
    else:
        if args.manifest is None:
            raise ValueError("Supply a CI manifest or --saved-comparison.")
        if args.previous_manifest is None and args.format != "html":
            raise ValueError("This format requires two manifests or a saved comparison.")
        saved = None
        manifest, payload = _read_ci_snapshot_manifest(Path(args.manifest))
        if args.previous_manifest is not None:
            _, previous_payload = _read_ci_snapshot_manifest(Path(args.previous_manifest))

    store = JsonReviewStore(Path(args.storage_dir))
    with store.locked_load(args.review_id) as state:
        if state.bundle is None:
            raise ValueError("CI snapshot requires an active analysis in the saved review")
        if saved is not None:
            try:
                comparison = load_ci_continuation(state.bundle, saved)
            except ValueError:
                raise ValueError(
                    "Check the saved comparison, review ID, commit and criteria revision."
                ) from None
        elif args.previous_manifest is not None:
            comparison = compare_ci_status(state.bundle, previous_payload, payload)
        else:
            snapshot = build_ci_status_snapshot(
                state.bundle, manifest, manifest_payload=payload, source="local-file",
            )
            atomic_create_text(output, export_ci_status_snapshot_html(snapshot))
            return 0
        if args.format == "comparison-json":
            store.require_export_destination(output)
            report = export_ci_continuation(comparison)
        else:
            report = export_ci_comparison_html(
                comparison, group_by_requirement=args.format == "grouped-html",
            )
        atomic_create_text(output, report)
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


def _require_criteria_revision(state: ReviewState, expected_revision: int) -> None:
    active_revision = state.criteria_revision.number
    if expected_revision != active_revision:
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
        _require_criteria_revision(state, args.criteria_revision)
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
    runtime_id = str(uuid4())
    reviewer = args.reviewer.strip()
    level = EvidenceLevel(args.level)
    event = ResolutionEvent(
        criterion_id=args.criterion_id,
        decision=HumanDecision.MANUALLY_VERIFIED,
        comment=Path(args.comment_file).read_text(encoding="utf-8"),
        claimed_evidence_level=level,
        runtime_evidence_id=runtime_id,
        reviewer=reviewer,
    )

    def transition(state: ReviewState) -> ReviewState:
        _require_criteria_revision(state, args.criteria_revision)
        evidence = RuntimeEvidence(
            runtime_evidence_id=runtime_id,
            repository=state.review.repository,
            pr_number=state.review.pr_number,
            head_sha=state.review.head_sha,
            criterion_id=args.criterion_id,
            artifact_reference=args.artifact_reference,
            scenario=args.scenario,
            environment=args.environment,
            result=args.result,
            reviewer=reviewer,
            evidence_level=level,
            limitations=args.limitation,
        )
        return append_external_verification(state, evidence, event)

    updated, path = store.mutate(args.review_id, transition)
    print(_mutation_metadata(updated, path, event.event_id).model_dump_json())
    return 0


def _scope_file(args: argparse.Namespace) -> int:
    """Record one explicit changed-file scope decision on a saved exact-head review."""
    store = JsonReviewStore(Path(args.storage_dir))
    note = Path(args.comment_file).read_text(encoding="utf-8")
    event_id = str(uuid4())

    def transition(state: ReviewState) -> ReviewState:
        _require_criteria_revision(state, args.criteria_revision)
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
        _require_criteria_revision(state, args.criteria_revision)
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
        _require_criteria_revision(state, args.criteria_revision)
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
    confirmation = build_criteria_source_provenance(
        source_uri=source_uri,
        source_revision=args.source_revision,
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


def _prepare_criteria(args: argparse.Namespace) -> int:
    """Create an editable unconfirmed intent document, without actor attestation."""

    source_text = read_exact_utf8_text(Path(args.requirements))
    document = NormalizedCriteriaDocument(
        schema_version=1, source_text_sha256=sha256(source_text.encode("utf-8")).hexdigest(),
        criteria=_criteria_from_text(source_text),
    )
    output = Path(args.output)
    rendered = document.model_dump_json(indent=2) + "\n"
    if len(rendered.encode("utf-8")) > MAX_CRITERIA_DOCUMENT_BYTES:
        raise ValueError("normalized criteria document exceeds the byte limit")
    atomic_create_text_with_receipt(output, rendered)
    print(json.dumps({"criteria_document": str(output), "confirmed": False}, indent=2))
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


def _add_criteria_revision_argument(parser: argparse.ArgumentParser) -> None:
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

    ci_snapshot = commands.add_parser(
        "ci-snapshot", help="Export externally supplied CI status for one saved review",
    )
    ci_snapshot.add_argument("review_id")
    ci_snapshot.add_argument("manifest", nargs="?", help="Local CI manifest JSON, up to 1 MiB")
    ci_snapshot.add_argument(
        "--saved-comparison", help="Reopen a saved comparison file for this exact review",
    )
    ci_snapshot.add_argument(
        "--format", choices=("html", "grouped-html", "comparison-json"), default="html",
        help="For comparisons, group HTML by requirement or save the pair to reopen later",
    )
    ci_snapshot.add_argument(
        "--previous-manifest",
        help="Compare an earlier supplied local manifest for the same review and exact commit",
    )
    ci_snapshot.add_argument(
        "--output", required=True, help="New .html file, or .json for comparison-json",
    )
    ci_snapshot.add_argument("--storage-dir", default=".scopeproof/reviews")
    ci_snapshot.set_defaults(handler=_ci_snapshot)
    list_reviews = commands.add_parser("list", help="List safe local saved review IDs")
    list_reviews.add_argument("--storage-dir", default=".scopeproof/reviews")
    list_reviews.set_defaults(handler=_list)
    delete = commands.add_parser("delete", help="Delete one saved local review")
    delete.add_argument("review_id")
    delete.add_argument("--storage-dir", default=".scopeproof/reviews")
    delete.set_defaults(handler=_delete)
    resolve = commands.add_parser("resolve", help="Record one human criterion decision")
    resolve.add_argument("review_id")
    _add_criteria_revision_argument(resolve)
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
    _add_criteria_revision_argument(scope_file)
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
        help="Atomically record external runtime evidence and manual verification",
    )
    verify_runtime.add_argument("review_id")
    verify_runtime.add_argument("--criterion-id", required=True)
    _add_criteria_revision_argument(verify_runtime)
    verify_runtime.add_argument(
        "--level",
        required=True,
        choices=[EvidenceLevel.E3.value, EvidenceLevel.E4.value],
    )
    verify_runtime.add_argument("--reviewer", required=True)
    verify_runtime.add_argument("--artifact-reference", required=True)
    verify_runtime.add_argument("--scenario", required=True)
    verify_runtime.add_argument("--environment", required=True)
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
    _add_criteria_revision_argument(final_acceptance)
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
    compare.add_argument("--format", choices=sorted(COMPARISON_RENDERERS), default="json")
    compare.add_argument("--output")
    compare.add_argument("--storage-dir", default=".scopeproof/reviews")
    compare.set_defaults(handler=_compare)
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
    _add_criteria_revision_argument(import_junit)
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
    prepare_confirmation.add_argument("--source-revision")
    prepare_confirmation.add_argument(
        "--confirmed-by",
        required=True,
        help="Human owner or authorized role explicitly attesting the criteria",
    )
    prepare_confirmation.add_argument("--output", required=True)
    prepare_confirmation.set_defaults(handler=_prepare_requirements_confirmation)
    prepare_criteria = commands.add_parser(
        "prepare-criteria", help="Create an editable unconfirmed criteria draft without networking"
    )
    prepare_criteria.add_argument("--requirements", required=True)
    prepare_criteria.add_argument("--output", required=True)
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
