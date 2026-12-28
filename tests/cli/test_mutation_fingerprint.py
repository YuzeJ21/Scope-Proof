"""Guard CLI saves against other reviewers' changes within a single criteria revision."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import EvidenceLevel, HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.cli.test_cli import (
    _save_final_acceptance_ready_review,
    save_exact_head_cli_review,
    write_junit_cli_files,
)


def _refuse_save(args, record, capsys):
    before = record.read_bytes()
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and "Saved review changed" in captured.err
    assert record.read_bytes() == before


@pytest.mark.parametrize("command", ["resolve", "verify-runtime", "scope-file", "import-junit"])
def test_same_revision_objection_invalidates_prepared_save(
    command, tmp_path, capsys, monkeypatch,
):
    store = JsonReviewStore(tmp_path / "reviews")
    state = save_exact_head_cli_review(store.directory)
    rid = state.review.review_id
    path = store.directory / f"{rid}.json"
    storage = ["--storage-dir", str(store.directory)]
    assert main(["history", rid, *storage]) == 0
    original = json.loads(capsys.readouterr().out)["state_fingerprint"]
    note = tmp_path / "note.txt"
    note.write_text("Constructed reviewer observation.", encoding="utf-8")
    reviewer = ["--reviewer", "Reviewer", "--comment-file", str(note)]
    if command == "import-junit":
        artifact, mapping = write_junit_cli_files(tmp_path, "AC-03")
        options = [str(artifact), "--mapping", str(mapping), "--importer", "QA owner"]
    elif command == "scope-file":
        options = [
            *reviewer, "--path", state.review.changed_file_inventory.files[0].path,
            "--head-sha", state.review.head_sha, "--disposition", "outside_confirmed_criteria",
        ]
    elif command == "verify-runtime":
        options = [
            *reviewer, "--criterion-id", "AC-03", "--level", EvidenceLevel.E3.value,
            "--scenario", "Constructed scenario", "--environment", "Local fixture",
            "--result", "Constructed outcome", "--artifact-reference", "https://example.test/1",
        ]
    else:
        options = [
            *reviewer, "--criterion-id", "AC-03",
            "--decision", HumanDecision.ACCEPTED_EXCEPTION.value,
        ]
    args = [command, rid, *options, *storage, "--expected-state-fingerprint"]
    changed = append_resolution(state, ResolutionEvent(
        criterion_id="AC-03", decision=HumanDecision.CHANGE_REQUIRED,
        reviewer="Other reviewer", comment="Recheck this case.",
    ))
    # Simulate a save after parsing inputs but immediately before acquiring the mutation lock.
    mutate = JsonReviewStore.mutate
    observed = []

    def race(self, review_id, transition):
        observed.append(self.save(changed).read_bytes())
        return mutate(self, review_id, transition)

    with monkeypatch.context() as patch:
        patch.setattr(JsonReviewStore, "mutate", race)
        with pytest.raises(SystemExit) as error:
            main([*args, original])
        assert error.value.code == 2 and observed == [path.read_bytes()]
        captured = capsys.readouterr()
        assert not captured.out and "Saved review changed" in captured.err
    fresh = store.state_fingerprint(store.load(rid))
    assert main([*args, fresh]) == 0
    assert capsys.readouterr().out
    _refuse_save([*args, fresh], path, capsys)


def test_old_acceptance_request_cannot_reverse_a_more_recent_revocation(tmp_path, capsys):
    storage, rid = _save_final_acceptance_ready_review(tmp_path)
    store = JsonReviewStore(storage)
    record = storage / f"{rid}.json"
    args = ["final-acceptance", rid, "--storage-dir", str(storage), "--reviewer", "Reviewer"]
    accept = [*args, "--accept", "--expected-state-fingerprint", store.state_fingerprint(
        store.load(rid),
    )]
    assert main(accept) == 0
    accept_id = json.loads(capsys.readouterr().out)["event_id"]
    revoke = [*args, "--revoke", "--expected-state-fingerprint", store.state_fingerprint(
        store.load(rid),
    )]
    assert main(revoke) == 0
    revoke_id = json.loads(capsys.readouterr().out)["event_id"]
    _refuse_save(accept, record, capsys)
    _refuse_save(revoke, record, capsys)
    saved = store.load(rid)
    assert not saved.review.final_acceptance
    assert [item.event_id for item in saved.resolution_events[-2:]] == [accept_id, revoke_id]
