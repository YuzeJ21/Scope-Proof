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
