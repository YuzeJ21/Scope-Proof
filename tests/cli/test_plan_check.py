"""One offline proposed check from a saved review, without a runner or a new decision."""

import io
import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.schemas.models import HumanDecision, ResolutionEvent
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.plan import verification_plan
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.reviews.test_historical_analysis import history_only_state
from tests.saved_comparison_fixture import _with_recorded_acceptance
from tests.verification.test_plan import _fixture, mixed_test_plan_state


def _saved(tmp_path, state):
    path = JsonReviewStore(tmp_path / "reviews").save(state)
    return path, [
        "plan-check", state.review.review_id, "--storage-dir", str(path.parent),
        "--criterion", "AC-01",
    ]


def _refused(args, capsys, message):
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out and message in output.err
    assert "Traceback" not in output.err and "private_" not in output.err


def test_plan_one_check_preserves_cautions_and_omits_excerpts(tmp_path, capsys):
    state = mixed_test_plan_state()
    path, args = _saved(tmp_path, state)
    before = path.read_bytes()
    assert main(args) == 0
    result = capsys.readouterr().out
    assert result == verification_plan(state.bundle, "AC-01").text() + "\n"
    assert "test.skip" in result and "test.failing" in result and "private_" not in result
    assert "No check has been run by ScopeProof" in result
    assert path.read_bytes() == before


def test_unsafe_terminal_content_rejected_before_any_plan_output(tmp_path, capsys):
    state = new_review_state(_fixture(text="Do not allow \x1b[2J above 10 items."))
    path, args = _saved(tmp_path, state)
    before = path.read_bytes()
    _refused(args, capsys, "unsafe to display")
    assert path.read_bytes() == before


def test_select_one_current_requirement_with_history_fingerprint(tmp_path, capsys):
    state = ci_comparison_inputs()[0]
    path, args = _saved(tmp_path, state)
    before = path.read_bytes()
    assert main(["history", *args[1:4]]) == 0
    fingerprint = json.loads(capsys.readouterr().out)["state_fingerprint"]
    assert main([*args, "--expected-state-fingerprint", fingerprint]) == 0
    result = capsys.readouterr().out
    assert state.bundle.criteria[0].text in result
    assert all(item.text not in result for item in state.bundle.criteria[1:])
    _refused([*args, "--expected-state-fingerprint", "0" * 64], capsys, "changed")
    _refused([*args[:-1], "AC-99"], capsys, "open criterion")
    assert path.read_bytes() == before


@pytest.mark.parametrize("kind", ["exception", "final", "pending", "wrong-owner"])
def test_plan_never_falls_back_to_closed_or_historical_checks(kind, tmp_path, capsys):
    state = mixed_test_plan_state()
    if kind in {"exception", "final"}:
        state = _with_recorded_acceptance(state, accepted=kind == "final")
    elif kind == "pending":
        state = history_only_state()
    path, args = _saved(tmp_path, state)
    if kind == "wrong-owner":
        args[1] = "other-review"
        path = path.rename(path.with_name("other-review.json"))
    before = path.read_bytes()
    _refused(args, capsys, "owning review ID" if kind == "wrong-owner" else "open criterion")
    assert path.read_bytes() == before


def _request(args, capsys):
    assert main([*args, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirement"}
    assert request["requirement"] == "Respect category_filter"
    assert "untrusted" in prompt
    for private in ("private_", "AC-01", "export.ts", args[1], "d" * 40):
        assert private not in prompt
    return {"context": request["context"], "ideas": [
        {"quote": "category_filter", "focus": "repeat"},
    ]}


def test_local_idea_round_trip_never_records_evidence(tmp_path, capsys, monkeypatch):
    state = mixed_test_plan_state()
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    args.extend(["--reviewer", "private_reviewer"])
    reply = _request(args, capsys)
    raw = json.dumps(reply).encode()
    path = tmp_path / "idea.json"
    path.write_bytes(raw)
    assert main([*args, "--idea-reply", str(path)]) == 0
    result = capsys.readouterr().out
    assert verification_plan(state.bundle, "AC-01").text() in result
    assert "Repeat · “category_filter”" in result and "twice" in result
    assert "No test ran and no evidence was added" in result
    assert "private_" not in result and reply["context"] not in result
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw)))
    assert main([*args, "--idea-reply", "-"]) == 0
    assert capsys.readouterr().out == result
    path.write_text(json.dumps({**reply, "ideas": []}))
    assert main([*args, "--idea-reply", str(path)]) == 0
    assert "No ideas proposed" in capsys.readouterr().out
    assert record.read_bytes() == before


def test_ideas_expire_on_reviewer_or_record_change_even_if_plan_is_identical(tmp_path, capsys):
    def objection(state, text):
        return append_resolution(state, ResolutionEvent(
            criterion_id="AC-01", decision=HumanDecision.CHANGE_REQUIRED, comment=text,
        ))

    state = objection(mixed_test_plan_state(), "private_first")
    record, args = _saved(tmp_path, state)
    args.extend(["--reviewer", "private_reviewer"])
    reply = tmp_path / "idea.json"
    reply.write_text(json.dumps(_request(args, capsys)))
    read = ["--idea-reply", str(reply)]
    _refused([*args[:-1], "Other reviewer", *read], capsys, "different check")
    updated = objection(state, "private_second")
    assert verification_plan(state.bundle, "AC-01") == verification_plan(updated.bundle, "AC-01")
    JsonReviewStore(record.parent).save(updated)
    before = record.read_bytes()
    _refused([*args, *read], capsys, "different check")
    assert record.read_bytes() == before


def test_event_worksheet_compares_actions_without_claiming_event_delivery(tmp_path, capsys):
    from scopeproof_core.schemas.models import CriterionType

    requirement = "Emit export_requested when the user confirms an export."
    state = new_review_state(_fixture(CriterionType.ANALYTICS, text=requirement, test=True))
    path, args = _saved(tmp_path, state)
    before = path.read_bytes()
    assert main([*args, "--focus", "event"]) == 0
    manual = capsys.readouterr().out
    args += ["--reviewer", "private_reviewer"]
    assert main([*args, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirement"} and request["requirement"] == requirement
    assert any("event" in line for line in prompt.splitlines() if "Allowed focus" in line)
    idea = {"quote": "confirms an export", "focus": "event"}
    reply = tmp_path / "suggestion.json"

    def supply(selected):
        reply.write_text(json.dumps({"context": request["context"], "ideas": [selected]}))
        return [*args, "--idea-reply", str(reply), "--worksheet", "1"]

    assert main(supply(idea)) == 0
    assisted = capsys.readouterr().out
    assert manual[manual.index("Case 1"):] == assisted[assisted.index("Case 1"):]
    for sheet in (manual, assisted):
        assert requirement in sheet and "raw payloads" in sheet and "Observation window" in sheet
        assert "Case 1 · Perform the stated trigger once" in sheet
        assert "Case 2 · Repeat the trigger" in sheet
        assert "Case 3 · Perform a similar action outside the trigger" in sheet
        for field in ("Expected event count", "Expected field names", "Observed event count",
                      "Observed field names", "Artifact reference"):
            assert sheet.count(f"{field}  ____") == 3
        assert "No test ran" in sheet and "E4 requires explicit human acceptance" in sheet
        assert "private_" not in sheet and "PRIVATE_TEST_CONTENT" not in sheet
    _refused(supply({**idea, "result": "passed"}), capsys, "reply")
    assert path.read_bytes() == before


def test_prepare_manual_worksheet_without_an_assistant_or_a_reviewer_label(tmp_path, capsys):
    from scopeproof_core.verification.check_ideas import manual_worksheet

    state, _, _, previous, current = ci_comparison_inputs()
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    args.extend(["--focus", "repeat"])
    assert main(args) == 0
    sheet = capsys.readouterr().out

    plan = verification_plan(state.bundle, "AC-01")
    assert sheet == manual_worksheet(plan, "repeat") + "\n"
    assert "Repeat the same action" in sheet and "No test ran" in sheet
    assert plan.head_sha in sheet and plan.requirement in sheet and "assistant" not in sheet
    earlier, latest = tmp_path / "previous.json", tmp_path / "current.json"
    earlier.write_bytes(previous)
    latest.write_bytes(current)
    inputs = [*args, "--manifest", str(latest), "--previous-manifest", str(earlier)]
    assert main(inputs) == 0 and capsys.readouterr().out == sheet
    latest.write_bytes(b"{}")
    _refused(inputs, capsys, "manifest")
    _refused([*args, "--expected-state-fingerprint", "0" * 64], capsys, "changed")
    _refused([*args, "--idea-request"], capsys, "not allowed")
    _refused([*args, "--idea-reply", "-"], capsys, "not allowed")
    _refused([*args, "--worksheet", "1"], capsys, "requires --idea-reply")
    _refused([*args[:-1], "approve"], capsys, "invalid choice")
    assert record.read_bytes() == before


def test_worksheet_matches_workbench_for_only_the_selected_question(tmp_path, capsys):
    from scopeproof_core.verification.check_ideas import IdeaRequest, check_worksheet

    state = mixed_test_plan_state()
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    args.extend(["--reviewer", "private_reviewer"])
    reply = _request(args, capsys)
    reply["ideas"].append({"quote": "Respect category_filter", "focus": "persistence"})
    path = tmp_path / "reply.json"
    path.write_text(json.dumps(reply))
    read = [*args, "--idea-reply", str(path)]
    assert main(read) == 0
    questions = capsys.readouterr().out
    assert "1. Repeat" in questions and "2. Persistence" in questions
    assert main([*read, "--worksheet", "2"]) == 0
    sheet = capsys.readouterr().out
    plan = verification_plan(state.bundle, "AC-01")
    request = IdeaRequest.for_plan(plan, "workbench")
    other = json.dumps({**reply, "context": request.context})
    assert sheet == check_worksheet(plan, "workbench", other, 2) + "\n"
    assert "Close and reopen" in sheet and "twice" not in sheet and "private_" not in sheet
    assert "Test markers · 2 cited lines" in sheet and "export.spec.ts" not in sheet
    _refused([*read, "--worksheet", "3"], capsys, "Choose a question")
    _refused([*args, "--worksheet", "1"], capsys, "requires --idea-reply")
    _refused([*args, "--idea-request", "--worksheet", "1"], capsys, "requires --idea-reply")
    reply["ideas"][0]["quote"] = "private_invalid"
    path.write_text(json.dumps(reply))
    _refused([*read, "--worksheet", "2"], capsys, "complete phrase")
    assert record.read_bytes() == before


def test_choose_one_confirmed_limit_without_an_assistant(tmp_path, capsys):
    from scopeproof_core.verification.check_ideas import manual_worksheet

    text = "Export at most 5 rows. Import between 2 and 10 files."
    state = new_review_state(_fixture(text=text))
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    focus = [*args, "--focus", "boundary"]
    assert main(focus) == 0
    preview = capsys.readouterr().out
    assert "Proposed counts" not in preview and "--limit-number" in preview
    assert "1 · Export at most 5 rows." in preview
    assert "2 · Import between 2 and 10 files." in preview
    plan = verification_plan(state.bundle, "AC-01")
    for position, steps in [(1, 3), (2, 6)]:
        assert main([*focus, "--limit-number", str(position)]) == 0
        output = capsys.readouterr().out
        assert output == manual_worksheet(plan, "boundary", limit_number=position) + "\n"
        assert text in output and output.count(" · Count ") == steps and "No test ran" in output
    for invalid in ("0", "3", "-1"):
        _refused([*focus, "--limit-number", invalid], capsys, "available limit")
    for other in ([], ["--focus", "repeat"], ["--idea-request"], ["--idea-reply", "-"]):
        _refused([*args, *other, "--limit-number", "1"], capsys, "requires --focus boundary")
    _refused([*focus, "--limit-number", "1", "--expected-state-fingerprint", "a" * 64],
             capsys, "changed")
    assert record.read_bytes() == before


@pytest.mark.parametrize(("focus", "selector", "first", "second"), [
    ("boundary", "--limit-number", "Export at most 3 files.", "Import below 10 rows."),
    ("condition", "--sentence-number", "Send only to managers.", "Save unless locked."),
])
def test_copied_manual_shortcuts_refuse_a_different_check(
    tmp_path, capsys, focus, selector, first, second,
):
    state = new_review_state(_fixture(text=f"{first} {second}"))
    record, args = _saved(tmp_path, state)
    local = [*args, "--reviewer", "private_reviewer"]
    assert main([*local, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    assert "--expected-check-context" not in prompt
    assert JsonReviewStore.state_fingerprint(state) not in prompt
    request = json.loads(prompt.splitlines()[-1])
    reply = tmp_path / "ideas.json"
    reply.write_text(json.dumps({"context": request["context"], "ideas": [
        {"quote": first[:-1], "focus": focus},
    ]}))
    assert main([*local, "--idea-reply", str(reply)]) == 0
    preview = capsys.readouterr().out
    shortcut = next(t.split(" · ", 1)[1] for t in preview.splitlines()
                    if t.startswith("Sentence 2 · --focus"))
    assert shortcut.startswith(f"--focus {focus} {selector} 2")
    assert main([*local, *shortcut.split()]) == 0
    assert second in capsys.readouterr().out
    assert main([*local, "--focus", focus]) == 0
    choices = capsys.readouterr().out
    assert f"{selector} N --expected-check-context {request['context']}" in choices
    assert shortcut.endswith("--expected-check-context " + request["context"])
    _refused([*local, *shortcut.split()[-2:]], capsys, "requires --focus")
    _refused([*args, *shortcut.split()], capsys, "different check")
    _refused([*local, *shortcut.split()[:-1], "bad"], capsys, "different check")
    replacement, _ = _saved(tmp_path, new_review_state(_fixture(text=f"{second} {first}")))
    assert replacement == record
    before = record.read_bytes()
    _refused([*local, *shortcut.split()], capsys, "different check")
    assert record.read_bytes() == before


@pytest.mark.parametrize("condition", ["unless approved", "when the account is locked"])
def test_reply_preview_offers_separate_manual_checks_for_overlooked_wording(
    tmp_path, capsys, condition,
):
    text = (
        "Retry upload. Export at most 3 files. Import below 10 rows. "
        f"Allow 2 calls per minute. Save unless locked. Guests cannot delete {condition}."
    )
    record, args = _saved(tmp_path, new_review_state(_fixture(text=text)))
    before = record.read_bytes()
    user = [*args, "--reviewer", "private_reviewer"]
    assert main([*user, "--idea-request"]) == 0
    request = json.loads(capsys.readouterr().out.splitlines()[-1])
    path = tmp_path / "reply.json"
    path.write_text(json.dumps({"context": request["context"], "ideas": [
        {"quote": "Export at most 3 files", "focus": "boundary"},
    ]}))
    read = [*user, "--idea-reply", str(path)]
    assert main(read) == 0
    preview = capsys.readouterr().out
    assert "private_reviewer" not in preview and "--limit-number 1" not in preview
    for n, flags, target in (
        (3, "--focus boundary --limit-number 2", "Selected limit 2 · Import below 10 rows."),
        (4, "--focus rate --sentence-number 4", "Selected rate · Sentence 4"),
        (5, "--focus condition --sentence-number 5", "Selected condition · Sentence 5"),
        (6, "--focus condition --sentence-number 6", "Selected condition · Sentence 6"),
        (6, "--focus prohibition --sentence-number 6", "Selected prohibition · Sentence 6"),
    ):
        assert f"Sentence {n} · {flags}" in preview
        assert main([*user, *flags.split()]) == 0
        assert target in capsys.readouterr().out
    _refused([*read, "--worksheet", "2"], capsys, "current assistant reply")
    assert record.read_bytes() == before


def test_preview_offers_checks_for_quoted_rules_with_different_questions(tmp_path, capsys):
    wording = "Export at most 2 files. Import below 10 rows. Never retry."
    record, args = _saved(tmp_path, new_review_state(_fixture(text=wording)))
    before = record.read_bytes()
    user = [*args, "--reviewer", "private_reviewer"]
    assert main([*user, "--idea-request"]) == 0
    request = json.loads(capsys.readouterr().out.splitlines()[-1])
    path = tmp_path / "reply.json"
    path.write_text(json.dumps({"context": request["context"], "ideas": [
        {"quote": "Export at most 2 files", "focus": "boundary"},
        {"quote": "Import below 10 rows", "focus": "repeat"},
        {"quote": "Never retry", "focus": "repeat"},
    ]}))
    assert main([*user, "--idea-reply", str(path)]) == 0
    preview = capsys.readouterr().out
    assert "Outside the selected quotes" not in preview
    assert "Other checks for quoted wording" in preview and "--limit-number 1" not in preview
    for flags, expected in (
        ("--focus boundary --limit-number 2", "Selected limit 2 · Import below 10 rows."),
        ("--focus prohibition --sentence-number 3", "Selected prohibition · Sentence 3"),
    ):
        assert flags in preview
        assert main([*user, *flags.split()]) == 0
        assert expected in capsys.readouterr().out
    assert record.read_bytes() == before


def test_preview_and_single_worksheet_locate_different_unquoted_constraints(tmp_path, capsys):
    wording = "Retry upload. Import at most 10 files. Send only to managers."
    record, args = _saved(tmp_path, new_review_state(_fixture(text=wording)))
    before = record.read_bytes()
    args.extend(["--reviewer", "private_reviewer"])
    assert main([*args, "--idea-request"]) == 0
    request = json.loads(capsys.readouterr().out.splitlines()[-1])
    path = tmp_path / "reply.json"
    path.write_text(json.dumps({"context": request["context"], "ideas": [
        {"quote": "Retry upload", "focus": "repeat"},
        {"quote": "at most 10 files", "focus": "boundary"},
    ]}))
    read = [*args, "--idea-reply", str(path)]
    for mode in ([], ["--worksheet", "1"], ["--worksheet", "2"]):
        assert main([*read, *mode]) == 0
        output = capsys.readouterr().out
        assert "sentence 3 (condition)" in output
        assert ("sentence 2 (numeric limit)" in output) == (mode == ["--worksheet", "1"])
        assert "private_reviewer" not in output
    assert record.read_bytes() == before


def test_prohibition_plan_uses_the_original_sentence_and_leaves_observations_empty(
    tmp_path, capsys,
):
    text = "Show previews. Guests cannot delete invoices. Never silently send emails."
    record, args = _saved(tmp_path, new_review_state(_fixture(text=text)))
    before = record.read_bytes()
    manual = [*args, "--focus", "prohibition"]
    assert main(manual) == 0
    options = capsys.readouterr().out
    assert "2 · Guests cannot delete invoices." in options and "--sentence-number" in options
    assert "Selected prohibition" not in options
    _refused([*manual, "--sentence-number", "1"], capsys, "available prohibition")
    user = [*args, "--reviewer", "private_reviewer"]
    assert main([*user, "--idea-request"]) == 0
    request = json.loads(capsys.readouterr().out.splitlines()[-1])
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"context": request["context"], "ideas": [
        {"quote": "Never silently send emails", "focus": "prohibition"},
    ]}))
    read = [*user, "--idea-reply", str(reply)]
    assert main(read) == 0
    assert "Sentence 2 · --focus prohibition --sentence-number 2" in capsys.readouterr().out
    for command in ([*manual, "--sentence-number", "3"], [*read, "--worksheet", "1"]):
        assert main(command) == 0
        sheet = capsys.readouterr().out
        assert "Selected prohibition · Sentence 3 · Never silently send emails." in sheet
        assert "private_reviewer" not in sheet and sheet.count("Observed result  ____") == 2
    assert before == record.read_bytes()


def test_condition_cases_use_the_selected_sentence_in_manual_and_assisted_plans(tmp_path, capsys):
    wording = "Check access. Send only to managers. Save unless locked."
    state = new_review_state(_fixture(text=wording))
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    pin = ["--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state)]
    manual = [*args, "--focus", "condition"]
    assert main([*manual, *pin]) == 0
    choices = capsys.readouterr().out
    assert "--sentence-number" in choices and "Selected condition" not in choices
    assert "2 · Send only to managers." in choices and "3 · Save unless locked." in choices
    local = [*args, "--reviewer", "private_reviewer"]
    assert main([*local, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    reply = tmp_path / "ideas.json"
    reply.write_text(json.dumps({"context": request["context"], "ideas": [
        {"quote": "Save unless locked", "focus": "condition"},
    ]}))
    for command in (
        [*manual, *pin, "--sentence-number", "3"],
        [*local, "--idea-reply", str(reply), "--worksheet", "1"],
    ):
        assert main(command) == 0
        sheet = capsys.readouterr().out
        assert wording in sheet and "Selected condition · Sentence 3 · Save unless locked." in sheet
        assert "Case 1 · Condition met" in sheet and "Case 2 · Condition unmet" in sheet
        assert "Condition being varied  ____" in sheet
        assert "Other conditions held fixed  ____" in sheet
        assert "Selected condition · Sentence 2" not in sheet and sheet.count("Case ") == 2
        assert "No test ran" in sheet and "private_reviewer" not in sheet
        for field in ("Expected result", "Observed result", "Artifact reference"):
            assert sheet.count(field + "  ____") == 2
    for value in ("0", "1", "4"):
        _refused([*manual, "--sentence-number", value], capsys, "available condition")
    _refused([*args, "--focus", "permission", "--sentence-number", "3"], capsys,
             "requires --focus condition")
    _refused([*manual, "--sentence-number", "3", "--expected-state-fingerprint", "0" * 64],
             capsys, "changed")
    assert record.read_bytes() == before


def test_rate_worksheet_keeps_the_selected_scope_and_window_across_a_local_reply(tmp_path, capsys):
    sentence = "Allow at most 3 requests per minute per user."
    wording = f"Keep logs. Allow 20 uploads per account per day. {sentence}"
    state = new_review_state(_fixture(text=wording))
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    pin = ["--expected-state-fingerprint", JsonReviewStore.state_fingerprint(state)]
    manual = [*args, *pin, "--focus", "rate"]
    assert main(manual) == 0
    listing = capsys.readouterr().out
    assert "--sentence-number" in listing and "3 · " + sentence in listing
    assert "2 · Allow 20 uploads per account per day." in listing
    assert "Selected rate" not in listing and "Count 20" not in listing
    _refused([*manual, "--sentence-number", "1"], capsys, "available rate")
    local = [*args, *pin, "--reviewer", "private_reviewer"]
    assert main([*local, "--idea-request"]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirement"} and request["requirement"] == wording
    assert "rate" in next(line for line in prompt.splitlines() if "Allowed focus" in line)
    reply = tmp_path / "ideas.json"

    def assisted(quote):
        reply.write_text(json.dumps({"context": request["context"], "ideas": [
            {"quote": quote, "focus": "rate"},
        ]}))
        return [*local, "--idea-reply", str(reply), "--worksheet", "1"]

    for partial in ("at most 3 requests", "Allow at most 3 requests per minute", "Keep logs"):
        _refused(assisted(partial), capsys, "rate")
    for cmd in ([*manual, "--sentence-number", "3"], assisted(sentence.rstrip("."))):
        assert main(cmd) == 0
        sheet = capsys.readouterr().out
        assert f"Selected rate · Sentence 3 · {sentence}" in sheet
        assert "Count 20" not in sheet and "private_reviewer" not in sheet
        for value in [2, 3, 4]:
            assert f"Count {value} ·" in sheet
        assert "Window rule  ____" in sheet and "Scope being counted  ____" in sheet
        assert "second scope" in sheet and "window changes" in sheet
        assert "No test ran" in sheet
        for label in ("Expected result", "Observed result", "Artifact reference"):
            assert sheet.count(label + "  ____") == 5
    assert "sentence 2 (rate window)" in sheet
    assert record.read_bytes() == before


def test_selected_boundary_worksheet_uses_only_its_own_sentence(tmp_path, capsys):
    wording = "Export at most 5 rows. Import at most 10 files."
    record, args = _saved(tmp_path, new_review_state(_fixture(text=wording)))
    before = record.read_bytes()
    assert main([*args, "--focus", "boundary"]) == 0
    assert "Proposed counts" not in capsys.readouterr().out
    args.extend(["--reviewer", "private_reviewer"])
    assert main([*args, "--idea-request"]) == 0
    context = json.loads(capsys.readouterr().out.splitlines()[-1])["context"]
    path = tmp_path / "reply.json"
    path.write_text(json.dumps({"context": context, "ideas": [
        {"quote": "at most 5 rows", "focus": "boundary"},
        {"quote": "at most 10 files", "focus": "boundary"},
    ]}))
    for index, limit in enumerate((5, 10), 1):
        assert main([*args, "--idea-reply", str(path), "--worksheet", str(index)]) == 0
        sheet = capsys.readouterr().out
        assert wording in sheet and "No test ran" in sheet
        assert f"Count {limit} · At the limit" in sheet and sheet.count(" · Count ") == 3
    assert record.read_bytes() == before


def test_worksheet_can_pin_the_exact_previewed_reply(tmp_path, capsys, monkeypatch):
    from hashlib import sha256

    record, args = _saved(tmp_path, mixed_test_plan_state())
    before = record.read_bytes()
    args.extend(["--reviewer", "private_reviewer"])
    reply = _request(args, capsys)
    reply["ideas"].append({"quote": "Respect category_filter", "focus": "persistence"})
    path = tmp_path / "reply.json"
    original = json.dumps(reply).encode() + b"\r\n"
    path.write_bytes(original)
    read = [*args, "--idea-reply", str(path)]
    assert main(read) == 0
    preview = capsys.readouterr().out
    assert "1. Repeat" in preview and "2. Persistence" in preview
    digest = sha256(original).hexdigest()
    assert f"--worksheet N --expected-reply-sha256 {digest}" in preview
    flags = ["--worksheet", "2", "--expected-reply-sha256", digest.upper()]
    assert main([*read, *flags]) == 0
    sheet = capsys.readouterr().out
    assert "Close and reopen" in sheet and digest not in sheet
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(original)))
    assert main([*args, "--idea-reply", "-", *flags]) == 0
    assert capsys.readouterr().out == sheet

    reply["ideas"].reverse()
    for changed in (json.dumps(reply).encode(), original.rstrip()):
        path.write_bytes(changed)
        _refused([*read, *flags], capsys, "reply changed")
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(changed)))
        _refused([*args, "--idea-reply", "-", *flags], capsys, "reply changed")
        assert path.read_bytes() == changed
    path.write_bytes(original)
    _refused([*args[:-1], "other", "--idea-reply", str(path), *flags], capsys, "different check")
    assert record.read_bytes() == before


def test_reply_pin_requires_worksheet_and_valid_hash_before_reading(tmp_path, capsys):
    record, args = _saved(tmp_path, mixed_test_plan_state())
    before = record.read_bytes()
    args.extend(["--reviewer", "private_reviewer"])
    pin = ["--expected-reply-sha256", "0" * 64]
    for mode in ([], ["--focus", "repeat"], ["--idea-request"], ["--idea-reply", "-"]):
        _refused([*args, *mode, *pin], capsys, "requires --worksheet")
    for bad in ("", "private_bad", "f" * 63, "f" * 65, "z" * 64):
        _refused([
            *args, "--idea-reply", "-", "--worksheet", "1", "--expected-reply-sha256", bad,
        ], capsys, "64 hexadecimal")
    assert record.read_bytes() == before


@pytest.mark.parametrize("wording", [
    "Guests must not export private_invoices.",
    "Guests must not automatically export private_invoices.",
    "Guests cannot view or export private_invoices.",
    "No guest may export private_invoices.",
    "No guest is allowed to export private_invoices.",
    "No external users are permitted to export private_invoices.",
    "Guests may export private_invoices only if a manager approves.",
    "Guests may export private_invoices only with manager approval.",
    "Guests may export private_invoices except for sealed records.",
    "Allow all operations except export private_invoices.",
])
def test_reject_dropped_negation_before_preview_or_worksheet(tmp_path, capsys, wording):
    state = new_review_state(_fixture(text="Review access. " + wording))
    record, args = _saved(tmp_path, state)
    before = record.read_bytes()
    args.extend(["--reviewer", "private_reviewer"])
    assert main([*args, "--idea-request"]) == 0
    context = json.loads(capsys.readouterr().out.splitlines()[-1])["context"]
    path = tmp_path / "reply.json"
    path.write_text(json.dumps({"context": context, "ideas": [
        {"quote": "Review access", "focus": "permission"},
        {"quote": "export private_invoices", "focus": "repeat"},
    ]}))
    read = [*args, "--idea-reply", str(path)]
    _refused(read, capsys, "complete phrase")
    _refused([*read, "--worksheet", "1"], capsys, "complete phrase")
    assert record.read_bytes() == before


def test_invalid_idea_inputs_show_no_partial_output(tmp_path, capsys):
    record, args = _saved(tmp_path, mixed_test_plan_state())
    before = record.read_bytes()
    _refused([*args, "--idea-request"], capsys, "--reviewer")
    _refused([*args, "--reviewer", "  ", "--idea-reply", "-"], capsys, "--reviewer")
    args.extend(["--reviewer", "private_reviewer"])
    valid = _request(args, capsys)
    path = tmp_path / "response.json"
    for raw, message in [
        (b"private_\xff", "UTF-8"),
        (b"x" * 8193, "byte limit"),
        (json.dumps({**valid, "verdict": "private_accepted"}).encode(), "JSON reply"),
        (json.dumps({**valid, "ideas": [
            *valid["ideas"], {"focus": "repeat", "quote": "private_fabrication"},
        ]}).encode(), "complete phrase"),
    ]:
        path.write_bytes(raw)
        _refused([*args, "--idea-reply", str(path)], capsys, message)
    _refused([*args, "--idea-reply", str(tmp_path)], capsys, "regular file")
    assert record.read_bytes() == before
