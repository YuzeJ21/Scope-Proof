"""Inspect interactions between open checks with separate observations and no model calls."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import read_sheet, review_session
from tests.ci_comparison_fixture import ci_comparison_inputs
from tests.verification.test_session import filled_sheet


def pairing(request):
    return json.dumps({
        "context": request["context"],
        "pairs": [{"first": 3, "second": 1, "focus": "order"}],
    })


def test_cli_preview_pair_and_return_two_distinct_checks(tmp_path, capsys):
    state, _, _, previous, _ = ci_comparison_inputs()
    saved = JsonReviewStore(tmp_path / "store").save(state)
    before = saved.read_bytes()
    source = tmp_path / "manifest.json"
    source.write_bytes(previous)
    cmd = [
        "verification-session", state.review.review_id, "--reviewer", "Private QA",
        "--storage-dir", str(saved.parent), "--manifest", str(source),
        "--criterion", "AC-01", "--criterion", "AC-02", "--criterion", "AC-03",
    ]
    assert main([*cmd, "--pair-request"]) == 0
    prompt = capsys.readouterr().out
    request = json.loads(prompt.splitlines()[-1])
    assert set(request) == {"context", "requirements"}
    assert request["requirements"] == [c.text for c in state.bundle.criteria]
    for secret in (
        "AC-01", "Private QA", "export_query.py", state.review.head_sha, state.review.review_id,
        sha256(previous).hexdigest(), "category_filter",
    ):
        assert secret not in prompt
    path = tmp_path / "reply"
    path.write_text(pairing(request))
    inspect = [*cmd, "--pair-reply", str(path)]
    assert main(inspect) == 0
    menu = json.loads(capsys.readouterr().out)
    option, = menu["options"]
    assert option["checks"] == ["AC-03", "AC-01"]
    assert "reverse the order" in option["guide"]
    assert "AC-02" not in option["guide"]
    assert "Static" in option["guide"]
    confirm = [*inspect, "--use-pair", "1", "--pair-sha256", menu["preview_sha256"]]
    assert main(confirm) == 0
    payload = capsys.readouterr().out
    sheet = read_sheet(payload.encode())
    assert sheet.planned_ci == (sha256(previous).hexdigest(),)
    assert [c.criterion_id for c in sheet.checks] == option["checks"]
    assert all(not any(c.observation.model_dump().values()) for c in sheet.checks)
    summary = review_session(
        state.bundle, "Private QA", filled_sheet(payload), supplied_ci=sheet.planned_ci,
    )
    assert [row.status for row in summary.checks] == ["Inspect observation", "Open"]
    path.write_text(pairing(request) + " ")
    with pytest.raises(SystemExit):
        main(confirm)
    capsys.readouterr()
    assert main([*cmd[:-2], "--pair", "overlap"]) == 0
    assert "both apply" in json.loads(capsys.readouterr().out)["options"][0]["guide"]
    assert saved.read_bytes() == before


def test_no_untrusted_text_or_stale_selections_in_pair_guide():
    from scopeproof_core.verification.interactions import interaction_request
    from scopeproof_core.verification.session import export_session

    bundle = ci_comparison_inputs()[0].bundle

    def request(ids=("AC-01", "AC-02", "AC-03"), reviewer="QA", ci=()):
        payload = export_session(bundle, reviewer, ids, planned_ci=ci)
        return interaction_request(read_sheet(payload.encode()))

    current = request()
    raw = pairing(current.model_dump())
    item, = json.loads(raw)["pairs"]
    for pairs in (
        [dict(item, first=True)], [dict(item, first=1)], [dict(item, second=4)],
        [dict(item, decision="accepted")], [dict(item, focus="do something else")],
        [item, dict(item, first=1, second=3)],
    ):
        with pytest.raises(ValueError):
            current.read(json.dumps({"context": current.context, "pairs": pairs}))
    for broken in (raw.replace('"first":', '"first":1,"first":'), raw + " " * 8192):
        with pytest.raises(ValueError):
            current.read(broken)
    for other in (request(reviewer="Other"), request(("AC-01", "AC-02")), request(ci=("e"*64,))):
        with pytest.raises(ValueError):
            other.read(raw)
