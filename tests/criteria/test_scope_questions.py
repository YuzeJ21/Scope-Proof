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
