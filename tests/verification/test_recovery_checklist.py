"""Locate previous report rows by run and head without transferring results."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.cli import main
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.ci_comparison_fixture import ci_comparison_inputs


def gap_sources():
    state, manifest = ci_comparison_inputs()[:2]
    root = f"https://github.com/{manifest.repository}/actions/runs/"

    def report(n, job, test="category_filter", *, workflow=77, stale=False):
        return manifest.runs[0 if stale else -1].model_copy(update={
            "run_id": f"private-report-{job}", "outcomes": {test: "skipped"},
            "source_url": f"{root}{workflow}/attempts/{n}/job/{job}#private-section",
        })

    def payload(*runs):
        return manifest.model_copy(update={"runs": list(runs)}).model_dump_json().encode()

    previous = payload(
        report(2, 10, stale=True), report(2, 11), report(2, 12, "csv_header"),
        report(3, 13, workflow=78),
    )
    current = payload(report(1, 14), report(4, 15), report(3, 16, "csv_header", workflow=78))
    return state, previous, current


def recovery_output(storage, state, previous, current, tmp_path, capsys):
    paths = tmp_path / "before", tmp_path / "after"
    for path, data in zip(paths, (previous, current), strict=True):
        path.write_bytes(data)
    args = [
        "verification-session", state.review.review_id, "--storage-dir", str(storage),
        "--reviewer", "Local reviewer", "--criterion", "AC-01", "--recovery-plan",
    ]
    with pytest.raises(SystemExit):
        main(args)
    assert main([*args, "--previous-manifest", str(paths[0]), "--manifest", str(paths[1])]) == 0
    return capsys.readouterr().out.strip()


def test_recovery_excludes_stale_rows_and_unrelated_runs_and_never_fills_a_gap(tmp_path, capsys):
    state, previous, current = gap_sources()
    storage = tmp_path / "records"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    raw = recovery_output(storage, state, previous, current, tmp_path, capsys)
    assert all(word not in raw for word in (
        "private-", "category_filter", "csv_header", "Local reviewer", "AC-03", "https://",
    ))
    result = json.loads(raw)
    assert result["manifest_sha256"] == [sha256(b).hexdigest() for b in (previous, current)]
    gap, = result["missing_attempts"]
    assert (gap["workflow_run"], gap["first"], gap["last"]) == ("77", 2, 3)
    assert gap["affected"] == ["AC-01"] and gap["current_rows"] == [1, 2]
    assert gap["previous_leads"] == [
        {"report_row": 2, "attempt": 2, "linked_checks": ["AC-01"]},
        {"report_row": 3, "attempt": 2, "linked_checks": []},
    ]
    assert "skipped" in raw and "No result" in result["guidance"]
    assert record.read_bytes() == before


def partial_jobs(*, skipped=False, numbered=True, restored=False):
    state, manifest = ci_comparison_inputs()[:2]
    stale, independent = manifest.runs
    independent.outcomes = {"category_filter": "passed", "row_entitlement": "passed"}
    root = f"https://github.com/{manifest.repository}/actions/runs/77/"
    if numbered:
        root += "attempts/1/"

    def job(number, **results):
        return independent.model_copy(update={
            "run_id": f"private-report-{number}", "outcomes": results,
            "source_url": f"{root}job/{number}#private-section",
        })

    def payload(*jobs):
        return manifest.model_copy(update={"runs": [independent, *jobs]}).model_dump_json().encode()

    previous = payload(job(41, csv_header="passed", category_filter="passed"))
    partial = job(41, csv_header="passed")
    if skipped:
        partial.outcomes["category_filter"] = "skipped"
    sibling = job(42, category_filter="passed")
    if not restored:
        sibling.head_sha = stale.head_sha
    return state, previous, payload(partial, sibling)


@pytest.mark.parametrize(("numbered", "skipped"), [(True, False), (True, True), (False, False)])
def test_partial_job_leads_survive_independent_pass_without_exposing_names(
    tmp_path, capsys, numbered, skipped,
):
    state, previous, current = partial_jobs(numbered=numbered, skipped=skipped)
    storage = tmp_path / "records"
    record = JsonReviewStore(storage).save(state)
    before = record.read_bytes()
    raw = recovery_output(storage, state, previous, current, tmp_path, capsys)
    assert all(word not in raw for word in (
        "private-", "category_filter", "csv_header", "Local reviewer", "AC-03", "https://",
    ))
    plan = json.loads(raw)
    assert not plan["missing_attempts"]
    lost, = plan["lost_observations"]
    assert lost["criterion_id"] == "AC-01" and lost["previous_tests"] == [1]
    assert lost["previous_row"] == 2 and lost["current_rows"] == [2]
    assert lost["workflow_run"] == "77" and lost["job"] == "41"
    assert lost["attempt"] == (1 if numbered else None)
    assert lost["reason"] == ("Only skipped" if skipped else "No longer reported")
    assert record.read_bytes() == before
    if numbered:
        _, _, complete = partial_jobs(skipped=skipped, restored=True)
        restored = recovery_output(storage, state, previous, complete, tmp_path, capsys)
        assert not json.loads(restored).get("lost_observations")


def public_recovery_state():
    from scopeproof_core.schemas.models import ReviewState

    state = ci_comparison_inputs()[0]
    return ReviewState.model_validate_json(
        state.model_dump_json().replace('"local_fixture"', '"live_public_github"')
        .replace('"unverified"', '"verified_public"')
    )


def attempt_api(state, calls, number, *, changed=False, unrelated=False, matrix=False):
    import httpx

    from tests.github.test_selected_public_sources import metadata

    pr = metadata(state)
    run = {
        "id": 77, "run_attempt": number, "head_sha": state.review.head_sha,
        "repository": pr["base"]["repo"], "status": "completed", "conclusion": "success",
        "pull_requests": [] if unrelated else [{"number": state.review.pr_number}],
    }
    job = {
        "id": 41, "run_id": 77, "run_attempt": number, "head_sha": state.review.head_sha,
        "name": "Earlier job", "status": "completed", "conclusion": "skipped",
    }

    def respond(request):
        assert request.method == "GET" and "authorization" not in request.headers
        assert request.url.host == "api.github.com"
        path = request.url.path.removeprefix(f"/repos/{state.review.repository}")
        calls.append(path)
        reply = {
            f"/pulls/{state.review.pr_number}": pr,
            f"/actions/runs/77/attempts/{number}": run,
            "/actions/runs/77/artifacts": {"total_count": 0, "artifacts": []},
            f"/actions/runs/77/attempts/{number}/jobs": {"total_count": 1, "jobs": [job]},
        }[path]
        if matrix and path.endswith("/artifacts"):
            first = request.url.params.get("page", "1") == "1"
            ids = range(1, 21) if first else [21]
            reply = {"total_count": 21, "artifacts": [
                dict(id=i, name=f"file-{i}", size_in_bytes=120, expired=False) for i in ids
            ]}
        if matrix and path.endswith("/jobs"):
            assert request.url.params["per_page"] == "20"
            page = request.url.params.get("page", "1")
            assert page in {"1", "2"}
            jobs = [dict(job, id=i, conclusion="success") for i in range(1, 21)]
            reply = {"total_count": 21, "jobs": jobs if page == "1" else [job]}
        if changed and len(calls) == 4:
            reply = metadata(state, head="d" * 40)
        return httpx.Response(200, json=reply)

    return httpx.MockTransport(respond)


def test_direct_lookup_is_bound_to_the_checklist_and_rechecks_public_source(tmp_path, capsys):
    from scopeproof_core.github.client import GitHubIngestionError
    from scopeproof_core.github.discovery import ChangedPullRequest, inspect_recovery_attempt
    from scopeproof_core.verification.recovery import RecoveryChecklist

    state = public_recovery_state()
    storage = tmp_path / "records"
    JsonReviewStore(storage).save(state)
    _, previous, current = gap_sources()
    raw = recovery_output(storage, state, previous, current, tmp_path, capsys)
    plan = RecoveryChecklist.model_validate_json(raw)
    calls = []

    def inspect(run="77", attempt=2, reviewer="Local reviewer", **options):
        return inspect_recovery_attempt(
            state.bundle, reviewer, plan, run, attempt,
            transport=attempt_api(state, calls, 2, **options),
        )

    for invalid in ({"run": "78"}, {"attempt": 4}, {"attempt": True}, {"reviewer": "Other"}):
        with pytest.raises(ValueError):
            inspect(**invalid)
        assert not calls
    with pytest.raises(GitHubIngestionError):
        inspect(unrelated=True)
    assert len(calls) == 2
    calls.clear()
    with pytest.raises(ChangedPullRequest):
        inspect(changed=True)
    assert len(calls) == 4
    calls.clear()
    assert inspect().attempt.run_attempt == 2
    assert calls == ["/pulls/1", "/actions/runs/77/attempts/2", "/actions/runs/77/artifacts",
                     "/pulls/1"]


def test_checklist_cannot_be_created_for_an_unrelated_commit(tmp_path, capsys):
    state, _, current = gap_sources()
    JsonReviewStore(tmp_path).save(state)
    path = tmp_path / "another-build"
    raw = json.loads(current)
    for row in raw["runs"]:
        row["head_sha"] = "a" * 40
    path.write_text(json.dumps(raw))
    with pytest.raises(SystemExit):
        main([
            "verification-session", state.review.review_id, "--storage-dir", str(tmp_path),
            "--reviewer", "QA", "--criterion", "AC-01", "--manifest", str(path),
            "--recovery-plan",
        ])
    assert "exact-head run" in capsys.readouterr().err
