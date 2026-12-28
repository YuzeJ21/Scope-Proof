"""An explicit previous-manifest flag adds a read-only comparison to CI export."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.reviews.lifecycle import revise_criteria
from scopeproof_core.schemas.models import Criterion
from tests.cli.test_ci_snapshot import snapshot_case as snapshot_case


def _decision_inputs(
    tmp_path, *, pair=True, revoke=False, detached=False, gaps=False, prepare=None,
):
    from scopeproof_core.reviews.ci_note import NoteReference
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import ResolutionEvent
    from scopeproof_core.storage.json_store import JsonReviewStore
    from tests.saved_comparison_fixture import saved_comparison_states

    _, state = saved_comparison_states(final_acceptance_context=True)
    reports = [tmp_path / name for name in ("previous.json", "current.json")]
    for path, outcome in zip(reports, ["failed", "passed"], strict=True):
        path.write_text(json.dumps({
            "schema_version": "criterion-ci-status-v1", "repository": state.review.repository,
            "pr_number": state.review.pr_number,
            "criteria_sha256": state.review.criteria_source_provenance.normalized_criteria_sha256,
            "expected_tests": {"AC-01": ["private_test"]},
            "runs": [{
                "run_id": outcome, "head_sha": state.review.head_sha,
                "source_url": f"https://ci.example.invalid/{outcome}",
                "outcomes": {"private_test": outcome},
            }],
        }))
    if gaps:
        for path, outcomes in zip(reports, [{"private_test": "skipped"}, {}], strict=True):
            data = json.loads(path.read_bytes())
            data["runs"][0]["outcomes"] = outcomes
            path.write_text(json.dumps(data))
    if prepare:
        prepare(*reports)
    digests = tuple(sha256(p.read_bytes()).hexdigest() for p in reports)
    note = NoteReference.for_inputs(state.bundle, digests if pair else digests[1:])
    comment = f"Private rationale\n\n{note.text()}"
    if detached:
        comment += "\n\nReviewed commit · " + "e" * 40
    saved = append_resolution(state, ResolutionEvent(final_acceptance=True, comment=comment))
    if revoke:
        saved = append_resolution(saved, ResolutionEvent(
            final_acceptance=False, comment="Private revocation",
        ))
    record = JsonReviewStore(tmp_path / "reviews").save(saved)
    args = ["check-ci-note", state.review.review_id, "--storage-dir", str(record.parent)]
    return args, record, *reports


@pytest.mark.parametrize("mode", [
    "single", "both", "saved", "reversed", "replacement", "revoked", "detached",
])
def test_cli_checks_only_the_latest_decision_without_exporting_notes(tmp_path, capsys, mode):
    args, record, previous, current = _decision_inputs(
        tmp_path, pair=mode != "single", revoke=mode == "revoked", detached=mode == "detached",
    )
    if mode == "reversed":
        current, previous = previous, current
    if mode == "replacement":
        current.write_bytes(current.read_bytes() + b"\n")
    paths = [record, previous, current]
    inputs = [str(current)]
    if mode != "single":
        inputs.extend(["--previous-manifest", str(previous)])
    if mode == "saved":
        pair = tmp_path / "saved.json"
        assert main([
            "ci-snapshot", args[1], *inputs, *args[2:],
            "--format", "comparison-json", "--output", str(pair),
        ]) == 0
        paths.append(pair)
        inputs = ["--saved-comparison", str(pair)]
        capsys.readouterr()
    before = {p: p.read_bytes() for p in paths}
    match = mode in {"single", "both", "saved"}
    assert main([*args[:2], *inputs, *args[2:]]) == (0 if match else 1)
    output = capsys.readouterr()
    assert not output.err
    assert ("match the attached inputs" in output.out) == match
    if match:
        assert "cannot verify execution or acceptance" in output.out
    elif mode in {"revoked", "detached"}:
        assert "latest final decision" in output.out and "no usable" in output.out
        assert ("partial, edited or repeated" in output.out) == (mode == "detached")
        assert "e" * 40 not in output.out
    elif mode == "reversed":
        assert "switched places" in output.out
    else:
        assert "differ" in output.out and "current input" in output.out
    digest = sha256(current.read_bytes()).hexdigest()
    for value in ["Private", "private_test", "ci.example", digest]:
        assert value not in output.out
    assert {p: p.read_bytes() for p in paths} == before
    assert not list(tmp_path.rglob("*.html"))


@pytest.mark.parametrize("mode,warning", [
    ("pair", "Conflicting pass and failure"),
    ("saved", "Conflicting pass and failure"),
    ("missing", "Earlier failure without a current pass or failure"),
    ("failed", "Current input reports failed tests"),
    ("conflict", "Conflicting pass and failure"),
    ("same-job", "Results changed for the same GitHub job"),
    ("gap", "Check the cited sources and attempt history"),
    ("removed", "Review removed test mappings for AC-01."),
    ("removed-saved", "Review removed test mappings for AC-01."),
    ("partial", "Current input lacks results for some mapped tests"),
    ("other-build", "Current input lacks results for some mapped tests"),
    ("parallel-skip", "Current input includes explicit skips"),
    ("mixed-skip", "Current input includes explicit skips"),
    ("pass", ""),
    ("stale", ""),
])
def test_matching_note_flags_disputed_or_unanswered_results_without_naming_tests(
    tmp_path, capsys, mode, warning,
):
    def prepare(previous, current):
        first, last = [json.loads(path.read_bytes()) for path in (previous, current)]
        old, new = first["runs"][0], last["runs"][0]
        if mode in {"removed", "removed-saved"}:
            old["outcomes"] = {"private_test": "passed", "private_prior": "passed"}
            first["expected_tests"]["AC-01"].append("private_prior")
        if mode in {"partial", "mixed-skip", "other-build"}:
            last["expected_tests"]["AC-01"].append("private_partial")
        if mode == "mixed-skip":
            new["outcomes"]["private_partial"] = "skipped"
        if mode == "parallel-skip":
            old["outcomes"]["private_test"] = "skipped"
            last["runs"].append(old)
        if mode == "other-build":
            old["head_sha"] = "b" * 40 if new["head_sha"] != "b" * 40 else "c" * 40
            old["outcomes"] = {"private_partial": "passed"}
            last["runs"].append(old)
        if mode == "missing":
            last["expected_tests"] = {"AC-01": ["replacement"]}
            new["outcomes"] = {"replacement": "passed"}
        if mode == "failed":
            new["outcomes"]["private_test"] = "failed"
        if mode == "gap":
            new["source_url"] = f"https://github.com/{last['repository']}/actions/runs/77/attempts/2"
        if mode == "same-job":
            old["outcomes"]["private_test"] = "skipped"
            for data in (first, last):
                data["runs"][0]["source_url"] = (
                    f"https://github.com/{data['repository']}/actions/runs/77/job/42"
                )
        if mode in {"conflict", "stale"}:
            if mode == "stale":
                old["head_sha"] = "b" * 40 if new["head_sha"] != "b" * 40 else "c" * 40
            last["runs"].append(old)
        previous.write_text(json.dumps(first))
        current.write_text(json.dumps(last))

    pair = mode in {"pair", "saved", "missing", "same-job", "removed", "removed-saved"}
    args, record, previous, current = _decision_inputs(tmp_path, pair=pair, prepare=prepare)
    before = record.read_bytes()
    inputs = [str(current)]
    if pair:
        inputs.extend(["--previous-manifest", str(previous)])
    if mode in {"saved", "removed-saved"}:
        path = tmp_path / "original.json"
        assert main([
            "ci-snapshot", args[1], *inputs, *args[2:],
            "--format", "comparison-json", "--output", str(path),
        ]) == 0
        capsys.readouterr()
        inputs = ["--saved-comparison", str(path)]
    for flags in ([], ["--all-decisions"]):
        command = [*args[:2], *inputs, *args[2:], *flags]
        assert main(command) == 0
        message = capsys.readouterr().out
        assert "match the attached inputs" in message
        assert ("Inspect the reports" in message) == bool(warning)
        if warning:
            assert warning in message
        for value in ("Private", "private_", "replacement", "ci.example", "job/42"):
            assert value not in message
    assert record.read_bytes() == before


@pytest.mark.parametrize("mode", ["parallel", "other-commit", "missing", "complete"])
def test_matching_note_keeps_earlier_gaps_separate_from_current_results(tmp_path, capsys, mode):
    def prepare(previous, current):
        for path in (previous, current):
            data = json.loads(path.read_bytes())
            run = data["runs"][0]
            run["outcomes"]["private_test"] = "passed"
            data["expected_tests"]["AC-01"].append("private_other")
            if mode != "missing" or path == current:
                run["outcomes"]["private_other"] = "passed"
            if path == previous and mode in {"parallel", "other-commit"}:
                data["runs"].append({
                    "run_id": "private_skip", "source_url": "https://ci.example.invalid/skip",
                    "head_sha": run["head_sha"] if mode == "parallel" else "f" * 40,
                    "outcomes": {"private_test": "skipped"},
                })
            path.write_text(json.dumps(data))

    args, record, previous, current = _decision_inputs(tmp_path, prepare=prepare)
    before = record.read_bytes()
    assert main([*args[:2], str(current), "--previous-manifest", str(previous), *args[2:]]) == 0
    text = capsys.readouterr().out
    assert ("Previous input includes explicit skips" in text) == (mode == "parallel")
    assert ("Previous input lacks results for some mapped tests" in text) == (mode == "missing")
    assert "Current input lacks results" not in text and "Current input includes" not in text
    assert "private_" not in text and "ci.example" not in text
    assert "match the attached inputs" in text and record.read_bytes() == before


@pytest.mark.parametrize("pair", [False, True])
def test_note_match_keeps_empty_and_skipped_input_warnings_without_changing_match(
    tmp_path, capsys, pair,
):
    args, record, previous, current = _decision_inputs(tmp_path, pair=pair, gaps=True)
    before = record.read_bytes()
    command = [*args[:2], str(current), *args[2:]]
    if pair:
        command.extend(["--previous-manifest", str(previous)])
    for mode in ([], ["--all-decisions"]):
        assert main([*command, *mode]) == 0
        text = capsys.readouterr().out
        assert "match the attached inputs" in text
        assert "Current input · No test outcomes reported for the reviewed commit." in text
        assert ("Previous input · Only skips reported for the reviewed commit." in text) is pair
        assert "private_test" not in text and "Private" not in text
    assert record.read_bytes() == before


@pytest.mark.parametrize("retained", [False, True])
def test_cli_check_rejects_unmatched_commit_without_disclosing_the_file(tmp_path, capsys, retained):
    from scopeproof_core.storage.json_store import JsonReviewStore

    args, record, _, current = _decision_inputs(tmp_path, pair=False)
    if retained:
        saved = _retain_decision(record)
        args.extend([
            "--decision-event", str(len(saved.resolution_events)), "--history-position", "1",
            "--expected-state-fingerprint", JsonReviewStore.state_fingerprint(saved),
        ])
    before = record.read_bytes()
    data = json.loads(current.read_bytes())
    data["runs"][0]["head_sha"] = "0" * 40
    current.write_text(json.dumps(data))
    with pytest.raises(SystemExit) as error:
        main([*args[:2], str(current), *args[2:]])
    output = capsys.readouterr()
    assert error.value.code == 2 and "exact-head" in output.err
    assert not output.out and "private_test" not in output.err
    assert record.read_bytes() == before


def test_fingerprint_match_still_shows_decisions_after_legacy_acceptance(tmp_path, capsys):
    from scopeproof_core.resolution_events import current_resolutions
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import ResolutionEvent
    from scopeproof_core.storage.json_store import JsonReviewStore

    args, record, previous, current = _decision_inputs(tmp_path)
    store = JsonReviewStore(record.parent)
    state = store.load(record.stem)
    position = len(state.resolution_events)
    original = next(e for e in reversed(state.resolution_events) if e.criterion_id == "AC-01")
    state.resolution_events.append(original.model_copy(update={
        "event_id": "replacement", "comment": "Private updated rationale",
    }))
    state.bundle.resolutions = current_resolutions(
        state.resolution_events, state.criteria_revision.number,
    )
    store.save(state)
    before = record.read_bytes()
    command = [*args[:2], str(current), "--previous-manifest", str(previous), *args[2:]]
    message = f"Final acceptance at event {position} predates AC-01 at event {position + 1}"
    for flags in ([], ["--decision-event", str(position)], ["--all-decisions"]):
        assert main([*command, *flags]) == 0
        line = capsys.readouterr().out
        assert message in line and "match the attached inputs" in line
        assert "Private" not in line and "private_test" not in line
    assert record.read_bytes() == before
    store.save(append_resolution(state, ResolutionEvent(final_acceptance=False)))
    before = record.read_bytes()
    assert main([*command, "--all-decisions"]) == 1
    latest, prior = capsys.readouterr().out.splitlines()
    assert message not in latest and "Latest revocation" in latest
    assert message in prior and "Superseded acceptance" in prior
    assert record.read_bytes() == before


def _retain_decision(record, *, active=False):
    from scopeproof_core.reviews.lifecycle import attach_analysis, confirm_criteria
    from scopeproof_core.storage.json_store import JsonReviewStore
    from tests.saved_comparison_fixture import _constructed_state

    store = JsonReviewStore(record.parent)
    saved = store.load(record.stem)
    updated = _constructed_state(
        record.stem, saved.review.head_sha, added_path=True, requirement_text="Export PDF",
    ).bundle
    state = revise_criteria(saved, updated.criteria, updated.source_text)
    if active:
        source = updated.review.criteria_source_provenance.model_copy(
            update={"confirmed_at": state.criteria_revision.created_at},
        )
        state = confirm_criteria(state, source)
        updated.review = state.review.model_copy(deep=True)
        state = attach_analysis(state, updated)
    store.save(state)
    return state


@pytest.mark.parametrize("mode", ["single", "pair", "saved"])
def test_retained_ci_inputs_require_the_explicit_revision_event_and_saved_state(
    tmp_path, capsys, mode,
):
    args, record, previous, current = _decision_inputs(tmp_path, pair=mode != "single", revoke=True)
    inputs = [str(current)]
    if mode != "single":
        inputs.extend(["--previous-manifest", str(previous)])
    if mode == "saved":
        pair = tmp_path / "pair.json"
        assert main([
            "ci-snapshot", args[1], *inputs, *args[2:],
            "--format", "comparison-json", "--output", str(pair),
        ]) == 0
        inputs = ["--saved-comparison", str(pair)]
        capsys.readouterr()
    state = _retain_decision(record, active=mode != "single")
    before = record.read_bytes(), current.read_bytes(), previous.read_bytes()
    assert main(["decision-history", *args[1:], "--final-only"]) == 0
    listing = json.loads(capsys.readouterr().out)
    row = listing["entries"][-2]
    assert row["event_number"] == len(state.resolution_events) - 1
    assert row["history_position"] == 1 and row["criteria_revision_number"] == 1
    command = [*args[:2], *inputs, *args[2:], "--decision-event", str(row["event_number"])]
    with pytest.raises(SystemExit):
        main(command)
    assert not capsys.readouterr().out
    assert main([
        *command, "--history-position", "1",
        "--expected-state-fingerprint", listing["state_fingerprint"],
    ]) == 0
    output = capsys.readouterr().out
    assert "Historical only" in output and "revision 1" in output
    assert "Superseded acceptance" in output
    assert "decision-time checkout is unknown" in output and "cannot verify execution" in output
    assert ("Conflicting pass and failure" in output) == (mode != "single")
    digest = sha256(current.read_bytes()).hexdigest()
    for private in ("Private", "private_test", "ci.example", digest):
        assert private not in output
    assert (record.read_bytes(), current.read_bytes(), previous.read_bytes()) == before


@pytest.mark.parametrize("mode,expected", [
    ("reversed", "switched places"), ("detached", "no usable CI fingerprint"),
    ("copy-current", "Replace the previous file"), ("copy-previous", "Replace the current file"),
    ("changed", "current input"), ("criteria", "criteria fingerprint"),
    ("links", "Reattach the reports"), ("head", "reviewed commit"),
])
def test_retained_ci_note_mismatch_is_never_silently_rebound(tmp_path, capsys, mode, expected):
    from scopeproof_core.reviews.ci_note import NoteReference
    from scopeproof_core.storage.json_store import JsonReviewStore

    args, record, previous, current = _decision_inputs(tmp_path, detached=mode == "detached")
    state = _retain_decision(record)
    if mode == "copy-current":
        previous = current
    if mode == "copy-previous":
        current = previous
    if mode == "reversed":
        previous, current = current, previous
    if mode == "changed":
        current.write_bytes(current.read_bytes() + b"\n")
    if mode in {"criteria", "links", "head"}:
        event = state.resolution_events[-1]
        note = NoteReference.from_comment(event.comment)
        change = {"criteria": "f" * 64, "links_sha256": "a" * 64, "head": "e" * 40}
        field = "links_sha256" if mode == "links" else mode
        event.comment = note.model_copy(update={field: change[field]}).text()
        JsonReviewStore(record.parent).save(state)
    before = record.read_bytes()
    assert main([
        *args[:2], str(current), "--previous-manifest", str(previous), *args[2:],
        "--decision-event", str(len(state.resolution_events)), "--history-position", "1",
        "--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state),
    ]) == 1
    output = capsys.readouterr().out
    assert expected in output and "Historical only" in output
    assert "match the attached inputs" not in output and "Private" not in output
    assert "private_test" not in output and "ci.example" not in output
    assert before == record.read_bytes()


@pytest.mark.parametrize("retained", [False, True])
def test_decision_ci_trace_requires_a_pinned_matching_event_and_preserves_attempts(
    tmp_path, capsys, retained,
):
    from scopeproof_core.storage.json_store import JsonReviewStore

    def prepare(previous, current):
        data = json.loads(current.read_bytes())
        run, = data["runs"]
        data["expected_tests"]["AC-01"].extend(["private_missing", "private_old"])
        for name, head, outcomes in [
            ("private_skip", run["head_sha"], {"private_test": "skipped"}),
            ("private_stale", "f" * 40, {"private_old": "passed"}),
        ]:
            data["runs"].append({
                "run_id": name, "head_sha": head, "outcomes": outcomes,
                "source_url": f"https://ci.example.invalid/{name}",
            })
        current.write_text(json.dumps(data))

    args, record, _, current = _decision_inputs(tmp_path, pair=False, prepare=prepare)
    store = JsonReviewStore(record.parent)
    state = _retain_decision(record) if retained else store.load(record.stem)
    before = record.read_bytes()
    base = [*args[:2], str(current), *args[2:]]
    if retained:
        base += ["--history-position", "1"]
    pin = ["--expected-state-fingerprint", store.state_fingerprint(state)]
    selection = ["--decision-event", str(len(state.resolution_events))]
    for flags in (pin, selection, [*selection, "--expected-state-fingerprint", "0" * 64]):
        with pytest.raises(SystemExit):
            main([*base, *flags, "--criterion", "AC-01"])
        assert not capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([*base, *pin, *selection, "--criterion", "AC-99"])
    assert not capsys.readouterr().out
    command = [*base, *pin, *selection, "--criterion", "AC-01"]
    assert main(command) == 0
    text = capsys.readouterr().out
    assert "CI positions · AC-01 · revision 1" in text
    assert ("Historical only" in text) == retained
    assert "AC-01 #1 · Passed" in text and "#1 Passed · #2 Explicitly skipped" in text
    assert "AC-01 #2 · No result on this commit" in text
    assert "AC-01 #3 · Stale" in text and "#3 Other commit (Passed)" in text
    assert "private_" not in text and "ci.example" not in text and "Private" not in text
    current.write_bytes(current.read_bytes() + b" ")
    assert main(command) == 1
    assert "CI positions" not in capsys.readouterr().out
    assert record.read_bytes() == before


@pytest.mark.parametrize("retained", [False, True])
def test_decision_trace_scopes_source_and_attempt_warnings_to_rows_in_their_input(
    tmp_path, capsys, retained,
):
    from scopeproof_core.storage.json_store import JsonReviewStore

    def prepare(previous, current):
        for path in (previous, current):
            data = json.loads(path.read_bytes())
            row = data["runs"][0]
            data["expected_tests"]["AC-01"].append("private_other")
            data["runs"] = [
                dict(row, run_id="private_sibling", outcomes={"private_other": "passed"}),
            ]
            for n in ([1, 3] if path == previous else [1, 2, 3]):
                source = "same" if path == previous else str(n)
                data["runs"].append(dict(
                    row, run_id=f"83/attempts/{n}",
                    source_url=f"https://ci.example.invalid/private/{source}",
                    outcomes={"private_test": "skipped" if n == 1 else "passed"},
                ))
            path.write_text(json.dumps(data))

    args, record, previous, current = _decision_inputs(tmp_path, prepare=prepare)
    store = JsonReviewStore(record.parent)
    state = _retain_decision(record) if retained else store.load(record.stem)
    original = record.read_bytes()
    base = [
        *args[:2], str(current), "--previous-manifest", str(previous), *args[2:],
        "--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state),
        "--decision-event", "2",
    ]
    if retained:
        base += ["--history-position", "1"]
    source = "Check source attribution · Report rows #2, #3"
    history = "Check attempt history · Report rows #2, #3"
    assert main([*base, "--criterion", "AC-01"]) == 0
    out = capsys.readouterr().out
    first, second = out.split("Input 2 of 2")
    assert source in first and history in first
    for message in ("Check source attribution", "Check attempt history"):
        assert message not in second
    assert not any(token in out for token in ("private", "83/attempts", "https://"))
    assert original == record.read_bytes()


@pytest.mark.parametrize("retained", [False, True])
def test_decision_trace_locates_a_lost_final_attempt_despite_an_independent_pass(
    tmp_path, capsys, retained,
):
    from scopeproof_core.storage.json_store import JsonReviewStore

    def prepare(previous, current):
        data = json.loads(current.read_bytes())
        independent, = data["runs"]
        for n in (1, 2):
            data["runs"].append(dict(
                independent, run_id=f"83/attempts/{n}",
                source_url=f"https://ci.example.invalid/private/{n}",
                outcomes={"private_test": "skipped" if n == 2 else "passed"},
            ))
        previous.write_text(json.dumps(data))
        data["runs"].pop()
        current.write_text(json.dumps(data))

    args, record, previous, current = _decision_inputs(tmp_path, prepare=prepare)
    store = JsonReviewStore(record.parent)
    state = _retain_decision(record) if retained else store.load(record.stem)
    original = record.read_bytes()
    assert main([
        *args[:2], str(current), "--previous-manifest", str(previous), *args[2:],
        "--decision-event", "2", "--criterion", "AC-01",
        "--expected-state-fingerprint", store.state_fingerprint(state),
        *(["--history-position", "1"] if retained else []),
    ]) == 0
    trace = capsys.readouterr().out.split("Input 1 of 2")[-1]
    first, second = trace.split("Input 2 of 2")
    assert "Check previous report row #3" in first and "#3 Explicitly skipped" in first
    assert "Check previous report" not in second and trace.count("AC-01 #1 · Passed") == 2
    assert all(s not in trace for s in ("83/attempts", "https://", "private_"))
    assert record.read_bytes() == original


@pytest.mark.parametrize("reverse", [False, True])
def test_retained_conflict_points_to_the_input_that_reported_it(tmp_path, capsys, reverse):
    from scopeproof_core.storage.json_store import JsonReviewStore

    def prepare(previous, current):
        mixed, skipped = (current, previous) if reverse else (previous, current)
        data = json.loads(mixed.read_bytes())
        data["runs"].extend(json.loads(skipped.read_bytes())["runs"])
        mixed.write_text(json.dumps(data))
        data = json.loads(skipped.read_bytes())
        data["runs"][0]["outcomes"]["private_test"] = "skipped"
        skipped.write_text(json.dumps(data))

    args, record, previous, current = _decision_inputs(tmp_path, prepare=prepare)
    state = _retain_decision(record)
    before = record.read_bytes()
    assert main([
        *args[:2], str(current), "--previous-manifest", str(previous), *args[2:],
        "--decision-event", "2", "--history-position", "1", "--criterion", "AC-01",
        "--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state),
    ]) == 0
    trace = capsys.readouterr().out.split("Input 1 of 2")[-1]
    first, second = trace.split("Input 2 of 2")
    conflict, skipped = (second, first) if reverse else (first, second)
    message = "Conflicting results on this commit · Unknown"
    assert message in conflict
    assert "AC-01 #1 · Explicitly skipped" in skipped and message not in skipped
    assert f"See the disagreement in input {2 if reverse else 1}" in skipped
    assert "private_test" not in trace and "https://" not in trace
    assert record.read_bytes() == before


def test_decision_ci_trace_keeps_removed_failure_separate_from_replacement(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    def prepare(previous, current):
        current.write_bytes(current.read_bytes().replace(b"private_test", b"replacement"))

    args, record, previous, current = _decision_inputs(tmp_path, prepare=prepare)
    state = _retain_decision(record)
    assert main([
        *args[:2], str(current), "--previous-manifest", str(previous), *args[2:],
        "--decision-event", "2", "--history-position", "1", "--criterion", "AC-01",
        "--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state),
    ]) == 0
    text = capsys.readouterr().out
    assert "AC-01 #1 · Failed · No longer mapped here" in text
    assert "Failure without a retest · Mapping removed" in text
    assert "AC-01 #1 · Passed" in text and "replacement" not in text and "private_test" not in text


def test_decision_positions_follow_reordered_identifiers_without_disclosing_them(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    def prepare(previous, current):
        for path in previous, current:
            data = json.loads(path.read_bytes())
            names = ["private_test", "private_sibling"]
            data["expected_tests"]["AC-01"] = names if path == previous else names[::-1]
            data["runs"][0]["outcomes"]["private_sibling"] = "skipped"
            path.write_text(json.dumps(data))

    args, record, previous, current = _decision_inputs(tmp_path, prepare=prepare)
    state = _retain_decision(record)
    assert main([
        *args[:2], str(current), "--previous-manifest", str(previous), *args[2:],
        "--decision-event", "2", "--history-position", "1", "--criterion", "AC-01",
        "--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state),
    ]) == 0
    text = capsys.readouterr().out
    assert "Same identifier in input 2 · AC-01 #2" in text
    assert "Same identifier in input 2 · AC-01 #1" in text
    assert "No longer mapped" not in text and "private_" not in text


def test_retained_ci_selection_cannot_fall_back_to_other_decisions(tmp_path, capsys):
    from scopeproof_core.reviews.lifecycle import append_resolution
    from scopeproof_core.schemas.models import ResolutionEvent
    from scopeproof_core.storage.json_store import JsonReviewStore
    from tests.saved_comparison_fixture import _constructed_state

    args, record, previous, current = _decision_inputs(tmp_path)
    state = _retain_decision(record, active=True)
    args = [*args[:2], str(current), "--previous-manifest", str(previous), *args[2:]]
    pin = ["--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state)]
    event = ["--decision-event", str(len(state.resolution_events))]
    retained = ["--history-position", "1"]
    before = record.read_bytes()
    for flags in (
        [*retained, *pin], [*retained, "--all-decisions", *pin], [*retained, *event],
        [*retained, *event, "--expected-state-fingerprint", "0" * 64],
        *([*retained, "--decision-event", n, *pin] for n in ("0", "1", "999")),
        *(["--history-position", n, *event, *pin] for n in ("0", "2", "3")),
    ):
        with pytest.raises(SystemExit) as exc:
            main([*args, *flags])
        assert exc.value.code == 2 and not capsys.readouterr().out
    assert record.read_bytes() == before
    state = append_resolution(state, ResolutionEvent(final_acceptance=False))
    JsonReviewStore(record.parent).save(state)
    current_event = ["--decision-event", str(len(state.resolution_events))]
    with pytest.raises(SystemExit):
        main([*args, *current_event, *retained, pin[0], JsonReviewStore.state_fingerprint(state)])
    output = capsys.readouterr()
    assert "belonging to the retained revision" in output.err and not output.out
    state.analysis_history[-1] = _constructed_state(
        record.stem, state.review.head_sha, added_path=False,
    ).bundle
    state.analysis_history[-1].criteria_revision_number = "unknown"
    JsonReviewStore(record.parent).save(state)
    with pytest.raises(SystemExit):
        main([*args, *event, *retained, pin[0], JsonReviewStore.state_fingerprint(state)])
    result = capsys.readouterr()
    assert "known" in result.err and not result.out


def test_cli_checks_an_earlier_decision_only_when_explicitly_selected(tmp_path, capsys):
    from scopeproof_core.storage.json_store import JsonReviewStore

    args, record, previous, current = _decision_inputs(tmp_path, revoke=True)
    before = record.read_bytes()
    state = JsonReviewStore(record.parent).load(record.stem)
    position = len(state.resolution_events) - 1
    command = [*args[:2], str(current), "--previous-manifest", str(previous), *args[2:]]
    assert main(command) == 1
    assert "Latest revocation" in capsys.readouterr().out
    assert main([*command, "--decision-event", str(position)]) == 0
    result = capsys.readouterr().out
    assert "Superseded acceptance" in result and "match the attached inputs" in result
    assert "Private" not in result and "private_test" not in result
    with pytest.raises(SystemExit) as caught:
        main([*command, "--decision-event", "1"])
    assert caught.value.code == 2
    assert "final decision" in capsys.readouterr().err
    assert record.read_bytes() == before


@pytest.mark.parametrize("mode", ["single", "pair", "saved"])
def test_cli_can_locate_matching_decisions_without_masking_the_latest(tmp_path, capsys, mode):
    from scopeproof_core.storage.json_store import JsonReviewStore

    args, record, previous, current = _decision_inputs(tmp_path, pair=mode != "single", revoke=True)
    inputs = [str(current)]
    if mode != "single":
        inputs.extend(["--previous-manifest", str(previous)])
    if mode == "saved":
        pair = tmp_path / "history.json"
        assert main([
            "ci-snapshot", args[1], *inputs, *args[2:],
            "--format", "comparison-json", "--output", str(pair),
        ]) == 0
        capsys.readouterr()
        inputs = ["--saved-comparison", str(pair)]
    state = JsonReviewStore(record.parent).load(record.stem)
    original = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    command = [*args[:2], *inputs, *args[2:], "--all-decisions"]
    assert main(command) == 1
    output = capsys.readouterr()
    assert not output.err
    lines = output.out.splitlines()
    assert len(lines) == 2
    assert "Latest revocation" in lines[0] and "no usable" in lines[0]
    assert "Superseded acceptance" in lines[1] and "match the attached inputs" in lines[1]
    for offset, line in enumerate(lines):
        number = len(state.resolution_events) - offset
        event = state.resolution_events[number - 1]
        assert f"Event {number} · revision {event.criteria_revision_number}" in line
        assert event.timestamp.isoformat() in line
    for secret in (
        "Private", "private_test", "ci.example", sha256(current.read_bytes()).hexdigest(),
        state.resolution_events[-1].reviewer,
    ):
        assert secret not in output.out
    with pytest.raises(SystemExit) as error:
        main([*command, "--decision-event", str(len(state.resolution_events) - 1)])
    assert error.value.code == 2
    assert {p: p.read_bytes() for p in tmp_path.rglob("*.json")} == original


@pytest.mark.parametrize("options", [[], ["--all-decisions"]])
def test_cli_check_reports_missing_decision_without_creating_a_snapshot(
    snapshot_case, capsys, options,
):
    state, _, record, current, _, output, _ = snapshot_case
    before = record.read_bytes()
    assert main([
        "check-ci-note", state.review.review_id, str(current), "--storage-dir", str(record.parent),
        *options,
    ]) == 1
    assert "No final decision exists" in capsys.readouterr().out
    assert record.read_bytes() == before and not output.parent.exists()


def test_installed_cli_note_check_works_without_a_checkout(tmp_path):
    import os
    import subprocess

    interpreter = os.environ.get("SCOPEPROOF_INSTALLED_PYTHON")
    if not interpreter:
        pytest.skip("set SCOPEPROOF_INSTALLED_PYTHON to an isolated installed-wheel interpreter")
    args, record, previous, current = _decision_inputs(tmp_path)
    before = record.read_bytes()
    for first, last, code, options in (
        (previous, current, 0, []), (current, previous, 1, []),
        (previous, current, 0, ["--all-decisions"]),
    ):
        result = subprocess.run(
            [interpreter, "-I", "-m", "scopeproof_core.cli", *args[:2], str(last),
             "--previous-manifest", str(first), *args[2:], *options],
            cwd=tmp_path, capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == code, result.stderr
        assert "Private" not in result.stdout and not result.stderr
        assert ("match the attached inputs" in result.stdout) == (code == 0)
        assert result.stdout.startswith("Event ") == bool(options)
    assert record.read_bytes() == before and not list(tmp_path.rglob("*.html"))


def _comparison_case(snapshot_case, tmp_path):
    state, store, record, current, data, output, command = snapshot_case
    previous = tmp_path / "previous.json"
    previous.write_bytes(current.read_bytes())
    data["runs"].append({
        "run_id": "targeted", "head_sha": state.review.head_sha,
        "source_url": "https://ci.example.invalid/targeted",
        "outcomes": {"error": "failed"},
    })
    current.write_text(json.dumps(data), encoding="utf-8")
    return state, store, record, current, previous, output, [
        *command, "--previous-manifest", str(previous),
    ]


def test_cli_exports_comparison_and_preserves_both_manifests_and_saved_record(
    snapshot_case, tmp_path, capsys,
):
    state, _, record, current, previous, output, command = _comparison_case(snapshot_case, tmp_path)
    before = {path: path.read_bytes() for path in (record, previous, current)}
    assert main(command) == 0
    assert not capsys.readouterr().err
    html = output.read_text(encoding="utf-8")
    assert "ScopeProof CI Context Comparison" in html
    assert "Explicitly skipped" in html and "Failed" in html
    assert "https://ci.example.invalid/targeted" in html
    assert state.review.head_sha in html
    assert sha256(before[previous]).hexdigest() in html
    assert sha256(before[current]).hexdigest() in html
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("change", ["repository", "head", "invalid", "oversized", "missing"])
def test_cli_refuses_bad_previous_context_before_creating_output(
    snapshot_case, tmp_path, change, capsys,
):
    _, _, record, _, previous, output, command = _comparison_case(snapshot_case, tmp_path)
    if change == "invalid":
        previous.write_bytes(b"{")
    elif change == "oversized":
        previous.write_bytes(b" " * (MAX_CI_STATUS_BYTES + 1))
    elif change == "missing":
        previous.unlink()
    else:
        data = json.loads(previous.read_bytes())
        if change == "repository":
            data["repository"] = "different/repository"
        else:
            for run in data["runs"]:
                run["head_sha"] = "e" * 40
        previous.write_text(json.dumps(data), encoding="utf-8")
    before = record.read_bytes()
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2
    assert "unrecognized arguments" not in capsys.readouterr().err
    assert not output.parent.exists()
    assert record.read_bytes() == before


def test_cli_sanitizes_invalid_values_in_previous_manifest(snapshot_case, tmp_path, capsys):
    _, _, _, _, previous, output, command = _comparison_case(snapshot_case, tmp_path)
    data = json.loads(previous.read_bytes())
    data["runs"][0]["source_url"] = "https://tester:constructed-secret@ci.example.invalid/run"
    previous.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "CI status manifest" in message and "constructed-secret" not in message
    assert not output.parent.exists()


def test_cli_context_mismatch_does_not_print_validation_payloads(snapshot_case, tmp_path, capsys):
    _, _, _, _, previous, output, command = _comparison_case(snapshot_case, tmp_path)
    data = json.loads(previous.read_bytes())
    data["repository"] = "different/repository"
    previous.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "input_value" not in message
    assert "ReviewBundle(" not in message and "CIStatusManifest(" not in message
    assert not output.parent.exists()


def test_cli_refuses_pending_review_comparison(snapshot_case, tmp_path, capsys):
    state, store, record, _, _, output, command = _comparison_case(snapshot_case, tmp_path)
    store.save(revise_criteria(
        state, [Criterion(criterion_id="AC-01", text="CONSTRUCTED updated requirement")],
        "CONSTRUCTED updated requirement",
    ))
    before = record.read_bytes()
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2
    assert "active analysis" in capsys.readouterr().err
    assert not output.parent.exists()
    assert record.read_bytes() == before


def test_cli_comparison_does_not_overwrite_existing_report(snapshot_case, tmp_path, capsys):
    _, _, record, current, previous, output, command = _comparison_case(snapshot_case, tmp_path)
    output.parent.mkdir()
    output.write_bytes(b"prior handoff")
    before = {path: path.read_bytes() for path in (record, current, previous)}
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2
    assert "already exists" in capsys.readouterr().err
    assert output.read_bytes() == b"prior handoff"
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("reopen", [False, True])
def test_ci_pair_cannot_appear_as_a_saved_review(snapshot_case, tmp_path, capsys, reopen):
    state, store, record, current, previous, output, command = _comparison_case(
        snapshot_case, tmp_path,
    )
    before = {path: path.read_bytes() for path in (record, current, previous)}
    saved = store.directory / "handoff" / "pair.json"
    command[command.index(str(output))] = str(saved)
    command.extend(["--format", "comparison-json"])
    assert main(command) == 0
    before[saved] = saved.read_bytes()
    target = store.directory / "comparison.json"
    if reopen:
        command = [
            "ci-snapshot", state.review.review_id, "--saved-comparison", str(saved),
            "--format", "comparison-json", "--storage-dir", str(store.directory),
            "--output", str(target),
        ]
    else:
        command[command.index(str(saved))] = str(target)
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 2
    assert "reserved for saved review records" in capsys.readouterr().err
    assert not target.exists() and store.list_review_ids() == [state.review.review_id]
    assert {path: path.read_bytes() for path in before} == before


def test_cli_opens_workbench_file_and_preserves_exact_pair_offline(snapshot_case, tmp_path):
    from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
    from scopeproof_core.reviews.ci_comparison import compare_ci_status
    from scopeproof_core.reviews.ci_continuation import export_ci_continuation

    state, _, record, current, previous, output, command = _comparison_case(snapshot_case, tmp_path)
    original = record.read_bytes()
    pair = compare_ci_status(state.bundle, previous.read_bytes(), current.read_bytes())
    saved = tmp_path / "resume.json"
    command[command.index(str(output))] = str(saved)
    assert main([*command, "--format", "comparison-json"]) == 0
    expected = export_ci_continuation(pair).encode()
    assert saved.read_bytes() == expected

    # Only a review and its saved comparison are needed in a new session.
    previous.unlink()
    current.unlink()
    reopen = [
        "ci-snapshot", state.review.review_id, "--saved-comparison", str(saved),
        "--storage-dir", str(record.parent), "--output", str(output), "--format", "grouped-html",
    ]
    assert main(reopen) == 0
    grouped = export_ci_comparison_html(pair, group_by_requirement=True)
    assert output.read_bytes() == grouped.encode()
    with pytest.raises(SystemExit):
        main(reopen)
    assert record.read_bytes() == original and saved.read_bytes() == expected


@pytest.mark.parametrize("problem", ["tampered", "revision", "oversized", "mixed"])
def test_cli_rejects_stale_or_ambiguous_comparison_without_output(
    snapshot_case, tmp_path, capsys, problem,
):
    from scopeproof_core.reviews.ci_continuation import MAX_CI_CONTINUATION_BYTES

    state, _, record, current, _, output, command = _comparison_case(snapshot_case, tmp_path)
    saved = tmp_path / "resume.json"
    original = record.read_bytes()
    command[command.index(str(output))] = str(saved)
    assert main([*command, "--format", "comparison-json"]) == 0
    data = json.loads(saved.read_bytes())
    args = [
        "ci-snapshot", state.review.review_id, "--storage-dir", str(record.parent),
        "--saved-comparison", str(saved), "--output", str(output),
    ]
    if problem == "revision":
        data["review"]["criteria_revision_number"] = 999
        saved.write_text(json.dumps(data))
    elif problem == "tampered":
        data["current"]["payload_base64"] = "private-marker"
        saved.write_text(json.dumps(data))
    elif problem == "oversized":
        saved.write_bytes(b" " * (MAX_CI_CONTINUATION_BYTES + 1))
    else:
        args.insert(2, str(current))
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2 and "private-marker" not in capsys.readouterr().err
    assert record.read_bytes() == original and not output.parent.exists()
