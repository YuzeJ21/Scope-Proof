"""A saved CI pair accompanies one offline check, without changing the saved review."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import (
    MAX_CI_CONTINUATION_BYTES,
    export_ci_continuation,
)
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.cli.test_plan_check import _refused, _saved


def _pair(tmp_path, update=None):
    state, _, _, previous, current = ci_comparison_inputs()
    if update:
        data = json.loads(current)
        update(data)
        current = json.dumps(data).encode()
    comparison = compare_ci_status(state.bundle, previous, current)
    file = tmp_path / "pair.json"
    file.write_text(export_ci_continuation(comparison), encoding="utf-8")
    record, args = _saved(tmp_path, state)
    return record, [*args, "--saved-comparison", str(file)], file, previous, current


def test_paired_check_retains_attempts_without_other_requirements(tmp_path, capsys):
    record, args, file, previous, current = _pair(tmp_path)
    before = record.read_bytes(), file.read_bytes()
    args[5] = "AC-02"
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "Supplied CI for AC-02" in output and "row_entitlement" in output
    assert "Previous input · Explicitly skipped → Current input · Failed" in output
    assert "#1 Other commit (Passed) · #2 Explicitly skipped · #3 Failed" in output
    assert "AC-02 #1" in output and "#3 · B-targeted" in output
    assert "Inspect the failed checks" in output and "cannot grant acceptance" in output
    for payload in (previous, current):
        assert sha256(payload).hexdigest() in output
        assert all(r["head_sha"] in output for r in json.loads(payload)["runs"])
    assert "category_filter" not in output and "csv_header" not in output
    assert "ci.example.invalid" not in output
    assert before == (record.read_bytes(), file.read_bytes())


@pytest.mark.parametrize(("outcome", "expected"), [
    ("passed", "Conflicting results on this commit"),
    ("skipped", "Failure without a retest · Explicitly skipped"),
    ("omitted", "Failure without a retest · No result supplied"),
    ("removed", "Failure without a retest · Mapping removed"),
    ("moved", "No longer mapped to AC-01"),
])
def test_changed_result_never_silently_clears_a_previous_failure(
    tmp_path, capsys, outcome, expected,
):
    def update(data):
        run = data["runs"][-1]
        data["runs"] = [run]
        run["source_url"] = "https://github.com/constructed/export/actions/runs/78/attempts/3/job/8"
        if outcome in {"removed", "moved"}:
            del data["expected_tests"]["AC-01"]
        if outcome == "moved":
            data["expected_tests"]["AC-02"].append("category_filter")
            run["outcomes"]["category_filter"] = "passed"
        elif outcome in {"removed", "omitted"}:
            del run["outcomes"]["category_filter"]
        else:
            run["outcomes"]["category_filter"] = outcome

    record, args, _, _, _ = _pair(tmp_path, update)
    before = record.read_bytes()
    assert main(args) == 0
    output = capsys.readouterr().out
    assert expected in output and "#2 Failed" in output
    if outcome in {"moved", "removed"}:
        assert "Current · No tests mapped to AC-01" in output
    else:
        assert "Run 78 · Attempt 3 · Job 8" in output
    if outcome in {"passed", "moved"}:
        assert "Conflicting results on this commit · Unknown" in output
        assert "Previous · B (Failed)" in output and "Current · B-targeted (Passed)" in output
    if outcome == "passed":
        assert "Reconcile conflicting results" in output and "#1 Passed" in output
    assert record.read_bytes() == before


@pytest.mark.parametrize(("outcome", "expected"), [
    ("passed", "Conflicting results on this commit · Unknown"),
    ("skipped", "Failure without a retest · Explicitly skipped"),
    ("removed", "Failure without a retest · Mapping removed"),
    ("missing", "Failure without a retest · No result supplied"),
])
def test_opt_in_worksheet_rechecks_use_positions_without_identifiers(
    tmp_path, capsys, outcome, expected,
):
    def update(data):
        run = data["runs"][-1]
        data["runs"] = [run]
        if outcome == "removed":
            del data["expected_tests"]["AC-01"]
        if outcome in ("removed", "missing"):
            del run["outcomes"]["category_filter"]
        else:
            run["outcomes"]["category_filter"] = outcome

    record, args, pair, previous, current = _pair(tmp_path, update)
    before = record.read_bytes(), pair.read_bytes()
    prior, latest = tmp_path / "prior.json", tmp_path / "latest.json"
    prior.write_bytes(previous)
    latest.write_bytes(current)
    flags = ["--focus", "repeat", "--include-ci-rechecks"]
    assert main([*args, *flags[:-1]]) == 0
    plain = capsys.readouterr().out
    assert "CI rechecks" not in plain and sha256(previous).hexdigest() not in plain
    assert main([*args, *flags]) == 0
    copied = capsys.readouterr().out
    assert copied.startswith(plain) and copied.count("Observed result  ____") == 2
    section = copied.split("CI rechecks · AC-01")[1]
    assert expected in section and "Previous · AC-01 #1 · Failed" in section
    assert "cannot grant acceptance" in section
    assert all(sha256(data).hexdigest() in section for data in (previous, current))
    for value in ("category_filter", "row_entitlement", "B-targeted", "https://", "AC-02"):
        assert value not in section
    raw = [*args[:-2], "--manifest", str(latest), "--previous-manifest", str(prior)]
    assert main([*raw, *flags]) == 0 and capsys.readouterr().out == copied
    assert main([*raw[:-2], *flags]) == 0
    single = capsys.readouterr().out
    assert "Previous" not in single and "Failure without a retest" not in single
    if outcome == "removed":
        assert "No tests mapped" in single
    if outcome == "missing":
        assert "No result" in single
    assert before == (record.read_bytes(), pair.read_bytes())


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("outcome", ["skipped", "missing", "stale", "failed"])
def test_worksheet_keeps_one_sided_conflict_with_its_actual_observations(
    tmp_path, capsys, reverse, outcome,
):
    state, source, *_ = ci_comparison_inputs()
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    run = source.runs[-1]
    test = "category_filter"
    source.expected_tests = {"AC-01": [test]}
    run.outcomes = {test: "failed"}
    source.runs = [run, run.model_copy(update={
        "run_id": "private_retry", "outcomes": {test: "passed"},
    })]
    both = source.model_dump_json().encode()
    source.runs = [run]
    if outcome == "stale":
        source.runs.append(run.model_copy(update={"run_id": "remote", "head_sha": "f" * 40}))
    run.outcomes = {} if outcome in {"missing", "stale"} else {test: outcome}
    other = source.model_dump_json().encode()
    ordered = (other, both) if reverse else (both, other)
    pair = tmp_path / "pair.json"
    pair.write_text(export_ci_continuation(compare_ci_status(state.bundle, *ordered)))
    assert main([*args, "--focus", "repeat", "--include-ci-rechecks",
                 "--saved-comparison", str(pair)]) == 0
    section = capsys.readouterr().out.split("CI rechecks · AC-01")[-1]
    previous, current = section.split("Current input SHA-256")
    conflict, single = (current, previous) if reverse else (previous, current)
    message = "Conflicting results on this commit · Unknown"
    assert message in conflict and "#1 Failed · #2 Passed" in conflict
    assert (message in single) == (outcome == "failed")
    if outcome != "failed":
        side = "current" if reverse else "previous"
        assert f"See the disagreement in the {side} input" in single
    assert test not in section and "private_retry" not in section
    assert record.read_bytes() == before


def test_worksheet_tracks_test_identifiers_across_reordering_and_replacement(tmp_path, capsys):
    state, source, *_ = ci_comparison_inputs()
    record, args = _saved(tmp_path, state)
    original = record.read_bytes()
    source.runs = [source.runs[-1]]
    before, after = tmp_path / "previous.json", tmp_path / "current.json"
    for path, names in (
        (before, ["private_a", "private_b", "private_old"]),
        (after, ["private_b", "private_a", "private_new"]),
    ):
        source.expected_tests = {"AC-01": names}
        source.runs[0].outcomes = dict.fromkeys(names, "passed")
        source.runs[0].outcomes["private_a"] = "failed"
        path.write_bytes(source.model_dump_json().encode())
    pair = tmp_path / "pair.json"
    pair.write_text(export_ci_continuation(compare_ci_status(
        state.bundle, before.read_bytes(), after.read_bytes(),
    )))
    flags = [*args, "--focus", "repeat", "--include-ci-rechecks"]
    assert main([*flags, "--saved-comparison", str(pair)]) == 0
    copied = capsys.readouterr().out
    section = copied.split("CI rechecks · AC-01")[-1]
    assert "Previous · AC-01 #1 · Failed · Same identifier in current input · AC-01 #2" in section
    assert "Previous · AC-01 #2 · Passed · Same identifier in current input · AC-01 #1" in section
    assert "Previous · AC-01 #3 · Passed · No longer mapped here" in section
    assert "Current · AC-01 #3 · Passed · Newly mapped here" in section
    assert section.count("Newly mapped here") == 1 and "private_" not in section
    assert "Conflicting results" not in section
    raw = [*flags, "--manifest", str(after)]
    assert main([*raw, "--previous-manifest", str(before)]) == 0
    assert capsys.readouterr().out == copied
    assert main(raw) == 0
    single = capsys.readouterr().out
    assert "Same identifier" not in single and "Newly mapped" not in single
    assert record.read_bytes() == original


def test_worksheet_points_only_to_previous_rows_that_lost_an_observation(tmp_path, capsys):
    state, source, *_ = ci_comparison_inputs()
    record, args = _saved(tmp_path, state)
    original = record.read_bytes()
    run = source.runs[-1]
    run.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}
    source.runs = [run]
    for n in (1, 2, 3):
        source.runs.append(run.model_copy(update={
            "run_id": f"79/attempts/{n}", "source_url": f"https://ci.example.org/private/{n}",
            "outcomes": dict(run.outcomes),
        }))
    before = source.model_dump_json().encode()
    source.runs[2].outcomes["category_filter"] = "skipped"
    del source.runs[3].outcomes["category_filter"]
    after = source.model_dump_json().encode()
    pair = tmp_path / "review.json"
    pair.write_text(export_ci_continuation(compare_ci_status(state.bundle, before, after)))
    flags = ["--focus", "repeat", "--include-ci-rechecks", "--saved-comparison", str(pair)]
    assert main([*args, *flags]) == 0
    trace = capsys.readouterr().out.split("CI rechecks · AC-01")[-1]
    first, second = trace.split("Current input SHA-256")
    assert "Check previous report rows #3, #4" in first
    assert "Check previous report" not in second
    assert "Current · AC-01 #1 · Passed" in second
    assert all(s not in trace for s in ("category_filter", "79/attempts", "private/"))
    args[5] = "AC-02"
    assert main([*args, *flags]) == 0 and "Check previous report" not in capsys.readouterr().out
    pair.write_text(export_ci_continuation(compare_ci_status(state.bundle, before, before)))
    args[5] = "AC-01"
    assert main([*args, *flags]) == 0 and "Check previous report" not in capsys.readouterr().out
    assert record.read_bytes() == original


def test_worksheet_keeps_resolved_source_problems_only_with_the_previous_input(tmp_path, capsys):
    state, source, *_ = ci_comparison_inputs()
    record, args = _saved(tmp_path, state)
    original = record.read_bytes()
    first = source.runs[-1]
    first.outcomes = {"category_filter": "passed"}
    first.run_id = "79/attempts/1"
    first.source_url = "https://ci.example.org/private/1"
    second = first.model_copy(update={"run_id": "79/attempts/2"})
    source.runs = [first, second]
    before = source.model_dump_json().encode()
    second.source_url = "https://ci.example.org/private/2"
    after = source.model_dump_json().encode()
    pair = tmp_path / "review.json"
    pair.write_text(export_ci_continuation(compare_ci_status(state.bundle, before, after)))
    flags = ["--focus", "repeat", "--include-ci-rechecks", "--saved-comparison", str(pair)]
    assert main([*args, *flags]) == 0
    text = capsys.readouterr().out.split("CI rechecks · ")[-1]
    previous, current = text.split("Current input SHA-256")
    warning = "Previous input · Check earlier source attribution"
    assert warning in previous.split("Previous input SHA-256")[-1]
    assert warning not in current and "Repeated source" not in text
    assert "private" not in text and "79/attempts" not in text
    args[5] = "AC-02"
    assert main([*args, *flags]) == 0 and warning not in capsys.readouterr().out
    assert record.read_bytes() == original


def test_worksheet_source_rechecks_follow_the_affected_requirement_and_exact_input(
    tmp_path, capsys,
):
    def update(data):
        first = data["runs"][1]
        first.update(
            run_id="77/attempts/1", source_url="https://ci.example.org/private-report",
            outcomes={"category_filter": "passed"},
        )
        data["runs"] = [first, dict(
            first, run_id="77/attempts/3", source_url="https://CI.example.org:443/private-report",
        )]

    record, args, pair, previous, current = _pair(tmp_path, update)
    original = record.read_bytes(), pair.read_bytes()
    prior, latest = tmp_path / "prior.json", tmp_path / "latest.json"
    prior.write_bytes(previous)
    latest.write_bytes(current)
    flags = ["--focus", "repeat", "--include-ci-rechecks"]
    raw = [*args[:-2], "--manifest", str(latest), "--previous-manifest", str(prior)]

    def sheet(inputs):
        assert main([*inputs, *flags]) == 0
        return capsys.readouterr().out.split("CI rechecks · ")[-1]

    combined = sheet(args)
    assert combined == sheet(raw)
    for section in (combined, sheet(raw[:-2])):
        assert "Current · AC-01 #1 · Passed" in section
        assert "Repeated source" in section and "Incomplete attempt history" in section
        for private in ("77/attempts", "private-report", "https://", "category_filter"):
            assert private not in section
    args[5] = "AC-02"
    other = sheet(args)
    assert "Repeated source" not in other and "Incomplete attempt history" not in other
    assert original == (record.read_bytes(), pair.read_bytes())


@pytest.mark.parametrize("extra", ["skipped", None])
def test_worksheet_separates_skips_and_missing_attempts_from_the_effective_result(
    tmp_path, capsys, extra,
):
    def update(data):
        data["runs"][1]["outcomes"]["category_filter"] = "passed"
        if extra is None:
            del data["runs"][2]["outcomes"]["category_filter"]

    record, args, saved, previous, current = _pair(tmp_path, update)
    before = record.read_bytes(), saved.read_bytes()
    prior, latest = tmp_path / "prior.json", tmp_path / "latest.json"
    prior.write_bytes(previous)
    latest.write_bytes(current)
    flags = ["--focus", "repeat", "--include-ci-rechecks"]
    single = [*args[:-2], "--manifest", str(latest)]
    assert main([*single, *flags]) == 0
    one = capsys.readouterr().out.split("Current input SHA-256")[1]
    assert "Current · AC-01 #1 · Passed" in one
    third = "Explicitly skipped" if extra else "No result"
    assert f"Report rows · #1 Other commit (Passed) · #2 Passed · #3 {third}" in one
    assert "Failed" not in one
    assert main([*args, *flags]) == 0
    paired = capsys.readouterr().out
    earlier, later = paired.split("Current input SHA-256")
    assert "Report rows · #1 Other commit (Passed) · #2 Failed" in earlier
    assert "Conflicting results" in later and one.split("Report rows")[1] in later
    for value in ("category_filter", "row_entitlement", "B-targeted", "https://", "AC-02"):
        assert value not in paired
    assert main([*single, "--previous-manifest", str(prior), *flags]) == 0
    assert capsys.readouterr().out == paired
    assert before == (record.read_bytes(), saved.read_bytes())


def test_worksheet_rechecks_are_local_and_require_ci_and_a_worksheet(tmp_path, capsys):
    record, args, pair, previous, current = _pair(tmp_path)
    before = record.read_bytes(), pair.read_bytes()
    flag = "--include-ci-rechecks"
    _refused([*args[:-2], "--focus", "repeat", flag], capsys, "CI input")
    _refused([*args, flag], capsys, "worksheet")
    args.extend(["--reviewer", "QA"])
    _refused([*args, "--idea-request", flag], capsys, "worksheet")
    assert main([*args, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    assert "CI rechecks" not in prompt and sha256(current).hexdigest() not in prompt
    request = json.loads(prompt.splitlines()[-1])
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"context": request["context"], "ideas": [
        {"quote": request["requirement"], "focus": "repeat"},
    ]}))
    read = [*args, "--idea-reply", str(reply), "--worksheet", "1", flag]
    assert main(read) == 0
    copied = capsys.readouterr().out
    assert "Current · AC-01 #1 · Failed" in copied and sha256(current).hexdigest() in copied
    assert before == (record.read_bytes(), pair.read_bytes())
    pair.write_text(export_ci_continuation(
        compare_ci_status(ci_comparison_inputs()[0].bundle, current, previous),
    ))
    _refused(read, capsys, "different check")
    assert record.read_bytes() == before[0]


def test_replaced_pair_invalidates_local_ideas_and_never_leaks_into_prompt(tmp_path, capsys):
    record, args, file, previous, current = _pair(tmp_path)
    before = record.read_bytes()
    args.extend(["--reviewer", "QA"])
    assert main([*args, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    for value in ("B-targeted", "row_entitlement", sha256(current).hexdigest()):
        assert value not in prompt
    request = json.loads(prompt.splitlines()[-1])
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"context": request["context"], "ideas": []}))
    answer = [*args, "--idea-reply", str(reply)]
    assert main(answer) == 0
    assert "Supplied CI for AC-01" in capsys.readouterr().out
    manual = [*args, "--focus", "repeat", "--expected-check-context", request["context"]]
    assert main(manual) == 0 and request["context"] not in capsys.readouterr().out
    other = manual.copy()
    other[5] = "AC-02"
    _refused(other, capsys, "different check")
    _refused([*args[:6], *args[8:], "--idea-reply", str(reply)], capsys, "different check")
    bundle = ci_comparison_inputs()[0].bundle
    file.write_text(export_ci_continuation(compare_ci_status(bundle, current, previous)))
    _refused(answer, capsys, "different check")
    _refused(manual, capsys, "different check")
    assert record.read_bytes() == before


def test_raw_pair_matches_saved_comparison_and_single_input_has_no_history(tmp_path, capsys):
    record, args, pair, previous, current = _pair(tmp_path)
    first = tmp_path / "previous.json"
    last = tmp_path / "current.json"
    first.write_bytes(previous)
    last.write_bytes(current)
    files = [record, pair, first, last]
    before = [file.read_bytes() for file in files]
    single = [*args[:-2], "--manifest", str(last)]
    both = [*single, "--previous-manifest", str(first)]
    assert main(single) == 0
    result = capsys.readouterr().out
    assert "Current input · Failed" in result and "AC-01 #1" in result
    assert "category_filter" in result and "row_entitlement" not in result
    assert "#2 Failed · #3 Explicitly skipped" in result and "Previous" not in result
    assert sha256(current).hexdigest() in result and sha256(previous).hexdigest() not in result
    assert main(args) == 0
    report = capsys.readouterr().out
    assert main(both) == 0
    assert capsys.readouterr().out == report
    request = ["--idea-request", "--reviewer", "Reviewer"]
    assert main([*both, *request]) == 0
    prompt = capsys.readouterr().out
    assert main([*args, *request]) == 0
    assert capsys.readouterr().out == prompt
    assert main([*single, *request]) == 0
    assert capsys.readouterr().out != prompt
    assert [file.read_bytes() for file in files] == before


@pytest.mark.parametrize("skipped", [False, True])
def test_exact_commit_run_header_never_substitutes_for_results(tmp_path, capsys, skipped):
    state, _, _, _, payload = ci_comparison_inputs()
    data = json.loads(payload)
    for run in data["runs"]:
        if run["head_sha"] == state.review.head_sha:
            run["outcomes"] = {"category_filter": "skipped"} if skipped else {}
    current = tmp_path / "current.json"
    current.write_text(json.dumps(data))
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    assert main([*args, "--manifest", str(current)]) == 0
    output = capsys.readouterr().out
    expected = "Only skips" if skipped else "No test outcomes"
    assert f"{expected} reported for the reviewed commit" in output
    assert "Current input · Passed" not in output
    assert record.read_bytes() == before


def test_plan_refuses_ambiguous_or_stale_manifest_input(tmp_path, capsys):
    record, args, _, _, current = _pair(tmp_path)
    before = record.read_bytes()
    manifest = tmp_path / "current.json"
    manifest.write_bytes(current)
    base = args[:-2]
    last = ["--manifest", str(manifest)]
    previous = ["--previous-manifest", str(manifest)]
    _refused([*base, *previous], capsys, "requires --manifest")
    _refused([*args, *previous], capsys, "requires --manifest")
    _refused([*args, *last], capsys, "not allowed")
    data = json.loads(current)
    data["runs"] = data["runs"][:1]
    manifest.write_text(json.dumps(data))
    _refused([*base, *last], capsys, "exact-head run")
    manifest.write_bytes(current)
    changed = tmp_path / "previous.json"
    data["repository"] = "wrong/private_repo"
    changed.write_text(json.dumps(data))
    _refused([*base, *last, "--previous-manifest", str(changed)], capsys, "confirmed review")
    assert record.read_bytes() == before


def test_invalid_pair_fails_before_any_output(tmp_path, capsys):
    record, args, file, _, _ = _pair(tmp_path)
    before = record.read_bytes()
    data = json.loads(file.read_bytes())
    data["review"]["review_id"] = "wrong-owner"
    file.write_text(json.dumps(data))
    _refused(args, capsys, "saved comparison")
    file.write_bytes(b"private_invalid")
    _refused(args, capsys, "saved comparison")
    file.write_bytes(b"x" * (MAX_CI_CONTINUATION_BYTES + 1))
    _refused(args, capsys, "byte limit")
    assert record.read_bytes() == before
