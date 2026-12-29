"""Optional assistance can select assumptions, never author evidence or a decision."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import new_review_state
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.verification.test_plan import _fixture


def test_choose_challenge_cases_from_both_sentences_without_transferring_the_reply(
    tmp_path, capsys,
):
    from hashlib import sha256

    from scopeproof_core.schemas.models import normalized_criteria_sha256
    from scopeproof_core.verification.session import read_sheet, review_session
    from tests.verification.test_session_scenarios import scenario_state

    state = scenario_state()
    record = JsonReviewStore(tmp_path).save(state)
    before = record.read_bytes()
    manifest = tmp_path / "input.json"
    manifest.write_text(json.dumps({
        "schema_version": "criterion-ci-status-v1",
        "repository": state.review.repository, "pr_number": state.review.pr_number,
        "criteria_sha256": normalized_criteria_sha256(state.bundle.criteria),
        "expected_tests": {"AC-01": ["private_name"]},
        "runs": [{"run_id": "private_report", "outcomes": {"private_name": "failed"},
                  "head_sha": state.review.head_sha, "source_url": "https://ci.example.org/12"}],
    }))
    args = ["explain", state.review.review_id, "--criterion", "AC-01", "--storage-dir",
            str(tmp_path), "--reviewer", "QA", "--manifest", str(manifest)]
    assert main([*args, "--challenge-request"]) == 0
    prompt = capsys.readouterr().out
    assert "private_" not in prompt and "failed" not in prompt
    request = json.loads(prompt.splitlines()[-1])
    reply = tmp_path / "reply.json"
    raw = json.dumps({
        "context": request["context"],
        "questions": [{"sentence": 1, "also": 3, "assumption": "scope"}],
    })
    reply.write_text(raw)
    ask = [*args, "--challenge-reply", str(reply)]
    assert main([*ask, "--preview-cases"]) == 0
    menu = json.loads(capsys.readouterr().out)
    assert [o["key"] for o in menu["options"]] == ["AC-01.1", "AC-01.3"]
    assert menu["outside_question"] == [2]
    pick = ["--cases-sha256", menu["preview_sha256"], "--case", "AC-01.3"]
    for invalid in ([*args, "--challenge-request", "--preview-cases"],
                    [*ask, *pick, "--case", "AC-01.2"], [*ask, *pick, "--case", "AC-01.3"],
                    [*ask, "--case", "AC-01.1"], [*ask, *pick, "--reviewer", "Different"]):
        with pytest.raises(SystemExit):
            main(invalid)
        assert not capsys.readouterr().out
    assert main([*ask, *pick]) == 0
    output = capsys.readouterr().out
    assert all(t not in output for t in ("private_", request["context"], "assumption"))
    sheet = read_sheet(output.encode())
    assert sheet.planned_ci == (sha256(manifest.read_bytes()).hexdigest(),)
    check, = sheet.checks
    assert not any(check.observation.model_dump().values())
    assert [g.sentence for g in check.scenarios] == [3]
    assert review_session(
        state.bundle, "QA", output.encode(), supplied_ci=sheet.planned_ci,
    ).checks[0].status == "Open"
    reply.write_text(raw + " ")
    with pytest.raises(SystemExit):
        main([*ask, *pick])
    reply.write_text(raw)
    manifest.write_bytes(manifest.read_bytes() + b" ")
    with pytest.raises(SystemExit):
        main([*ask, *pick])
    assert main([*args, "--challenge", "scope", "--preview-cases"]) == 0
    assert len(json.loads(capsys.readouterr().out)["options"]) == 3
    assert record.read_bytes() == before


def test_challenge_related_sentences_and_keep_unselected_wording_visible(tmp_path, capsys):
    clauses = [
        "Users can export matching rows.", "Guests cannot export rows.", "Keep headers in order.",
    ]
    state = new_review_state(_fixture(text=" ".join(clauses), test=True))
    record = JsonReviewStore(tmp_path).save(state)
    before = record.read_bytes()
    args = [
        "explain", state.review.review_id, "--criterion", "AC-01", "--storage-dir", str(tmp_path),
    ]
    assert main([*args, "--challenge", "coverage"]) == 0
    manual = capsys.readouterr().out
    assert "EV-check" in manual and "Which assertion" in manual and "Optional question" in manual
    assert main([*args, "--reviewer", "Fixture QA", "--challenge-request"]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert request == {"context": request["context"], "sentences": clauses}
    for secret in ("Fixture QA", state.review.head_sha, "EV-check", "PRIVATE_TEST_CONTENT"):
        assert secret not in prompt
    reply = tmp_path / "reply.json"
    question = {"sentence": 1, "also": 2, "assumption": "coverage"}
    reply.write_text(json.dumps({"context": request["context"], "questions": [question]}))
    options = ["--challenge-reply", str(reply), "--reviewer", "Fixture QA"]
    assert main([*args, *options]) == 0
    output = capsys.readouterr().out
    assert f"Sentence 1 · {clauses[0]}" in output and f"Sentence 2 · {clauses[1]}" in output
    assert "Also inspect sentence 3" in output and "E4 requires explicit" in output
    assert "EV-check" in output.split("Optional question")[-1]
    assert "PRIVATE_TEST_CONTENT" not in output
    with pytest.raises(SystemExit):
        main([*args, *options[:-1], "Different reviewer"])
    assert "current decision brief" in capsys.readouterr().err
    assert record.read_bytes() == before


def test_reject_untrusted_suggestions_and_stale_evidence_without_echoing_a_claim(tmp_path, capsys):
    state, _, _, previous, current = ci_comparison_inputs()
    JsonReviewStore(tmp_path).save(state)
    manifest = tmp_path / "results.json"
    manifest.write_bytes(current)
    args = [
        "explain", state.review.review_id, "--criterion", "AC-01", "--storage-dir", str(tmp_path),
        "--reviewer", "QA", "--manifest", str(manifest),
    ]
    assert main([*args, "--challenge-request"]) == 0
    request = json.loads(capsys.readouterr().out.splitlines()[-1])
    reply = tmp_path / "reply.json"
    question = {"sentence": 1, "assumption": "execution"}

    def refused(raw):
        reply.write_text(raw)
        with pytest.raises(SystemExit):
            main([*args, "--challenge-reply", str(reply)])
        result = capsys.readouterr()
        assert not result.out and "fabricated" not in result.err

    def packet(*rows):
        return json.dumps({"context": request["context"], "questions": rows})

    for invalid in (
        dict(question, sentence=True), dict(question, sentence=2), dict(question, also=1),
        dict(question, verdict="fabricated"), dict(question, assumption="accept"),
    ):
        refused(packet(question, invalid))
    refused(packet(question, question))
    refused(packet(question).replace('"sentence":', '"sentence": 2, "sentence":'))
    refused(packet(question) + " " * 8192)
    manifest.write_bytes(previous)
    refused(packet(question))


def test_current_pass_and_skip_dispute_requires_earlier_failure(tmp_path, capsys):
    state, _, _, previous, current = ci_comparison_inputs()
    JsonReviewStore(tmp_path).save(state)
    now = json.loads(current)
    now["runs"][1]["outcomes"]["category_filter"] = "passed"
    (tmp_path / "current").write_text(json.dumps(now))
    (tmp_path / "previous").write_bytes(previous)
    args = [
        "explain", state.review.review_id, "--criterion", "AC-01", "--storage-dir", str(tmp_path),
        "--challenge", "consistency", "--manifest", str(tmp_path / "current"),
    ]
    assert main(args) == 0
    text = capsys.readouterr().out.split("Optional question")[-1]
    assert "reported pass" in text and "conflicting results" not in text
    assert main([*args, "--previous-manifest", str(tmp_path / "previous")]) == 0
    text = capsys.readouterr().out.split("Optional question")[-1]
    assert "Previous input · AC-01 #1 · Current input · AC-01 #1" in text
    assert "conflicting results" in text and "reported pass" not in text


def test_explanation_never_prints_terminal_controls(tmp_path, capsys):
    state = new_review_state(_fixture(text="Show \x1b[2J guest details."))
    JsonReviewStore(tmp_path).save(state)
    with pytest.raises(SystemExit):
        main([
            "explain", state.review.review_id, "--criterion", "AC-01",
            "--storage-dir", str(tmp_path),
        ])
    result = capsys.readouterr()
    assert not result.out and "unsafe to display" in result.err
