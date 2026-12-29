"""Issued work can be tracked after decisions without reviving a stale plan."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import read_sheet
from scopeproof_core.verification.sheet_pack import compare_sheet_plan, sheet_plan
from scopeproof_core.verification.worksheet_archive import WorksheetArchive, worksheet_zip
from tests.verification.test_session import filled_sheet
from tests.verification.test_sheet_pack import saved_pair


def closed_assignment(store, *, change=False, with_ci=False):
    from scopeproof_core.reviews.lifecycle import (
        append_external_verification,
        append_runtime_change_request,
    )
    from scopeproof_core.schemas.models import EvidenceLevel
    from tests.reviews.test_lifecycle import linked_manual_event, scoped_runtime_evidence
    from tests.reviews.test_runtime_evidence_level import _review_requiring

    state = _review_requiring(EvidenceLevel.E3)
    key = state.review.review_id
    reports = {key: [decision_report(state, "passed")]} if with_ci else {}
    plan = sheet_plan({key: state}, "QA", [(key, "AC-01")], manifests=reports)
    issued = plan.archive(plan.preview_sha256)
    returned = filled_sheet(plan.sheets[0].sheet.export())
    fields = json.loads(returned)["checks"][0]["observation"]
    fields.update(result="Private original result", limitations=["One sample only"])
    evidence = scoped_runtime_evidence(head_sha=state.review.head_sha, **fields)
    if change:
        updated = append_runtime_change_request(state, evidence, comment="Private change request")
    else:
        verified = append_external_verification(state, evidence, linked_manual_event())
        updated = append_resolution(verified, ResolutionEvent(final_acceptance=True))
    store.save(updated)
    return updated, issued, returned


@pytest.mark.parametrize("change", [False, True])
def test_compare_received_observation_to_linked_decision_without_disclosing_values(
    tmp_path, capsys, change,
):
    from scopeproof_core.verification.assignment_progress import assignment_progress

    store = JsonReviewStore(tmp_path / "reviews")
    state, issued, returned = closed_assignment(store, change=change)
    key = state.review.review_id
    files = [tmp_path / "issued.zip", tmp_path / "returned.json"]
    files[0].write_bytes(issued)
    files[1].write_bytes(returned)
    args = ["handoff", key, "--storage-dir", str(store.directory), "--reviewer", "QA",
            "--track-worksheets", str(files[0]), "--received", str(files[1])]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert all(word not in text for word in (
        "Private", "local-run-15", "Observed a missing header", "One sample only", "QA",
    ))
    row, = json.loads(text)["checks"]
    info = row["observation_review"]
    assert info["different_fields"] == ["result"]
    assert info["linked_to"] == ("Change request" if change else "Manual verification")
    assert info["final_acceptance_recorded"] is (not change)
    assert row["current"] == ("Context changed" if change else "Review closed")
    for payloads in ([returned, returned], [returned.replace(b"AC-01", b"AC-03")]):
        progress = assignment_progress({key: state}, "QA", issued, payloads)
        assert not any(c.observation_review for c in progress.checks)
    same = returned.replace(b"Observed a missing header", b"Private original result")
    record, = assignment_progress({key: state}, "QA", issued, [same]).checks
    assert not record.observation_review.different_fields
    assert store.load(key) == state


def progress_inputs(store):
    first, other = saved_pair(store)
    a, b = first.review.review_id, other.review.review_id
    plan = sheet_plan({a: first, b: other}, "QA", [
        (a, "AC-01"), (a, "AC-03"), (b, "AC-01"),
    ])
    issued = plan.archive(plan.preview_sha256)
    returned = filled_sheet(plan.sheets[0].sheet.export())
    updated = append_resolution(first, ResolutionEvent(
        criterion_id="AC-03", decision=HumanDecision.ACCEPTED, comment="Private assessment",
    ))
    store.save(updated)
    return {a: updated, b: other}, plan, issued, returned


def follow_up_args(store, tmp_path, states, issued, returned):
    archive = tmp_path / "original.zip"
    archive.write_bytes(issued)
    response = tmp_path / "received.json"
    response.write_bytes(returned)
    return [
        "handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA",
        "--plan-checks", "--from-assignment", str(archive), "--received", str(response),
    ]


def resumed_pack(store):
    states = {s.review.review_id: s for s in saved_pair(store)}
    a, b = states
    plan = sheet_plan(states, "QA", [(a, "AC-01"), (a, "AC-03"), (b, "AC-01")])
    issued = plan.archive(plan.preview_sha256)
    old = json.loads(filled_sheet(plan.sheets[0].sheet.export()))
    old["checks"][1]["observation"].update(environment="Original private environment")
    earlier = json.dumps(old).encode()
    newer = json.loads(earlier)
    newer["checks"].pop(0)
    newer["checks"][0]["observation"].update(
        scenario="Private updated scenario", artifact_reference="local-run-99", result="Observed",
    )
    sheet = read_sheet(json.dumps(newer).encode())
    other = read_sheet(filled_sheet(plan.sheets[1].sheet.export()))
    return states, issued, earlier, WorksheetArchive(sheets=(sheet, other))


def test_reconcile_a_resumed_pack_requires_whole_unchanged_prior_answers(tmp_path, capsys):
    from scopeproof_core.verification.assignment_progress import assignment_progress

    store = JsonReviewStore(tmp_path / "reviews")
    states, issued, earlier, updates = resumed_pack(store)
    old = read_sheet(earlier)
    update = tmp_path / "updated.zip"
    update.write_bytes(updates.return_zip())
    args = [*follow_up_args(store, tmp_path, states, issued, earlier),
            "--updated-return", str(update)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in ("private environment", "local-run-", "Private updated"))
    preview = json.loads(raw)
    saved, completed, added = preview["checks"]
    assert saved["source"] == "Earlier" and saved["earlier_file"] == 1
    assert completed["source"] == "Updated" and completed["updated_file"] == 1
    assert set(completed["added_fields"]) == {"scenario", "artifact_reference", "result"}
    assert added["earlier_file"] is None and added["updated_file"] == 2
    output = tmp_path / "work.zip"
    save = [*args, "--sheet-zip", preview["preview_sha256"], "--output", str(output)]
    for option in (["--resume-unfinished"], ["--choose", next(iter(states)), "AC-01"]):
        with pytest.raises(SystemExit):
            main([*save, *option])
    for change in (
        {"environment": "Different environment"}, {"environment": ""},
        {"scenario": "Another new value"},
    ):
        sheet = updates.sheets[0]
        draft = sheet.checks[0].observation.model_copy(update=change)
        changed = sheet.with_observation(0, draft)
        update.write_bytes(WorksheetArchive(sheets=(changed, updates.sheets[1])).return_zip())
        with pytest.raises(SystemExit):
            main(save)
        assert not output.exists()
    update.write_bytes(WorksheetArchive(sheets=(old,)).return_zip())
    with pytest.raises(SystemExit):
        main(args)
    update.write_bytes(updates.return_zip())
    assert main(save) == 0
    result = WorksheetArchive.read(output.read_bytes(), returns_only=True)
    assert result.sheets[0].checks == (old.checks[0], updates.sheets[0].checks[0])
    assert result.sheets[1] == updates.sheets[1]
    tracked = assignment_progress(
        states, "QA", issued, [s.export().encode() for s in result.sheets],
    )
    assert [r.response for r in tracked.checks] == ["Observation supplied"] * 3
    assert all(store.load(k) == s for k, s in states.items())


def unfinished_assignment(store):
    states, plan, issued, raw = progress_inputs(store)
    response = json.loads(raw)
    response["checks"][0]["observation"].update(result="", environment="Private pending lab")
    response["checks"][1]["observation"].update(scenario="Old closed notes")
    return states, plan, issued, json.dumps(response).encode()


def test_resume_assignment_keeps_only_open_drafts_and_binds_every_return(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    states, plan, issued, returned = unfinished_assignment(store)
    first, second = states
    args = follow_up_args(store, tmp_path, states, issued, returned)
    plain = [*args]
    args.append("--resume-unfinished")
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in (
        "Private pending lab", "Private assessment", "closed notes", "local-run-15", "QA",
    ))
    from scopeproof_core.verification.assignment_progress import AssignmentResume

    preview = AssignmentResume.model_validate_json(raw)
    with pytest.raises(ValueError):
        preview.archive(preview.preview_sha256)
    report = json.loads(raw)
    assert [(r["review_id"], r["criterion_id"], r["response"]) for r in report["checks"]] == [
        (first, "AC-01", "Incomplete"), (second, "AC-01", "Missing"),
    ]
    path = tmp_path / "resume.zip"
    save = ["--sheet-zip", report["preview_sha256"], "--output", str(path)]
    for invalid in ([*plain, *save], [*args, "--choose", first, "AC-03"],
                    [*args, "--reviewer", "Other"], [*args, "--choose", second, "AC-01", *save],
                    [*args, "--received", str(tmp_path / "received.json"), *save]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not path.exists() and not capsys.readouterr().out
    response = tmp_path / "received.json"
    response.write_bytes(returned.replace(b"Private pending lab", b"Other pending lab"))
    with pytest.raises(SystemExit):
        main([*args, *save])
    assert not path.exists()
    response.write_bytes(returned)
    assert main([*args, *save]) == 0
    first_sheet, other_sheet = WorksheetArchive.read(path.read_bytes(), returns_only=True).sheets
    row, = first_sheet.checks
    assert row == read_sheet(returned).checks[0] and other_sheet == plan.sheets[1].sheet
    assert b"Old closed notes" not in path.read_bytes()
    with pytest.raises(SystemExit):
        main([*args, *save])
    response.write_bytes(filled_sheet(plan.sheets[0].sheet.export()))
    assert main(args) == 0
    assert [c["review_id"] for c in json.loads(capsys.readouterr().out)["checks"]] == [second]
    assert all(store.load(k) == s for k, s in states.items())


def test_private_resume_requires_all_original_ci_in_order():
    from scopeproof_core.verification.assignment_progress import resume_assignment
    from tests.verification.test_return_manifests import planned_returns

    states, _, inputs = planned_returns()
    key = states[0].review.review_id
    saved = {key: states[0]}
    reports = [inputs[2], inputs[0]]
    original = sheet_plan(saved, "QA", [(key, "AC-03")], manifests={key: reports})
    issued = original.archive(original.preview_sha256)
    blank = original.sheets[0].sheet.export().encode()
    for bad in ({}, {key: reports[::-1]}, {key: reports[1:]}):
        with pytest.raises(ValueError):
            resume_assignment(saved, "QA", issued, [blank], manifests=bad)
    resume = resume_assignment(saved, "QA", issued, [blank], manifests={key: reports})
    assert resume.checks[0].response == "Blank"
    sheet, = WorksheetArchive.read(resume.archive(resume.preview_sha256), returns_only=True).sheets
    assert sheet == read_sheet(blank)
    edited = json.loads(blank)
    edited["checks"][0]["question"] = "An altered question"
    for disputed in ([blank, blank], [json.dumps(edited).encode()]):
        with pytest.raises(ValueError):
            resume_assignment(
                saved, "QA", issued, disputed, choices=[(key, "AC-03")], manifests={key: reports},
            )


def test_only_still_missing_work_is_eligible_for_a_fresh_plan(tmp_path, capsys):
    from scopeproof_core.verification.sheet_pack import restore_sheet_plan

    store = JsonReviewStore(tmp_path / "reviews")
    states, plan, issued, returned = progress_inputs(store)
    first, second = states
    args = follow_up_args(store, tmp_path, states, issued, returned)
    assert main(args) == 0
    receipt = capsys.readouterr().out
    assert "Private assessment" not in receipt and "Observed a missing header" not in receipt
    fresh = restore_sheet_plan(states, "QA", receipt.encode())
    row, = fresh.sheets
    assert row.review_id == second and row.criteria == ("AC-01",)
    assert row.sheet == plan.sheets[1].sheet
    assert fresh.preview_sha256 != plan.preview_sha256
    with pytest.raises(SystemExit):
        main([*args, "--choose", first, "AC-01"])
    with pytest.raises(SystemExit):
        main([*args, "--choose", first, "AC-03"])
    destination = tmp_path / "pending.zip"
    save = [*args, "--sheet-zip", fresh.preview_sha256, "--output", str(destination)]
    # A different file can leave exactly the same checks missing.
    (tmp_path / "received.json").write_bytes(returned + b" ")
    with pytest.raises(SystemExit):
        main(save)
    assert not destination.exists()
    (tmp_path / "received.json").write_bytes(returned)
    assert main(save) == 0
    assert destination.read_bytes() == fresh.archive(fresh.preview_sha256)
    assert all(store.load(key) == state for key, state in states.items())


def test_missing_work_requires_exact_ci_and_keeps_validated_guides(tmp_path):
    from scopeproof_core.verification.assignment_progress import follow_up_plan
    from tests.verification.test_pack_questions import scenario_pack
    from tests.verification.test_return_manifests import planned_returns

    states, _, inputs = planned_returns()
    key = states[0].review.review_id
    saved = {key: states[0]}
    reports = [inputs[2], inputs[0]]
    original = sheet_plan(saved, "QA", [(key, "AC-03")], manifests={key: reports})
    issued = original.archive(original.preview_sha256)
    for bad in ({}, {key: reports[::-1]}, {key: reports[1:]}):
        with pytest.raises(ValueError):
            follow_up_plan(saved, "QA", issued, [], manifests=bad)
    checked = follow_up_plan(saved, "QA", issued, [], manifests={key: reports})
    assert checked.sheets[0].recovery == original.sheets[0].recovery
    sources, _ = scenario_pack(JsonReviewStore(tmp_path))
    first, second = sources
    plan = sheet_plan(sources, "QA", [(first, "AC-01"), (second, "AC-01")])
    prompt = plan.idea_request(first)
    reply = json.dumps({
        "context": prompt.context,
        "suggestions": [{"check": 1, "quote": "Never resend.", "focus": "prohibition"}],
    })
    plan = plan.with_questions(sources, "QA", {first: (reply, ["AC-01"])})
    menu = plan.scenario_menu(first)
    plan = plan.with_scenarios(sources, "QA", [(first, "AC-01.1", menu.preview_sha256)])
    fresh = follow_up_plan(sources, "QA", plan.archive(plan.preview_sha256),
                           [filled_sheet(plan.sheets[1].sheet.export())])
    assert fresh.sheets == plan.sheets[:1]


def test_original_work_is_read_only_after_an_independent_decision(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    states, plan, issued, returned = progress_inputs(store)
    with pytest.raises(ValueError, match="unchanged saved reviews"):
        compare_sheet_plan(states, "QA", plan.model_dump_json().encode(), [returned])
    archive = tmp_path / "issued.zip"
    archive.write_bytes(issued)
    response = tmp_path / "received.json"
    response.write_bytes(returned)
    before = {path: path.read_bytes() for path in store.directory.glob("*.json")}
    args = ["handoff", *states, "--storage-dir", str(store.directory), "--track-worksheets",
            str(archive), "--reviewer", "QA"]
    assert main(args) == 0
    assert all(c["response"] == "Missing" for c in json.loads(capsys.readouterr().out)["checks"])
    assert main([*args, "--received", str(response)]) == 0
    text = capsys.readouterr().out
    assert all(s not in text for s in (
        "Private assessment", "Observed a missing header", "local-run-15", "category_filter",
    ))
    active, decided, missing = json.loads(text)["checks"]
    assert active["response"] == "Observation supplied" and active["current"] == "Open"
    assert active["decision"] is None
    assert decided["response"] == "Blank" and decided["current"] == "No longer open"
    assert decided["decision"] == "accepted"
    assert missing["response"] == "Missing" and missing["current"] == "Open"
    assert main([*args, "--received", str(response), "--received", str(response)]) == 0
    assert json.loads(capsys.readouterr().out)["checks"][0]["response"] == "Repeated"
    assert {p: p.read_bytes() for p in before} == before
    for invalid in ([*args, "--reviewer", "Other"], [*args, "--missing-zip", "a" * 64]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    archive.write_bytes(WorksheetArchive(sheets=(read_sheet(returned),)).return_zip())
    with pytest.raises(SystemExit):
        main(args)


def test_changed_original_and_modified_returns_stay_disputed(tmp_path):
    from scopeproof_core.verification.assignment_progress import assignment_progress

    states, _, issued, returned = progress_inputs(JsonReviewStore(tmp_path))
    edited = json.loads(returned)
    edited["checks"][0]["question"] = "Different question"
    progress = assignment_progress(states, "QA", issued, [json.dumps(edited).encode()])
    assert progress.checks[0].response == "Changed plan"
    edited["checks"][0]["observation"] = dict.fromkeys(edited["checks"][0]["observation"], "")
    sheet = read_sheet(json.dumps(edited).encode())
    raw = sheet.export().encode()
    name = f"checks-01-pr-{sheet.context.pr_number}-{sha256(raw).hexdigest()[:12]}.json"
    disputed = worksheet_zip([(name, raw)])
    result = assignment_progress(states, "QA", disputed, [raw])
    assert result.checks[0].current == "Context changed"
    assert result.checks[0].response == "Blank"


def competing_updates(store):
    states, issued, earlier, updates = resumed_pack(store)
    current = json.loads(earlier)
    current["checks"][0]["observation"]["result"] = "Private replacement"
    current["checks"][1]["observation"].update(
        environment="", scenario="Private added field", result="Private added outcome",
    )
    revised = WorksheetArchive(sheets=(read_sheet(json.dumps(current).encode()), updates.sheets[1]))
    return states, issued, earlier, revised


def test_retain_complete_and_changed_drafts_as_whole_checks_then_use_independent_additions(
    tmp_path, capsys,
):
    store = JsonReviewStore(tmp_path / "reviews")
    states, issued, earlier, revised = competing_updates(store)
    original, other = states
    path = tmp_path / "working.zip"
    path.write_bytes(revised.return_zip())
    args = [*follow_up_args(store, tmp_path, states, issued, earlier),
            "--updated-return", str(path)]
    assert main([*args, "--inspect-conflicts"]) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in ("Private ", "private environment", "local-run-"))
    review = json.loads(raw)
    full, draft = review["conflicts"]
    assert full["earlier_complete"] and full["changed_fields"] == ["result"]
    assert not draft["earlier_complete"] and draft["cleared_fields"] == ["environment"]
    assert set(draft["set_aside_fields"]) == {"scenario", "result"}
    pin = review["preview_sha256"]
    keep = ["--keep-earlier", original, "AC-01", pin]
    rest = ["--keep-earlier", original, "AC-03", pin]
    for bad in ([], keep, keep * 2, [*keep, "--keep-earlier", other, "AC-01", pin],
                [*keep, *rest[:-1], "0" * 64], [*keep, *rest, "--inspect-conflicts"]):
        with pytest.raises(SystemExit):
            main([*args, *bad])
        captured = capsys.readouterr()
        assert not captured.out and "Private " not in captured.err
    approved = [*args, *keep, *rest]
    assert main(approved) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["preview_sha256"] != pin
    assert [r["source"] for r in preview["checks"]] == ["Earlier", "Earlier", "Updated"]
    assert all(r["retained_after_conflict"] for r in preview["checks"][:2])
    target = tmp_path / "combined.zip"
    command = [*approved, "--sheet-zip", preview["preview_sha256"], "--output", str(target)]
    assert main(command) == 0
    combined = WorksheetArchive.read(target.read_bytes(), returns_only=True)
    assert combined.sheets == (read_sheet(earlier), revised.sheets[1])
    assert path.read_bytes() == revised.return_zip()
    assert all(store.load(k) == s for k, s in states.items())
    changed = revised.sheets[0]
    edit = changed.checks[0].observation.model_copy(update={"result": "Another replacement"})
    path.write_bytes(WorksheetArchive(
        sheets=(changed.with_observation(0, edit), revised.sheets[1]),
    ).return_zip())
    with pytest.raises(SystemExit):
        main(approved)


def decision_report(state, result):
    from tests.storage.test_ci_queue import cited_run

    return cited_run(state, "https://ci.example.org/private-job", result)


def test_closed_assignment_compares_rerun_separately_from_the_return(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    state, issued, returned = closed_assignment(store, with_ci=True)
    key = state.review.review_id
    original = decision_report(state, "passed")
    proposed = decision_report(state, "failed")
    # The response and the linked decision agree. Only the CI report calls for a recheck.
    returned = returned.replace(b"Observed a missing header", b"Private original result")
    args = ["handoff", key, "--storage-dir", str(store.directory), "--reviewer", "QA"]
    for option, payload in (
        ("--track-worksheets", issued), ("--received", returned),
        ("--manifest", original), ("--compare-rerun", proposed),
    ):
        path = tmp_path / option[2:]
        path.write_bytes(payload)
        args.extend([option, str(path)])
    assert main(args) == 0
    text = capsys.readouterr().out
    assert not any(s in text for s in ("Private", "private_shared", "private-job", "local-run"))
    report = json.loads(text)
    row, = report["checks"]
    assert row["response"] == "Observation supplied" and row["current"] == "Review closed"
    assert not row["observation_review"]["different_fields"]
    assert row["rerun"]["action"] == "Revisit recorded acceptance"
    assert "Conflicting outcomes" in row["rerun"]["signals"]
    match, = report["reruns"]["matches"]
    assert match["report"]["proposed_sha256"] == sha256(proposed).hexdigest()
    assert match["report"]["checks"][0]["failed"] == [1]
    for bad in (args[:-2], args[:-4] + args[-2:], args + args[-2:], args[:5] + args[-2:]):
        with pytest.raises(SystemExit):
            main(bad)
    (tmp_path / "manifest").write_bytes(proposed)
    with pytest.raises(SystemExit):
        main(args)
    assert store.load(key) == state


def test_issued_order_links_reruns_even_when_a_shared_job_has_no_second_proposal():
    from scopeproof_core.verification.assignment_progress import assignment_progress
    from tests.storage.test_shared_issues import split_reviews
    from tests.verification.test_worksheet_ci import offline_shared_jobs

    states = split_reviews()
    _, (first, previous, current), proposed, _ = offline_shared_jobs()
    plan = sheet_plan(
        states, "QA", [("a", "AC-02"), ("b", "AC-01")],
        manifests={"a": [first], "b": [previous, current]},
    )
    issued = plan.archive(plan.preview_sha256)
    files = [filled_sheet(row.sheet.export()) for row in reversed(plan.sheets)]
    reports = dict(manifests=[current, first, previous], reruns=[proposed])
    progress = assignment_progress(states, "QA", issued, files, **reports)
    a, b = progress.checks
    assert a.files == (2,) and b.files == (1,)
    assert a.rerun.sheet_number == 1 and a.rerun.file_number is None
    assert "No proposed report" in a.rerun.signals
    assert "Opposing results across builds" in a.rerun.signals
    assert b.rerun.sheet_number == 2 and b.rerun.file_number == 1
    assert "Failure" in b.rerun.signals
    assert b.current == "Restore CI inputs" and progress.reruns.shared_sources
    stale = {**states, "b": states["a"]}
    old = assignment_progress(stale, "QA", issued, [], **reports).checks[1]
    assert old.current == "Different review context" and old.response == "Missing"
    assert old.rerun.action == "Historical assignment"
    assert old.decision is None and old.observation_review is None
    with pytest.raises(ValueError, match="original reviewer"):
        assignment_progress(states, "Other", issued, files, **reports)


def test_compare_progress_from_the_same_assignment_by_check_not_by_file_order(tmp_path, capsys):
    from scopeproof_core.verification.assignment_progress import assignment_progress

    store = JsonReviewStore(tmp_path / "reviews")
    states, plan, issued, first = progress_inputs(store)
    earlier, _ = saved_pair(JsonReviewStore(tmp_path / "old"))
    before_decision = {**states, earlier.review.review_id: earlier}
    other = filled_sheet(plan.sheets[1].sheet.export())
    previous = assignment_progress(before_decision, "QA", issued, [first, other])
    history = tmp_path / "earlier.json"
    history.write_text(previous.model_dump_json())
    archive = tmp_path / "issued.zip"
    archive.write_bytes(issued)
    paths = [tmp_path / str(n) for n in (1, 2)]
    paths[0].write_bytes(other)
    paths[1].write_bytes(first)
    args = [
        "handoff", *reversed(states), "--storage-dir", str(store.directory), "--reviewer", "QA",
        "--track-worksheets", str(archive), "--compare-progress", str(history),
    ]
    current = [*args, "--received", str(paths[0]), "--received", str(paths[1])]
    assert main(current) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["changed_records"] == [next(iter(states))]
    assert result["unchanged"] == 2
    decision, = result["changes"]
    assert decision["criterion_id"] == "AC-03"
    assert decision["previous"]["decision"] is None
    assert decision["current"]["decision"] == "accepted"
    assert "Saved decision changed" in decision["reasons"]
    assert main([*args, "--received", str(paths[1])]) == 0
    output = capsys.readouterr().out
    assert all(t not in output for t in ("Private", "Observed", "local-run-15"))
    missing, = [c for c in json.loads(output)["changes"] if c["current"]["response"] == "Missing"]
    assert "Return no longer supplied" in missing["reasons"]
    doc = json.loads(previous.model_dump_json())
    for suspect in (
        dict(doc, issued_sha256="0" * 64),
        dict(doc, checks=doc["checks"][:-1]),
        dict(doc, checks=doc["checks"] + doc["checks"][:1]),
        dict(doc, checks=[dict(doc["checks"][0], response="private"), *doc["checks"][1:]]),
    ):
        history.write_text(json.dumps(suspect))
        with pytest.raises(SystemExit):
            main(args)
        result = capsys.readouterr()
        assert not result.out and "private" not in result.err
    history.write_text('{"format":"private",' + previous.model_dump_json()[1:])
    with pytest.raises(SystemExit):
        main(args)
    for key, state in states.items():
        assert store.load(key) == state


def test_changed_or_missing_proposal_cannot_be_mistaken_for_a_resolved_conflict(tmp_path):
    from scopeproof_core.verification.assignment_changes import compare_progress
    from scopeproof_core.verification.assignment_progress import assignment_progress

    state, issued, returned = closed_assignment(JsonReviewStore(tmp_path), with_ci=True)
    sources = {state.review.review_id: state}
    args = sources, "QA", issued, [returned]
    original, failure = decision_report(state, "passed"), decision_report(state, "failed")
    earlier = assignment_progress(*args, manifests=[original], reruns=[failure])
    raw = earlier.model_dump_json().encode()
    current = assignment_progress(*args, manifests=[original], reruns=[failure + b"\n"])
    updated, = compare_progress(current, raw).changes
    assert "Proposed report changed" in updated.reasons
    assert updated.previous.decision == updated.current.decision
    omitted, = compare_progress(assignment_progress(*args), raw).changes
    assert "CI comparison no longer supplied" in omitted.reasons
    assert not compare_progress(earlier, raw).changes
    assert not any(t in raw for t in (b"private_shared", b"Private original", b"private-job"))


def split_progress(store):
    from tests.verification.test_sheet_pack import split_requirements

    records = split_requirements(store)
    plan = sheet_plan(
        records, "QA", [], reassessments=[("baseline", "split")],
        recheck_links=[("split", "AC-01", "AC-03"), ("split", "AC-01", "AC-04")],
    )
    issued = plan.archive(plan.preview_sha256)
    first = json.loads(filled_sheet(plan.sheets[0].sheet.export()))
    first["checks"].pop()
    records["split"] = append_resolution(records["split"], ResolutionEvent(
        criterion_id="AC-03", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Private new rationale", reviewer="Second reviewer",
    ))
    store.save(records["split"])
    return records, plan, issued, json.dumps(first).encode()


def test_trace_a_split_decision_across_returns_without_reviving_the_plan(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "records")
    states, plan, issued, response = split_progress(store)
    receipt = plan.model_dump_json().encode()
    with pytest.raises(ValueError, match="unchanged saved reviews"):
        compare_sheet_plan(states, "QA", receipt, [response])
    sources = [tmp_path / f"input{i}" for i in range(3)]
    for path, payload in zip(sources, (issued, response, receipt), strict=True):
        path.write_bytes(payload)
    archive, answer, reference = map(str, sources)
    args = ["handoff", "split", "baseline", "--storage-dir", str(store.directory),
            "--reviewer", "QA", "--track-worksheets", archive, "--trace-reassessment", reference]
    assert main([*args, "--received", answer]) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in (
        "Private reviewer", "Private new rationale", "Second reviewer", "Invoice totals",
        "Observed a missing header", "Private author", "sales tax",
    ))
    report = json.loads(raw)
    trace = report["reassessment"]
    assert trace["plan_sha256"] == plan.preview_sha256
    group, = trace["decisions"]
    assert group["baseline"] == "baseline" and group["target"] == "split"
    assert group["criterion_id"] == "AC-01" and group["decision"] == "accepted_exception"
    assert group["targets"] == {"AC-03": "Reviewer link", "AC-04": "Reviewer link"}
    first, second = report["checks"]
    assert first["decision"] == "accepted_exception" and first["response"] == "Observation supplied"
    assert second["decision"] is None and second["response"] == "Missing"
    prior = tmp_path / "before.json"
    prior.write_text(raw)
    assert main([*args, "--compare-progress", str(prior)]) == 0
    delta, = json.loads(capsys.readouterr().out)["changes"]
    assert delta["criterion_id"] == "AC-03" and delta["current"]["response"] == "Missing"
    assert all(store.load(key) == state for key, state in states.items())


def test_trace_rejects_a_different_assignment_changed_baseline_or_stale_definition(tmp_path):
    from scopeproof_core.verification.assignment_progress import assignment_progress

    store = JsonReviewStore(tmp_path)
    states, plan, issued, response = split_progress(store)
    raw = plan.model_dump_json().encode()
    current = sheet_plan(states, "QA", [("split", "AC-04")])
    other = current.archive(current.preview_sha256)
    edited = raw.replace(b'"baseline_id":"AC-01"', b'"baseline_id":"AC-99"')
    assert edited != raw
    for sources, data, receipt in (
        (states, issued, edited), (states, other, raw),
        ({"split": states["split"]}, issued, raw),
        (dict(states, split=store.load("changed")), issued, raw),
    ):
        with pytest.raises(ValueError):
            assignment_progress(sources, "QA", data, [response], reassessment_plan=receipt)
    states["baseline"].review.tool_version = states["baseline"].bundle.review.tool_version = "new"
    with pytest.raises(ValueError):
        assignment_progress(states, "QA", issued, [response], reassessment_plan=raw)


def test_trace_distinguishes_unassigned_decisions_and_moved_or_reused_ids(tmp_path):
    from scopeproof_core.verification.assignment_changes import compare_progress
    from scopeproof_core.verification.assignment_progress import assignment_progress
    from tests.verification.test_sheet_pack import moved_requirement, reassessment_builds

    store = JsonReviewStore(tmp_path)
    states, ids, _ = reassessment_builds(store)
    records = dict(zip(ids, states, strict=True))
    a, b, c, d = ids
    plan = sheet_plan(
        records, "QA", [(b, "AC-02"), (d, "AC-01")], reassessments=[(a, b), (c, d)],
    )
    issued = plan.archive(plan.preview_sha256)
    result = assignment_progress(
        records, "QA", issued, [], reassessment_plan=plan.model_dump_json().encode(),
    )
    rows = {(r.target, r.criterion_id): r.targets for r in result.reassessment.decisions}
    assert rows[b, "AC-01"] == {} and rows[b, "AC-02"] == {"AC-02": "Same ID"}
    assert rows[d, "AC-01"] == {"AC-01": "Reused ID"}
    without = assignment_progress(records, "QA", issued, [])
    with pytest.raises(ValueError):
        compare_progress(result, without.model_dump_json().encode())
    pair = moved_requirement(JsonReviewStore(tmp_path / "another"))
    plan = sheet_plan(
        pair, "QA", [("changed", "AC-02")], reassessments=[("baseline", "changed")],
    )
    result = assignment_progress(
        pair, "QA", plan.archive(plan.preview_sha256), [],
        reassessment_plan=plan.model_dump_json().encode(),
    )
    lead, = result.reassessment.decisions
    assert lead.targets == {"AC-02": "Same wording"}


def test_trace_retains_moved_wording_when_both_ids_were_decided(tmp_path):
    from scopeproof_core.verification.assignment_progress import assignment_progress
    from tests.storage.test_requirement_trace import trace_selection

    store = JsonReviewStore(tmp_path)
    _, baseline, target, _ = trace_selection(store, current_decision=None, swap=True)
    baseline = append_resolution(baseline, ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED,
        comment="Separate decision", reviewer="Private reviewer",
    ))
    store.save(baseline)
    states = {"baseline": baseline, "changed": target}
    plan = sheet_plan(
        states, "QA", [("changed", "AC-02")], reassessments=[("baseline", "changed")],
    )
    result = assignment_progress(
        states, "QA", plan.archive(plan.preview_sha256), [],
        reassessment_plan=plan.model_dump_json().encode(),
    )
    links = {r.criterion_id: r.targets for r in result.reassessment.decisions}
    assert links == {"AC-01": {"AC-02": "Same wording"}, "AC-02": {"AC-02": "Reused ID"}}
    check, = result.checks
    assert check.criterion_id == "AC-02" and check.decision is None
    assert "Invoice totals" not in result.model_dump_json()
    assert store.load("changed") == target


def test_same_build_conflict_across_two_confirmed_revisions_in_one_assignment():
    from scopeproof_core.schemas.models import ReviewState
    from scopeproof_core.verification.assignment_progress import assignment_progress
    from tests.storage.test_shared_issues import split_reviews
    from tests.verification.test_worksheet_ci import offline_shared_jobs

    states = split_reviews()
    second = states["b"]
    second.review.pr_number = second.bundle.review.pr_number = 1
    states["b"] = ReviewState.model_validate_json(second.model_dump_json())
    _, (first, previous, current), proposed, _ = offline_shared_jobs()

    def same_pr(raw):
        return json.dumps(dict(json.loads(raw), pr_number=1)).encode()

    plan = sheet_plan(
        states, "QA", [("a", "AC-02"), ("b", "AC-01")],
        manifests={"a": [first], "b": [same_pr(previous), same_pr(current)]},
    )
    issued = plan.archive(plan.preview_sha256)
    progress = assignment_progress(
        states, "QA", issued, [], manifests=[same_pr(current), first, same_pr(previous)],
        reruns=[same_pr(proposed)],
    )
    assert all("Opposing results on the same build" in r.rerun.signals for r in progress.checks)
    assert all("Opposing results across builds" not in r.rerun.signals for r in progress.checks)
    group, = progress.reruns.shared_sources
    assert [(u.sheet_number, u.role, u.conflicts) for u in group.uses] == [
        (1, "current", ("AC-02",)), (2, "proposed", ("AC-01",)),
    ]


def revised_responses(store):
    states, plan, issued, first = progress_inputs(store)
    other = filled_sheet(plan.sheets[1].sheet.export())
    data = json.loads(first)
    data["checks"][1]["observation"] = data["checks"][0]["observation"].copy()
    old = json.dumps(data).encode()
    data["checks"][1]["observation"].update(
        result="Private opposite result", limitations="", environment="Another private system",
    )
    new = json.dumps(data).encode()
    return states, issued, old, new, other


def test_compare_return_fields_after_decision_without_recording_either_version(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "saved")
    states, issued, old, new, other = revised_responses(store)
    paths = [tmp_path / str(n) for n in range(4)]
    for path, raw in zip(paths, (issued, old, new, other), strict=True):
        path.write_bytes(raw)
    blank, a, b, c = map(str, paths)
    args = ["handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA",
            "--track-worksheets", blank, "--earlier-response", a, "--earlier-response", c]
    assert main([*args, "--received", c, "--received", b]) == 0
    text = capsys.readouterr().out
    assert not any(s in text for s in ("Private", "private", "missing header", "local-run-15"))
    result = json.loads(text)
    assert result["unchanged"] == 2
    changed, = result["changes"]
    assert changed["criterion_id"] == "AC-03" and changed["decision"] == "accepted"
    assert changed["earlier_files"] == [1] and changed["latest_files"] == [2]
    assert changed["earlier"] == changed["latest"] == "Observation supplied"
    assert changed["changed_fields"] == ["environment", "result"]
    assert changed["cleared_fields"] == ["limitations"] and not changed["added_fields"]
    assert changed["action"] == "Revisit decision"

    assert main([*args, "--received", b]) == 0
    missing, = [r for r in json.loads(capsys.readouterr().out)["changes"]
                if r["latest"] == "Missing"]
    assert not missing["cleared_fields"]
    assert main([*args, "--received", a, "--received", b]) == 0
    repeated = json.loads(capsys.readouterr().out)["changes"][0]
    assert repeated["action"] == "Inspect separately" and not repeated["changed_fields"]
    altered = json.loads(new)
    altered["checks"][1]["question"] += " Private instructions."
    paths[2].write_text(json.dumps(altered))
    assert main([*args, "--received", b]) == 0
    changed = json.loads(capsys.readouterr().out)["changes"][0]
    assert changed["latest"] == "Changed plan" and not changed["changed_fields"]
    for bad in (args, [*args, "--received", b, "--compare-progress", a],
                [*args, "--received", b, "--earlier-response", blank]):
        with pytest.raises(SystemExit):
            main(bad)
        assert not capsys.readouterr().out
    assert all(store.load(k) == s for k, s in states.items())
