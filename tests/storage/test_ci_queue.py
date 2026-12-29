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
