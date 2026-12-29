"""Compare one chosen ID across independent records without inferring lineage."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.reviews.test_comparison import bundle_with, evidence
from tests.verification.test_plan import _refresh


def trace_selection(store, *, duplicate=False, current_decision="AC-02", swap=False):
    def build(key, definitions, decided=None):
        head = key[0] * 40
        bundle = bundle_with(*(
            evidence(f"EV-{cid}", sha=head, criterion_id=cid) for cid in definitions
        ), head_sha=head)
        bundle.review.review_id = key
        for item in bundle.criteria:
            item.text = definitions[item.criterion_id]
        bundle.source_text = "\n".join(definitions.values())
        bundle.review.criteria_source_provenance = build_criteria_source_provenance(
            source_uri="https://example.test/private", source_text=bundle.source_text,
            criteria=bundle.criteria, confirmed_by="Private author",
            confirmed_at=bundle.review.created_at,
        )
        _refresh(bundle)
        state = new_review_state(bundle)
        if decided:
            state = append_resolution(state, ResolutionEvent(
                criterion_id=decided, decision=HumanDecision.ACCEPTED_EXCEPTION,
                comment="Private rationale", reviewer="Private reviewer",
            ))
        store.save(state)
        return state

    wording = "Invoice totals include tax"
    other = "Export totals without tax"
    return (
        build("anchor", {"AC-01": wording}),
        build("baseline", {"AC-01": wording, **({"AC-02": other} if swap else {})}, "AC-01"),
        build("changed", {
            "AC-01": other, "AC-02": wording, **({"AC-03": wording} if duplicate else {}),
        }, current_decision),
        build("different", {"AC-03": other}),
    )


def changed_citations(store):
    from scopeproof_core.schemas.models import ChangedFileScope, EvidenceType

    states = trace_selection(store)
    bundle = states[-1].bundle
    bundle.review.changed_file_inventory.files.append(
        ChangedFileScope(path="tests/test_exports.py", status="modified"),
    )
    bundle.evidence[0].excerpt = "export_csv(updated)"
    bundle.evidence.append(evidence(
        "EV-test", sha=bundle.review.head_sha, criterion_id="AC-03",
        evidence_type=EvidenceType.TEST, path="tests/test_exports.py",
    ))
    _refresh(bundle)
    store.save(new_review_state(bundle))
    return [s.review.review_id for s in states]


def test_explicit_checks_compare_citations_even_after_rewrite_and_renumber(tmp_path, capsys):
    from tests.storage.test_reassessment_queue import same_head

    store = JsonReviewStore(tmp_path)
    ids = changed_citations(store)
    other = same_head(store)[0].review.review_id
    before = {p: p.read_bytes() for p in tmp_path.glob("*.json")}
    args = ["handoff", *ids, other, "--storage-dir", str(tmp_path), "--compare-checks",
            "baseline", "AC-01"]
    assert main([*args, "different", "AC-03"]) == 0
    raw = capsys.readouterr().out
    for private in ("Private", "totals", "export_csv", "src/", "tests/", "https:", "EV-"):
        assert private not in raw
    result = json.loads(raw)
    assert {"criterion_id", "text"} <= set(result["changed_fields"])
    left, right = result["anchor"], result["other"]
    assert left["check"]["decision"] == "accepted_exception"
    assert right["check"]["decision"] is None
    assert left["head"] != right["head"]
    assert left["citations"][0]["comparison"] == "Different excerpt"
    implementation, test = right["citations"]
    assert implementation["other_position"] == 1 and implementation["kind"] == "implementation"
    assert test["kind"] == "test" and test["comparison"] == "No matching location"
    assert not test["other_position"] and not right["linked_observation"]
    assert main([*args, "changed", "AC-02"]) == 0
    other_id = json.loads(capsys.readouterr().out)
    assert "text" not in other_id["changed_fields"]
    assert other_id["other"]["citations"][0]["comparison"] == "Same excerpt"
    for bad in (("baseline", "AC-01"), (other, "AC-01"), ("anchor", "AC-09")):
        with pytest.raises(SystemExit):
            main([*args, *bad])
        assert not capsys.readouterr().out
    assert all(p.read_bytes() == data for p, data in before.items())


def test_trace_keeps_same_commit_report_drift_separate_from_other_prs(tmp_path, capsys):
    from tests.storage.test_reassessment_queue import same_head

    store = JsonReviewStore(tmp_path)
    earlier, changed = same_head(store)
    unrelated = trace_selection(store)[0]
    anchor = changed.review.review_id
    assert main(["handoff", anchor, earlier.review.review_id, unrelated.review.review_id,
                 "--storage-dir", str(tmp_path), "--trace", anchor, "AC-02"]) == 0
    trace = json.loads(capsys.readouterr().out)
    assert trace["excluded"] == [unrelated.review.review_id]
    target, previous = trace["builds"]
    assert target["head_sha"] == previous["head_sha"]
    assert target["same_id"]["report_issues"][0]["failures"] == 1
    assert "JUnit mapping changed" in previous["changes"]
    assert previous["recorded_final_acceptance"] and not target["recorded_final_acceptance"]


def test_trace_shows_changed_and_missing_definitions_without_connecting_other_ids(tmp_path, capsys):
    states = trace_selection(JsonReviewStore(tmp_path))
    ids = [s.review.review_id for s in states]
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    args = ["handoff", "--storage-dir", str(tmp_path), "--trace", "anchor", "AC-01"]
    assert main([*args, *ids]) == 0
    raw = capsys.readouterr().out
    assert not any(t in raw for t in ("Private", "totals", "export_csv", "src/", "https:"))
    assert main([*args, *reversed(ids)]) == 0
    assert capsys.readouterr().out == raw
    trace = json.loads(raw)
    anchor, earlier, changed, missing = trace["builds"]
    assert anchor["review_id"] == "anchor" and anchor["same_id"]["decision"] is None
    assert earlier["same_id"]["decision"] == "accepted_exception"
    assert earlier["decision_at"] and "Reviewed commit changed" in earlier["changes"]
    assert earlier["same_id"]["follow_up"] == ["Inspect recorded exception"]
    assert changed["changed_fields"] == ["text"]
    assert changed["comparison"] == "requirements_only"
    assert changed["same_id"]["decision"] is None
    alternative, = changed["other_wording_matches"]
    assert alternative["criterion_id"] == "AC-02"
    assert alternative["decision"] == "accepted_exception"
    assert missing["same_id"] is None and not missing["other_wording_matches"]
    assert not missing["decision_at"]
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before
    for invalid in (ids[:1], ids[1:]):
        with pytest.raises(SystemExit):
            main([*args, *invalid])
    assert not capsys.readouterr().out
