"""Review potential omissions before explicitly preparing and confirming a checklist."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.criteria.document import NormalizedCriteriaDocument

SOURCE = (
    "## Eligibility\nUsers must have export rights.\n"
    "<!-- Users must see this hidden comment. -->\n"
    "    - Never read this example.\n"
    "## Acceptance Criteria\n\n- [x] Export matching records.\n"
    "## Edge cases\n- [ ] Never include secret rows.\n"
    "~~~\n- Must not select code examples.\n~~~\n"
    "- ~~Include withdrawn fields.~~\n- Follow up on ticket.\n"
)


def test_preview_uses_only_visible_lines_and_explicit_source_bound_choices(tmp_path, capsys):
    source = tmp_path / "source.txt"
    source.write_bytes(SOURCE.replace("\n", "\r\n").encode())
    args = ["--requirements", str(source)]
    assert main(["preview-checklist", *args]) == 0
    raw = capsys.readouterr().out
    preview = json.loads(raw)
    assert not preview["confirmed"]
    assert [r["number"] for r in preview["other_lines"]] == [2, 9, 14]
    assert [r["number"] for r in preview["other_lines"] if r["cue"]] == [2, 9]
    assert preview["other_lines"][1]["section"] == "Edge cases"
    for text in ("hidden comment", "example", "withdrawn"):
        assert text not in raw
    digest = preview["source_text_sha256"]
    assert digest == sha256(source.read_bytes()).hexdigest()
    output = tmp_path / "draft.json"
    prepare = ["prepare-criteria", *args, "--checklist-sha256", digest, "--output", str(output)]
    for selection in (["3"], ["4"], ["7"], ["11"], ["13"], ["2", "2"]):
        with pytest.raises(SystemExit):
            main([*prepare, *(v for n in selection for v in ("--include-line", n))])
        assert not output.exists()
    source.write_text(SOURCE)
    with pytest.raises(SystemExit):
        main([*prepare, "--include-line", "9"])
    assert not output.exists()
    source.write_bytes(SOURCE.replace("\n", "\r\n").encode())
    assert main([*prepare, "--include-line", "9", "--include-line", "2"]) == 0
    document = NormalizedCriteriaDocument.model_validate_json(output.read_bytes())
    rows = document.criteria_for_source(source.read_bytes().decode())
    assert [(r.criterion_id, r.source_span, r.text) for r in rows] == [
        ("AC-01", "L7", "Export matching records."),
        ("AC-02", "L2", "Users must have export rights."),
        ("AC-03", "L9", "Never include secret rows."),
    ]
    assert not json.loads(capsys.readouterr().out)["confirmed"]


PR_LIST = (
    "Fixes #12\n## Acceptance Criteria\n- Export up to 100 records.\n- [x] Escape fields.\n"
    "- Show status.\n- Show status.\n## Exclusions\nNever include secret rows.\n"
    "<!-- Retain audit events. -->\n"
)
ISSUE_LIST = (
    "## Acceptance Criteria\n- [ ] Escape fields.\n- Export up to 10 records.\n"
    "- Never include secret rows.\n- Retain audit events.\n- Show status.\n"
    "- ~~Drop all fields.~~\n## Notes\nPrivate unrelated note\n"
)


def test_two_source_preview_never_merges_rewrites_or_hidden_examples(tmp_path, capsys):
    left, right = tmp_path / "pr.md", tmp_path / "issue.md"
    left.write_text(PR_LIST)
    right.write_text(ISSUE_LIST)
    args = ["preview-checklist", "--requirements", str(left), "--compare-source", str(right)]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "Private unrelated" not in text
    comparison = json.loads(text)
    assert comparison["first_sha256"] == sha256(left.read_bytes()).hexdigest()
    assert comparison["second_sha256"] == sha256(right.read_bytes()).hexdigest()
    assert not comparison["confirmed"]
    rows = {row["wording"]: row for row in comparison["rows"]}
    shared = rows["Escape fields."]
    assert shared["first"] == [4] and shared["second"] == [2]
    assert shared["status"] == "Same wording"
    assert rows["Show status."]["status"] == "Repeated wording"
    assert rows["~~Drop all fields.~~"]["status"] == "Check crossed-out wording"
    assert rows["Export up to 10 records."]["related_first"] == [3]
    assert rows["Export up to 100 records."]["related_second"] == [3]
    assert rows["Never include secret rows."]["outside_first"] == [8]
    assert not rows["Retain audit events."]["outside_first"]
    assert rows["Never include secret rows."]["status"] == "Second list only"
    assert main(["prepare-criteria", "--requirements", str(left), "--checklist-sha256",
                 comparison["first_sha256"], "--include-line", "8",
                 "--output", str(tmp_path / "draft")]) == 0
    result = NormalizedCriteriaDocument.model_validate_json((tmp_path / "draft").read_bytes())
    criteria = result.criteria_for_source(PR_LIST)
    assert criteria[-1].source_span == "L8" and criteria[-1].text == "Never include secret rows."
    assert not json.loads(capsys.readouterr().out)["confirmed"]
    for invalid in (["--consider-line", "8"], ["--against", "AC-01"], ["--compare-lines"]):
        with pytest.raises(SystemExit):
            main([*args, *invalid])
        assert not capsys.readouterr().out
    right.write_text("## Acceptance Criteria\n- One item\nUnsupported continuation")
    with pytest.raises(SystemExit):
        main(args)
    assert not capsys.readouterr().out


PR_RULES = (
    "Fixes #12\n## Acceptance Criteria\n- Export matching records.\n"
    "## Limits\nExport a maximum of 100 records.\nOnly managers can export records.\n"
    "Never include archived data.\n"
)
ISSUE_RULES = (
    "## Acceptance Criteria\n- Export matching records.\n## Notes\n"
    "Export a maximum of 10 records.\nNever include archived data.\n"
    "Private unrelated note\n<!-- Only export blocked records. -->\n"
    "~~Export a maximum of 500 records.~~\n"
)


def test_identical_lists_do_not_hide_restrictions_outside_both_sources(tmp_path, capsys):
    a, b = tmp_path / "pr.md", tmp_path / "issue.md"
    a.write_text(PR_RULES)
    b.write_text(ISSUE_RULES)
    assert main(["preview-checklist", "--requirements", str(a), "--compare-source", str(b)]) == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert not result["confirmed"] and result["rows"][0]["status"] == "Same wording"
    cues = {(c["source"], c["line"]): c for c in result["outside_rules"]}
    assert set(cues) == {("first", 5), ("first", 6), ("first", 7), ("second", 4), ("second", 5)}
    assert cues["first", 5]["related"] == [4] and cues["second", 4]["related"] == [5, 6]
    assert cues["first", 7]["same"] == [5] and cues["second", 5]["same"] == [7]
    assert cues["second", 4]["listed_line"] == 2
    assert not any(s in raw for s in ("Private unrelated", "archived data", "managers", "maximum"))
    draft = tmp_path / "criteria.json"
    assert main(["prepare-criteria", "--requirements", str(b), "--checklist-sha256",
                 result["second_sha256"], "--include-line", "4", "--output", str(draft)]) == 0
    criteria = NormalizedCriteriaDocument.model_validate_json(draft.read_bytes())
    assert criteria.criteria_for_source(ISSUE_RULES)[-1].text == "Export a maximum of 10 records."
