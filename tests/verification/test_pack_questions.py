"""A reviewer-selected question belongs to one worksheet and one exact private plan."""

import json
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import read_sheet
from scopeproof_core.verification.sheet_pack import compare_sheet_plan
from tests.verification.test_session import filled_sheet
from tests.verification.test_session_ideas import fixture_reply
from tests.verification.test_sheet_pack import reassessment_builds


def scenario_pack(store):
    from tests.verification.test_session_replan import scenario_build

    sources = {}
    for name, head in (("build-one", "a"), ("build-two", "b")):
        state = scenario_build(head * 40)
        state.review.review_id = state.bundle.review.review_id = name
        store.save(state)
        sources[name] = state
    a, b = sources
    args = [
        "handoff", a, b, "--storage-dir", str(store.directory), "--plan-checks",
        "--reviewer", "QA", "--choose", a, "AC-01", "--choose", b, "AC-01",
    ]
    return sources, args


def test_pack_scenarios_follow_the_selected_sheet_and_missing_return(tmp_path, capsys):
    from scopeproof_core.verification.sheet_pack import restore_sheet_plan

    store = JsonReviewStore(tmp_path / "reviews")
    sources, args = scenario_pack(store)
    first, second = sources
    assert main(args) == 0
    base = json.loads(capsys.readouterr().out)
    assert main([*args, "--preview-scenarios", first]) == 0
    menu = json.loads(capsys.readouterr().out)
    assert [o["key"] for o in menu["options"]] == ["AC-01.1", "AC-01.2", "AC-01.3"]
    assert "Count 11" in menu["options"][0]["guide"]["cases"][-1]
    pin = menu["preview_sha256"]
    for bad in ([*args, "--scenario", second, "AC-01.1", pin],
                [*args, "--scenario", first, "AC-01.4", pin],
                [*args, *(["--scenario", first, "AC-01.1", pin] * 2)],
                [*args[:-3], "--scenario", first, "AC-01.1", pin]):
        with pytest.raises(SystemExit):
            main(bad)
    capsys.readouterr()
    selected = [*args, "--scenario", first, "AC-01.2", pin,
                "--scenario", first, "AC-01.1", pin]
    assert main(selected) == 0
    receipt = capsys.readouterr().out
    plan = json.loads(receipt)
    assert "Count 11" not in receipt and "Never resend" not in receipt
    assert plan["sheets"][0]["scenarios"] == ["AC-01.1", "AC-01.2"]
    assert plan["sheets"][1] == base["sheets"][1]
    current = restore_sheet_plan(sources, "QA", receipt.encode())
    with pytest.raises(ValueError):
        current.archive(base["preview_sha256"])
    with pytest.raises(ValueError):
        restore_sheet_plan(sources, "QA", receipt.replace("AC-01.2", "AC-01.3").encode())
    with ZipFile(BytesIO(current.archive(current.preview_sha256))) as archive:
        one, two = (archive.read(n) for n in archive.namelist())
    check, = read_sheet(one).checks
    assert [s.focus for s in check.scenarios] == ["boundary", "prohibition"]
    assert not any(check.observation.model_dump().values())
    assert not read_sheet(two).checks[0].scenarios
    reissue = compare_sheet_plan(sources, "QA", receipt.encode(), [filled_sheet(two.decode())])
    with ZipFile(BytesIO(reissue.missing_archive(reissue.preview_sha256))) as missing:
        name, = missing.namelist()
        assert missing.read(name) == one


def test_question_context_includes_other_ci_files_and_retains_recovery_guidance():
    from scopeproof_core.verification.sheet_pack import restore_sheet_plan, sheet_plan
    from tests.verification.test_return_manifests import planned_returns

    states, _, inputs = planned_returns()
    sources = {s.review.review_id: s for s in states}
    first, other = sources
    checks = [(first, "AC-03"), (other, "AC-01")]
    reports = {first: [inputs[2], inputs[0]], other: [inputs[1]]}
    plan = sheet_plan(sources, "Fixture QA", checks, manifests=reports)
    request = plan.idea_request(first)
    assert "category_filter" not in request.prompt()
    assert "private_other_test" not in request.prompt()
    reply = json.dumps({
        "context": request.context, "suggestions": [
            {"check": 1, "quote": request.requirements[0], "focus": "empty"},
        ],
    })
    selected = {first: (reply, ["AC-03"])}
    improved = plan.with_questions(sources, "Fixture QA", selected)
    assert improved.sheets[0].recovery == plan.sheets[0].recovery
    assert improved.sheets[0].planned_ci == plan.sheets[0].planned_ci
    assert improved.sheets[1].sha256 == plan.sheets[1].sha256
    receipt = json.loads(improved.model_dump_json())
    receipt["sheets"][0]["questions"][0]["sentence"] = 999
    with pytest.raises(ValueError, match="original worksheet plan"):
        restore_sheet_plan(sources, "Fixture QA", json.dumps(receipt).encode())
    reports[other] = [inputs[1] + b" "]
    changed = sheet_plan(sources, "Fixture QA", checks, manifests=reports)
    with pytest.raises(ValueError, match="different session"):
        changed.with_questions(sources, "Fixture QA", selected)


def test_target_questions_are_redacted_pinned_and_reissued_without_replaying_the_reply(
    tmp_path, capsys,
):
    store = JsonReviewStore(tmp_path / "reviews")
    states, ids, args = reassessment_builds(store)
    baseline, first, _, other = ids
    before = {p: p.read_bytes() for p in store.directory.glob("*.json")}
    assert main([*args, "--idea-request", first]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"requirements", "context"}
    assert request["requirements"] == [c.text for c in states[1].bundle.criteria]
    for private in (*ids, "AC-01", "Export only", "JUnit", states[1].review.head_sha):
        assert private not in prompt
    reply = tmp_path / "ideas.json"
    reply.write_text(fixture_reply(request))
    pin = sha256(reply.read_bytes()).hexdigest()
    preview = [*args, "--idea-reply", first, str(reply)]
    assert main(preview) == 0
    local = capsys.readouterr().out
    assert "Optional question" in local and "AC-02" in local and pin in local
    with pytest.raises(SystemExit):
        main([*args, "--idea-reply", other, str(reply)])
    assert "different session" in capsys.readouterr().err
    use = [*preview, "--use-question", first, "AC-01", pin]
    assert main(use) == 0
    receipt = capsys.readouterr().out
    plan = json.loads(receipt)
    assert "CONSTRUCTED" not in receipt and "quote" not in receipt and pin not in receipt
    assert plan["sheets"][0]["questions"] == [
        {"criterion_id": "AC-01", "sentence": 1, "focus": "empty"},
    ]
    assert "questions" not in plan["sheets"][1]
    output = tmp_path / "checks.zip"
    save = ["--sheet-zip", plan["preview_sha256"], "--output", str(output)]
    reply.write_text(fixture_reply(request) + " ")
    with pytest.raises(SystemExit):
        main([*use, *save])
    assert not output.exists()
    reply.write_text(fixture_reply(request))
    assert main([*use, *save]) == 0
    with ZipFile(output) as z:
        one, two = [z.read(n) for n in z.namelist()]
    assert [bool(c.extra) for c in read_sheet(one).checks] == [True, False]
    assert not read_sheet(two).checks[0].extra
    reply.unlink()
    sources = dict(zip(ids, states, strict=True))
    summary = compare_sheet_plan(sources, "QA", receipt.encode(), [filled_sheet(two)])
    with ZipFile(BytesIO(summary.missing_archive(summary.preview_sha256))) as z:
        assert z.read(z.namelist()[0]) == one
    summary = compare_sheet_plan(sources, "QA", receipt.encode(), [filled_sheet(one), two])
    assert summary.checks[0].status == "Inspect observation"
    assert {p: p.read_bytes() for p in before} == before
    states[0].review.tool_version = states[0].bundle.review.tool_version = "other"
    assert baseline == states[0].review.review_id
    store.save(states[0])
    reply.write_text(fixture_reply(request))
    with pytest.raises(SystemExit):
        main(preview)
    assert "different session" in capsys.readouterr().err


def combined_reply(request):
    return json.dumps({
        "context": request["context"],
        "suggestions": [
            {"check": 2, "quote": "Never resend.", "focus": "prohibition"},
            {"check": 1, "quote": "Export at most 10 rows.", "focus": "boundary"},
        ],
    })


def test_one_private_reply_for_separate_worksheets_selects_only_reviewed_questions(
    tmp_path, capsys,
):
    from scopeproof_core.verification.sheet_pack import restore_sheet_plan

    sources, args = scenario_pack(JsonReviewStore(tmp_path / "saved"))
    first, second = sources
    assert main(args) == 0
    original = json.loads(capsys.readouterr().out)
    batch = [*args, "--batch-ideas", first, "--batch-ideas", second]
    assert main(batch) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirements"}
    assert len(request["requirements"]) == 2
    assert request["requirements"][0] == request["requirements"][1]
    for secret in (*sources, "AC-01", "QA", "EV-one", "https:", "a" * 40):
        assert secret not in prompt
    path = tmp_path / "reply.json"
    path.write_text(combined_reply(request))
    pin = sha256(path.read_bytes()).hexdigest()
    preview = [*batch, "--batch-reply", str(path)]
    assert main(preview) == 0
    local = capsys.readouterr().out
    assert local.count("Optional question") == 2 and pin in local
    chosen = [*preview, "--use-question", second, "AC-01", pin]
    assert main(chosen) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in ("Never resend", "quote", pin))
    plan = restore_sheet_plan(sources, "QA", raw.encode())
    assert json.loads(raw)["sheets"][0] == original["sheets"][0]
    check, = plan.sheets[1].sheet.checks
    assert check.extra.quote == "Never resend." and not any(check.observation.model_dump().values())
    assert main([*chosen, "--preview-scenarios", second]) == 0
    assert json.loads(capsys.readouterr().out)["options"]
    for invalid in (
        [*args, "--batch-ideas", first], [*batch, "--batch-ideas", first],
        [*preview, "--idea-request", first], [*chosen, "--use-question", second, "AC-01", pin],
        [*args, "--batch-reply", str(path)], [*preview, "--use-question", first, "AC-02", pin],
    ):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    path.write_text(path.read_text() + " ")
    with pytest.raises(SystemExit):
        main(chosen)
    assert "reply changed" in capsys.readouterr().err


def test_combined_reply_is_bound_to_worksheet_order_reviewer_and_other_ci():
    from scopeproof_core.verification.sheet_pack import sheet_plan
    from tests.verification.test_return_manifests import planned_returns

    states, _, inputs = planned_returns()
    sources = {s.review.review_id: s for s in states}
    first, second = keys = list(sources)
    checks = [(first, "AC-03"), (second, "AC-01")]
    reports = {first: [inputs[2]], second: [inputs[1]]}
    plan = sheet_plan(sources, "QA", checks, manifests=reports)
    request = plan.batch_idea_request(keys)
    for name in ("private_other_test", "category_filter"):
        assert name not in request.prompt(independent=True)
    raw = json.dumps({"context": request.context, "suggestions": []})
    assert plan.read_batch_ideas(keys, raw) == {}
    for changed, ordered in (
        (plan, keys[::-1]),
        (sheet_plan(sources, "Other", checks, manifests=reports), keys),
        (sheet_plan(sources, "QA", checks, manifests={**reports, first: [inputs[0]]}), keys),
    ):
        with pytest.raises(ValueError, match="different session"):
            changed.read_batch_ideas(ordered, raw)
    ungrounded = {"check": 1, "quote": "Invented requirement.", "focus": "empty"}
    valid = dict(ungrounded, quote=request.requirements[0])
    for rows in [[ungrounded], [valid, valid]]:
        with pytest.raises(ValueError):
            reply = json.dumps({"context": request.context, "suggestions": rows})
            plan.read_batch_ideas(keys, reply)
