"""Constructed issue splits. Saved text equality cannot transfer acceptance."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.review_handoff import handoff_from_sources
from tests.github.test_selected_public_sources import public_state, ticket_review
from tests.verification.test_plan import _refresh


def split_reviews():
    first = ticket_review("a", 1)
    second = ticket_review("b", 2, revision="2026-11-30T00:00:00Z")
    bundle = second.bundle
    bundle.resolutions = []
    a, b, c = bundle.criteria
    a.text, b.text, c.text = b.text, a.text, a.text
    b.required_evidence_level = type(b.required_evidence_level).E4
    bundle.source_text = "\n".join(row.text for row in bundle.criteria)
    old = bundle.review.criteria_source_provenance
    bundle.review.criteria_source_provenance = build_criteria_source_provenance(
        source_uri=old.source_uri, source_text=bundle.source_text, criteria=bundle.criteria,
        source_revision=old.source_revision, confirmed_by=old.confirmed_by,
        confirmed_at=old.confirmed_at,
    )
    _refresh(bundle)
    second = append_resolution(new_review_state(bundle), ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED_EXCEPTION,
        reviewer="PRIVATE reviewer", comment="PRIVATE reason",
    ))
    return {"a": first, "b": second, "c": ticket_review("c", 3, ticket=13)}


def test_split_issue_uses_exact_wording_and_keeps_every_decision_local(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    records = split_reviews()
    for state in records.values():
        store.save(state)
    assert main(["handoff", "b", "a", "c", "--shared-issues", "--storage-dir", str(tmp_path)]) == 0
    raw = capsys.readouterr().out
    assert "PRIVATE" not in raw and "https:" not in raw
    assert all(c.text not in raw for c in records["a"].bundle.criteria)
    result = json.loads(raw)
    assert result["excluded"] == ["c"]
    issue, = result["issues"]
    assert issue["issue_number"] == 12 and issue["repository"] == "constructed/export"
    first, second = issue["builds"]
    assert first["review_id"] == "a" and second["review_id"] == "b"
    assert first["issue_revision"] != second["issue_revision"]
    assert first["unassigned_report_issues"] == 0
    assert first["source_group"] != second["source_group"]
    assert first["criteria_group"] != second["criteria_group"]
    repeated, moved, absent = issue["rules"]
    assert repeated["definitions_differ"] and repeated["decisions_differ"]
    assert [(r["review_id"], r["check"]["criterion_id"], r["check"]["decision"])
            for r in repeated["matches"]] == [
        ("a", "AC-01", "accepted"), ("b", "AC-02", "accepted_exception"), ("b", "AC-03", None),
    ]
    assert "Inspect recorded exception" in repeated["matches"][1]["check"]["follow_up"]
    assert [r["check"]["criterion_id"] for r in moved["matches"]] == ["AC-02", "AC-01"]
    assert absent["missing_verbatim"] == ["b"]
    assert not absent["decisions_differ"]
    assert all(store.load(k) == v for k, v in records.items())


def test_same_pr_unsupported_sources_and_changed_selection_do_not_join():
    from scopeproof_core.storage.shared_issues import shared_issues

    records = {"a": ticket_review("a", 1), "b": ticket_review("b", 1),
               "c": public_state("c", 2), "d": ticket_review("d", 3, ticket=13)}
    packet = handoff_from_sources(records)
    result = shared_issues(packet, records)
    assert not result.issues and set(result.excluded) == set(records)
    records["b"] = ticket_review("b", 2)
    with pytest.raises(ValueError, match="Reload"):
        shared_issues(packet, records)
    issue, = shared_issues(handoff_from_sources(records), records).issues
    assert len(issue.rules) == 3
    assert all(len(r.matches) == 2 and not r.missing_verbatim for r in issue.rules)
