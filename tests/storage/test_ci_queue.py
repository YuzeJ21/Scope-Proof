"""Check supplied reports across PRs without changing a single saved decision."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.schemas.models import normalized_criteria_sha256
from tests.storage.test_review_inbox import accepted_report
from tests.verification.test_return_manifests import planned_returns


def queue_inputs():
    accepted = accepted_report()
    states, _, payloads = planned_returns()
    meta = json.loads(payloads[1])
    meta.update(
        repository=accepted.review.repository, pr_number=accepted.review.pr_number,
        criteria_sha256=normalized_criteria_sha256(accepted.bundle.criteria),
        expected_tests={"AC-01": ["kept_private", "lost_private"], "AC-02": ["second_private"]},
        runs=[dict(
            run_id="first", head_sha=accepted.review.head_sha,
            source_url="https://ci.example.org/first",
            outcomes={
                "kept_private": "passed", "lost_private": "failed", "second_private": "passed",
            },
        )],
    )
    previous = json.dumps(meta).encode()
    meta["expected_tests"]["AC-01"].remove("lost_private")
    result = meta["runs"][0]
    result["run_id"] = "second"
    result["source_url"] = "https://ci.example.org/second"
    del result["outcomes"]["lost_private"]
    result["outcomes"]["second_private"] = "failed"
    meta["runs"].append(dict(
        run_id="parallel", head_sha=accepted.review.head_sha,
        source_url="https://ci.example.org/parallel", outcomes={"kept_private": "skipped"},
    ))
    return [states[1], accepted, states[0]], [json.dumps(meta).encode(), payloads[1], previous]


def saved_comparison(state, inputs):
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    comparison = compare_ci_status(state.bundle, inputs[2], inputs[0])
    return export_ci_continuation(comparison).encode()


def test_use_downloaded_comparison_for_same_inbox_checks_and_refuse_mixed_inputs(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    store = JsonReviewStore(tmp_path / "reviews")
    ids, inputs, command = queue_plan(store, tmp_path)
    args = ["handoff", *ids, "--storage-dir", str(store.directory), "--triage-ci"]
    pair = tmp_path / "comparison.json"
    # The wrapper may exceed one MiB. Each individual manifest must still fit.
    inputs[0] += b" " * (800 * 1024)
    (tmp_path / "source0.json").write_bytes(inputs[0])
    assert main([*args, *command[-9:]]) == 0
    expected = capsys.readouterr().out
    pair.write_bytes(saved_comparison(store.load(ids[1]), inputs))
    assert pair.stat().st_size > 1024 * 1024
    packed = ["--plan-ci", ids[1], str(pair), *command[-6:-3]]
    assert main([*args, *packed]) == 0
    assert capsys.readouterr().out == expected
    for invalid in ([*packed, *command[-3:]], ["--plan-ci", ids[0], str(pair)]):
        with pytest.raises(SystemExit):
            main([*args, *invalid])
        assert not capsys.readouterr().out
    data = json.loads(pair.read_bytes())
    data["review"]["criteria_revision_number"] = 99
    pair.write_text(json.dumps(data))
    with pytest.raises(SystemExit):
        main([*args, *packed])
    assert "private" not in capsys.readouterr().err


def queue_plan(store, tmp_path):
    states, inputs = queue_inputs()
    ids = [s.review.review_id for s in states]
    for state in states:
        store.save(state)
    args = [
        "handoff", *ids, "--storage-dir", str(store.directory), "--plan-checks", "--from-ci",
        "--reviewer", "Local reviewer",
    ]
    for index, key in ((2, ids[1]), (1, ids[0]), (0, ids[1])):
        path = tmp_path / f"source{index}.json"
        path.write_bytes(inputs[index])
        args.extend(["--plan-ci", key, str(path)])
    return ids, inputs, args


def test_plan_only_eligible_ci_followups(tmp_path, capsys):
    from hashlib import sha256
    from zipfile import ZipFile

    from scopeproof_core.storage.json_store import JsonReviewStore
    from scopeproof_core.verification.session import read_sheet

    store = JsonReviewStore(tmp_path / "reviews")
    ids, inputs, args = queue_plan(store, tmp_path)
    assert main(args) == 0
    plan = json.loads(capsys.readouterr().out)
    issued, = plan["sheets"]
    assert issued["review_id"] == ids[0] and issued["criteria"] == ["AC-01"]
    for excluded in ids[1:]:
        with pytest.raises(SystemExit):
            main([*args, "--choose", excluded, "AC-01"])
    output = tmp_path / "followups.zip"
    command = [*args, "--sheet-zip", plan["preview_sha256"], "--output", str(output)]
    assert main(command) == 0
    with ZipFile(output) as archive:
        name, = archive.namelist()
        sheet = read_sheet(archive.read(name))
    assert sheet.context.review_id == ids[0]
    assert sheet.planned_ci == (sha256(inputs[1]).hexdigest(),)
    assert all(not any(row.observation.model_dump().values()) for row in sheet.checks)
    assert store.load(ids[1]).review.final_acceptance


def test_batch_ci_priority_missing_review_and_redacted_output(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    store = JsonReviewStore(tmp_path / "reviews")
    states, inputs = queue_inputs()
    records = {p: p.read_bytes() for p in (store.save(state) for state in states)}
    first, accepted, uncovered = [s.review.review_id for s in states]
    args = ["handoff", first, accepted, uncovered, "--storage-dir", str(store.directory),
            "--triage-ci"]
    for index, key in ((2, accepted), (1, first), (0, accepted)):
        path = tmp_path / f"{index}.json"
        path.write_bytes(inputs[index])
        args.extend(["--plan-ci", key, str(path)])
    assert main(args) == 0
    raw = capsys.readouterr().out
    for secret in ("lost_private", "second_private", "ci.example", "Constructed reviewer",
                   "private_other_test", "acceptance decision rationale"):
        assert secret not in raw
    queue = json.loads(raw)
    assert queue["without_reports"] == [uncovered]
    rows = queue["items"]
    assert rows[0]["review_id"] == accepted and rows[0]["action"] == "Revisit acceptance"
    checks = {r["criterion_id"]: r for r in rows if r["review_id"] == accepted}
    assert checks["AC-01"]["reported"] == "passed"
    assert "Mapping removed" in checks["AC-01"]["reasons"]
    assert "Skipped in another report" in checks["AC-01"]["reasons"]
    assert checks["AC-01"]["test_positions"] == [1]
    assert "Conflicting reports" in checks["AC-02"]["reasons"]
    assert any(r["review_id"] == first and "Failed" in r["reasons"] for r in rows)
    path.write_bytes(inputs[1])
    with pytest.raises(SystemExit):
        main(args)
    captured = capsys.readouterr()
    assert not captured.out and "private_other_test" not in captured.err
    assert all(p.read_bytes() == data for p, data in records.items())


def cited_run(state, url, outcome="passed", *, test="private_shared", cid="AC-01"):
    review = state.review
    return json.dumps(dict(
        schema_version="criterion-ci-status-v1",
        repository=review.repository, pr_number=review.pr_number,
        criteria_sha256=normalized_criteria_sha256(state.bundle.criteria),
        expected_tests={cid: [test]},
        runs=[dict(run_id="private_job", head_sha=review.head_sha, source_url=url,
                   outcomes={test: outcome})],
    )).encode()


def cited_jobs():
    from tests.storage.test_shared_issues import split_reviews

    records = split_reviews()
    root = "https://github.com/constructed/export/actions/runs/77/"
    first = cited_run(records["a"], root + "attempts/1/job/42#step:2")
    other = cited_run(records["b"], root + "job/42", "failed", cid="AC-02")
    sibling = cited_run(records["a"], root + "job/43")
    return records, first, other, sibling


def test_shared_job_keeps_previous_references_and_opposing_results_private(tmp_path, capsys):
    from scopeproof_core.storage.ci_queue import ci_queue
    from scopeproof_core.storage.json_store import JsonReviewStore

    records, first, other, sibling = cited_jobs()
    store = JsonReviewStore(tmp_path)
    for state in records.values():
        store.save(state)
    args = ["handoff", *records, "--storage-dir", str(tmp_path), "--triage-ci"]
    for n, (rid, payload) in enumerate([("a", first), ("a", sibling), ("b", other)]):
        path = tmp_path / f"{n}.json"
        path.write_bytes(payload)
        args.extend(["--plan-ci", rid, str(path)])
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in ("private_", "github.com", "job/42", "PRIVATE"))
    queue = json.loads(raw)
    group, = queue["shared_sources"]
    assert group["kind"] == "Actions job" and group["opposing_results"]
    assert not group["different_heads"]
    assert [(u["review_id"], u["role"], u["report_row"], u["criterion_ids"])
            for u in group["uses"]] == [
        ("a", "previous", 1, ["AC-01"]), ("b", "current", 1, ["AC-02"]),
    ]
    flagged = [i for i in queue["items"] if "Opposing results across builds" in i["reasons"]]
    assert {(i["review_id"], i["criterion_id"], i["reported"]) for i in flagged} == {
        ("a", "AC-01", "passed"), ("b", "AC-02", "failed"),
    }
    assert all(not i["worksheet_eligible"] for i in flagged)
    assert queue["without_reports"] == ["c"]
    assert "shared_sources" not in ci_queue(records, {"a": [sibling], "b": [other]}).model_dump()
    assert all(store.load(k) == v for k, v in records.items())


def test_same_link_across_heads_but_not_duplicate_reviews_or_unrelated_tests(tmp_path):
    from scopeproof_core.storage.ci_queue import ci_queue
    from scopeproof_core.storage.json_store import JsonReviewStore
    from tests.github.test_selected_public_sources import ticket_review
    from tests.verification.test_reassessment import saved_builds

    url = "https://ci.example.org/private_run"
    states = {k: ticket_review(k, 1) for k in ("a", "b")}
    reports = {k: [cited_run(s, url)] for k, s in states.items()}
    assert not ci_queue(states, reports).shared_sources
    old, new = saved_builds(JsonReviewStore(tmp_path))
    states = {s.review.review_id: s for s in (old, new)}
    reports = {
        old.review.review_id: [cited_run(old, url)],
        new.review.review_id: [cited_run(new, url, "failed", test="unrelated")],
    }
    queue = ci_queue(states, reports)
    group, = queue.shared_sources
    assert group.kind == "source link" and group.different_heads and not group.opposing_results
    assert any(i.review_id == old.review.review_id and i.criterion_id == "AC-01"
               and "Different commits cited" in i.reasons for i in queue.items)


def same_build_reports():
    from tests.github.test_selected_public_sources import ticket_review

    records = {k: ticket_review(k, 1) for k in ("a", "b")}
    root = f"https://github.com/{records['a'].review.repository}/actions/runs/77/"
    first = cited_run(records["a"], root + "attempts/1/job/42#step:3")
    other = cited_run(records["b"], root + "job/42", "failed", cid="AC-02")
    return records, first, other


def test_same_job_disagreement_within_one_build_reopens_only_affected_checks():
    from scopeproof_core.storage.ci_queue import CIQueue, ci_queue
    from tests.github.test_selected_public_sources import ticket_review

    states, first, other = same_build_reports()
    warnings = "Opposing results on the same build"
    files = {"a": [first], "b": [other]}
    report = ci_queue(states, files)
    group, = report.shared_sources
    assert group.opposing_results and not group.across_builds and not group.different_heads
    assert [(u.review_id, u.same_build_opposed_criteria) for u in group.uses] == [
        ("a", ("AC-01",)), ("b", ("AC-02",)),
    ]
    assert CIQueue.model_validate_json(report.model_dump_json()) == report
    assert not any(s in report.model_dump_json() for s in ("private_", "github.com", "PRIVATE"))
    assert {(i.review_id, i.criterion_id, i.reported) for i in report.items
            if warnings in i.reasons} == {("a", "AC-01", "passed"), ("b", "AC-02", "failed")}
    assert report.items[0].action == "Recheck decision"
    assert not any("across builds" in reason for i in report.items for reason in i.reasons)
    for independent in (
        other.replace(b"job/42", b"job/43"), other.replace(b"failed", b"skipped"),
        other.replace(b"private_shared", b"another"), other.replace(b"failed", b"passed"),
    ):
        assert not ci_queue(states, dict(files, b=[independent])).shared_sources
    assert not ci_queue(states, {"a": [first, other]}).shared_sources

    # A second PR sharing the citation must not relabel a disagreement on the first PR.
    states["c"] = ticket_review("c", 2)
    url = json.loads(other)["runs"][0]["source_url"]
    files["c"] = [cited_run(states["c"], url, test="unrelated")]
    mixed = ci_queue(states, files)
    assert mixed.shared_sources[0].across_builds
    assert {i.review_id for i in mixed.items if warnings in i.reasons} == {"a", "b"}
    assert not any("Opposing results across builds" in i.reasons for i in mixed.items)
    files["c"] = [cited_run(states["c"], url, "failed")]
    both = ci_queue(states, files)
    assert {i.review_id for i in both.items if "Opposing results across builds" in i.reasons} == {
        "a", "c",
    }
    assert {i.review_id for i in both.items if warnings in i.reasons} == {"a", "b"}
