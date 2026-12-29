"""Investigate saved evidence across builds without crediting or moving results."""

import json

from scopeproof_core.cli import main
from scopeproof_core.importers.junit import JUnitMappingSelection, build_junit_evidence_import
from scopeproof_core.reviews.junit_audit import withdraw_junit_evidence_import
from scopeproof_core.reviews.lifecycle import (
    append_external_verification,
    append_junit_evidence_import,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.reviews.test_lifecycle import linked_manual_event, scoped_runtime_evidence
from tests.reviews.test_repeat_build import repeat_builds


def shared_builds(store):
    first, second = repeat_builds(store)
    second = append_external_verification(
        second, scoped_runtime_evidence(head_sha=second.review.head_sha, result="private_pass"),
        linked_manual_event(),
    )
    saved = []
    for state in (first, second):
        report = build_junit_evidence_import(
            state, b'<testsuite name="private_suite"><testcase name="one"/>'
            b'<testcase name="private_two"/></testsuite>',
            [JUnitMappingSelection(criterion_id="AC-02", scope_id="suite-0001-case-0001")],
            importer="private_importer", import_id="private_report",
        )
        saved.append(append_junit_evidence_import(state, report))
        store.save(saved[-1])
    return saved


def test_shared_pass_and_manual_change_are_redacted_and_reproducible(tmp_path, capsys):
    states = shared_builds(JsonReviewStore(tmp_path))
    ids = [s.review.review_id for s in states]
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    args = ["handoff", "--storage-dir", str(tmp_path), "--shared-evidence"]
    assert main([*args, *ids]) == 0
    raw = capsys.readouterr().out
    assert "private_" not in raw and "example.test" not in raw and "staging" not in raw
    report = json.loads(raw)
    assert {b["head_sha"] for b in report["builds"]} == {"a" * 40, "b" * 40}
    manual, junit = report["matches"]
    assert manual["kind"] == "reference" and manual["result_text_differs"]
    assert {r["decision"] for r in manual["uses"]} == {"change_required", "manually_verified"}
    assert junit["kind"] == "junit" and len(junit["uses"]) == 4
    assert {r["criterion_id"] for r in junit["uses"]} == {"AC-02", None}
    assert all(r["report"]["passed"] == 1 for r in junit["uses"])
    assert main([*args, *reversed(ids)]) == 0
    assert raw == capsys.readouterr().out
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before


def test_withdrawn_report_and_same_build_copies_do_not_establish_reuse(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    first, second = shared_builds(store)
    copy = first.model_copy(deep=True)
    copy.review.review_id = copy.bundle.review.review_id = "duplicate"
    store.save(copy)
    args = ["handoff", "--storage-dir", str(tmp_path), "--shared-evidence",
            first.review.review_id, "duplicate"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == []
    store.save(withdraw_junit_evidence_import(
        second, import_id="private_report", reviewer="QA", reason="Unrelated run",
        expected_state_fingerprint=store.state_fingerprint(second),
    ))
    assert main([*args, second.review.review_id]) == 0
    assert [g["kind"] for g in json.loads(capsys.readouterr().out)["matches"]] == ["reference"]
