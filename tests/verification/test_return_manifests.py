"""Restore the exact planned CI inputs without trusting filenames or file order."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.schemas.models import normalized_criteria_sha256
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.handoff_returns import reconcile_returns
from scopeproof_core.verification.session import export_session
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.saved_comparison_fixture import saved_requirements_states
from tests.verification.test_session import filled_sheet


def planned_returns():
    first, _, _, earlier, current = ci_comparison_inputs()
    other = saved_requirements_states()[0]
    alternate = json.loads(current)
    alternate.update(
        repository=other.review.repository, pr_number=other.review.pr_number,
        criteria_sha256=normalized_criteria_sha256(other.bundle.criteria),
        expected_tests={"AC-01": ["private_other_test"]},
        runs=[dict(
            run_id="other", head_sha=other.review.head_sha,
            outcomes={"private_other_test": "failed"},
            source_url="https://ci.example.org/other",
        )],
    )
    single = json.dumps(alternate).encode()
    sheets = [
        filled_sheet(export_session(
            state.bundle, "Fixture QA", [cid],
            planned_ci=tuple(sha256(p).hexdigest() for p in inputs),
        ))
        for state, cid, inputs in ((other, "AC-01", [single]), (first, "AC-03", [earlier, current]))
    ]
    return [first, other], sheets, [current, single, earlier]


def test_restore_comparison_only_for_the_exact_ordered_worksheet(tmp_path, capsys):
    from tests.storage.test_ci_queue import saved_comparison

    states, sheets, inputs = planned_returns()
    store = JsonReviewStore(tmp_path / "reviews")
    for state in states:
        store.save(state)
    args = ["handoff", *(s.review.review_id for s in states), "--reviewer", "Fixture QA",
            "--storage-dir", str(store.directory)]
    for i, raw in enumerate(sheets):
        file = tmp_path / f"return{i}.json"
        file.write_bytes(raw)
        args.extend(["--return-sheet", str(file)])
    pair = tmp_path / "comparison.json"
    pair.write_bytes(saved_comparison(states[0], inputs))
    other = tmp_path / "other.json"
    other.write_bytes(inputs[1])
    args.extend(["--manifest", str(pair), "--manifest", str(other)])
    assert main(args) == 0
    a, b = json.loads(capsys.readouterr().out)["reviews"]
    assert [f["file_number"] for f in a["planned_inputs"]] == [1, 2]
    assert b["planned_inputs"][0]["file_number"] == 3
    assert a["checks"][0]["status"] == "Inspect observation"
    pair.write_bytes(saved_comparison(states[0], inputs[::-1]))
    with pytest.raises(SystemExit):
        main(args)
    assert not capsys.readouterr().out


def test_match_by_exact_bytes_and_restore_only_a_complete_plan(tmp_path, capsys):
    states, sheets, inputs = planned_returns()
    sources = {s.review.review_id: s for s in states}
    records = [JsonReviewStore(tmp_path).save(state) for state in states]
    before = [p.read_bytes() for p in records]
    args = ["handoff", *sources, "--reviewer", "Fixture QA", "--storage-dir", str(tmp_path)]
    for flag, files in (("--return-sheet", sheets), ("--manifest", inputs)):
        for index, data in enumerate(files):
            path = tmp_path / f"{flag}{index}"
            path.write_bytes(data)
            args.extend((flag, str(path)))
    assert main(args) == 0
    raw = capsys.readouterr().out
    excluded = ("private_other_test", "category_filter", "Observed", "https:")
    assert not any(t in raw for t in excluded)
    a, b = json.loads(raw)["reviews"]
    assert [f["file_number"] for f in a["planned_inputs"]] == [3, 1]
    assert [f["file_number"] for f in b["planned_inputs"]] == [2]
    assert a["checks"][0]["status"] == b["checks"][0]["status"] == "Inspect observation"
    modified = [*inputs[:2], inputs[2] + b"\n"]
    summary = reconcile_returns(sources, "Fixture QA", sheets, manifests=modified)
    assert summary.unmatched_manifests == (3,)
    assert summary.reviews[0].checks[0].status == "Restore CI inputs"
    assert summary.reviews[1].checks[0].status == "Inspect observation"
    assert [p.read_bytes() for p in records] == before


def test_even_matching_digests_need_an_exact_build_and_eligible_sheet():
    states, sheets, inputs = planned_returns()
    state = states[0]
    sources = {state.review.review_id: state}
    wrong = json.loads(inputs[0])
    for run in wrong["runs"]:
        run["head_sha"] = "f" * 40
    for payload in [inputs[1], json.dumps(wrong).encode()]:
        sheet = filled_sheet(export_session(
            state.bundle, "Fixture QA", ["AC-01"], planned_ci=(sha256(payload).hexdigest(),),
        ))
        with pytest.raises(ValueError, match="reviewed commit"):
            reconcile_returns(sources, "Fixture QA", [sheet], manifests=[payload])
    with pytest.raises(ValueError, match="once"):
        reconcile_returns(sources, "Fixture QA", [sheets[1]], manifests=[inputs[0], inputs[0]])
    with pytest.raises(ValueError):
        reconcile_returns(sources, "Fixture QA", [sheets[1]], manifests=[b"x" * (1024**2 + 1)])
