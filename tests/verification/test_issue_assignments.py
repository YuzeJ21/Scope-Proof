"""Find work outside an issued ZIP without extending decisions to other PRs."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.assignment_progress import assignment_progress
from scopeproof_core.verification.sheet_pack import restore_sheet_plan, sheet_plan
from tests.storage.test_shared_issues import split_reviews
from tests.verification.test_session import filled_sheet


def partial_issue(store):
    states = split_reviews()
    plan = sheet_plan(states, "QA", [("a", "AC-02")])
    issued = plan.archive(plan.preview_sha256)
    answer = filled_sheet(plan.sheets[0].sheet.export())
    states["a"] = append_resolution(states["a"], ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="Private new reason", reviewer="QA",
    ))
    for s in states.values():
        store.save(s)
    return states, issued, answer


def test_closed_assignment_exposes_unassigned_issue_checks_and_plans_just_one(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    states, issued, response = partial_issue(store)
    assert not assignment_progress(states, "QA", issued, [response]).resumable()
    original, reply = tmp_path / "issued.zip", tmp_path / "return.json"
    original.write_bytes(issued)
    reply.write_bytes(response)
    args = ["handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA",
            "--issue-assignments", "--received", str(reply)]
    assert main([*args, "--track-worksheets", str(original)]) == 0
    text = capsys.readouterr().out
    assert not any(s in text for s in (
        "Private new reason", "PRIVATE", "Observed a missing", "https://",
        *(c.text for s in states.values() for c in s.bundle.criteria),
    ))
    report = json.loads(text)
    assert report["excluded"] == ["c"]
    issue, = report["issues"]
    assert issue["issue_number"] == 12
    repeated, moved, absent = issue["rules"]
    assert repeated["definitions_differ"] and repeated["decisions_differ"]
    assert absent["missing_verbatim"] == ["b"]
    closed, peer = moved["checks"]
    assert closed["response"] == "Observation supplied"
    assert closed["decision"] == "accepted_exception" and not closed["can_assign"]
    assert peer["review_id"] == "b" and peer["criterion_id"] == "AC-01"
    assert peer["assignment"] == "Not in ZIP" and peer["can_assign"]
    assert peer["response"] is None and peer["decision"] is None

    plan_args = [*args, "--plan-checks", "--from-assignment", str(original)]
    for bad in ([], ["--choose", "c", "AC-02"], ["--choose", "a", "AC-02"],
                ["--choose", "b", "AC-02"], ["--resume-unfinished"]):
        with pytest.raises(SystemExit):
            main([*plan_args, *bad])
        assert not capsys.readouterr().out
    plan_args.extend(["--choose", "b", "AC-01"])
    assert main(plan_args) == 0
    plan = restore_sheet_plan(states, "QA", capsys.readouterr().out.encode())
    entry, = plan.sheets
    assert entry.review_id == "b" and entry.criteria == ("AC-01",)
    assert entry.sheet.context.pr_number == 2 and not entry.sheet.planned_ci
    assert "Observed a missing" not in entry.sheet.export()
    output = tmp_path / "next.zip"
    export = [*plan_args, "--sheet-zip", plan.preview_sha256, "--output", str(output)]
    reply.write_bytes(response + b"\n")
    with pytest.raises(SystemExit):
        main(export)
    assert not output.exists()
    reply.write_bytes(response)
    assert main(export) == 0
    assert output.read_bytes() == plan.archive(plan.preview_sha256)
    assert all(store.load(k) == v for k, v in states.items())


def test_unrequested_return_and_revised_build_need_separate_inspection(tmp_path):
    from scopeproof_core.verification.issue_assignments import issue_assignments, plan_unassigned

    store = JsonReviewStore(tmp_path)
    states, issued, _ = partial_issue(store)
    separate = sheet_plan(states, "QA", [("b", "AC-01")])
    unexpected = filled_sheet(separate.sheets[0].sheet.export())
    progress = assignment_progress(states, "QA", issued, [unexpected])
    snapshot = issue_assignments(states, progress)
    issue, = snapshot.issues
    peer = issue.rules[1].checks[1]
    assert peer.assignment == "Unrequested return" and not peer.can_assign
    with pytest.raises(ValueError):
        plan_unassigned(states, "QA", issued, [unexpected], [("b", "AC-01")])
    with pytest.raises(ValueError):
        plan_unassigned(states, "Other", issued, [], [("b", "AC-01")])

    earlier = separate.archive(separate.preview_sha256)
    states["b"] = split_reviews(rewrite=True)["b"]
    changed = issue_assignments(states, assignment_progress(states, "QA", earlier, []))
    item = changed.issues[0].rules[1].checks[1]
    assert item.assignment == "Other context" and not item.can_assign
    assert item.response is None
    with pytest.raises(ValueError):
        plan_unassigned(states, "QA", earlier, [], [("b", "AC-01")])


@pytest.mark.parametrize("closed", [False, True])
def test_edited_definition_cannot_rejoin_a_decided_check(tmp_path, closed):
    from hashlib import sha256

    from scopeproof_core.verification.issue_assignments import issue_assignments
    from scopeproof_core.verification.session import read_sheet, review_session
    from scopeproof_core.verification.worksheet_archive import WorksheetArchive, worksheet_zip
    from tests.verification.test_assignment_progress import closed_assignment

    store = JsonReviewStore(tmp_path)
    if closed:
        state, issued, _ = closed_assignment(store)
        states = {state.review.review_id: state}
    else:
        states, issued, _ = partial_issue(store)
        state = states["a"]
    sheet, = WorksheetArchive.read(issued, issued_only=True).sheets
    for change in ({"requirement": "Different condition."}, {
        "required_level": "E4" if sheet.checks[0].required_level.value != "E4" else "E1",
    }):
        obj = json.loads(sheet.export())
        obj["checks"][0].update(change)
        raw = read_sheet(json.dumps(obj).encode()).export().encode()
        filename = f"checks-01-pr-{sheet.context.pr_number}-{sha256(raw).hexdigest()[:12]}.json"
        edited = worksheet_zip([(filename, raw)])
        result = assignment_progress(states, "QA", edited, [filled_sheet(raw)])
        row, = result.checks
        assert row.current == "Context changed" and row.observation_review is None
        if not closed:
            assert review_session(state.bundle, "QA", raw).checks[0].status == "Context changed"
            report = issue_assignments(states, result)
            check = report.issues[0].rules[1].checks[0]
            assert check.assignment == "Other context" and check.response is None
            assert not report.available()
