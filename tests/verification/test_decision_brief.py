"""Explain one current requirement without inventing the reviewer's reasons."""

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_runtime_change_request
from scopeproof_core.schemas.models import EvidenceLevel
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.reviews.test_lifecycle import scoped_runtime_evidence
from tests.reviews.test_runtime_evidence_level import _review_requiring
from tests.storage.test_review_inbox import accepted_report


@pytest.mark.parametrize("unassigned", [False, True])
def test_explain_preserves_acceptance_and_current_case_assignments(tmp_path, capsys, unassigned):
    state = accepted_report(unassigned=unassigned)
    JsonReviewStore(tmp_path).save(state)
    record = tmp_path / f"{state.review.review_id}.json"
    before = record.read_bytes()
    args = ["explain", state.review.review_id, "--storage-dir", str(tmp_path), "--criterion"]
    assert main([*args, "AC-02"]) == 0
    text = capsys.readouterr().out
    assert "Recorded decision · accepted" in text and "Final acceptance recorded" in text
    assert "No cited source" in text and state.review.head_sha in text
    assert "Constructed reviewer rationale" not in text
    assert "No CI inputs supplied" in text
    if unassigned:
        assert "Unassigned JUnit" in text and "Saved JUnit failure" not in text
        assert "suite-0001-case-0002" not in text
    else:
        assert "Saved JUnit failure" in text and "suite-0001-case-0002" in text
        assert "constructed-junit-import" in text and "Failures 1" in text
    with pytest.raises(SystemExit):
        main([*args, "AC-01", "--expected-state-fingerprint", "f" * 64])
    assert "Saved review changed" in capsys.readouterr().err
    assert record.read_bytes() == before


def test_change_observation_is_cited_without_passing_or_leaking_the_record():
    from scopeproof_core.verification.decision_brief import decision_brief

    state = _review_requiring(EvidenceLevel.E4)
    observation = scoped_runtime_evidence(
        head_sha=state.review.head_sha, result="Private result", limitations=["Private detail"],
    )
    state = append_runtime_change_request(state, observation, comment="Private note")
    before = state.model_dump_json()
    text = decision_brief(state.bundle, "AC-01").text()
    assert "Change request observation" in text and observation.runtime_evidence_id in text
    assert "No verification credit" in text and "E4 requires explicit human acceptance" in text
    assert "Private" not in text and observation.artifact_reference not in text
    assert state.model_dump_json() == before
    with pytest.raises(ValueError):
        decision_brief(state.bundle, "AC-99")
    state.bundle.criteria_revision_number = "unknown"
    with pytest.raises(ValueError):
        decision_brief(state.bundle, "AC-01")
