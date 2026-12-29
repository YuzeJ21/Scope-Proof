"""Search a private report by terminology without treating a name as evidence."""

import json

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.verification.test_session_replan import scenario_build

REQUIREMENT = "A repeated submission must not create another order."


def lookup_review():
    return scenario_build("c" * 40, second=REQUIREMENT)


def report(failed=0):
    titles = [
        "testIdempotencyKey", "test_idempotency_key", "test_other[idempotency_key]",
        "test_idempotency_keyboard", "test_other", "test_idempotency_key[retry]",
        "scopeproof_opaque_" + "b" * 64,
    ]
    cases = "".join(
        f'<testcase name="{title}">{"<failure/>" if n == failed else ""}</testcase>'
        for n, title in enumerate(titles)
    )
    return f'<testsuite name="idempotency_key">{cases}</testsuite>'.encode()


def suggestion(prompt):
    binding = json.loads(prompt.strip().splitlines()[-1])
    assert set(binding) == {"requirement", "context"} and binding["requirement"] == REQUIREMENT
    assert "testIdempotencyKey" not in prompt and "Private" not in prompt
    return json.dumps({
        "context": binding["context"],
        "names": [{"quote": REQUIREMENT, "term": "idempotency_key"}],
    })


def test_cli_locates_titles_only_and_rejects_changed_context(tmp_path, capsys):
    store = JsonReviewStore(tmp_path / "saved")
    state = lookup_review()
    saved = store.save(state)
    before = saved.read_bytes()
    xml = tmp_path / "cases.xml"
    xml.write_bytes(report())
    args = [
        "find-junit", state.review.review_id, str(xml), "--storage-dir", str(store.directory),
        "--criterion-id", "AC-02", "--reviewer", "Private reviewer", "--importer", "Private QA",
    ]
    assert main([*args, "--name-request"]) == 0
    reply = tmp_path / "reply.json"
    reply.write_text(suggestion(capsys.readouterr().out))
    explore = [*args, "--name-reply", str(reply)]
    assert main(explore) == 0
    data = json.loads(capsys.readouterr().out)
    search, = data["searches"]
    assert search["quote"] == REQUIREMENT
    assert [c["case_id"] for c in search["matches"]] == [
        f"suite-0001-case-000{i}" for i in (1, 2, 6)
    ]
    assert all(not c["wording_hint"] for c in search["matches"])
    assert "Private QA" not in str(data) and "Private reviewer" not in str(data)
    assert "outcome" not in search["matches"][0]
    xml.write_bytes(report(failed=1))
    with pytest.raises(SystemExit):
        main(explore)
    assert "current request" in capsys.readouterr().err
    assert main([*args, "--term", "idempotency_key"]) == 0
    manual, = json.loads(capsys.readouterr().out)["searches"]
    assert manual["matches"] == search["matches"]
    assert saved.read_bytes() == before
