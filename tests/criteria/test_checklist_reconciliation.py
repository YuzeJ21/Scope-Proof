"""A new ticket can keep reviewer edits, never a confirmation or a verification."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.criteria.checklist import preview_checklist
from scopeproof_core.criteria.document import NormalizedCriteriaDocument
from scopeproof_core.schemas.models import EvidenceLevel, source_text_sha256

EARLIER = "## Acceptance Criteria\n- Filter rows\n- Show totals\n## Access\nAdmins only"
UPDATED = (
    "## Acceptance Criteria\n- Show totals\n- Export CSV\n- Filter rows\n## Access\nAdmins only"
)


def draft():
    source = preview_checklist(EARLIER)
    rows = source.prepare(source.source_text_sha256, [5])
    rows[0].text = "Keep active filters"
    rows[1].required_evidence_level = EvidenceLevel.E3
    rows[2].text = "Restrict exports to admins"
    return rows


def test_cli_binds_exact_edits_and_preserves_ids_across_two_updates(tmp_path, capsys):
    before, after, edits, out = [
        tmp_path / n for n in ("old.md", "new.md", "edits.json", "out.json")
    ]
    before.write_text(EARLIER)
    after.write_text(UPDATED)
    document = NormalizedCriteriaDocument(
        schema_version=1,
        source_text_sha256=source_text_sha256(EARLIER),
        criteria=draft(),
    )
    edits.write_text(document.model_dump_json())
    args = [
        "reconcile-checklist",
        "--requirements",
        str(before),
        "--updated",
        str(after),
        "--criteria",
        str(edits),
    ]
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["confirmed"] and not out.exists()
    assert [(r["earlier_span"], r["criterion"]["source_span"]) for r in preview["rows"]] == [
        ("L3", "L2"),
        (None, "L3"),
        ("L2", "L4"),
        ("L5", "L6"),
    ]
    apply = [*args, "--apply", preview["preview_sha256"], "--output", str(out)]
    after.write_text(UPDATED + "\n")
    with pytest.raises(SystemExit):
        main(apply)
    after.write_text(UPDATED)
    edits.write_text(document.model_dump_json().replace("Keep active", "Ignore active"))
    with pytest.raises(SystemExit):
        main(apply)
    assert not out.exists()
    edits.write_text(document.model_dump_json())
    assert main(apply) == 0
    assert not json.loads(capsys.readouterr().out)["confirmed"]
    rows = NormalizedCriteriaDocument.model_validate_json(out.read_bytes()).criteria_for_source(
        UPDATED
    )
    assert [r.criterion_id for r in rows] == ["AC-02", "AC-04", "AC-01", "AC-03"]
    assert rows[0].required_evidence_level is EvidenceLevel.E3
    assert [r.text for r in rows[1:]] == [
        "Export CSV",
        "Keep active filters",
        "Restrict exports to admins",
    ]
    with pytest.raises(SystemExit):
        main(apply)
    from scopeproof_core.criteria.reconciliation import reconcile_checklist

    newer = UPDATED.replace("- Show totals", "- Mask addresses\n- Show totals")
    plan = reconcile_checklist(UPDATED, newer, rows)
    assert [r.criterion.criterion_id for r in plan.rows] == [
        "AC-05",
        "AC-02",
        "AC-04",
        "AC-01",
        "AC-03",
    ]


def test_retire_only_explicit_unmatched_rows_and_reconfirm_the_updated_draft(tmp_path, capsys):
    before, after, edits, out = [tmp_path / name for name in ("old", "new", "edits", "out")]
    updated = UPDATED.replace("- Filter rows", "- Hide archived rows").replace(
        "Admins only", "Managers only",
    )
    before.write_text(EARLIER)
    after.write_text(updated)
    source = NormalizedCriteriaDocument(
        schema_version=1, source_text_sha256=source_text_sha256(EARLIER), criteria=draft(),
    )
    edits.write_text(source.model_dump_json())
    args = [
        "reconcile-checklist", "--requirements", str(before), "--updated", str(after),
        "--criteria", str(edits), "--include-line", "6",
    ]
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["confirmed"]
    assert [(r["source_wording"], r["criterion"]["text"]) for r in preview["unmatched"]] == [
        ("Filter rows", "Keep active filters"), ("Admins only", "Restrict exports to admins"),
    ]
    apply = ["--apply", preview["preview_sha256"], "--output", str(out)]
    retire = ["--retire", "AC-01", "--retire", "AC-03"]
    for invalid in ([], retire[:2], retire * 2, [*retire, "--retire", "AC-02"]):
        with pytest.raises(SystemExit):
            main([*args, *apply, *invalid])
    with pytest.raises(SystemExit):
        main([*args[:-2], *apply, *retire])
    edits.write_text(source.model_dump_json().replace("Keep active", "Exclude active"))
    with pytest.raises(SystemExit):
        main([*args, *apply, *retire])
    assert not out.exists()
    edits.write_text(source.model_dump_json())
    assert main([*args, *apply, *retire]) == 0
    assert not json.loads(capsys.readouterr().out)["confirmed"]
    rows = NormalizedCriteriaDocument.model_validate_json(out.read_bytes()).criteria_for_source(
        updated
    )
    assert [(c.criterion_id, c.text) for c in rows] == [
        ("AC-02", "Show totals"), ("AC-04", "Export CSV"),
        ("AC-05", "Hide archived rows"), ("AC-06", "Managers only"),
    ]
    assert rows[0].required_evidence_level == EvidenceLevel.E3
    from scopeproof_core.criteria.reconciliation import reconcile_checklist

    next_source = updated.replace("- Export CSV", "- Download\n- Export CSV")
    plan = reconcile_checklist(updated, next_source, rows)
    assert [r.criterion.criterion_id for r in plan.rows] == [
        "AC-02", "AC-07", "AC-04", "AC-05", "AC-06",
    ]


def test_reconciliation_refuses_ambiguous_or_incomplete_matches():
    from scopeproof_core.criteria.reconciliation import reconcile_checklist

    for changed in (
        UPDATED.replace("- Filter rows", "- Filter rows\n- Filter   ROWS"),
        UPDATED.replace("- Filter rows", "- Filter all rows"),
        UPDATED.replace("- Filter rows", ""),
        UPDATED.replace("## Access", "## Future"),
        UPDATED + "\nAdmins only",
        UPDATED.replace("Admins only", "All users"),
    ):
        with pytest.raises(ValueError):
            reconcile_checklist(EARLIER, changed, draft())
    rows = draft()
    for incomplete in (rows[1:], rows[::-1], [*rows, rows[0]]):
        with pytest.raises(ValueError):
            reconcile_checklist(EARLIER, UPDATED, incomplete)
    rows[0].source_span = None
    with pytest.raises(ValueError):
        reconcile_checklist(EARLIER, UPDATED, rows)


def test_review_surrounding_constraints_separately_from_list_edits(tmp_path, capsys):
    before, after, edits, result = [tmp_path / n for n in ("old", "new", "draft", "out")]
    before.write_text(EARLIER)
    updated = EARLIER.replace("Admins only", "Show totals only if approved.")
    after.write_text(updated)
    edits.write_text(NormalizedCriteriaDocument(
        schema_version=1, source_text_sha256=source_text_sha256(EARLIER), criteria=draft()[:2],
    ).model_dump_json())
    args = ["reconcile-checklist", "--requirements", str(before), "--updated", str(after),
            "--criteria", str(edits)]
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert "Admins only" not in raw and "only if approved" not in raw
    preview = json.loads(raw)
    assert len(preview["rows"]) == 2 and not preview["confirmed"]
    old, new = preview["surrounding_changes"]
    assert old["earlier_lines"] == [5] and not old["updated_lines"]
    assert new["updated_lines"] == [5] and not new["earlier_lines"]
    assert new["related_id"] == "AC-02" and "prerequisite" in new["question"]
    choose = [*args, "--include-line", "5"]
    with pytest.raises(SystemExit):
        main([*choose, "--apply", preview["preview_sha256"], "--output", str(result)])
    assert not result.exists()
    assert main(choose) == 0
    pin = json.loads(capsys.readouterr().out)["preview_sha256"]
    assert main([*choose, "--apply", pin, "--output", str(result)]) == 0
    assert not json.loads(capsys.readouterr().out)["confirmed"]
    rows = NormalizedCriteriaDocument.model_validate_json(result.read_bytes()).criteria_for_source(
        updated,
    )
    assert rows[0].text == "Keep active filters" and rows[1].required_evidence_level == "E3"
    assert (rows[2].source_span, rows[2].text) == ("L5", "Show totals only if approved.")


def test_scope_changes_preserve_ambiguity_and_warn_on_incomplete_lists():
    from scopeproof_core.criteria.reconciliation import preview_reconciliation

    old = EARLIER + "\nNo copying"
    revised = UPDATED + "\nNo copying\nNo copying\nShow totals within 5 seconds."
    plan = preview_reconciliation(old, revised, draft()[:2])
    repeat, limit = plan.surrounding_changes
    assert repeat.earlier_lines == (6,) and repeat.updated_lines == (7, 8)
    assert limit.updated_lines == (9,) and limit.related_id == "AC-02"
    assert "limit" in limit.question
    moved = preview_reconciliation(old, UPDATED + "\nNo copying", draft()[:2])
    assert not moved.surrounding_changes
    partial = preview_reconciliation(old, revised + "\nMore" * 200, draft()[:2])
    assert partial.surrounding_incomplete and not partial.surrounding_changes
