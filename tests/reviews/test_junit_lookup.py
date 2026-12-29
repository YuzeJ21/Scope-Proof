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


def test_title_suggestions_expire_on_reviewer_or_saved_mapping_change():
    from scopeproof_core.verification.archive_titles import (
        archive_name_request,
        search_archive_titles,
    )
    from scopeproof_core.verification.report_candidates import ReportArchive
    from tests.importers.test_ci_artifact import archive

    state = lookup_review()
    reports = ReportArchive.read(archive(("report.xml", report())))
    request = archive_name_request(reports, state, "AC-02", "QA", "a" * 64)
    reply = suggestion(request.prompt())
    for reviewer, digest in (("QA", "b" * 64), ("other", "a" * 64)):
        with pytest.raises(ValueError, match="current request"):
            search_archive_titles(
                reports, state, "AC-02", reviewer, baseline_sha256=digest, reply=reply,
            )


def test_cli_searches_original_zip_positions_without_leaking_member_names(tmp_path, capsys):
    from hashlib import sha256

    from tests.importers.test_ci_artifact import archive

    state = lookup_review()
    store = JsonReviewStore(tmp_path / "saved")
    saved = store.save(state)
    before = saved.read_bytes()
    path = tmp_path / "reports.zip"
    members = [
        ("private.json", b"{}"), ("private-first.xml", report()),
        ("unsupported.xml", b"<broken>"), ("private-retry.xml", report(failed=6)),
        ("duplicate.xml", report()),
    ]
    path.write_bytes(archive(*members))
    args = [
        "find-junit", state.review.review_id, str(path), "--storage-dir", str(store.directory),
        "--criterion-id", "AC-02", "--reviewer", "Private reviewer", "--importer", "Private QA",
        "--archive",
    ]
    assert main([*args, "--name-request"]) == 0
    reply = tmp_path / "names.json"
    reply.write_text(suggestion(capsys.readouterr().out))
    explore = [*args, "--name-reply", str(reply)]
    assert main(explore) == 0
    raw = capsys.readouterr().out
    assert all(s not in raw for s in ("private", ".xml", "testIdempotencyKey", "failure"))
    data = json.loads(raw)
    assert data["archive_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert data["unreadable_members"] == [1, 3]
    rows = data["searches"][0]["matches"]
    assert [m["member"] for m in rows] == [2, 4, 5]
    assert [m["positions"] for m in rows] == [[1, 2, 6]] * 3
    assert rows[-1]["same_bytes_as"] == 2
    assert main([*args, "--term", "idempotency_key"]) == 0
    assert json.loads(capsys.readouterr().out)["searches"][0]["matches"] == rows
    path.write_bytes(archive(*reversed(members)))
    with pytest.raises(SystemExit):
        main(explore)
    assert "current request" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main([*args, "--archive-sha256", data["archive_sha256"], "--term", "idempotency_key"])
    assert saved.read_bytes() == before
