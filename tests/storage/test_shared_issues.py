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


def split_reviews(*, rewrite=False):
    first = ticket_review("a", 1)
    second = ticket_review("b", 2, revision="2026-11-30T00:00:00Z")
    bundle = second.bundle
    bundle.resolutions = []
    a, b, c = bundle.criteria
    a.text, b.text, c.text = b.text, a.text, a.text
    if rewrite:
        c.text = "Require the CSV header to put category before id."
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


def test_search_missing_wording_only_in_other_prs_and_pin_local_suggestions(tmp_path, capsys):
    records = split_reviews(rewrite=True)
    records["sibling"] = ticket_review("sibling", 1)
    store = JsonReviewStore(tmp_path)
    for s in records.values():
        store.save(s)
    args = ["handoff", *records, "--storage-dir", str(tmp_path),
            "--issue-rewrites", "a", "AC-03"]
    assert main(args) == 0
    local = capsys.readouterr().out
    assert "Shared words" in local and "PR #2 · b · AC-03" in local
    assert "sibling" not in local and "PRIVATE" not in local
    args.extend(["--reviewer", "Private QA"])
    assert main([*args, "--rule-request"]) == 0
    prompt = capsys.readouterr().out
    data = json.loads(prompt.splitlines()[-1])
    assert set(data) == {"anchor", "requirements", "context"}
    assert len(data["requirements"]) == 3
    assert all(t not in prompt for t in (
        "PRIVATE", "AC-03", "constructed/export", "Private QA", records["b"].review.head_sha,
    ))
    reply = tmp_path / "pointer.json"
    reply.write_text(json.dumps({
        "context": data["context"],
        "matches": [{"anchor": 1, "requirement": 1, "other": 1}],
    }))
    inspect = [*args, "--rule-reply", str(reply)]
    assert main(inspect) == 0
    leads = capsys.readouterr().out
    assert "Local suggestion" in leads and "PR #2 · b · AC-01" in leads
    with pytest.raises(SystemExit):
        main([*inspect, "--reviewer", "Other"])
    with pytest.raises(SystemExit):
        main([*args[:args.index("--issue-rewrites")], "--issue-rewrites", "a", "AC-01"])
    records["b"].review.tool_version = records["b"].bundle.review.tool_version = "changed"
    store.save(records["b"])
    with pytest.raises(SystemExit):
        main(inspect)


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


def test_shared_issue_ci_redacts_and_rejects_reports_for_an_unrelated_issue(tmp_path, capsys):
    from hashlib import sha256

    from tests.ci_comparison_fixture import ci_comparison_inputs

    store = JsonReviewStore(tmp_path / "reviews")
    records = split_reviews()
    for state in records.values():
        store.save(state)
    args = ["handoff", *records, "--shared-issues", "--storage-dir", str(store.directory)]
    previous, current = ci_comparison_inputs()[-2:]
    old, new = tmp_path / "old.json", tmp_path / "current.json"
    old.write_bytes(previous)
    new.write_bytes(current)
    assert main([*args, "--plan-ci", "a", str(old), "--plan-ci", "a", str(new)]) == 0
    text = capsys.readouterr().out
    assert all(s not in text for s in ("row_entitlement", "https:", "PRIVATE"))
    ci = json.loads(text)["ci"]
    assert ci["without_reports"] == ["b"]
    entry, = ci["reviews"]
    assert entry["review_id"] == "a"
    assert entry["inputs"] == [sha256(b).hexdigest() for b in (previous, current)]
    row, = [i for i in ci["items"] if i["criterion_id"] == "AC-02"]
    assert row["reported"] == "failed" and "Skipped in another report" in row["reasons"]
    assert all(i["review_id"] == "a" for i in ci["items"])
    with pytest.raises(SystemExit):
        main([*args, "--plan-ci", "b", str(new)])
    new.write_text(json.dumps(dict(json.loads(current), pr_number=3)))
    with pytest.raises(SystemExit):
        main([*args, "--plan-ci", "c", str(new)])
    assert not capsys.readouterr().out
