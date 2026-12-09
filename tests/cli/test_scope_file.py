from datetime import timedelta
from pathlib import Path

import pytest

from scopeproof_core.cli import _build_bundle, main
from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
from scopeproof_core.demo import build_review_from_paths
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.reviews.lifecycle import (
    attach_analysis,
    confirm_criteria,
    new_review_state,
    revise_criteria,
)
from scopeproof_core.schemas.models import LifecycleMutationMetadata, PullRequestSnapshot
from scopeproof_core.storage.json_store import JsonReviewStore


def test_cli_records_exact_head_scope_decision(tmp_path: Path, capsys) -> None:
    root = Path(__file__).resolve().parents[2] / "evals"
    bundle = build_review_from_paths(
        root / "fixtures/scope_expansion_pr.json",
        root / "labels/benchmark_scope_expansion.json",
    )
    bundle.review.final_acceptance = False
    bundle.resolutions = []
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, [], bundle.evidence
    )
    state = new_review_state(bundle)
    store = JsonReviewStore(tmp_path / "reviews")
    store.save(state)
    note = tmp_path / "note.txt"
    note.write_text("Reviewed the auth change against confirmed CSV criteria.", encoding="utf-8")

    assert main([
        "scope-file", state.review.review_id,
        "--head-sha", state.review.head_sha,
        "--path", "src/auth.py",
        "--disposition", "outside_confirmed_criteria",
        "--reviewer", "CLI reviewer",
        "--comment-file", str(note),
        "--storage-dir", str(store.directory),
    ]) == 0

    reopened = store.load(state.review.review_id)
    assert reopened.bundle.file_scope_decisions[-1].head_sha == "head-scope-001"
    assert reopened.bundle.file_scope_decisions[-1].reviewer == "CLI reviewer"
    assert "head-scope-001" in capsys.readouterr().out


def test_cli_rejects_stale_expected_head(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2] / "evals"
    bundle = build_review_from_paths(
        root / "fixtures/scope_expansion_pr.json",
        root / "labels/benchmark_scope_expansion.json",
    )
    bundle.review.final_acceptance = False
    bundle.resolutions = []
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, [], bundle.evidence
    )
    store = JsonReviewStore(tmp_path / "reviews")
    state = new_review_state(bundle)
    store.save(state)
    note = tmp_path / "note.txt"
    note.write_text("Reviewed scope", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        main([
            "scope-file", state.review.review_id, "--head-sha", "stale-head",
            "--path", "src/auth.py", "--disposition", "outside_confirmed_criteria",
            "--reviewer", "CLI reviewer", "--comment-file", str(note),
            "--storage-dir", str(store.directory),
        ])
    assert error.value.code == 2
    assert store.load(state.review.review_id).bundle.file_scope_decisions == []


def test_cli_scope_file_requires_current_criteria_revision(tmp_path: Path, capsys) -> None:
    root = Path(__file__).resolve().parents[2] / "evals"
    fixture = root / "fixtures/scope_expansion_pr.json"
    bundle = build_review_from_paths(
        fixture, root / "labels/benchmark_scope_expansion.json",
    )
    bundle.review.final_acceptance = False
    bundle.resolutions = []
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, [], bundle.evidence
    )
    original = new_review_state(bundle)
    store = JsonReviewStore(tmp_path / "reviews")
    store.save(original)
    note = tmp_path / "note.txt"
    note.write_text("Reviewed the auth change against the CSV criteria.", encoding="utf-8")
    command = [
        "scope-file", original.review.review_id,
        "--head-sha", original.review.head_sha,
        "--path", "src/auth.py",
        "--disposition", "outside_confirmed_criteria",
        "--reviewer", "CLI reviewer",
        "--comment-file", str(note),
        "--storage-dir", str(store.directory),
    ]

    source_text = "Export CSV with all selected columns"
    criterion, = original.criteria_revision.criteria
    revised_criteria = [criterion.model_copy(update={"text": source_text})]
    pending = revise_criteria(original, revised_criteria, source_text)
    provenance = build_criteria_source_provenance(
        source_uri="https://example.test/requirements",
        source_revision="revision-2",
        source_text=source_text,
        criteria=revised_criteria,
        confirmed_by="Scope fixture owner",
        confirmed_at=pending.criteria_revision.created_at + timedelta(seconds=1),
    )
    confirmed = confirm_criteria(pending, provenance)
    snapshot = PullRequestSnapshot.model_validate_json(fixture.read_text(encoding="utf-8"))
    reanalyzed = attach_analysis(
        confirmed,
        _build_bundle(
            snapshot, revised_criteria, source_text, provenance,
            input_origin=original.review.input_origin,
        ),
    )
    assert reanalyzed.review.review_id == original.review.review_id
    assert reanalyzed.review.head_sha == original.review.head_sha
    assert reanalyzed.criteria_revision.number == 2
    original_provenance = original.review.criteria_source_provenance
    assert original_provenance is not None
    assert provenance.normalized_criteria_sha256 != original_provenance.normalized_criteria_sha256
    record = store.save(reanalyzed)
    before = record.read_bytes()

    for revision_flags in ([], ["--criteria-revision", "1"]):
        with pytest.raises(SystemExit) as error:
            main([*command, *revision_flags])
        assert error.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "--criteria-revision 2" in captured.err
        assert record.read_bytes() == before

    assert main([*command, "--criteria-revision", "2"]) == 0
    payload = LifecycleMutationMetadata.model_validate_json(capsys.readouterr().out)
    saved = store.load(original.review.review_id)
    assert saved.bundle is not None
    decision, = saved.bundle.file_scope_decisions
    assert decision.review_id == original.review.review_id
    assert decision.head_sha == original.review.head_sha
    assert decision.path == "src/auth.py"
    assert decision.criteria_revision_number == 2
    assert decision.normalized_criteria_sha256 == provenance.normalized_criteria_sha256
    assert payload.event_id == decision.event_id
