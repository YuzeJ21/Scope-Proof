"""Local session planner suggestions are untrusted, opt-in and never observations."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import export_session, read_sheet, review_session
from tests.ci_comparison_fixture import ci_comparison_inputs


def fixture_reply(request):
    return json.dumps({
        "context": request["context"],
        "suggestions": [
            {"check": 1, "quote": request["requirements"][0], "focus": "empty"},
            {"check": 2, "quote": request["requirements"][1], "focus": "permission"},
        ],
    })


def test_cli_reviews_one_private_request_and_carries_only_the_chosen_question(tmp_path, capsys):
    state, _, _, previous, _ = ci_comparison_inputs()
    path = JsonReviewStore(tmp_path).save(state)
    original = path.read_bytes()
    manifest = tmp_path / "previous.ci"
    manifest.write_bytes(previous)
    cmd = [
        "verification-session", state.review.review_id, "--storage-dir", str(tmp_path),
        "--reviewer", "Fixture reviewer", "--manifest", str(manifest),
        "--criterion", "AC-01", "--criterion", "AC-02", "--criterion", "AC-03",
    ]
    assert main([*cmd, "--idea-request"]) == 0
    prompt = capsys.readouterr().out.strip()
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirements"}
    assert request["requirements"] == [c.text for c in state.bundle.criteria]
    for private in (
        "AC-01", "Fixture reviewer", "export_query.py", state.review.review_id,
        state.review.head_sha, sha256(previous).hexdigest(), "category_filter",
    ):
        assert private not in prompt
    raw = fixture_reply(request)
    reply = tmp_path / "suggestions.txt"
    reply.write_text(raw)
    preview = [*cmd, "--idea-reply", str(reply)]
    assert main(preview) == 0
    text = capsys.readouterr().out
    assert "AC-02" in text and "denied" in text
    assert "AC-03" in text and "No suggestion" in text
    assert "export_query.py" in text and sha256(raw.encode()).hexdigest() in text
    use = [*preview, "--use-question", "AC-02"]
    with pytest.raises(SystemExit):
        main(use)
    capsys.readouterr()
    approved = [*use, "--expected-reply-sha256", sha256(raw.encode()).hexdigest()]
    assert main(approved) == 0
    result = capsys.readouterr().out
    sheet = read_sheet(result.encode())
    first, second, third = sheet.checks
    assert not first.extra and not third.extra
    assert second.extra.focus == "permission" and "denied" in second.extra.question
    assert second.requirement == request["requirements"][1]
    assert all(not any(c.observation.model_dump().values()) for c in sheet.checks)
    assert request["context"] not in result and "suggestions" not in result
    original_sheet = json.loads(export_session(
        state.bundle, "Fixture reviewer", ["AC-01", "AC-02", "AC-03"],
        planned_ci=(sha256(previous).hexdigest(),),
    ))
    assert original_sheet["checks"][0] == json.loads(result)["checks"][0]
    reply.write_text(raw + " ")
    with pytest.raises(SystemExit):
        main(approved)
    assert path.read_bytes() == original


def test_batch_ideas_reject_cross_requirement_claims_stale_selections_and_weakened_rules():
    from scopeproof_core.verification.session_ideas import SessionIdeaRequest

    bundle = ci_comparison_inputs()[0].bundle

    def request(selected=("AC-01", "AC-02"), reviewer="QA", ci=()):
        raw = export_session(bundle, reviewer, selected, planned_ci=ci)
        return SessionIdeaRequest.from_sheet(read_sheet(raw.encode()))

    current = request()
    raw = fixture_reply(json.loads(current.model_dump_json()))
    assert set(current.read(raw)) == {1, 2}
    for other in (
        request(reviewer="PM"), request(("AC-02", "AC-01")), request(ci=("b" * 64,)),
    ):
        with pytest.raises(ValueError, match="different"):
            other.read(raw)
    data = json.loads(raw)
    first = data["suggestions"][0]
    for invalid in (
        [first, first], [dict(first, check=True)], [dict(first, check=2)],
        [dict(first, check=3)], [dict(first, result="private result")],
        [dict(first, quote="Export")], [dict(first, focus="approve")],
    ):
        with pytest.raises(ValueError) as failure:
            current.read(json.dumps({**data, "suggestions": invalid}))
        assert "private result" not in str(failure.value)
    with pytest.raises(ValueError):
        current.read(raw.replace('"check": 1', '"check": 2, "check": 1'))
    negated = SessionIdeaRequest(context="a" * 64, requirements=(
        "No guest is allowed to edit or delete invoices.", "Allow an owner to edit.",
    ))
    with pytest.raises(ValueError):
        negated.read(json.dumps({
            "context": negated.context, "suggestions": [
                {"check": 1, "quote": "delete invoices", "focus": "permission"},
            ],
        }))


def test_modified_focus_never_stages_even_if_the_phrase_remains_valid():
    from scopeproof_core.verification.check_ideas import CheckIdea

    bundle = ci_comparison_inputs()[0].bundle
    extra = CheckIdea(focus="empty", quote=bundle.criteria[0].text)
    raw = export_session(bundle, "QA", ["AC-01", "AC-02"], extras={"AC-01": extra})
    data = json.loads(raw)
    data["checks"][0]["extra"]["focus"] = "repeat"
    revised = review_session(bundle, "QA", json.dumps(data).encode())
    assert [row.status for row in revised.checks] == ["Context changed", "Open"]
    with pytest.raises(ValueError):
        export_session(bundle, "QA", ["AC-02"], extras={"AC-01": extra})
