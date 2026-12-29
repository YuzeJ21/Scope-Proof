"""An omission suggestion is a question about original ticket wording only."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.criteria.checklist import preview_checklist
from scopeproof_core.criteria.scope_questions import compare_lines, scope_request
from tests.criteria.test_checklist_scope import SOURCE

TICKET = SOURCE.replace("Follow up on ticket.", "Export links expire after 24 hours.").replace(
    "## Edge cases", "- Archive the receipts.\n## Edge cases",
)


def test_local_comparison_grounds_related_and_unmatched_constraints():
    preview = preview_checklist(TICKET)
    report = compare_lines(preview)
    rows = {item.line.number: item for item in report.questions}
    assert set(rows) == {2, 10, 15}
    assert rows[15].related.criterion_id == "AC-01"
    assert "24 hours" in rows[15].line.text and "limit" in rows[15].question
    assert rows[10].related is None
    assert not report.confirmed and len(preview.listed) == 2
    tie = preview_checklist(TICKET.replace("Archive", "Export"))
    assert next(q for q in compare_lines(tie).questions if q.line.number == 15).related is None


def test_local_request_only_discloses_selected_wording_and_rejects_unbound_choices():
    preview = preview_checklist(TICKET)
    request = scope_request(preview, "AC-01", [15, 2])
    prompt = request.prompt()
    assert "Export matching" in prompt and "24 hours" in prompt
    for omitted in ("AC-01", "Edge cases", "secret rows", "hidden", "Archive", "example"):
        assert omitted not in prompt
    for lines in ([], [3], [2, 2], [True], [7], [12], [14]):
        with pytest.raises(ValueError):
            scope_request(preview, "AC-01", lines)
    with pytest.raises(ValueError):
        scope_request(preview, "AC-02", [15] * 21)
    for changed in (
        scope_request(preview, "AC-01", [15]),
        scope_request(preview, "AC-02", [2, 15]),
        scope_request(preview_checklist(TICKET + "\n"), "AC-01", [2, 15]),
    ):
        assert changed.context != request.context
    payload = {"context": request.context, "suggestions": [{"position": 2, "focus": "limit"}]}
    raw = json.dumps(payload)
    for bad in (
        raw.replace("2,", "true,"), raw.replace("2,", "3,"),
        raw.replace("2,", '1,"position":2,'), raw.replace("limit", "accept"),
        raw.replace("limit", 'limit", "text":"pass'), raw + " " * 8193,
        json.dumps({**payload, "suggestions": payload["suggestions"] * 2}),
        raw.replace(request.context, changed.context),
    ):
        with pytest.raises(ValueError):
            compare_lines(preview, against="AC-01", selected=[2, 15], reply=bad)
    result = compare_lines(preview, against="AC-01", selected=[2, 15], reply=raw)
    question, = result.questions
    assert question.line.number == 15 and question.related == preview.listed[0]


def test_cli_only_proposes_lines_from_the_exact_ticket(tmp_path, capsys):
    path = tmp_path / "ticket.md"
    path.write_text(TICKET)
    args = ["preview-checklist", "--requirements", str(path)]
    assert main([*args, "--compare-lines"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["confirmed"] and len(report["questions"]) == 3
    args += ["--against", "AC-01", "--consider-line", "15"]
    assert main([*args, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    context = json.loads(prompt.splitlines()[-1])["context"]
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({
        "context": context, "suggestions": [{"position": 1, "focus": "condition"}],
    }))
    assert main([*args, "--idea-reply", str(reply)]) == 0
    row, = json.loads(capsys.readouterr().out)["questions"]
    assert row["line"]["number"] == 15 and row["related"]["source_span"] == "L7"
    path.write_text(TICKET.replace("24", "48"))
    with pytest.raises(SystemExit):
        main([*args, "--idea-reply", str(reply)])
    assert not capsys.readouterr().out and len(list(tmp_path.iterdir())) == 2


def test_partial_and_empty_replies_never_hide_local_cues_or_disclose_extra_text():
    preview = preview_checklist(TICKET)
    request = scope_request(preview, "AC-01", [15])

    def review(*suggestions):
        raw = json.dumps({"context": request.context, "suggestions": suggestions})
        report = compare_lines(preview, against="AC-01", selected=[15], reply=raw)
        assert not report.confirmed and "secret rows" not in report.model_dump_json()
        assert "export rights" not in report.model_dump_json()
        assert [r.number for r in report.line_review] == [2, 10, 15]
        assert [r.requested for r in report.line_review] == [False, False, True]
        return report.line_review[-1].prompts

    local, = review()
    assert local.basis == "wording" and "limit" in local.question
    shared, = review({"position": 1, "focus": "limit"})
    assert shared.basis == "both" and shared.related_id == "AC-01"
    first, second = review({"position": 1, "focus": "condition"})
    assert first == local and second.basis == "assistant" and "prerequisite" in second.question


def test_compare_several_listed_items_with_one_bound_local_reply(tmp_path, capsys):
    path, reply = tmp_path / "ticket.md", tmp_path / "ideas.json"
    path.write_text(TICKET)
    args = ["preview-checklist", "--requirements", str(path),
            "--against", "AC-02", "--against", "AC-01", "--consider-line", "15"]
    assert main([*args, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    data = json.loads(prompt.splitlines()[-1])
    assert data["listed"] == ["Archive the receipts.", "Export matching records."]
    assert all(s not in prompt for s in ("secret rows", "AC-02", "export rights", "hidden comment"))
    choices = [
        {"position": 1, "target": 1, "focus": "condition"},
        {"position": 1, "target": 2, "focus": "limit"},
    ]
    for invalid in (
        choices * 2, [dict(choices[0], target=True)], [dict(choices[0], target=3)],
        [dict(choices[0], position=2)], [{"position": 1, "focus": "condition"}],
        [dict(choices[0], text="approve")],
    ):
        reply.write_text(json.dumps({"context": data["context"], "suggestions": invalid}))
        with pytest.raises(SystemExit):
            main([*args, "--idea-reply", str(reply)])
        assert not capsys.readouterr().out
    reply.write_text(json.dumps({"context": data["context"], "suggestions": choices}))
    assert main([*args, "--idea-reply", str(reply)]) == 0
    raw = capsys.readouterr().out
    assert "export rights" not in raw and "secret rows" not in raw
    report = json.loads(raw)
    assert [r["related"]["criterion_id"] for r in report["questions"]] == ["AC-02", "AC-01"]
    last = report["line_review"][-1]
    assert [(p["related_id"], p["basis"]) for p in last["prompts"]] == [
        ("AC-01", "both"), ("AC-02", "assistant"),
    ]
    reordered = [*args[:3], "--against", "AC-01", "--against", "AC-02", *args[-2:]]
    with pytest.raises(SystemExit):
        main([*reordered, "--idea-reply", str(reply)])
    with pytest.raises(SystemExit):
        main([*args, "--against", "AC-01", "--idea-request"])
    assert not capsys.readouterr().out and path.read_text() == TICKET
