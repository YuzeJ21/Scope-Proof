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
