import json
from pathlib import Path

import pytest

from scopeproof_core.cli import main
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.reporting.exporters import export_json
from scopeproof_core.resolution_events import current_resolutions
from scopeproof_core.reviews.historical_analysis import (
    locked_historical_analysis,
    prepare_historical_analysis,
)
from scopeproof_core.reviews.lifecycle import (
    append_external_verification,
    append_resolution,
    can_record_final_acceptance,
    new_review_state,
    revise_criteria,
)
from scopeproof_core.schemas.models import (
    Criterion,
    EvidenceLevel,
    GateDecision,
    GateVerdict,
    HumanDecision,
    ResolutionEvent,
    ReviewState,
    normalized_criteria_sha256,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.storage.transfer import export_review, import_review
from scopeproof_core.verification.service import build_findings
from tests.reviews.test_lifecycle import (
    exact_head_state,
    linked_manual_event,
    scoped_runtime_evidence,
)


def _review_requiring(level: EvidenceLevel) -> ReviewState:
    bundle = exact_head_state().bundle
    assert bundle is not None
    provenance = bundle.review.criteria_source_provenance
    assert provenance is not None
    bundle.criteria[0].required_evidence_level = level
    bundle.review.criteria_source_provenance = provenance.model_copy(
        update={"normalized_criteria_sha256": normalized_criteria_sha256(bundle.criteria)},
    )
    bundle.findings = build_findings(
        bundle.criteria, bundle.evidence, bundle.review.ingestion_state,
    )
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, [], bundle.evidence,
    )
    return new_review_state(bundle)


def _previous_policy_record(*, accepted: bool) -> ReviewState:
    """Reconstruct recorded facts allowed by the previous write path."""
    state = _review_requiring(EvidenceLevel.E4)
    bundle = state.bundle
    assert bundle is not None
    evidence = scoped_runtime_evidence(head_sha=state.review.head_sha)
    event = linked_manual_event(criteria_revision_number=state.criteria_revision.number)
    state.resolution_events = [event]
    if accepted:
        state.resolution_events.append(
            ResolutionEvent(
                event_id="accepted", final_acceptance=True,
                criteria_revision_number=state.criteria_revision.number,
            )
        )
    state.review.final_acceptance = accepted
    bundle.review.final_acceptance = accepted
    bundle.runtime_evidence = [evidence]
    bundle.resolutions = current_resolutions(
        state.resolution_events, state.criteria_revision.number,
    )
    bundle.gate = (
        GateDecision(verdict=GateVerdict.READY)
        if accepted
        else GateDecision(
            verdict=GateVerdict.NEEDS_REVIEW,
            reason_codes=["final_acceptance_required"],
        )
    )
    return state


@pytest.mark.parametrize("required", [EvidenceLevel.E3, EvidenceLevel.E4])
def test_change_request_keeps_the_observation_without_claiming_verification(tmp_path, required):
    import csv
    import io

    from scopeproof_core.reporting.exporters import export_csv, export_html, export_markdown
    from scopeproof_core.reviews.comparison import compare_reviews
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = _review_requiring(required)
    original = state.model_dump_json()
    assert "change_observation_id" not in original
    evidence = scoped_runtime_evidence(
        head_sha=state.review.head_sha, result="Export contained extra rows",
        limitations=["One browser"],
    )
    updated = append_runtime_change_request(state, evidence, comment="Check row filtering.")
    assert state.model_dump_json() == original
    assert updated.bundle.findings == state.bundle.findings
    assert updated.bundle.gate.verdict is GateVerdict.BLOCKED
    assert updated.bundle.gate.blocking_criteria == ["AC-01"]
    assert not updated.review.final_acceptance and not can_record_final_acceptance(updated)
    assert updated.bundle.runtime_evidence == [evidence]
    event, = updated.resolution_events
    decision, = updated.bundle.resolutions
    for record in (decision, event):
        assert record.change_observation_id == evidence.runtime_evidence_id
        assert record.runtime_evidence_id is None and record.claimed_evidence_level is None
        assert record.decision is HumanDecision.CHANGE_REQUIRED and record.reviewer == "QA"
        assert record.comment == "Check row filtering."
    assert event.criteria_revision_number == 1
    with pytest.raises(ValueError, match="prerequisites"):
        append_resolution(updated, ResolutionEvent(final_acceptance=True))
    sender = JsonReviewStore(tmp_path / "sender")
    saved = sender.save(updated)
    portable = tmp_path / "handoff.json"
    export_review(sender, state.review.review_id, portable)
    recipient = JsonReviewStore(tmp_path / "recipient")
    import_review(recipient, portable)
    reopened = recipient.load(state.review.review_id)
    assert reopened == updated and portable.read_bytes() == saved.read_bytes()
    for render in (export_markdown, export_html):
        text = render(reopened)
        assert "Change request observation" in text and "runtime-001" in text
        assert "Export contained extra rows" in text and "One browser" in text
    row, = csv.DictReader(io.StringIO(export_csv(reopened)))
    assert row["change_observation_id"] == "runtime-001" and not row["manual_runtime_evidence_id"]
    assert "change_observation_id" not in export_csv(state)
    assert json.loads(export_json(reopened))["bundle"]["resolutions"][0][
        "change_observation_id"
    ] == "runtime-001"
    pair = compare_reviews(state.bundle, reopened.bundle)
    change, = pair.decision_context_comparison.record_changes
    assert change.current.runtime_link_status == "linked"
    assert "runtime-001" in " ".join(change.runtime_differences())
    fixed = append_external_verification(
        reopened,
        evidence.model_copy(update={
            "runtime_evidence_id": "verified-2", "evidence_level": required, "result": "Passed",
        }),
        linked_manual_event(runtime_evidence_id="verified-2", claimed_evidence_level=required),
    )
    assert can_record_final_acceptance(fixed) and not fixed.review.final_acceptance
    first, second = list(resolution_history_rows(fixed))
    assert dict(first[2])["Change request observation"] == "runtime-001"
    assert "result" in dict(second[2])["Observation comparison with event 1"]
    assert fixed.bundle.runtime_evidence[0] == evidence
    retained = revise_criteria(
        fixed, [Criterion(criterion_id="AC-01", text="Filter private rows")], "Filter private rows",
    )
    sender.save(retained)
    assert sender.load(state.review.review_id).analysis_history[0].runtime_evidence[0] == evidence
    assert retained.bundle is None and not retained.review.final_acceptance


def test_current_recheck_warning_expires_with_the_criterion_decision():
    from scopeproof_core.reporting.exporters import export_html
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request

    state = _review_requiring(EvidenceLevel.E3)
    failed = scoped_runtime_evidence(head_sha=state.review.head_sha, result="Missing rows")
    blocked = append_runtime_change_request(state, failed, comment="Recheck filter")
    fixed = append_external_verification(
        blocked, failed.model_copy(update={"runtime_evidence_id": "new", "result": "Passed"}),
        linked_manual_event(runtime_evidence_id="new"),
    )
    original = fixed.model_dump_json()
    label = "Change request at event 1 and verification at event 2"
    assert label in export_html(fixed)
    assert label not in export_html(fixed.bundle)
    newer = append_external_verification(
        fixed, failed.model_copy(update={
            "runtime_evidence_id": "other", "artifact_reference": "new run", "result": "Passed",
        }), linked_manual_event(event_id="other-event", runtime_evidence_id="other"),
    )
    report = export_html(newer)
    assert label not in report and "Same artifact reference" in report
    assert fixed.model_dump_json() == original


def test_observation_link_cannot_be_forged_or_reused_as_verification():
    from scopeproof_core.gates.validation import validated_review_state
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request

    state = _review_requiring(EvidenceLevel.E3)
    evidence = scoped_runtime_evidence(head_sha=state.review.head_sha, result="Missing rows")
    blocked = append_runtime_change_request(state, evidence, comment="Check filter")
    event, = blocked.resolution_events
    with pytest.raises(ValueError):
        append_resolution(state, event)
    for change in (
        {"decision": HumanDecision.ACCEPTED}, {"claimed_evidence_level": EvidenceLevel.E3},
        {"runtime_evidence_id": "runtime-001"}, {"final_acceptance": True},
    ):
        with pytest.raises(ValueError):
            ResolutionEvent.model_validate({**event.model_dump(), **change})
    corrected = append_external_verification(
        blocked, evidence.model_copy(update={"runtime_evidence_id": "verified-2"}),
        linked_manual_event(runtime_evidence_id="verified-2"),
    )
    for change in (
        {"change_observation_id": "missing"}, {"change_observation_id": "verified-2"},
        {"reviewer": "Another reviewer"}, {"criterion_id": "AC-02"},
    ):
        forged = corrected.model_copy(deep=True)
        forged.resolution_events[0] = event.model_copy(update=change)
        with pytest.raises(ValueError):
            validated_review_state(forged)


def test_failed_check_rejects_invalid_inputs_without_partial_writes():
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request

    state = _review_requiring(EvidenceLevel.E4)
    evidence = scoped_runtime_evidence(head_sha=state.review.head_sha, result="Missing rows")
    before = state.model_dump_json()
    for change in (
        {"evidence_level": EvidenceLevel.E4}, {"reviewer": " "}, {"criterion_id": "AC-02"},
        {"head_sha": "a different head"}, {"runtime_evidence_id": "  "},
    ):
        with pytest.raises(ValueError):
            append_runtime_change_request(state, evidence.model_copy(update=change), comment="Fix")
    with pytest.raises(ValueError):
        append_runtime_change_request(state, evidence, comment=" ")
    assert state.model_dump_json() == before
    locked = _previous_policy_record(accepted=True)
    with pytest.raises(ValueError, match="Revoke"):
        append_runtime_change_request(
            locked, evidence.model_copy(update={"runtime_evidence_id": "new"}), comment="Fix",
        )
    assert len(locked.bundle.runtime_evidence) == 1


def test_request_changes_cli_keeps_the_review_lock_and_rejects_acceptance_level(tmp_path, capsys):
    state = _review_requiring(EvidenceLevel.E4)
    store = JsonReviewStore(tmp_path / "reviews")
    path = store.save(state)
    before = path.read_bytes()
    note = tmp_path / "note.txt"
    note.write_text("Fix row filtering.", encoding="utf-8")
    args = [
        "verify-runtime", state.review.review_id, "--request-changes",
        "--criterion-id", "AC-01", "--reviewer", "QA",
        "--artifact-reference", "private_run", "--scenario", "Export CSV",
        "--environment", "staging", "--result", "private_observation",
        "--comment-file", str(note), "--storage-dir", str(store.directory),
        "--expected-state-fingerprint", store.state_fingerprint(state), "--level",
    ]
    with pytest.raises(SystemExit) as mismatch:
        main([*args, "E4"])
    assert mismatch.value.code == 2 and "E3" in capsys.readouterr().err
    assert path.read_bytes() == before
    assert main([*args, "E3"]) == 0
    message = capsys.readouterr().out
    assert "private" not in message and json.loads(message)["verdict"] == "blocked"
    saved = store.load(state.review.review_id)
    event, = saved.resolution_events
    evidence, = saved.bundle.runtime_evidence
    assert event.change_observation_id == evidence.runtime_evidence_id
    assert event.event_id == json.loads(message)["event_id"] and event.comment == note.read_text()
    assert evidence.result == "private_observation"
    after = path.read_bytes()
    plan = [
        "plan-check", state.review.review_id, "--storage-dir", str(store.directory),
        "--criterion", "AC-01",
    ]
    for options in ([], ["--focus", "repeat"]):
        assert main([*plan, *options]) == 0
        text = capsys.readouterr().out
        assert "observation linked to the change request" in text
        assert "E4 requires explicit human acceptance" in text
        assert "private_" not in text and evidence.runtime_evidence_id not in text
        assert path.read_bytes() == after
    with pytest.raises(SystemExit):
        main([*args, "E3"])
    assert "Saved review changed" in capsys.readouterr().err and path.read_bytes() == after


@pytest.mark.parametrize("prior", ["current", "superseded", "new_reference"])
def test_recheck_warnings_follow_only_the_current_failed_observation(
    tmp_path, capsys, prior,
):
    from scopeproof_core.reporting.exporters import export_html, export_markdown
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request
    from scopeproof_core.reviews.resolution_history import resolution_history_rows

    state = _review_requiring(EvidenceLevel.E3)
    previous = scoped_runtime_evidence(
        head_sha=state.review.head_sha, artifact_reference="private_artifact",
        scenario="private_export", environment="private_staging", result="Missing rows",
    )
    state = append_runtime_change_request(state, previous, comment="Check row filtering.")
    if prior == "superseded":
        state = append_resolution(state, ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED, comment="Other issue",
        ))
    store = JsonReviewStore(tmp_path / "reviews")
    record = store.save(state)
    note = tmp_path / "note.txt"
    note.write_text("Revisited the export.")
    fresh = prior == "new_reference"
    args = [
        "verify-runtime", state.review.review_id, "--level", "E3", "--criterion-id", "AC-01",
        "--reviewer", "Reviewer", "--storage-dir", str(store.directory),
        "--artifact-reference", "private_other" if fresh else " private_artifact ",
        "--scenario", previous.scenario if fresh else "private_retry",
        "--environment", previous.environment if fresh else "private_test",
        "--result", "All rows present", "--comment-file", str(note),
        "--expected-state-fingerprint", store.state_fingerprint(state),
    ]
    assert main(args) == 0
    output = capsys.readouterr()
    updated = store.load(state.review.review_id)
    before = record.read_bytes()
    assert "private_" not in output.err + output.out
    assert json.loads(output.out)["event_id"] == updated.resolution_events[-1].event_id
    assert can_record_final_acceptance(updated) and not updated.review.final_acceptance
    fields = dict(list(resolution_history_rows(updated))[-1][2])
    notices = ("Same artifact reference", "Scenario changed", "Environment changed")
    for text in (
        output.err, fields.get("Recheck context", ""),
        export_markdown(updated), export_html(updated),
    ):
        for notice in notices:
            assert (notice in text) == (prior == "current")
    assert record.read_bytes() == before
    with pytest.raises(SystemExit):
        main(args)
    assert "Same artifact reference" not in capsys.readouterr().err
    assert record.read_bytes() == before


def _failed_check_cli(tmp_path):
    from scopeproof_core.reviews.lifecycle import append_runtime_change_request

    state = _review_requiring(EvidenceLevel.E3)
    prior = scoped_runtime_evidence(
        head_sha=state.review.head_sha, scenario="private_scenario",
        environment="private_environment", result="private_failure",
        limitations=["private_limit"],
    )
    state = append_runtime_change_request(state, prior, comment="Check row filtering.")
    store = JsonReviewStore(tmp_path / "reviews")
    store.save(state)
    note = tmp_path / "note.txt"
    note.write_text("Reviewed the second run.")
    args = [
        "verify-runtime", state.review.review_id, "--level", "E3", "--criterion-id", "AC-01",
        "--reviewer", "Second reviewer", "--storage-dir", str(store.directory),
        "--artifact-reference", "new-run", "--comment-file", str(note),
    ]
    return store, state, args


@pytest.mark.parametrize("failed", [True, False])
def test_cli_reuses_only_the_open_failure_setup(tmp_path, capsys, failed):
    store, state, args = _failed_check_cli(tmp_path)
    assert main(["history", state.review.review_id, "--storage-dir", str(store.directory)]) == 0
    pin = json.loads(capsys.readouterr().out)["state_fingerprint"]
    result = "Still missing a row" if failed else "All rows present"
    args.extend(["--reuse-setup", "--expected-state-fingerprint", pin, "--result", result])
    if failed:
        args.append("--request-changes")
    assert main(args) == 0
    output = capsys.readouterr()
    assert not output.err and "private_" not in output.out
    updated = store.load(state.review.review_id)
    first, second = updated.bundle.runtime_evidence
    assert first == state.bundle.runtime_evidence[0]
    assert second.runtime_evidence_id != first.runtime_evidence_id
    assert (second.scenario, second.environment) == (first.scenario, first.environment)
    assert (second.reviewer, second.result) == ("Second reviewer", result)
    assert second.artifact_reference == "new-run" and not second.limitations
    event = updated.resolution_events[-1]
    assert event.event_id == json.loads(output.out)["event_id"]
    assert (event.change_observation_id if failed else event.runtime_evidence_id) == (
        second.runtime_evidence_id
    )
    assert can_record_final_acceptance(updated) == (not failed)
    assert not updated.review.final_acceptance
    with pytest.raises(SystemExit):
        main(args)
    assert "Saved review changed" in capsys.readouterr().err
    assert store.load(state.review.review_id) == updated


def test_cli_reuse_requires_exact_setup_and_current_failure(tmp_path, capsys):
    store, state, args = _failed_check_cli(tmp_path)
    superseded = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED, comment="Other issue",
    ))
    path = store.save(superseded)
    before = path.read_bytes()
    args.extend(["--result", "All rows present"])
    pin = ["--expected-state-fingerprint", store.state_fingerprint(superseded)]
    for flags, reason in (
        (["--reuse-setup"], "--expected-state-fingerprint"),
        (["--reuse-setup", *pin, "--scenario", "abc"], "cannot combine"),
        (["--reuse-setup", *pin, "--environment", "abc"], "cannot combine"),
        (["--environment", "abc"], "--scenario"),
        (["--scenario", "abc"], "--environment"),
        (["--reuse-setup", *pin], "current change request"),
    ):
        with pytest.raises(SystemExit) as error:
            main([*args, *flags])
        output = capsys.readouterr()
        assert error.value.code == 2 and reason in output.err
        assert "private_" not in output.err + output.out and path.read_bytes() == before


def test_linked_e3_cannot_resolve_e4_and_does_not_mutate_state() -> None:
    state = _review_requiring(EvidenceLevel.E4)
    original = state.model_dump_json()
    evidence = scoped_runtime_evidence(head_sha=state.review.head_sha)

    with pytest.raises(ValueError, match="requires E4 evidence"):
        append_external_verification(state, evidence, linked_manual_event())

    assert state.model_dump_json() == original


@pytest.mark.parametrize("level", [EvidenceLevel.E3, EvidenceLevel.E4])
def test_matching_runtime_level_resolves_criterion_and_enables_acceptance(
    level: EvidenceLevel,
) -> None:
    state = _review_requiring(level)
    assert state.bundle is not None
    evidence = scoped_runtime_evidence(head_sha=state.review.head_sha, evidence_level=level)
    event = linked_manual_event(claimed_evidence_level=level)

    verified = append_external_verification(state, evidence, event)

    assert verified.bundle is not None
    assert verified.bundle.runtime_evidence == [evidence]
    assert verified.bundle.resolutions[0].runtime_evidence_id == evidence.runtime_evidence_id
    assert verified.bundle.findings == state.bundle.findings
    assert not verified.review.final_acceptance
    assert can_record_final_acceptance(verified)
    accepted = append_resolution(verified, ResolutionEvent(final_acceptance=True))
    assert accepted.bundle is not None
    assert accepted.bundle.gate.verdict is GateVerdict.READY


def test_previously_recorded_e3_link_cannot_support_new_final_acceptance(tmp_path: Path) -> None:
    old = _previous_policy_record(accepted=False)
    store = JsonReviewStore(tmp_path / "reviews")
    path = store.save(old)
    original = path.read_bytes()
    loaded = store.load(old.review.review_id)
    assert loaded == old

    with pytest.raises(ValueError):
        store.mutate(
            loaded.review.review_id,
            lambda state: append_resolution(state, ResolutionEvent(final_acceptance=True)),
        )

    assert not can_record_final_acceptance(loaded)
    assert path.read_bytes() == original
    assert store.load(old.review.review_id) == old


def test_legacy_below_level_link_can_be_superseded_by_documented_reviewer_acceptance() -> None:
    old = _previous_policy_record(accepted=False)
    assert old.bundle is not None
    decision = ResolutionEvent(criterion_id="AC-01", decision=HumanDecision.ACCEPTED)
    with pytest.raises(ValueError, match="reviewer comment is required"):
        append_resolution(old, decision)

    resolved = append_resolution(
        old,
        decision.model_copy(update={"comment": "Accepted after inspecting the recorded evidence."}),
    )
    assert resolved.bundle is not None
    assert resolved.bundle.runtime_evidence == old.bundle.runtime_evidence
    assert resolved.resolution_events[:-1] == old.resolution_events
    assert resolved.bundle.resolutions[0].decision is HumanDecision.ACCEPTED
    assert resolved.bundle.resolutions[0].claimed_evidence_level is None
    assert can_record_final_acceptance(resolved)


def _report_json(store: JsonReviewStore, state: ReviewState, *, retained: bool) -> str:
    if not retained:
        return export_json(state)
    selection = prepare_historical_analysis(store, state, 0)
    with locked_historical_analysis(store, selection) as report:
        return report.model_dump_json()


@pytest.mark.parametrize("retained", [False, True], ids=["active", "retained"])
def test_prior_ready_record_preserves_review_transfer_and_report(
    tmp_path: Path, retained: bool,
) -> None:
    old = _previous_policy_record(accepted=True)
    if retained:
        old = revise_criteria(
            old, [Criterion(criterion_id="AC-01", text="Export filtered CSV")],
            "Export filtered CSV",
        )
    sender = JsonReviewStore(tmp_path / "sender")
    original_record = sender.save(old)
    saved_bytes = original_record.read_bytes()
    review_id = old.review.review_id
    assert sender.load(review_id) == old
    original_report = _report_json(sender, old, retained=retained)

    portable = tmp_path / "portable.json"
    export_review(sender, review_id, portable)
    recipient = JsonReviewStore(tmp_path / "recipient")
    import_review(recipient, portable)
    reopened = recipient.load(review_id)
    assert reopened == old

    transferred_report = _report_json(recipient, reopened, retained=retained)
    assert transferred_report == original_report
    report_bundle = json.loads(transferred_report)["analysis" if retained else "bundle"]
    assert report_bundle["gate"]["verdict"] == "ready"
    assert report_bundle["review"]["final_acceptance"] is True
    assert report_bundle["criteria"][0]["required_evidence_level"] == "E4"
    assert report_bundle["runtime_evidence"][0]["evidence_level"] == "E3"
    assert report_bundle["resolutions"][0]["runtime_evidence_id"] == "runtime-001"
    assert original_record.read_bytes() == portable.read_bytes() == saved_bytes
    assert (recipient.directory / original_record.name).read_bytes() == saved_bytes


def test_verify_runtime_cli_reports_level_mismatch_without_rewriting_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    state = _review_requiring(EvidenceLevel.E4)
    store = JsonReviewStore(tmp_path / "reviews")
    path = store.save(state)
    original = path.read_bytes()
    comment = tmp_path / "comment.txt"
    comment.write_text("Observed the constructed export scenario.", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        main([
            "verify-runtime", state.review.review_id,
            "--criterion-id", "AC-01", "--level", "E3", "--reviewer", "QA",
            "--artifact-reference", "https://example.test/run/1",
            "--scenario", "Export CSV", "--environment", "staging", "--result", "passed",
            "--comment-file", str(comment), "--storage-dir", str(store.directory),
        ])

    assert error.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "Criterion AC-01 requires E4 evidence. E3 is below the required level." in output.err
    assert path.read_bytes() == original
