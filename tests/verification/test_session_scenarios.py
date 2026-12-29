"""Explicit, source-bound case choices remain instructions from planning to return."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import new_review_state
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import read_sheet, review_session
from tests.verification.test_plan import _fixture
from tests.verification.test_session import filled_sheet

RULES = "Export at most 10 rows. Never resend. Export only if approved."


def scenario_state():
    return new_review_state(_fixture(text=RULES))


def test_select_several_grounded_scenarios_preserving_original_versions(tmp_path, capsys):
    state = scenario_state()
    path = JsonReviewStore(tmp_path).save(state)
    before = path.read_bytes()
    args = ["verification-session", state.review.review_id, "--storage-dir", str(tmp_path),
            "--criterion", "AC-01", "--reviewer"]
    assert main([*args, "Fixture reviewer"]) == 0
    plain = json.loads(capsys.readouterr().out)
    assert plain["schema_version"].endswith("-v1") and "scenarios" not in plain["checks"][0]
    assert main([*args, "Fixture reviewer", "--preview-scenarios"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert [item["guide"]["focus"] for item in preview["options"]] == [
        "boundary", "prohibition", "condition",
    ]
    select = ["--scenario", "AC-01.1", "--scenario", "AC-01.2",
              "--scenarios-sha256", preview["preview_sha256"]]
    with pytest.raises(SystemExit):
        main([*args, "Different", *select])
    with pytest.raises(SystemExit):
        main([*args, "Fixture reviewer", *select, "--scenario", "AC-01.1"])
    with pytest.raises(SystemExit):
        main([*args, "Fixture reviewer", *select, "--scenario", "AC-02.1"])
    assert main([*args, "Fixture reviewer", *select]) == 0
    raw = capsys.readouterr().out
    guided = json.loads(raw)
    check, = guided["checks"]
    assert guided["schema_version"].endswith("-v2")
    assert "PRIVATE_TEST_CONTENT" not in raw and "Fixture reviewer" not in raw
    assert check["question"] == plain["checks"][0]["question"]
    assert check["plan_sha256"] != plain["checks"][0]["plan_sha256"]
    assert not any(check["observation"].values())
    first, second = check["scenarios"]
    assert "Count 9" in first["cases"][0] and "Count 11" in first["cases"][-1]
    assert second["quote"] == "Never resend."
    assert "inconclusive" in str(second["setup"])
    payload = filled_sheet(raw)
    returned = review_session(state.bundle, "Fixture reviewer", payload)
    assert returned.checks[0].status == "Inspect observation"
    assert "Count 11" in returned.checks[0].additional_question
    assert "Observed a missing header" not in returned.model_dump_json()
    for tampered in (
        raw.replace("Never resend.", "Always resend.", 1),
        raw.replace("Count 11", "Count 12"),
        raw.replace("-v2", "-v1"),
    ):
        with pytest.raises(ValueError):
            read_sheet(tampered.encode())
    check["scenarios"].pop()
    changed = review_session(state.bundle, "Fixture reviewer", json.dumps(guided).encode())
    assert changed.checks[0].status == "Context changed"
    assert not changed.checks[0].additional_question
    assert path.read_bytes() == before
