"""Human-readable exports retain the scope basis for an exact-head Ready gate."""

import csv
import io
import json
from pathlib import Path

from scopeproof_core.demo import build_review_from_paths
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.reporting.exporters import export_csv, export_html, export_markdown
from scopeproof_core.reviews.lifecycle import append_file_scope_decision
from scopeproof_core.schemas.models import FileScopeDecision, GateVerdict
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.reviews.test_file_scope_lifecycle import scope_decision, scope_state


def scope_bundle():
    root = Path(__file__).resolve().parents[2] / "evals"
    return build_review_from_paths(
        root / "fixtures/scope_expansion_pr.json",
        root / "labels/benchmark_scope_expansion.json",
    )


def test_ready_exports_show_file_decision_rationale_and_binding() -> None:
    bundle = scope_bundle()
    bundle.criteria_revision_number = 1
    bundle.file_scope_decisions = [FileScopeDecision(
        review_id=bundle.review.review_id,
        path="src/auth.py",
        head_sha=bundle.review.head_sha,
        criteria_revision_number=1,
        normalized_criteria_sha256=(
            bundle.review.criteria_source_provenance.normalized_criteria_sha256
        ),
        disposition="outside_confirmed_criteria",
        note="=ignored <script>alert(1)</script> after criteria review",
        reviewer="Fixture reviewer",
    )]
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, bundle.resolutions,
        bundle.evidence, bundle.file_scope_decisions,
    )
    assert bundle.gate.verdict is GateVerdict.READY

    markdown = export_markdown(bundle)
    page = export_html(bundle)
    row = next(csv.DictReader(io.StringIO(export_csv(bundle))))
    assert "Changed-file Scope" in markdown and "src/auth.py" in markdown
    assert "Fixture reviewer" in markdown and bundle.review.head_sha in markdown
    assert "<script>" not in markdown
    assert "Changed-file Scope" in page and "src/auth.py" in page
    assert "Fixture reviewer" in page and bundle.review.head_sha in page
    assert "<script>" not in page
    assert row["changed_file_inventory_state"] == "verified"
    decisions = json.loads(row["file_scope_decisions"])
    assert decisions[0]["note"].startswith("=ignored")
    assert decisions[0]["review_id"] == bundle.review.review_id


def test_reopened_file_history_identifies_each_decision_and_its_own_criterion(tmp_path):
    state = scope_state()
    linked = scope_decision(state)
    linked.event_id = "decision<first>"
    linked.disposition = "within_confirmed_criteria"
    linked.criterion_id = "AC-01"
    linked.note = "Review the auth change against the CSV criterion."
    state = append_file_scope_decision(state, linked)
    outside = scope_decision(state)
    state = append_file_scope_decision(state, outside)
    store = JsonReviewStore(tmp_path / "reviews")
    path = store.save(state)
    original = path.read_bytes()
    saved = store.load(state.review.review_id)

    for report in (export_markdown(saved), export_html(saved)):
        history = report.split("File decision history", 1)[1]
        assert "decision<first>" not in history
        first, last = history.split(f"Decision ID: <code>{outside.event_id}</code>")
        assert "Decision ID: <code>decision&lt;first&gt;</code>" in first
        assert "Linked criterion: <code>AC-01</code>" in first
        assert "Linked criterion: <code>None</code>" in last
    assert path.read_bytes() == original


def test_unknown_historical_inventory_is_visible_in_exports() -> None:
    bundle = scope_bundle()
    bundle.review.changed_file_inventory = None
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, bundle.resolutions,
        bundle.evidence,
    )
    assert bundle.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert "unknown legacy inventory" in export_markdown(bundle)
    assert "unknown legacy inventory" in export_html(bundle)
    row = next(csv.DictReader(io.StringIO(export_csv(bundle))))
    assert row["changed_file_inventory_state"] == "unknown legacy inventory"


def test_csv_cites_only_finding_evidence_when_reopening_a_saved_candidate_pool(tmp_path) -> None:
    state = scope_state()
    bundle = state.bundle
    assert bundle is not None
    cited = bundle.evidence[0]
    uncited = cited.model_copy(update={
        "evidence_id": "EV-UNCITED",
        "file_path": "src/auth.py",
        "permalink": (
            "https://github.com/scopeproof/bench/blob/head-scope-001/src/auth.py#L10-L10"
        ),
    })
    bundle.evidence.append(uncited)
    bundle.retrieval_diagnostics = []
    store = JsonReviewStore(tmp_path / "reviews")
    path = store.save(state)
    original = path.read_bytes()

    reopened = store.load(state.review.review_id)
    assert reopened.bundle is not None
    assert [item.evidence_id for item in reopened.bundle.evidence] == [
        cited.evidence_id, uncited.evidence_id,
    ]
    row = next(csv.DictReader(io.StringIO(export_csv(reopened))))
    assert row["criterion_id"] == cited.criterion_id
    assert row["evidence_count"] == "1"
    assert [item["evidence_id"] for item in json.loads(row["candidate_evidence"])] == [
        cited.evidence_id,
    ]
    assert json.loads(row["evidence_links"]) == [cited.permalink]
    assert json.loads(row["unresolved_changed_paths"]) == [uncited.file_path]
    assert path.read_bytes() == original
