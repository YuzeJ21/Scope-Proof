"""Focus a fresh session on observed changes without carrying decisions forward."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.reviews.test_comparison import bundle_with, evidence
from tests.saved_comparison_fixture import saved_requirements_states


def saved_builds(store):
    def build(head, excerpt):
        return new_review_state(bundle_with(
            evidence("EV-first", sha=head, excerpt=excerpt),
            evidence("EV-second", sha=head, criterion_id="AC-02", path="src/other.py",
                     excerpt="stable()"),
            head_sha=head,
        ))

    old = append_resolution(build("a" * 40, "export_csv()"), ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED,
        reviewer="Fixture reviewer", comment="Confidential baseline comment",
    ))
    new = build("b" * 40, "export_csv(filtered)")
    store.save(old)
    store.save(new)
    return old, new


def test_recheck_brief_distinguishes_changed_open_and_already_decided(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    old, current = saved_builds(store)
    args = ["compare", old.review.review_id, current.review.review_id,
            "--format", "rechecks", "--storage-dir", str(tmp_path)]
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert "Confidential baseline comment" not in raw and "export_csv" not in raw
    report = json.loads(raw)
    assert report["scope"] == "analysis"
    assert report["open_checks"] == ["AC-01"]
    assert report["other_open_checks"] == ["AC-02"]
    row, = report["changes"]
    assert row["previous_decision"] == "accepted" and row["current_decision"] is None
    assert "Reviewed commit changed" in row["reasons"]
    assert any("modified" in reason.lower() for reason in row["reasons"])
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before

    store.save(append_resolution(current, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Independent exception",
    )))
    assert main(args) == 0
    decided = json.loads(capsys.readouterr().out)
    assert not decided["open_checks"]
    assert decided["changes"][0]["current_decision"] == "accepted_exception"


def test_new_head_keeps_a_prior_acceptance_even_when_the_cited_line_is_identical(tmp_path):
    from scopeproof_core.verification.reassessment import compare_for_rechecks

    previous, current = saved_builds(JsonReviewStore(tmp_path))
    previous = append_resolution(previous, ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED, comment="Separate decision",
    ))
    report = compare_for_rechecks(previous.bundle, current.bundle)
    assert report.open_checks == ("AC-01", "AC-02")
    assert "Reviewed commit changed" in report.changes[1].reasons
    assert not any("relocated" in reason for reason in report.changes[1].reasons)


def revised_ticket(store, *, source_only=False):
    from tests.saved_comparison_fixture import CURRENT_HEAD, _constructed_state

    earlier = _constructed_state("original-ticket", CURRENT_HEAD, added_path=False)
    earlier = append_resolution(earlier, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Confidential exception details",
    ))
    current = _constructed_state(
        "updated-ticket", CURRENT_HEAD, added_path=False, revision_number=2,
        requirement_text="Export CSV" if source_only else "Export only visible CSV rows",
    )
    provenance = current.review.criteria_source_provenance.model_copy(
        update={"source_revision": "revised-ticket"}
    )
    current.review.criteria_source_provenance = provenance
    current.bundle.review.criteria_source_provenance = provenance
    current.criteria_revision.source_provenance = provenance
    store.save(earlier)
    store.save(current)
    return earlier, current


def test_same_head_source_revision_reopens_a_check_without_carrying_an_exception(tmp_path, capsys):
    old, current = revised_ticket(JsonReviewStore(tmp_path), source_only=True)
    args = ["compare", old.review.review_id, current.review.review_id,
            "--format", "rechecks", "--storage-dir", str(tmp_path)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert "Confidential" not in raw and "Export CSV" not in raw
    report = json.loads(raw)
    assert report["scope"] == "requirements_only" and report["open_checks"] == ["AC-01"]
    row, = report["changes"]
    assert "Requirements source revision changed" in row["reasons"]
    assert "Reviewed commit changed" not in row["reasons"]
    assert row["previous_decision"] == "accepted_exception"
    assert row["current_decision"] is None
    assert "earlier definition only" in report["guidance"]
    assert not current.bundle.resolutions and not current.review.final_acceptance


def test_definition_only_changes_cannot_claim_evidence_comparison_or_cross_pr(tmp_path, capsys):
    store = JsonReviewStore(tmp_path)
    current, old = saved_requirements_states()
    store.save(current)
    store.save(old)
    args = ["compare", old.review.review_id, current.review.review_id,
            "--format", "rechecks", "--storage-dir", str(tmp_path)]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["scope"] == "requirements_only"
    assert result["open_checks"] == ["AC-01"]
    assert "text" in result["changes"][0]["reasons"][0]
    assert "not compared" in result["guidance"]
    store.save(saved_requirements_states(baseline_repository="acme/another")[1])
    with pytest.raises(SystemExit):
        main(args)
