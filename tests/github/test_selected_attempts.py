"""Public run discovery for saved CI inputs. Synthetic responses, no live network."""

import json
from unittest.mock import patch

import httpx
import pytest

from scopeproof_core.cli import main
from scopeproof_core.reviews.lifecycle import append_resolution
from scopeproof_core.schemas.models import ResolutionEvent
from scopeproof_core.storage.ci_queue import ci_queue
from scopeproof_core.storage.json_store import JsonReviewStore
from tests.github.test_actions_discovery import RUN
from tests.github.test_selected_public_sources import metadata, public_builds


def accepted_input(name="public-a", number=1):
    state, _ = public_builds()
    for review in (state.review, state.bundle.review):
        review.review_id = name
        review.pr_number = number
    state = append_resolution(state, ResolutionEvent(final_acceptance=True))
    review = state.review
    raw = json.dumps({
        "schema_version": "criterion-ci-status-v1", "repository": review.repository,
        "pr_number": number,
        "criteria_sha256": review.criteria_source_provenance.normalized_criteria_sha256,
        "expected_tests": {"AC-01": ["category_filter"]},
        "runs": [{
            "run_id": "initial", "head_sha": review.head_sha,
            "source_url": f"https://github.com/{review.repository}/actions/runs/77/attempts/1",
            "outcomes": {"category_filter": "passed"},
        }],
    }).encode()
    return state, raw


def reader(state, calls, *, changed=False, unlinked=False, attempt=4):
    def handle(request):
        assert request.method == "GET" and "authorization" not in request.headers
        assert request.url.host == "api.github.com" and "PRIVATE" not in str(request.url)
        calls.append(request.url.path)
        if request.url.path.endswith("/pulls/2"):
            return httpx.Response(404)
        if request.url.path.endswith("/pulls/1"):
            head = "e" * 40 if changed and len(calls) == 3 else None
            return httpx.Response(200, json=metadata(state, head=head))
        assert request.url.path.endswith("/actions/runs")
        assert request.url.params["head_sha"] == state.review.head_sha
        match = {"number": 1}
        if unlinked:
            match["base"] = {"sha": "e" * 40}
        run = dict(
            RUN, name="PRIVATE workflow", run_attempt=attempt, head_sha=state.review.head_sha,
            repository=metadata(state)["base"]["repo"], pull_requests=[match],
        )
        return httpx.Response(200, json={"total_count": 30, "workflow_runs": [run]})

    return httpx.MockTransport(handle)


def test_check_public_attempts_for_accepted_reviews(tmp_path, capsys):
    state, raw = accepted_input()
    other, second = accepted_input("other", 2)
    store = JsonReviewStore(tmp_path)
    store.save(state)
    store.save(other)
    manifest = tmp_path / "first.ci"
    manifest.write_bytes(raw)
    paired = tmp_path / "second.ci"
    paired.write_bytes(second)
    args = ["handoff", "public-a", "other", "--storage-dir", str(tmp_path),
            "--plan-ci", "public-a", str(manifest), "--plan-ci", "other", str(paired)]
    assert not ci_queue({"public-a": state}, {"public-a": [raw]}).items
    from scopeproof_core.github.attempt_check import inspect_selected_attempts

    calls = []
    transport = reader(state, calls)
    with patch("scopeproof_core.cli.inspect_selected_attempts", side_effect=lambda states, files:
               inspect_selected_attempts(states, files, transport=transport)):
        assert main([*args, "--triage-ci"]) == 0
        capsys.readouterr()
        assert not calls
        assert main([*args, "--check-attempts"]) == 0
        text = capsys.readouterr().out
        assert len(calls) == 4
        assert all(x not in text for x in ("PRIVATE", "category_filter", "success", "https://"))
        one, two = json.loads(text)["reviews"]
        assert one["partial"] and one["final_acceptance"]
        lead, = one["runs"]
        assert lead["run_id"] == "77" and lead["listed_attempt"] == 4
        assert lead["saved_attempt"] == 1 and lead["reported_criteria"] == ["AC-01"]
        assert lead["status"] == "Later attempts" and lead["rows"] == [1]
        assert two["status"] == "Unavailable" and not two["runs"]
        assert store.load("public-a") == state
        paired.write_bytes(raw)
        with pytest.raises(SystemExit):
            main([*args, "--check-attempts"])
        assert len(calls) == 4


def test_attempt_check_excludes_mismatched_links_and_changed_prs():
    from scopeproof_core.github.attempt_check import inspect_selected_attempts

    state, raw = accepted_input()
    states = {"public-a": state}
    inputs = {"public-a": [raw]}
    for options, status in (
        ({"unlinked": True}, "Not matched"),
        ({"attempt": 1}, "No later attempt listed"),
        ({"changed": True}, "Source changed"),
    ):
        calls = []
        report = inspect_selected_attempts(
            states, inputs, transport=reader(state, calls, **options),
        )
        row, = report.reviews
        assert len(calls) == 3
        if options.get("changed"):
            assert row.status == status and not row.runs and row.preview is None
        else:
            assert row.runs[0].status == status
            if options.get("unlinked"):
                assert row.runs[0].listed_attempt is None


def run_reader(state, payload, calls, *, changed=False, conflict=False, expired=False):
    from hashlib import sha256

    def handle(request):
        assert request.method == "GET" and "authorization" not in request.headers
        assert request.url.host == "api.github.com" and not request.content
        calls.append(request.url.path.split("/project/")[-1])
        if request.url.path.endswith("/pulls/1"):
            head = "e" * 40 if changed and len(calls) == 4 else None
            return httpx.Response(200, json=metadata(state, head=head))
        if request.url.path.endswith("/actions/runs/77"):
            return httpx.Response(200, json=dict(
                RUN, name="PRIVATE workflow", run_attempt=4, head_sha=state.review.head_sha,
                repository=metadata(state)["base"]["repo"], pull_requests=[{"number": 1}],
            ))
        assert request.url.path.endswith("/actions/runs/77/artifacts")
        assert request.url.params["per_page"] == "20"
        artifact = {
            "id": 321, "name": "junit-77-attempt-2", "size_in_bytes": len(payload),
            "expired": expired, "digest": "sha256:" + sha256(payload).hexdigest(),
            "workflow_run": {"id": 78 if conflict else 77, "head_sha": state.review.head_sha},
        }
        return httpx.Response(200, json={"total_count": 24, "artifacts": [
            artifact, dict(artifact, name="PRIVATE logs", id=322, expired=True),
            dict(artifact, name="PRIVATE unknown", id=323, digest=None),
        ]})

    return httpx.MockTransport(handle)


def test_check_cited_run_and_inspect_matching_archive_without_a_run_page(tmp_path, capsys):
    from scopeproof_core.github.run_artifacts import inspect_run_artifacts
    from tests.verification.test_candidate_reports import candidates

    state, raw = accepted_input()
    manifest = json.loads(raw)
    manifest["runs"].append(dict(
        manifest["runs"][0], run_id="retry",
        source_url=manifest["runs"][0]["source_url"][:-1] + "3",
    ))
    source = tmp_path / "original.json"
    source.write_text(json.dumps(manifest))
    payload = candidates(raw)
    local = tmp_path / "private.zip"
    local.write_bytes(payload)
    store = JsonReviewStore(tmp_path)
    before = store.save(state)
    saved = before.read_bytes()
    calls = []
    transport = run_reader(state, payload, calls)
    args = ["handoff", "public-a", "--storage-dir", str(tmp_path),
            "--plan-ci", "public-a", str(source), "--check-run", "public-a", "77",
            "--candidate-zip", str(local)]
    with patch("scopeproof_core.cli.inspect_run_artifacts", side_effect=lambda *a, **kw:
               inspect_run_artifacts(*a, **kw, transport=transport)):
        assert main(args) == 0
        text = capsys.readouterr().out
        assert all(s not in text for s in (
            "PRIVATE", "private", "category_filter", "success", "https://", "junit-77",
        ))
        report = json.loads(text)
        assert report["run"]["reported_criteria"] == ["AC-01"]
        assert report["run"]["listed_attempt"] == 4 and report["run"]["saved_attempt"] == 3
        assert report["missing"][0]["first"] == report["missing"][0]["last"] == 2
        assert report["partial"] and report["artifacts"][0]["attempt_hint"] == 2
        assert report["candidate"]["matching_ids"] == [321]
        hits, = report["candidate"]["scan"]["checks"]
        assert hits["current"]["opposes_original"] == [1]
        assert len(calls) == 4 and calls[1].endswith("actions/runs/77")
        assert report["final_acceptance"] and before.read_bytes() == saved
        local.write_bytes(b"invalid ZIP")
        with pytest.raises(SystemExit):
            main(args)
        assert len(calls) == 4


def test_check_run_refuses_unbound_or_conflicting_sources_and_bytes():
    from scopeproof_core.github.client import GitHubIngestionError
    from scopeproof_core.github.discovery import ChangedPullRequest, discover_runs
    from scopeproof_core.github.run_artifacts import inspect_run_artifacts
    from tests.verification.test_candidate_reports import candidates

    state, raw = accepted_input()
    data = candidates(raw)
    sources = {"public-a": state}
    files = {"public-a": [raw]}
    calls = []
    for key, run in (("other", "77"), ("public-a", "78"), ("public-a", "../77")):
        with pytest.raises(ValueError):
            inspect_run_artifacts(
                sources, files, key, run, transport=run_reader(state, data, calls),
            )
    filtered = discover_runs(state.review, transport=reader(state, [], unlinked=True))
    with pytest.raises(ValueError, match="excluded"):
        inspect_run_artifacts(
            sources, files, "public-a", "77", prior=filtered,
            transport=run_reader(state, data, calls),
        )
    assert not calls
    for opts, exc in (({"changed": True}, ChangedPullRequest),
                      ({"conflict": True}, GitHubIngestionError)):
        with pytest.raises(exc):
            inspect_run_artifacts(
                sources, files, "public-a", "77", transport=run_reader(state, data, [], **opts),
            )
    for payload, expired in ((data, True), (b"other archive", False)):
        report = inspect_run_artifacts(
            sources, files, "public-a", "77",
            transport=run_reader(state, payload, [], expired=expired),
        )
        result = report.compare(files["public-a"], data).candidate
        assert not result.matching_ids and result.scan is None
        with pytest.raises(ValueError):
            report.compare([raw + b" "], data)


def test_cited_zip_checks_unreported_mappings_across_runs():
    from scopeproof_core.github.run_artifacts import inspect_run_artifacts
    from tests.github.test_selected_public_sources import public_state
    from tests.verification.test_candidate_reports import candidates

    state = public_state()
    before = state.model_dump_json()
    review = state.review
    manifest = json.loads(accepted_input()[1])
    manifest.update(
        repository=review.repository, pr_number=review.pr_number,
        criteria_sha256=review.criteria_source_provenance.normalized_criteria_sha256,
        expected_tests={"AC-01": ["csv_header"], "AC-02": ["category_filter"]},
    )
    root = f"https://github.com/{review.repository}/actions/runs/"
    first = manifest["runs"][0]
    first.update(head_sha=review.head_sha, outcomes={"csv_header": "passed"},
                 source_url=root + "77/attempts/1")
    manifest["runs"].append(dict(
        first, run_id="second", outcomes={"category_filter": "passed"},
        source_url=root + "78/attempts/1",
    ))
    raw = json.dumps(manifest).encode()
    data = candidates(raw)
    report = inspect_run_artifacts(
        {"public-a": state}, {"public-a": [raw]}, "public-a", "77",
        transport=run_reader(state, data, []), candidate_zip=data,
    )
    assert report.run.reported_criteria == ("AC-01",)
    original, added = report.candidate.scan.checks
    assert original.current.missing == (1,)
    assert added.criterion_id == "AC-02"
    assert added.current.failures == added.current.opposes_original == (1,)
    assert "category_filter" not in report.model_dump_json()
    assert state.model_dump_json() == before


def saved_job_reports():
    state, raw = accepted_input()
    data = json.loads(raw)
    row = data["runs"][0]
    root = row["source_url"]
    row["source_url"] = root + "/job/42"
    data["runs"].extend([
        dict(row, run_id="other", source_url=root + "/job/43",
             outcomes={"category_filter": "skipped"}),
        dict(row, run_id="unseen", source_url=root + "/job/44"),
    ])
    return state, json.dumps(data).encode()


def job_reader(state, calls, *, total=3, changed=False, other_attempt=False):
    def handle(request):
        assert request.method == "GET" and not request.content
        assert "authorization" not in request.headers
        assert request.url.host == "api.github.com"
        path = request.url.path
        calls.append(path)
        if path.endswith("/pulls/1"):
            head = "d" * 40 if changed and len(calls) == 4 else None
            return httpx.Response(200, json=metadata(state, head=head))
        base = "/actions/runs/77/attempts/1"
        if path.endswith(base):
            return httpx.Response(200, json=dict(
                RUN, name="PRIVATE", head_sha=state.review.head_sha, run_attempt=1,
                repository=metadata(state)["base"]["repo"], pull_requests=[{"number": 1}],
            ))
        assert path.endswith(base + "/jobs") and request.url.params["per_page"] == "20"
        job = dict(
            run_id=77, head_sha=state.review.head_sha, name="PRIVATE job", status="completed",
            run_attempt=2 if other_attempt else 1, conclusion="skipped",
        )
        return httpx.Response(200, json={"total_count": total, "jobs": [
            dict(job, id=42), dict(job, id=43), dict(job, id=45, conclusion="success"),
        ]})

    return httpx.MockTransport(handle)


def test_compare_job_citations_including_skipped_jobs_and_partial_pages(tmp_path, capsys):
    from scopeproof_core.github.job_citations import inspect_cited_jobs

    state, raw = saved_job_reports()
    files = []
    for n, data in enumerate((raw.replace(b'"passed"', b'"failed"'), raw)):
        file = tmp_path / f"job-{n}.json"
        file.write_bytes(data)
        files.extend(["--plan-ci", "public-a", str(file)])
    record = JsonReviewStore(tmp_path).save(state)
    before = record.read_bytes()
    args = ["handoff", "public-a", "--storage-dir", str(tmp_path), *files,
            "--check-jobs", "public-a", "77", "1"]
    for total in (3, 27):
        calls = []
        transport = job_reader(state, calls, total=total)
        with patch("scopeproof_core.cli.inspect_cited_jobs",
                   side_effect=lambda *a, reader=transport, **kw:
                   inspect_cited_jobs(*a, **kw, transport=reader)):
            assert main(args) == 0
        assert len(calls) == 4 and calls[0] == calls[-1]
        text = capsys.readouterr().out
        assert all(s not in text for s in ("PRIVATE", "category_filter", "https:", "success"))
        data = json.loads(text)
        assert data["final_acceptance"] and data["uncited_jobs"] == [45]
        assert data["partial"] == (total == 27)
        previous, skipped, missing, current, *_ = data["citations"]
        assert previous["role"] == "Previous" and current["role"] == "Current"
        assert previous["execution"] == current["execution"] == ["AC-01"]
        assert current["status"] == "Skipped job reports execution" and current["job"] == 42
        assert skipped["status"] == "Skipped job" and skipped["execution"] == []
        assert missing["status"] == ("Not on page" if total == 27 else "Not listed")
        assert before == record.read_bytes()


def test_mismatched_or_uncited_job_attempt_is_never_attached():
    from scopeproof_core.github.discovery import ChangedPullRequest
    from scopeproof_core.github.job_citations import inspect_cited_jobs

    state, raw = saved_job_reports()
    args = {"public-a": state}, {"public-a": [raw]}, "public-a"
    calls = []
    for run, n in (("78", 1), ("77", 2), ("../77", 1), ("77", True)):
        with pytest.raises(ValueError):
            inspect_cited_jobs(*args, run, n, transport=job_reader(state, calls))
    assert not calls
    with pytest.raises(ChangedPullRequest):
        inspect_cited_jobs(*args, "77", 1, transport=job_reader(state, [], changed=True))
    with pytest.raises(ValueError):
        inspect_cited_jobs(*args, "77", 1, transport=job_reader(state, [], other_attempt=True))


def plain_job():
    state, raw = accepted_input()
    return state, raw.replace(b"/attempts/1", b"/job/42#step:5:1")


def direct_job_reader(state, calls, *, changed=False, **updates):
    def handle(request):
        assert request.method == "GET" and not request.content and not request.url.query
        assert request.url.host == "api.github.com" and "authorization" not in request.headers
        path = request.url.path
        calls.append(path)
        if path.endswith("/pulls/1"):
            head = "d" * 40 if changed and len(calls) == 4 else None
            return httpx.Response(200, json=metadata(state, head=head))
        if path.endswith("/actions/runs/77"):
            return httpx.Response(200, json=dict(
                RUN, head_sha=state.review.head_sha, run_attempt=5, name="PRIVATE",
                repository=metadata(state)["base"]["repo"], pull_requests=[{"number": 1}],
            ))
        assert path.endswith("/actions/jobs/42")
        job = dict(
            id=42, run_id=77, head_sha=state.review.head_sha, status="completed",
            name="PRIVATE job", run_attempt=2, conclusion="skipped",
        )
        job.update(updates)
        return httpx.Response(200, json=job)

    return httpx.MockTransport(handle)


def test_recover_unnumbered_job_attempt_without_inheriting_the_run_number(tmp_path, capsys):
    from scopeproof_core.github.job_citations import trace_job
    from scopeproof_core.reviews.ci_history import saved_actions_runs
    from scopeproof_core.reviews.ci_status import load_ci_status_manifest

    state, raw = plain_job()
    assert not saved_actions_runs(load_ci_status_manifest(raw), state.review.head_sha)
    record = JsonReviewStore(tmp_path).save(state)
    before = record.read_bytes()
    file = tmp_path / "input.json"
    file.write_bytes(raw)
    args = ["handoff", "public-a", "--storage-dir", str(tmp_path), "--plan-ci", "public-a",
            str(file), "--trace-job", "public-a", "1"]
    for number in (2, None):
        calls = []
        transport = direct_job_reader(state, calls, run_attempt=number)
        with patch("scopeproof_core.cli.trace_job", side_effect=lambda *a, reader=transport, **kw:
                   trace_job(*a, **kw, transport=reader)):
            assert main(args) == 0
        assert len(calls) == 4 and calls[0] == calls[-1]
        output = capsys.readouterr().out
        assert all(s not in output for s in ("category_filter", "PRIVATE", "https:", "success"))
        result = json.loads(output)
        assert result["job"] == 42 and result["run_id"] == 77 and result["row"] == 1
        assert result["attempt"] == number and result["latest"] == 5
        assert result["execution"] == ["AC-01"] and result["skipped"]
        assert result["later_attempts"] == (3 if number else None)
        assert result["final_acceptance"] and before == record.read_bytes()
        assert file.read_bytes() == raw


def test_refuse_unrelated_jobs_and_ambiguous_links_before_display():
    from scopeproof_core.github.discovery import ChangedPullRequest
    from scopeproof_core.github.job_citations import trace_job

    state, raw = plain_job()
    calls = []

    def inspect(data, row=1, **updates):
        return trace_job(
            {"public-a": state}, {"public-a": [data]}, "public-a", row,
            transport=direct_job_reader(state, calls, **updates),
        )

    for bad in (b"/job%2f42", b"/job/0", b"/job/99999999999999999999", b"/artifacts/42",
                b"/attempts/2/job/42", b"/job/42/../job/42"):
        with pytest.raises(ValueError):
            inspect(raw.replace(b"/job/42", bad))
    for n in (0, 2, True):
        with pytest.raises(ValueError):
            inspect(raw, n)
    assert not calls
    with pytest.raises(ChangedPullRequest):
        inspect(raw, changed=True)
    for change in ({"id": 99}, {"run_id": 78}, {"head_sha": "d" * 40}, {"run_attempt": 6},
                   {"run_url": "https://api.github.com/repos/other/repo/actions/runs/77"}):
        with pytest.raises(ValueError):
            inspect(raw, **change)
