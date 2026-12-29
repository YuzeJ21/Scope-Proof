"""Inspect interactions between open checks with separate observations and no model calls."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import read_sheet, review_session
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.verification.test_session import filled_sheet


def pairing(request):
    return json.dumps({
        "context": request["context"],
        "pairs": [{"first": 3, "second": 1, "focus": "order"}],
    })


def test_cli_preview_pair_and_return_two_distinct_checks(tmp_path, capsys):
    state, _, _, previous, _ = ci_comparison_inputs()
    saved = JsonReviewStore(tmp_path / "store").save(state)
    before = saved.read_bytes()
    source = tmp_path / "manifest.json"
    source.write_bytes(previous)
    cmd = [
        "verification-session", state.review.review_id, "--reviewer", "Private QA",
        "--storage-dir", str(saved.parent), "--manifest", str(source),
        "--criterion", "AC-01", "--criterion", "AC-02", "--criterion", "AC-03",
    ]
    assert main([*cmd, "--pair-request"]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirements"}
    assert request["requirements"] == [c.text for c in state.bundle.criteria]
    for secret in (
        "AC-01", "Private QA", "export_query.py", state.review.head_sha, state.review.review_id,
        sha256(previous).hexdigest(), "category_filter",
    ):
        assert secret not in prompt
    path = tmp_path / "reply"
    path.write_text(pairing(request))
    inspect = [*cmd, "--pair-reply", str(path)]
    assert main(inspect) == 0
    menu = json.loads(capsys.readouterr().out)
    option, = menu["options"]
    assert option["checks"] == ["AC-03", "AC-01"]
    assert "reverse the order" in option["guide"]
    assert "AC-02" not in option["guide"]
    assert "Static" in option["guide"]
    confirm = [*inspect, "--use-pair", "1", "--pair-sha256", menu["preview_sha256"]]
    assert main(confirm) == 0
    payload = capsys.readouterr().out
    sheet = read_sheet(payload.encode())
    assert sheet.planned_ci == (sha256(previous).hexdigest(),)
    assert [c.criterion_id for c in sheet.checks] == option["checks"]
    assert sheet.schema_version == "scopeproof-verification-session-v3"
    assert "reverse the order" in payload
    assert "Private QA" not in payload and "export_query.py" not in payload
    assert all(not any(c.observation.model_dump().values()) for c in sheet.checks)
    summary = review_session(
        state.bundle, "Private QA", filled_sheet(payload), supplied_ci=sheet.planned_ci,
    )
    assert [row.status for row in summary.checks] == ["Inspect observation", "Open"]
    assert all("Check AC-03 then AC-01" in row.additional_question for row in summary.checks)
    unfinished = summary.export_unfinished(summary.unfinished_sha256)
    other, = read_sheet(unfinished.encode()).checks
    assert other.criterion_id == "AC-01" and "local-run-15" not in unfinished
    remaining = review_session(
        state.bundle, "Private QA", unfinished.encode(), supplied_ci=sheet.planned_ci,
    )
    assert "AC-03 is outside this sheet" in remaining.checks[0].additional_question
    assert remaining.checks[0].status == "Open"
    path.write_text(pairing(request) + " ")
    with pytest.raises(SystemExit):
        main(confirm)
    capsys.readouterr()
    assert main([*cmd[:-2], "--pair", "overlap"]) == 0
    assert "both apply" in json.loads(capsys.readouterr().out)["options"][0]["guide"]
    assert saved.read_bytes() == before


def test_interaction_instructions_are_bound_to_both_ids_order_and_focus(tmp_path, capsys):
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent

    state = ci_comparison_inputs()[0]
    JsonReviewStore(tmp_path).save(state)
    cmd = [
        "verification-session", state.review.review_id, "--reviewer", "QA",
        "--storage-dir", str(tmp_path), "--criterion", "AC-01", "--criterion", "AC-02",
    ]

    def choose(focus):
        pair = [*cmd, "--pair", focus]
        assert main(pair) == 0
        pin = json.loads(capsys.readouterr().out)["preview_sha256"]
        assert main([*pair, "--use-pair", "1", "--pair-sha256", pin]) == 0
        return json.loads(capsys.readouterr().out)

    for field in ("focus", "question", "checks"):
        broken = choose("order")
        for check in broken["checks"]:
            guide = check["interaction"]
            guide[field] = {"focus": "exception", "question": "Approved", "checks": [
                "AC-02", "AC-01",
            ]}[field]
        with pytest.raises(ValueError):
            read_sheet(json.dumps(broken).encode())
    original = choose("order")
    changed = choose("exception")
    for old, new in zip(original["checks"], changed["checks"], strict=True):
        old["interaction"] = new["interaction"]
    drift = review_session(state.bundle, "QA", filled_sheet(json.dumps(original)))
    assert all(row.status == "Context changed" and not row.draft for row in drift.checks)
    payload = filled_sheet(json.dumps(changed))
    updated = append_resolution(state, ResolutionEvent(
        criterion_id="AC-01", decision=HumanDecision.ACCEPTED, comment="Reviewed independently",
    ))
    result = review_session(updated.bundle, "QA", payload)
    assert [row.status for row in result.checks] == ["No longer open", "Open"]
    rest = result.export_remaining(result.remaining_sha256)
    assert "Could AC-02 limit when AC-01 applies?" in rest
    assert "local-run-15" not in rest


def test_no_untrusted_text_or_stale_selections_in_pair_guide():
    from scopeproof_core.verification.interactions import interaction_request
    from scopeproof_core.verification.session import export_session

    bundle = ci_comparison_inputs()[0].bundle

    def request(ids=("AC-01", "AC-02", "AC-03"), reviewer="QA", ci=()):
        payload = export_session(bundle, reviewer, ids, planned_ci=ci)
        return interaction_request(read_sheet(payload.encode()))

    current = request()
    raw = pairing(current.model_dump())
    item, = json.loads(raw)["pairs"]
    for pairs in (
        [dict(item, first=True)], [dict(item, first=1)], [dict(item, second=4)],
        [dict(item, decision="accepted")], [dict(item, focus="do something else")],
        [item, dict(item, first=1, second=3)],
    ):
        with pytest.raises(ValueError):
            current.read(json.dumps({"context": current.context, "pairs": pairs}))
    for broken in (raw.replace('"first":', '"first":1,"first":'), raw + " " * 8192):
        with pytest.raises(ValueError):
            current.read(broken)
    for other in (request(reviewer="Other"), request(("AC-01", "AC-02")), request(ci=("e"*64,))):
        with pytest.raises(ValueError):
            other.read(raw)


def test_questions_follow_the_chosen_pair_instead_of_the_original_selection(tmp_path, capsys):
    from tests.verification.test_session_ideas import fixture_reply

    state, _, _, manifest, _ = ci_comparison_inputs()
    store = JsonReviewStore(tmp_path / "saved")
    path = store.save(state)
    before = path.read_bytes()
    ci = tmp_path / "results.json"
    ci.write_bytes(manifest)
    cmd = [
        "verification-session", state.review.review_id, "--storage-dir", str(store.directory),
        "--reviewer", "Private QA", "--criterion", "AC-01", "--criterion", "AC-02",
        "--criterion", "AC-03", "--manifest", str(ci),
    ]
    assert main([*cmd, "--pair-request"]) == 0
    request = json.loads(capsys.readouterr().out.splitlines()[-1])
    pairs = tmp_path / "pairs.json"
    pairs.write_text(pairing(request))
    preview = [*cmd, "--pair-reply", str(pairs)]
    with pytest.raises(SystemExit):
        main([*preview, "--idea-request"])
    capsys.readouterr()

    def select():
        assert main(preview) == 0
        pin = json.loads(capsys.readouterr().out)["preview_sha256"]
        return [*preview, "--use-pair", "1", "--pair-sha256", pin]

    chosen = select()
    assert main([*chosen, "--recovery-plan"]) == 0
    recovery = json.loads(capsys.readouterr().out)
    assert recovery["selected"] == ["AC-03", "AC-01"]
    assert recovery["manifest_sha256"] == [sha256(manifest).hexdigest()]
    assert "AC-02" not in str(recovery)
    assert main([*chosen, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    assert all(value not in prompt for value in ("Private QA", "AC-03", "category_filter"))
    question = json.loads(prompt.splitlines()[-1])
    assert question["requirements"] == [request["requirements"][i] for i in (2, 0)]
    reply = tmp_path / "reply.json"
    reply.write_text(fixture_reply(question))
    include = [
        "--idea-reply", str(reply), "--expected-reply-sha256",
        sha256(reply.read_bytes()).hexdigest(), "--use-question",
    ]
    with pytest.raises(SystemExit):
        main([*chosen, *include, "AC-02"])
    capsys.readouterr()
    assert main([*chosen, *include, "AC-03"]) == 0
    issued = read_sheet(capsys.readouterr().out.encode())
    assert issued.planned_ci == (sha256(manifest).hexdigest(),)
    first, second = issued.checks
    assert first.criterion_id == "AC-03" and first.extra.focus == "empty"
    assert second.criterion_id == "AC-01" and not second.extra
    assert first.interaction == second.interaction and first.interaction.focus == "order"
    for change in ({"focus": "exception"}, {"first": 1, "second": 3}):
        edited = json.loads(pairing(request))
        edited["pairs"][0].update(change)
        pairs.write_text(json.dumps(edited))
        changed = select()
        with pytest.raises(SystemExit):
            main([*changed, *include, "AC-01"])
        capsys.readouterr()
    assert path.read_bytes() == before
