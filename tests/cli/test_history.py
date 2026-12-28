"""CONSTRUCTED saved-history handoff; removing explicit selection must break these tests."""

import json
from importlib import import_module

import pytest

from scopeproof_core.cli import main
from scopeproof_core.demo import build_demo_review
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.version import __version__
from tests.historical_analysis_fixture import HISTORICAL_PRODUCER_VERSION, historical_analysis_state


def test_decision_history_filters_after_comparison_and_omits_private_fields(tmp_path, capsys):
    from scopeproof_core.reviews.history_catalog import DecisionHistoryCatalog
    from tests.resolution_audit_fixture import changed_requirement_history

    state = append_resolution(changed_requirement_history(), ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED, reviewer="PRIVATE actor",
        comment="PRIVATE review of EV-AC-01-02", evidence_url="https://example.test/private",
        event_id="PRIVATE event",
    ))
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes()
    args = ["decision-history", state.review.review_id, "--storage-dir", str(tmp_path)]
    assert main(args) == 0
    output = capsys.readouterr().out
    for secret in ("PRIVATE", "Constructed current reviewer", "example.test", "Earlier request"):
        assert secret not in output
    data = json.loads(output)
    assert data["report_kind"] == "scopeproof_decision_history"
    assert data["state_fingerprint"] == store.state_fingerprint(state)
    assert data["current_criteria_revision_number"] == 3
    rows = data["entries"]
    assert [r["event_number"] for r in rows] == list(range(1, 11))
    assert [r["status"] for r in rows[-3:]] == ["prior_revision", "superseded", "current"]
    assert rows[2]["recorded_at"] == state.resolution_events[2].timestamp.isoformat()
    assert rows[-1]["decision"] == "change_required" and rows[-1]["final_acceptance"] is None
    checks = rows[-1]["checks"]
    delta = checks["Candidate changes from retained revision 2 to decision revision 3"]
    assert "EV-AC-01-02 · Changed line range, excerpt" in delta and "Wording changed" in delta
    assert "Changes since event 9" in checks
    assert rows[7]["final_acceptance"] is False and rows[7]["decision"] is None
    assert "Changes since event 7" in rows[7]["checks"]
    for flags, wanted in [
        (["--criterion", "AC-01"], [1, 2, 3, 9, 10]),
        (["--criterion", "AC-02"], [4]),
        (["--final-only"], [7, 8]),
        (["--decision-event", "8", "--expected-state-fingerprint", data["state_fingerprint"]], [8]),
    ]:
        assert main([*args, *flags]) == 0
        filtered = json.loads(capsys.readouterr().out)
        assert filtered["entries"] == [rows[n - 1] for n in wanted]
        assert filtered["total_events"] == 10
    for invalid in (
        [rows[2], rows[1]], [rows[0], rows[0]], [{**rows[0], "final_acceptance": True}],
    ):
        with pytest.raises(ValueError):
            DecisionHistoryCatalog.model_validate({**data, "entries": invalid})
    assert path.read_bytes() == before


def test_redacted_checks_identify_original_ci_files_and_mapping_sources(tmp_path, capsys):
    from scopeproof_core.reviews.ci_note import NoteReference
    from scopeproof_core.reviews.history_catalog import DecisionHistoryCatalog
    from tests.saved_comparison_fixture import saved_comparison_states

    _, state = saved_comparison_states(final_acceptance_context=True)
    pair = NoteReference.for_inputs(
        state.bundle, ("a" * 64, "b" * 64), links_sha256="c" * 64,
    )
    single = NoteReference.for_inputs(state.bundle, pair.inputs[:1])
    duplicate = NoteReference.for_inputs(state.bundle, pair.inputs[:1] * 2)
    for comment in (single.text(), pair.text(), duplicate.text(), pair.text()[:-1], "No files"):
        state = append_resolution(state, ResolutionEvent(
            final_acceptance=False, comment="Private reasoning\n\n" + comment,
        ))
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes()
    command = ["decision-history", path.stem, "--storage-dir", str(tmp_path)]
    assert main([*command, "--final-only"]) == 0
    raw = capsys.readouterr().out
    for private in ("Private reasoning", *pair.inputs, pair.links_sha256, pair.head, pair.criteria):
        assert private not in raw
    listing = DecisionHistoryCatalog.model_validate_json(raw)
    first, second, third, damaged, absent = listing.entries[-5:]
    key = "CI inputs to locate"
    assert first.checks[key] == "One original manifest."
    assert "Previous and current manifests in order" in second.checks[key]
    assert "saved comparison" in second.checks[key] and "changed test links" in second.checks[key]
    assert "same fingerprint" in third.checks[key] and "changed test links" not in third.checks[key]
    assert key not in absent.checks and key not in damaged.checks
    assert "partial or repeated" in damaged.checks["CI reference check"]
    assert main([*command, "--decision-event", str(second.event_number),
                 "--expected-state-fingerprint", listing.state_fingerprint]) == 0
    pinned = DecisionHistoryCatalog.model_validate_json(capsys.readouterr().out)
    assert pinned.entries == (second,)
    assert path.read_bytes() == before


def test_final_action_uses_the_previous_flag_in_its_own_revision(tmp_path, capsys):
    from tests.resolution_audit_fixture import changed_requirement_history

    state = changed_requirement_history()
    for _ in range(2):
        state = append_resolution(state, ResolutionEvent(final_acceptance=False))
    store = JsonReviewStore(tmp_path)
    path = store.save(state)
    before = path.read_bytes()
    base = ["decision-history", state.review.review_id, "--storage-dir", str(tmp_path)]
    main([*base, "--final-only"])
    data = json.loads(capsys.readouterr().out)
    assert [entry["checks"]["Final action"] for entry in data["entries"]] == [
        "acceptance", "revocation", "final acceptance flag set to false",
        "final acceptance flag set to false",
    ]
    main([
        *base, "--decision-event", "8", "--expected-state-fingerprint", data["state_fingerprint"],
    ])
    event, = json.loads(capsys.readouterr().out)["entries"]
    assert event["checks"]["Final action"] == "revocation"
    assert path.read_bytes() == before


def test_decision_history_rejects_stale_or_missing_selection(tmp_path, capsys):
    from tests.resolution_audit_fixture import changed_requirement_history

    store = JsonReviewStore(tmp_path)
    state = changed_requirement_history()
    store.save(state)
    base = [state.review.review_id, "--storage-dir", str(tmp_path)]
    main(["history", *base])
    stale = json.loads(capsys.readouterr().out)["state_fingerprint"]
    state = append_resolution(state, ResolutionEvent(final_acceptance=False))
    path = store.save(state)
    before = path.read_bytes()
    pin = ["--expected-state-fingerprint", store.state_fingerprint(state)]
    for flags in [
        ["--decision-event", "1"], ["--criterion", "AC-99"],
        ["--decision-event", "0", *pin], ["--decision-event", "11", *pin],
        ["--decision-event", "1", "--expected-state-fingerprint", stale],
        ["--final-only", "--expected-state-fingerprint", stale],
        ["--criterion", "AC-01", "--final-only"],
    ]:
        with pytest.raises(SystemExit) as caught:
            main(["decision-history", *base, *flags])
        result = capsys.readouterr()
        assert caught.value.code == 2 and result.out == ""
        if stale in flags:
            assert "changed" in result.err
    assert path.read_bytes() == before


def test_decision_history_keeps_reassigned_junit_warning(tmp_path, capsys):
    from tests.junit_audit_fixture import revised_junit_state

    state = append_resolution(revised_junit_state(), ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED,
        comment="PRIVATE case suite-0001-case-0002",
    ))
    JsonReviewStore(tmp_path).save(state)
    main(["decision-history", state.review.review_id, "--storage-dir", str(tmp_path)])
    output = capsys.readouterr().out
    assert "PRIVATE" not in output and "replacement" not in output
    row, = json.loads(output)["entries"]
    notice = row["checks"]["Saved JUnit case references"]
    assert "Different set of JUnit artifacts since retained revision 1" in notice
    assert "current-report · passed · AC-02" in notice


def test_decision_history_empty_and_malformed_records(tmp_path, capsys):
    from scopeproof_core.reviews.history_catalog import DecisionHistoryCatalog

    state = new_review_state(build_demo_review())
    JsonReviewStore(tmp_path).save(state)
    args = ["decision-history", state.review.review_id, "--storage-dir", str(tmp_path)]
    main([*args, "--final-only"])
    data = json.loads(capsys.readouterr().out)
    assert data["entries"] == [] and data["total_events"] == 0
    with pytest.raises(ValueError):
        DecisionHistoryCatalog.model_validate({**data, "reviewer": "PRIVATE"})


def saved(tmp_path):
    state = historical_analysis_state()
    store = JsonReviewStore(tmp_path / "records")
    path = store.save(state)
    return state, store, path


def test_catalog_pending_record_is_metadata_only_and_preserves_bytes(tmp_path, capsys):
    state, store, path = saved(tmp_path)
    before = path.read_bytes()
    assert main(["history", state.review.review_id, "--storage-dir", str(store.directory)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["report_kind"] == "scopeproof_retained_analysis_catalog"
    assert data["review_id"] == state.review.review_id
    assert data["repository"] == "acme/constructed-history"
    assert data["pr_number"] == 17
    assert data["state_fingerprint"] == store.state_fingerprint(state)
    assert data["current_criteria_revision_number"] == 3
    assert data["current_criteria_confirmed"] is False
    assert data["has_active_analysis"] is False
    assert len(data["entries"]) == 1
    entry = data["entries"][0]
    assert entry["history_position"] == 1
    assert entry["head_sha"] == "f" * 40
    assert entry["criteria_revision_number"] == 1
    assert entry["tool_version"] == HISTORICAL_PRODUCER_VERSION
    assert len(entry["analysis_fingerprint"]) == 64
    assert "findings" not in entry and "review_status" not in entry
    assert "not current-head verification" in data["boundary"]
    assert path.read_bytes() == before


def test_catalog_empty_history_has_no_implicit_active_entry(tmp_path, capsys):
    state = new_review_state(build_demo_review())
    store = JsonReviewStore(tmp_path)
    store.save(state)
    main(["history", state.review.review_id, "--storage-dir", str(tmp_path)])
    data = json.loads(capsys.readouterr().out)
    assert data["entries"] == [] and data["has_active_analysis"] is True


def test_catalog_preserves_duplicate_heads_and_unknown_revision(tmp_path, capsys):
    state, store, _ = saved(tmp_path)
    second = state.analysis_history[0].model_copy(deep=True)
    second.criteria_revision_number = "unknown"
    second.review.tool_version = "CONSTRUCTED legacy producer"
    second.review.analysis_source_identity = None
    second.reviewer_selected_references = []
    second.selected_reference_events = []
    state.analysis_history.append(second)
    store.save(state)
    main(["history", state.review.review_id, "--storage-dir", str(store.directory)])
    entries = json.loads(capsys.readouterr().out)["entries"]
    assert [row["history_position"] for row in entries] == [1, 2]
    assert entries[0]["head_sha"] == entries[1]["head_sha"]
    assert entries[1]["criteria_revision_number"] == "unknown"
    assert entries[1]["analysis_source_identity"] is None
    assert entries[0]["analysis_fingerprint"] != entries[1]["analysis_fingerprint"]


@pytest.mark.parametrize("report_format", ["json", "markdown"])
def test_export_history_stdout_and_file_preserve_record(tmp_path, capsys, report_format):
    state, store, path = saved(tmp_path)
    before = path.read_bytes()
    args = ["export-history", state.review.review_id, "--history-position", "1",
            "--expected-state-fingerprint", store.state_fingerprint(state),
            "--storage-dir", str(store.directory), "--format", report_format]
    assert main(args) == 0
    output = capsys.readouterr().out
    if report_format == "json":
        data = json.loads(output)
        assert data["report_kind"] == "scopeproof_historical_analysis"
        assert data["selection"]["history_index"] == 0
        assert data["analysis"]["criteria_revision_number"] == 1
        assert data["analysis"]["review"]["tool_version"] == HISTORICAL_PRODUCER_VERSION
        assert data["validation_tool_version"] == __version__
    else:
        assert output.startswith("# ScopeProof Historical Analysis\n")
        assert "Retained history position: 1" in output
        assert "**Recorded recommendation:**" in output
        assert "## What To Do Next" not in output
        assert "not current-head verification or acceptance" in output
    target = tmp_path / "report.txt"
    assert main([*args, "--output", str(target)]) == 0
    assert capsys.readouterr().out == ""
    assert target.read_text(encoding="utf-8") == output
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("command", "report_format"),
    [("export-history", "json"), ("export-criteria-changes", "markdown")],
)
def test_historical_outputs_refuse_reserved_review_record_destination(
    tmp_path, capsys, command, report_format,
):
    state, store, path = saved(tmp_path)
    before = path.read_bytes()
    with pytest.raises(SystemExit) as error:
        main([
            command, state.review.review_id,
            "--history-position", "1",
            "--expected-state-fingerprint", store.state_fingerprint(state),
            "--storage-dir", str(store.directory), "--format", report_format,
            "--output", str(store.directory / "report.json"),
        ])

    assert error.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "reserved for saved review records" in captured.err
    assert list(store.directory.glob("*.json")) == [path]
    assert path.read_bytes() == before


@pytest.mark.parametrize("position", ["0", "-1", "2", "true", "1.0"])
def test_export_invalid_position_no_fallback(tmp_path, capsys, position):
    state, store, _ = saved(tmp_path)
    with pytest.raises(SystemExit) as error:
        main(["export-history", state.review.review_id, "--history-position", position,
              "--expected-state-fingerprint", store.state_fingerprint(state),
              "--storage-dir", str(store.directory)])
    assert error.value.code == 2
    assert capsys.readouterr().out == ""


def test_catalog_and_request_revalidate_constructed_instances(tmp_path):
    state, _, _ = saved(tmp_path)
    api = import_module("scopeproof_core.reviews.history_catalog")
    report = api.build_history_catalog(state)
    data = report.model_dump(mode="python")
    data["entries"][0]["history_position"] = 2
    with pytest.raises(ValueError):
        api.RetainedAnalysisCatalog.model_validate(data)
    request = api.HistoricalExportRequest(
        review_id=state.review.review_id, history_position=1,
        expected_state_fingerprint="a" * 64,
    )
    for updates in ({"history_position": True}, {"history_position": "1"},
                    {"expected_state_fingerprint": "A" * 64}):
        with pytest.raises(ValueError):
            api.HistoricalExportRequest.model_validate(request.model_copy(update=updates))
