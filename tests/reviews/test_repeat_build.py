"""Repeat a reported failure across two explicitly chosen, comparable saved builds."""

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_runtime_change_request
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.reviews.test_lifecycle import scoped_runtime_evidence
from tests.verification.test_session_replan import scenario_build


def repeat_builds(store, **target_options):
    baseline = scenario_build("a" * 40)
    observation = scoped_runtime_evidence(
        head_sha=baseline.review.head_sha, result="private_failure", scenario="Export twice",
        environment="QA lab", limitations=["private_constraint"], reviewer="private_reviewer",
    )
    baseline = append_runtime_change_request(baseline, observation, comment="private_note")
    target = scenario_build(**({"head": "b" * 40} | target_options))
    store.save(baseline)
    store.save(target)
    return baseline, target


@pytest.mark.parametrize("mismatch", ["changed", "same-head", "stale", "missing-pin", None])
def test_cli_repeat_build_requires_both_current_records(tmp_path, capsys, mismatch):
    store = JsonReviewStore(tmp_path / "reviews")
    options = {
        "changed": {"second": "Different requirement."}, "same-head": {"head": "a" * 40},
    }
    baseline, target = repeat_builds(store, **options.get(mismatch, {}))
    note = tmp_path / "note"
    note.write_text("Repeated on the second commit.")
    args = [
        "verify-runtime", target.review.review_id, "--level", "E3", "--criterion-id", "AC-01",
        "--reviewer", "New QA", "--storage-dir", str(store.directory),
        "--artifact-reference", "new-run", "--comment-file", str(note), "--result", "New result",
        "--reuse-setup", "--setup-from", baseline.review.review_id,
        "--expected-state-fingerprint", store.state_fingerprint(target),
    ]
    if mismatch != "missing-pin":
        args.extend(["--expected-setup-fingerprint", store.state_fingerprint(baseline)])
    if mismatch == "stale":
        baseline.review.tool_version = baseline.bundle.review.tool_version = "changed"
        store.save(baseline)
    before = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    if mismatch:
        with pytest.raises(SystemExit):
            main(args)
        assert all(p.read_bytes() == content for p, content in before.items())
        assert "private_" not in capsys.readouterr().err
        return
    assert main(args) == 0
    assert "private_" not in capsys.readouterr().out
    assert store.load(baseline.review.review_id) == baseline
    updated = store.load(target.review.review_id)
    check, = updated.bundle.runtime_evidence
    assert (check.scenario, check.environment) == ("Export twice", "QA lab")
    assert check.head_sha == target.review.head_sha and check.result == "New result"
    assert check.reviewer == "New QA" and check.artifact_reference == "new-run"
    assert "private_" not in updated.model_dump_json() and not updated.review.final_acceptance
