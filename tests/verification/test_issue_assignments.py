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


def test_compare_separate_batches_and_dispute_overlaps_before_reissuing(tmp_path, capsys):
    from hashlib import sha256

    store = JsonReviewStore(tmp_path / "saved")
    states, issued, first = partial_issue(store)
    original = tmp_path / "first.zip"
    original.write_bytes(issued)

    def batch(filename, checks, reviewer="QA"):
        plan = sheet_plan(states, reviewer, [("b", cid) for cid in checks])
        file = tmp_path / filename
        file.write_bytes(plan.archive(plan.preview_sha256))
        return file, filled_sheet(plan.sheets[0].sheet.export())

    second, answer = batch("second.zip", ["AC-01"])
    third, _ = batch("third.zip", ["AC-01", "AC-03"])
    other, _ = batch("other.zip", ["AC-03"], "Other")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(first)
    b.write_bytes(answer)
    args = ["handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA",
            "--received", str(b), "--received", str(a), "--issue-assignments"]
    view = [*args, "--track-worksheets", str(original)]
    later = ["--also-issued", str(second)]
    assert main([*view, *later]) == 0
    raw = capsys.readouterr().out
    assert not any(t in raw for t in ("PRIVATE", "second.zip", "Observed a missing"))
    summary = json.loads(raw)
    assert summary["additional_sha256"] == [sha256(second.read_bytes()).hexdigest()]
    a1, b1 = summary["issues"][0]["rules"][1]["checks"]
    assert a1["zip_numbers"] == [1] and b1["zip_numbers"] == [2]
    assert b1["response"] == "Observation supplied" and not b1["can_assign"]
    overlap = [*later, "--also-issued", str(third)]
    assert main([*view, *overlap]) == 0
    issue = json.loads(capsys.readouterr().out)["issues"][0]
    contested = issue["rules"][1]["checks"][1]
    assert contested["zip_numbers"] == [2, 3]
    assert contested["assignment"] == "Overlapping ZIPs" and contested["response"] is None
    assert not contested["can_assign"] and not contested["current"]
    fresh = [*args, "--plan-checks", "--from-assignment", str(original), *later]
    assert main([*fresh, "--choose", "b", "AC-03"]) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    dest = tmp_path / "out.zip"
    for invalid in (
        [*view, *later, *later], [*view, "--also-issued", str(original)],
        [*view, "--also-issued", str(other)], [*view, *later * 10],
        [*fresh, "--choose", "b", "AC-01"],
        [*fresh, "--choose", "b", "AC-03", "--also-issued", str(third)],
        [*fresh[:-2], "--choose", "b", "AC-03", "--sheet-zip", pin, "--output", str(dest)],
    ):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out and not dest.exists()
    assert all(store.load(key) == state for key, state in states.items())


def split_ci_assignments(store):
    from tests.storage.test_ci_queue import cited_run

    states = split_reviews()
    url = "https://ci.example.org/reused"
    original = cited_run(states["a"], url, cid="AC-02")
    second = cited_run(states["b"], "https://ci.example.org/initial")
    proposed = cited_run(states["b"], url, "failed")
    files = []
    for key, cid, raw in (("a", "AC-02", original), ("b", "AC-01", second)):
        plan = sheet_plan(states, "QA", [(key, cid)], manifests={key: [raw]})
        files.append(plan.archive(plan.preview_sha256))
    states["a"] = append_resolution(states["a"], ResolutionEvent(
        criterion_id="AC-02", decision=HumanDecision.ACCEPTED_EXCEPTION,
        comment="PRIVATE reason", reviewer="QA",
    ))
    for state in states.values():
        store.save(state)
    return states, (*files, second, original, proposed)


def split_ci_args(store, states, files, directory):
    args = ["handoff", *states, "--storage-dir", str(store.directory), "--reviewer", "QA",
            "--issue-assignments"]
    flags = ["--track-worksheets", "--also-issued", "--manifest", "--manifest", "--compare-rerun"]
    for i, (flag, raw) in enumerate(zip(flags, files, strict=True)):
        path = directory / f"file-{i}"
        path.write_bytes(raw)
        args.extend((flag, str(path)))
    return args


def test_reconcile_reruns_across_split_issue_assignments(tmp_path, capsys):
    from hashlib import sha256

    store = JsonReviewStore(tmp_path / "saved")
    states, files = split_ci_assignments(store)
    args = split_ci_args(store, states, files, tmp_path)
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(t not in raw for t in ("PRIVATE", "private_shared", "private_job", "https:"))
    report = json.loads(raw)
    a, b = report["issues"][0]["rules"][1]["checks"]
    assert a["decision"] == "accepted_exception"
    assert a["rerun"]["action"] == "Revisit saved decision"
    assert b["rerun"]["file_number"] == 1 and b["rerun"]["sheet_number"] == 2
    assert "Failure" in b["rerun"]["signals"]
    assert all("Opposing results across builds" in r["rerun"]["signals"] for r in (a, b))
    one, two = report["ci_inputs"]
    assert one["zip_number"] == 1 and one["review_id"] == "a"
    assert two["zip_number"] == 2 and two["proposed_sha256"] == sha256(files[-1]).hexdigest()
    assert two["planned_ci"] == [sha256(files[2]).hexdigest()]
    group, = report["shared_sources"]
    assert group["opposing_results"] and {u["role"] for u in group["uses"]} == {
        "current", "proposed",
    }
    overlap = sheet_plan(states, "QA", [("b", "AC-03")])
    duplicate = tmp_path / "overlap.zip"
    duplicate.write_bytes(overlap.archive(overlap.preview_sha256))
    for invalid in (
        args[:-6] + args[-4:], args + args[-2:],
        [*args, "--also-issued", str(duplicate)],
    ):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    assert all(store.load(k) == state for k, state in states.items())


def test_route_same_build_proposal_between_assignments_and_check_the_saved_selection(
    tmp_path, capsys,
):
    from tests.github.test_selected_public_sources import ticket_review
    from tests.storage.test_ci_queue import cited_run
    from tests.verification.test_worksheet_ci import rerun_preview

    store = JsonReviewStore(tmp_path / "reviews")
    states = split_reviews()
    states["twin"] = ticket_review("twin", 1)
    for state in states.values():
        store.save(state)
    original = cited_run(states["a"], "https://ci.example.org/first", cid="AC-02")
    other = cited_run(states["twin"], "https://ci.example.org/second", cid="AC-02")
    proposed = cited_run(states["a"], "https://ci.example.org/next", "failed", cid="AC-02")

    def issue(files):
        plan = sheet_plan(states, "QA", [(k, "AC-02") for k in files], manifests=files)
        return plan.archive(plan.preview_sha256)

    files = {"a": [original], "twin": [other]}
    args = split_ci_args(store, states, (
        issue({"a": [original]}), issue({"twin": [other]}), other, original, proposed,
    ), tmp_path)
    pin = rerun_preview(args, capsys)
    assert main([*args, "--rerun-sheet", "1", "2", pin]) == 0
    first, second = json.loads(capsys.readouterr().out)["ci_inputs"]
    assert first["file_number"] is None and "reviewer_selected" not in first
    assert second["review_id"] == "twin" and second["reviewer_selected"]
    path = tmp_path / "issued.zip"
    path.write_bytes(issue(files))
    single = [*args[:args.index("--issue-assignments")], "--track-worksheets", str(path),
              *args[-6:]]
    pin = rerun_preview(single, capsys)
    chosen = [*single, "--rerun-sheet", "1", "1", pin]
    assert main(chosen) == 0
    progress = json.loads(capsys.readouterr().out)
    assert progress["checks"][0]["rerun"]["reviewer_selected"]
    assert "reviewer_selected" not in progress["checks"][1]["rerun"]
    before = tmp_path / "prior.json"
    before.write_text(json.dumps(progress))
    assert main([*chosen, "--compare-progress", str(before)]) == 0
    assert not json.loads(capsys.readouterr().out)["changes"]
    del progress["checks"][0]["rerun"]["reviewer_selected"]
    before.write_text(json.dumps(progress))
    with pytest.raises(SystemExit):
        main([*chosen, "--compare-progress", str(before)])
    assert not capsys.readouterr().out
    assert all(store.load(k) == s for k, s in states.items())
