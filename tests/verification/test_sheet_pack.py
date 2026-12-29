"""Plan selected checks across PRs and return individual compatible sheets."""

import json
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.handoff_returns import reconcile_returns
from scopeproof_core.verification.session import read_sheet
from tests.storage.test_review_inbox import accepted_report
from tests.verification.test_handoff_returns import returned_reviews
from tests.verification.test_session import filled_sheet


def saved_pair(store):
    states = [state for state, _ in returned_reviews()]
    for state in states:
        store.save(state)
    return states


def plan_args(store, states):
    ids = [state.review.review_id for state in states]
    return [
        "handoff", *ids, "--storage-dir", str(store.directory), "--plan-checks",
        "--reviewer", "Private QA", "--choose", ids[0], "AC-03", "--choose", ids[1], "AC-01",
    ]


def reassessment_builds(store):
    from tests.storage.test_reassessment_queue import same_head
    from tests.verification.test_reassessment import revised_ticket

    states = [*same_head(store), *revised_ticket(store)]
    a, b, c, d = ids = [s.review.review_id for s in states]
    args = [
        "handoff", *ids, "--storage-dir", str(store.directory), "--reviewer", "QA",
        "--plan-checks", "--from-reassessment", a, b, "--from-reassessment", c, d,
    ]
    return states, ids, args


def test_reassessment_pack_binds_only_explicit_changed_decisions(tmp_path, capsys):
    from scopeproof_core.verification.sheet_pack import compare_sheet_plan, restore_sheet_plan

    store = JsonReviewStore(tmp_path / "records")
    states, ids, args = reassessment_builds(store)
    a, b, c, d = ids
    assert main(args) == 0
    raw = capsys.readouterr().out
    assert "Confidential" not in raw and "Export only" not in raw
    preview = json.loads(raw)
    first, second = preview["sheets"]
    assert [s["review_id"] for s in preview["sheets"]] == [b, d]
    assert first["criteria"] == ["AC-01", "AC-02"] and second["criteria"] == ["AC-01"]
    assert first["reassessment"]["baseline"] == a
    assert "JUnit mapping changed" in first["reassessment"]["changes"][1]["reasons"]
    assert second["reassessment"]["baseline"] == c
    assert second["reassessment"]["scope"] == "requirements_only"
    output = tmp_path / "recheck.zip"
    export = ["--sheet-zip", preview["preview_sha256"], "--output", str(output)]
    assert main([*args, "--choose", d, "AC-01", "--choose", b, "AC-02"]) == 0
    reduced = json.loads(capsys.readouterr().out)
    assert reduced["sheets"][0]["criteria"] == ["AC-02"]
    assert reduced["preview_sha256"] != preview["preview_sha256"]
    for invalid in (
        [*args, "--choose", d, "AC-01", "--choose", b, "AC-03"],
        [*args, "--from-reassessment", a, b], [*args, "--from-ci"],
        [*args[:-2], d, c], [*args[:-2], a, d], [*args[:-2], b, a],
    ):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not output.exists()
    assert main([*args, *export]) == 0
    with ZipFile(output) as archive:
        sheets = [archive.read(n) for n in archive.namelist()]
    assert all(not any(c.observation.model_dump().values())
               for data in sheets for c in read_sheet(data).checks)
    sources = dict(zip(ids, states, strict=True))
    result = compare_sheet_plan(sources, "QA", raw.encode(), [filled_sheet(sheets[1])])
    assert [r.status for r in result.checks] == ["Missing", "Missing", "Inspect observation"]
    assert result.missing.sheets[0].reassessment.baseline == a
    states[0].review.tool_version = states[0].bundle.review.tool_version = "new"
    with pytest.raises(ValueError, match="original worksheet plan"):
        restore_sheet_plan(sources, "QA", raw.encode())


def test_plan_pins_ci_for_returns_and_missing_checks(tmp_path, capsys):
    from scopeproof_core.verification.sheet_pack import compare_sheet_plan
    from tests.verification.test_return_manifests import planned_returns

    states, returns, inputs = planned_returns()
    store = JsonReviewStore(tmp_path / "saved")
    sources = {s.review.review_id: s for s in states}
    a, b = sources
    before = {p: p.read_bytes() for p in (store.save(s) for s in states)}
    files = [tmp_path / f"report{i}.json" for i in range(3)]
    for path, data in zip(files, inputs, strict=True):
        path.write_bytes(data)
    current, other, previous = map(str, files)
    args = [
        "handoff", a, b, "--storage-dir", str(store.directory), "--plan-checks",
        "--reviewer", "Fixture QA", "--choose", a, "AC-03", "--choose", b, "AC-01",
        "--plan-ci", a, previous, "--plan-ci", b, other, "--plan-ci", a, current,
    ]
    assert main(args) == 0
    receipt = capsys.readouterr().out.encode()
    parsed = json.loads(receipt)
    pins = [tuple(item["planned_ci"]) for item in parsed["sheets"]]
    assert pins == [read_sheet(raw).planned_ci for raw in reversed(returns)]
    output = tmp_path / "sheets.zip"
    export = ["--sheet-zip", parsed["preview_sha256"], "--output", str(output)]
    files[0].write_bytes(inputs[0] + b"\n")
    with pytest.raises(SystemExit):
        main([*args, *export])
    assert not output.exists()
    invalid = json.loads(inputs[0])
    for run in invalid["runs"]:
        run["head_sha"] = "f" * 40
    files[0].write_text(json.dumps(invalid))
    with pytest.raises(SystemExit):
        main(args)
    assert "reviewed commit" in capsys.readouterr().err
    files[0].write_bytes(inputs[0])
    for pair in ((current, previous), (previous, previous), (previous, other)):
        changed = [*args]
        changed[-7], changed[-1] = pair
        with pytest.raises(SystemExit):
            main([*changed, *export])
        assert not output.exists()
    assert main([*args, *export]) == 0
    with ZipFile(output) as archive:
        issued = [read_sheet(archive.read(n)) for n in archive.namelist()]
    assert [s.planned_ci for s in issued] == pins
    assert all(not any(c.observation.model_dump().values()) for s in issued for c in s.checks)
    for term in (b"private_other_test", b"category_filter", b"ci.example.org", b"report0.json"):
        assert term not in receipt + output.read_bytes()
    diff = compare_sheet_plan(sources, "Fixture QA", receipt, returns[:1])
    assert [c.status for c in diff.checks] == ["Missing", "Inspect observation"]
    with ZipFile(BytesIO(diff.missing_archive(diff.preview_sha256))) as archive:
        blank = read_sheet(archive.read(archive.namelist()[0]))
        assert blank == issued[0]
    summary = reconcile_returns(sources, "Fixture QA", returns, manifests=inputs)
    assert summary.reviews[0].original_files(inputs) == (inputs[2], inputs[0])
    assert summary.reviews[1].original_files(inputs) == (inputs[1],)
    parsed["sheets"][0]["planned_ci"].reverse()
    with pytest.raises(ValueError):
        compare_sheet_plan(sources, "Fixture QA", json.dumps(parsed).encode(), returns)
    assert all(p.read_bytes() == content for p, content in before.items())


def test_compare_plan_and_reissue_only_unreturned_checks(tmp_path, capsys):
    from scopeproof_core.verification.session import export_session

    store = JsonReviewStore(tmp_path / "reviews")
    states = saved_pair(store)
    first = states[0]
    a, b = [s.review.review_id for s in states]
    args = plan_args(store, states)
    assert main([*args, "--choose", a, "AC-01"]) == 0
    receipt = tmp_path / "plan.json"
    receipt.write_text(capsys.readouterr().out)
    sheets = tmp_path / "returns.json"
    sheets.write_bytes(filled_sheet(export_session(first.bundle, "Private QA", ["AC-03", "AC-02"])))
    match = [
        "handoff", b, a, "--storage-dir", str(store.directory), "--reviewer", "Private QA",
        "--worksheet-plan", str(receipt), "--return-sheet", str(sheets),
    ]
    assert main(match) == 0
    raw = capsys.readouterr().out
    summary = json.loads(raw)
    assert "Private QA" not in raw and "Observed a missing header" not in raw
    assert first.bundle.criteria[2].text not in raw
    assert [(r["review_id"], r["criterion_id"], r["status"]) for r in summary["checks"]] == [
        (a, "AC-03", "Inspect observation"), (a, "AC-01", "Missing"),
        (b, "AC-01", "Missing"), (a, "AC-02", "Unrequested"),
    ]
    output = tmp_path / "missing.zip"
    flags = ["--missing-zip", summary["preview_sha256"], "--output", str(output)]
    original = sheets.read_bytes()
    sheets.write_bytes(original.replace(b"Observed a missing header", b"PRIVATE change"))
    with pytest.raises(SystemExit):
        main([*match, *flags])
    assert not output.exists()
    sheets.write_bytes(original)
    assert main([*match, *flags]) == 0
    with ZipFile(output) as archive:
        blanks = [read_sheet(archive.read(name)) for name in archive.namelist()]
    assert [s.context.review_id for s in blanks] == [a, b]
    for sheet in blanks:
        check, = sheet.checks
        assert check.criterion_id == "AC-01" and not any(check.observation.model_dump().values())
    with pytest.raises(SystemExit):
        main([*match, *flags])


def test_unmatched_or_stale_checks_never_count_as_returned(tmp_path):
    from scopeproof_core.verification.sheet_pack import compare_sheet_plan, sheet_plan

    first, other = saved_pair(JsonReviewStore(tmp_path / "saved"))
    a, b = [s.review.review_id for s in (first, other)]
    sources = {a: first, b: other}
    plan = sheet_plan(sources, "QA", [(a, "AC-01"), (a, "AC-03"), (b, "AC-01")])
    receipt = plan.model_dump_json().encode()
    one, two = [sheet.sheet.export().encode() for sheet in plan.sheets]
    doc = json.loads(one)
    doc["checks"][0]["question"] += " PRIVATE"
    doc["checks"][1]["observation"]["scenario"] = "PRIVATE scenario"
    changed = json.dumps(doc).encode()
    diff = compare_sheet_plan(sources, "QA", receipt, [filled_sheet(two), changed])
    assert [(r.files, r.status) for r in diff.checks] == [
        ((2,), "Changed plan"), ((2,), "Incomplete"), ((1,), "Inspect observation"),
    ]
    assert "PRIVATE" not in diff.model_dump_json()
    with pytest.raises(ValueError):
        diff.missing_archive(diff.preview_sha256)
    duplicate = compare_sheet_plan(sources, "QA", receipt, [two, filled_sheet(two), one])
    assert duplicate.checks[-1].status == "Repeated" and duplicate.checks[-1].files == (1, 2)
    for bad in (
        receipt.replace(b'{', b'{"format": "duplicate",', 1),
        receipt.replace(b"AC-03", b"AC-02"), receipt + b" " * (1024 * 1024),
    ):
        with pytest.raises(ValueError):
            compare_sheet_plan(sources, "QA", bad, [one])
    with pytest.raises(ValueError):
        compare_sheet_plan(sources, "Other", receipt, [two])
    first.review.tool_version = first.bundle.review.tool_version = "changed"
    with pytest.raises(ValueError):
        compare_sheet_plan(sources, "QA", receipt, [two])


def test_cli_export_returns_to_exact_reviews_and_never_replaces_files(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    first, other = states = saved_pair(store)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    args = plan_args(store, states)
    assert main(args) == 0
    raw = capsys.readouterr().out
    for private in ("Private QA", first.bundle.criteria[2].text, other.bundle.criteria[0].text):
        assert private not in raw
    plan = json.loads(raw)
    assert len(plan["sheets"]) == 2
    output = tmp_path / "checks.zip"
    commit = ["--sheet-zip", plan["preview_sha256"], "--output", str(output)]
    assert main([*args, *commit]) == 0
    zipped = output.read_bytes()
    with ZipFile(BytesIO(zipped)) as archive:
        assert archive.namelist() == [s["filename"] for s in plan["sheets"]]
        payloads = [archive.read(name) for name in archive.namelist()]
    for i, payload in enumerate(payloads):
        assert b"Private QA" not in payload
        assert sha256(payload).hexdigest() == plan["sheets"][i]["sha256"]
        sheet = read_sheet(payload)
        assert sheet.for_reviewer("Private QA") and not sheet.planned_ci
        assert sheet.context.review_id == states[i].review.review_id
        check, = sheet.checks
        assert check.criterion_id == ("AC-03" if i == 0 else "AC-01")
        assert not any(check.observation.model_dump().values())
    sources = {state.review.review_id: state for state in states}
    joined = reconcile_returns(sources, "Private QA", [filled_sheet(p) for p in reversed(payloads)])
    assert [row.file_number for row in joined.reviews] == [2, 1]
    with pytest.raises(SystemExit):
        main([*args, *commit])
    assert output.read_bytes() == zipped
    assert before == {p.name: p.read_bytes() for p in store.directory.glob("*.json")}


def test_reject_stale_reviewer_selection_or_closed_record_without_partial_archive(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "reviews")
    first, other = states = saved_pair(store)
    args = plan_args(store, states)
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    output = tmp_path / "checks.zip"
    export = ["--sheet-zip", preview["preview_sha256"], "--output", str(output)]
    for changed in (
        [v.replace("Private QA", "Other QA") for v in args],
        [v.replace("AC-03", "AC-01") for v in args],
        [*args, "--choose", other.review.review_id, "AC-01"],
        [*args, "--choose", "unselected", "AC-02"],
    ):
        with pytest.raises(SystemExit):
            main([*changed, *export])
    first.review.tool_version = first.bundle.review.tool_version = "changed"
    store.save(first)
    with pytest.raises(SystemExit):
        main([*args, *export])
    closed = accepted_report()
    store.save(closed)
    with pytest.raises(SystemExit):
        main(plan_args(store, [first, closed]))
    assert not output.exists()


def moved_requirement(store):
    from tests.storage.test_requirement_trace import trace_selection

    _, old, state, _ = trace_selection(store, current_decision=None)
    return {old.review.review_id: old, state.review.review_id: state}


def test_plan_moved_wording_only_by_explicit_target_and_rebuild_receipt(tmp_path, capsys):
    from scopeproof_core.verification.sheet_pack import restore_sheet_plan

    store = JsonReviewStore(tmp_path / "saved")
    records = moved_requirement(store)
    args = ["handoff", *records, "--storage-dir", str(store.directory)]
    assert main([*args, "--reassess"]) == 0
    summary = capsys.readouterr().out
    pair, = json.loads(summary)["comparisons"]
    lead, = pair["wording_leads"]
    assert lead == dict(
        baseline_id="AC-01", decision="accepted_exception", id_reused=True,
        target_ids=["AC-02"], open_ids=["AC-02"],
    )
    args.extend(["--plan-checks", "--reviewer", "QA", "--from-reassessment", *records])
    assert main(args) == 0
    default = json.loads(capsys.readouterr().out)
    assert default["sheets"][0]["criteria"] == ["AC-01"]
    args.extend(["--choose", "changed", "AC-02"])
    assert main(args) == 0
    raw = capsys.readouterr().out
    for secret in ("Invoice totals", "Private author", "Private reviewer", "Private rationale"):
        assert secret not in summary + raw
    plan = restore_sheet_plan(records, "QA", raw.encode())
    issued, = plan.sheets
    assert issued.criteria == ("AC-02",)
    row, = issued.reassessment.changes
    assert row.previous_decision is None and row.current_decision is None
    assert any("AC-01" in s and "accepted exception" in s for s in row.reasons)
    check, = issued.sheet.checks
    assert not any(check.observation.model_dump().values())
    with pytest.raises(ValueError):
        restore_sheet_plan(records, "QA", raw.replace("accepted exception", "accepted").encode())
    assert all(store.load(k) == state for k, state in records.items())


def test_duplicate_wording_leads_keep_decided_checks_separate(tmp_path):
    from scopeproof_core.verification.reassessment import compare_for_rechecks
    from scopeproof_core.verification.sheet_pack import sheet_plan
    from tests.storage.test_requirement_trace import trace_selection

    store = JsonReviewStore(tmp_path)
    _, baseline, current, _ = trace_selection(store, duplicate=True)
    records = {"baseline": baseline, "changed": current}
    brief = compare_for_rechecks(baseline.bundle, current.bundle)
    lead, = brief.wording_leads
    assert lead.target_ids == ("AC-02", "AC-03") and lead.open_ids == ("AC-03",)
    pairs = [("baseline", "changed")]
    with pytest.raises(ValueError):
        sheet_plan(records, "QA", [("changed", "AC-02")], reassessments=pairs)
    result = sheet_plan(records, "QA", [("changed", "AC-03")], reassessments=pairs)
    assert result.sheets[0].criteria == ("AC-03",)


def paired_plan(store):
    states = saved_pair(store)
    records = {s.review.review_id: s for s in states}
    first, _ = records
    args = [*plan_args(store, states), "--choose", first, "AC-01"]
    return records, [*args, "--check-together", first, "AC-01", "AC-03", "order"]


def test_paired_assignment_survives_partial_returns_and_keeps_other_pr_separate(tmp_path, capsys):
    from scopeproof_core.verification.assignment_progress import follow_up_plan
    from scopeproof_core.verification.sheet_pack import compare_sheet_plan, restore_sheet_plan

    records, args = paired_plan(JsonReviewStore(tmp_path))
    assert main(args) == 0
    raw = capsys.readouterr().out.encode()
    plan = restore_sheet_plan(records, "Private QA", raw)
    assert b"Private QA" not in raw
    first, other = plan.sheets
    assert first.criteria == ("AC-03", "AC-01")
    pair = first.interaction
    assert pair.checks == ("AC-01", "AC-03") and pair.focus == "order"
    assert all(c.interaction == pair for c in first.sheet.checks)
    assert other.interaction is None and other.sheet.checks[0].interaction is None
    assert first.sheet.schema_version.endswith("-v3") and other.sheet.schema_version.endswith("-v1")
    issued = plan.archive(plan.preview_sha256)
    data = json.loads(filled_sheet(first.sheet.export()))
    data["checks"].pop()
    files = [json.dumps(data).encode(), filled_sheet(other.sheet.export())]
    comparison = compare_sheet_plan(records, "Private QA", raw, files)
    assert [c.status for c in comparison.checks] == [
        "Inspect observation", "Missing", "Inspect observation",
    ]
    follow_up = follow_up_plan(records, "Private QA", issued, files)
    for pending in (comparison.missing, follow_up):
        restored = restore_sheet_plan(records, "Private QA", pending.model_dump_json().encode())
        member, = restored.sheets
        assert member.criteria == ("AC-01",) and member.interaction == pair
        check, = member.sheet.checks
        assert check == first.sheet.checks[1]
        assert "AC-03 is outside" in member.sheet.interaction_text(check)
    with pytest.raises(ValueError):
        restore_sheet_plan(records, "Private QA", raw.replace(b"Reset to", b"Approved in"))


def test_reject_unselected_or_repeated_assignment_pair_and_stale_preview(tmp_path, capsys):
    records, args = paired_plan(JsonReviewStore(tmp_path))
    assert main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    first, second = records
    target = tmp_path / "wrong.zip"
    for invalid in (
        [*args[:-4], second, "AC-01", "AC-03", "order"],
        [*args[:-3], "AC-01", "AC-01", "order"],
        [*args[:-3], "AC-01", "AC-02", "order"],
        [*args[:-1], "approve"],
        [*args, "--check-together", first, "AC-03", "AC-01", "order"],
        [*args[:-3], "AC-03", "AC-01", "order", "--sheet-zip", receipt["preview_sha256"],
         "--output", str(target)],
    ):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out and not target.exists()


def split_requirements(store):
    from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
    from scopeproof_core.reviews.lifecycle import new_review_state
    from tests.reviews.test_comparison import bundle_with, evidence
    from tests.storage.test_requirement_trace import trace_selection
    from tests.verification.test_plan import _refresh

    _, old, _, _ = trace_selection(store, current_decision=None)
    head = "f" * 40
    definitions = {
        "AC-03": "Show the invoice subtotal without sales tax.",
        "AC-04": "Include sales tax in the final invoice totals.",
        "AC-05": "Allow search by customer number.",
    }
    bundle = bundle_with(*(
        evidence(f"EV-{cid}", sha=head, criterion_id=cid) for cid in definitions
    ), head_sha=head)
    bundle.review.review_id = "split"
    for c in bundle.criteria:
        c.text = definitions[c.criterion_id]
    bundle.source_text = "\n".join(definitions.values())
    bundle.review.criteria_source_provenance = build_criteria_source_provenance(
        source_uri="https://example.test/private", source_text=bundle.source_text,
        criteria=bundle.criteria, confirmed_by="Private author",
        confirmed_at=bundle.review.created_at,
    )
    _refresh(bundle)
    current = new_review_state(bundle)
    store.save(current)
    return {"baseline": old, "split": current}


def split_args(store):
    return ["handoff", "baseline", "split", "--storage-dir", str(store.directory),
            "--plan-checks", "--from-reassessment", "baseline", "split", "--reviewer", "QA",
            "--recheck-link", "split", "AC-01", "AC-03",
            "--recheck-link", "split", "AC-01", "AC-04"]


def test_reassess_one_decision_split_across_rewritten_checks_and_reissue_missing(tmp_path, capsys):
    from scopeproof_core.verification.sheet_pack import compare_sheet_plan, restore_sheet_plan

    store = JsonReviewStore(tmp_path)
    records = split_requirements(store)
    args = split_args(store)
    assert main([*args, "--check-together", "split", "AC-03", "AC-04", "overlap"]) == 0
    raw = capsys.readouterr().out.encode()
    for secret in (b"Private author", b"Private reviewer", b"Private rationale", b"invoice"):
        assert secret not in raw
    plan = restore_sheet_plan(records, "QA", raw)
    issued, = plan.sheets
    assert issued.criteria == ("AC-03", "AC-04") and issued.interaction
    review = issued.reassessment
    assert review.baseline == "baseline"
    assert [(r.baseline_id, r.target_id) for r in review.links] == [
        ("AC-01", "AC-03"), ("AC-01", "AC-04"),
    ]
    for row in review.changes:
        assert row.previous_decision is None and row.current_decision is None
        assert any("AC-01" in r and "accepted exception" in r for r in row.reasons)
    assert all(not any(t.observation.model_dump().values()) for t in issued.sheet.checks)
    assert "Private rationale" not in issued.sheet.export()
    assert "Invoice totals include tax" not in issued.sheet.export()
    one = json.loads(filled_sheet(issued.sheet.export()))
    one["checks"].pop()
    diff = compare_sheet_plan(records, "QA", raw, [json.dumps(one).encode()])
    pending = restore_sheet_plan(records, "QA", diff.missing.model_dump_json().encode())
    row, = pending.sheets
    assert row.criteria == ("AC-04",) and row.reassessment.links == review.links[1:]
    tampered = json.loads(raw)
    tampered["sheets"][0]["reassessment"]["links"][0]["target_id"] = "AC-05"
    with pytest.raises(ValueError):
        restore_sheet_plan(records, "QA", json.dumps(tampered).encode())
    output = tmp_path / "invalid.zip"
    with pytest.raises(SystemExit):
        main([*args[:-4], "--sheet-zip", plan.preview_sha256, "--output", str(output)])
    assert not output.exists() and all(store.load(k) == v for k, v in records.items())


def test_rewrite_requires_affected_decision_and_distinct_open_target(tmp_path):
    from scopeproof_core.verification.sheet_pack import sheet_plan
    from tests.storage.test_requirement_trace import trace_selection

    store = JsonReviewStore(tmp_path)
    _, baseline, decided, _ = trace_selection(store)
    pair = [("baseline", "changed")]
    records = {"baseline": baseline, "changed": decided}
    for links in (
        [("changed", "AC-01", "AC-02")],
        [("changed", "AC-99", "AC-01")],
        [("other", "AC-01", "AC-01")],
        [("changed", "AC-01", "AC-01")] * 2,
    ):
        with pytest.raises(ValueError):
            sheet_plan(records, "QA", [], reassessments=pair, recheck_links=links)
    with pytest.raises(ValueError):
        sheet_plan(records, "QA", [], recheck_links=[("changed", "AC-01", "AC-01")])


def test_merge_two_earlier_decisions_into_one_blank_check_without_inheriting_either(tmp_path):
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
    from scopeproof_core.verification.sheet_pack import restore_sheet_plan, sheet_plan

    store = JsonReviewStore(tmp_path)
    records = split_requirements(store)
    previous = records["split"]
    for cid in ("AC-03", "AC-04"):
        previous = append_resolution(previous, ResolutionEvent(
            criterion_id=cid, decision=HumanDecision.ACCEPTED_EXCEPTION,
            comment="Private rationale", reviewer="Private reviewer",
        ))
    builds = {"split": previous, "anchor": store.load("anchor")}
    request = sheet_plan(
        builds, "QA", [], reassessments=[("split", "anchor")],
        recheck_links=[("anchor", "AC-03", "AC-01"), ("anchor", "AC-04", "AC-01")],
    )
    plan = restore_sheet_plan(builds, "QA", request.model_dump_json().encode())
    row, = plan.sheets
    assert row.criteria == ("AC-01",) and len(row.reassessment.links) == 2
    reasons = row.reassessment.changes[0].reasons
    assert all(any(cid in s for s in reasons) for cid in ("AC-03", "AC-04"))
    assert not any(row.sheet.checks[0].observation.model_dump().values())


def worksheet_pair_reply(prompt):
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirements"}
    assert len(request["requirements"]) == 2
    return json.dumps({
        "context": request["context"],
        "pairs": [{"first": 2, "second": 1, "focus": "order"}],
    })


def test_assistant_pair_stays_local_and_expires_with_the_full_plan(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "records")
    records, manual = paired_plan(store)
    key, peer = records
    args = manual[:-5]
    assert main([*args, "--pair-request", key]) == 0
    prompt = capsys.readouterr().out
    assert all(x not in prompt for x in (
        "AC-01", key, peer, "Private QA", "category_filter", records[key].review.head_sha,
    ))
    reply = tmp_path / "pair.json"
    raw = worksheet_pair_reply(prompt)
    reply.write_text(raw)
    inspect = [*args, "--pair-reply", key, str(reply)]
    assert main(inspect) == 0
    menu = json.loads(capsys.readouterr().out)
    option, = menu["options"]
    assert option["checks"] == ["AC-01", "AC-03"] and "reverse the order" in option["guide"]
    assert "AC-02" not in option["guide"]
    select = ["--use-pair", key, "1", menu["preview_sha256"]]
    assert main([*inspect, *select]) == 0
    receipt = capsys.readouterr().out
    assert main(manual) == 0 and receipt == capsys.readouterr().out
    assert json.loads(raw)["context"] not in receipt
    path = tmp_path / "checks.zip"
    issue = ["--sheet-zip", json.loads(receipt)["preview_sha256"], "--output", str(path)]
    for extra in (
        issue, [*select, *manual[-5:]], [*select, *select],
        [*select, "--choose", peer, "AC-02"], [*select[:-1], "f" * 64],
    ):
        with pytest.raises(SystemExit):
            main([*inspect, *extra])
        assert not path.exists() and not capsys.readouterr().out
    for changed in (raw + " ", raw.replace('"order"', '"overlap"'),
                    raw.replace('"order"', '"order", "decision":"accepted"')):
        reply.write_text(changed)
        with pytest.raises(SystemExit):
            main([*inspect, *select, *issue])
        assert not path.exists() and not capsys.readouterr().out
    reply.write_text(raw)
    assert main([*inspect, *select, *issue]) == 0
    with ZipFile(path) as z:
        first, other = [read_sheet(z.read(n)) for n in z.namelist()]
    assert all(c.interaction.checks == ("AC-01", "AC-03") for c in first.checks)
    assert other.checks[0].interaction is None
    assert not any(any(c.observation.model_dump().values()) for c in (*first.checks, *other.checks))
    assert all(store.load(k) == s for k, s in records.items())


def test_pair_reply_is_bound_to_peer_ci_and_shows_local_recovery():
    from scopeproof_core.verification.sheet_pack import sheet_plan
    from tests.verification.test_return_manifests import planned_returns

    states, _, (current, other, previous) = planned_returns()
    sources = {s.review.review_id: s for s in states}
    a, b = sources

    def plan(peer):
        return sheet_plan(
            sources, "Fixture QA", [(a, "AC-03"), (a, "AC-01"), (b, "AC-01")],
            manifests={a: [previous, current], b: [peer]},
        )

    selected = plan(other)
    prompt = selected.pair_request(a).prompt()
    assert sha256(current).hexdigest() not in prompt and "category_filter" not in prompt
    raw = worksheet_pair_reply(prompt)
    guide = selected.pair_menu(sources, a, raw).options[0].guide
    assert sha256(current).hexdigest() in guide and "CI follow-up" in guide
    assert "category_filter" not in guide and "AC-02" not in guide
    with pytest.raises(ValueError, match="selection changed"):
        plan(other + b"\n").pair_menu(sources, a, raw)
    with pytest.raises(ValueError):
        selected.pair_request(b)
