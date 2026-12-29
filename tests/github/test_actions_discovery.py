"""Exercise opt-in discovery without contacting GitHub."""

import httpx
import pytest

from scopeproof_core.criteria.confirmation import pr_description_revision
from scopeproof_core.github.client import GitHubIngestionError, PrivateOrInaccessibleRepository
from scopeproof_core.github.discovery import (
    ChangedPullRequest,
    RepositoryIdentityConflict,
    discover_runs,
    fetch_linked_issue,
    inspect_attempt,
    issue_references,
)
from scopeproof_core.schemas.models import (
    CriteriaSourceProvenance,
    PullRequestSnapshot,
    RepositoryVisibility,
    Review,
    ReviewInputOrigin,
)

REPO = "sample/project"
ROOT = f"/repos/{REPO}"
HEAD = "f" * 40
BASE = "a" * 40
BODY = "Fixes #12. Also closes #12, resolves #21. Fixes other/repo#9."
PUBLIC = {"full_name": REPO, "private": False, "visibility": "public"}
PR = {
    "number": 44, "body": BODY, "head": {"sha": HEAD},
    "base": {"sha": BASE, "repo": PUBLIC},
}
RUN = {
    "id": 77, "head_sha": HEAD, "name": "Build", "repository": PUBLIC, "run_attempt": 2,
    "pull_requests": [{"number": 44}], "status": "completed", "conclusion": "success",
    "html_url": "https://unexpected.example.invalid/run",
}
ISSUE = {
    "number": 12, "title": "Export", "body": "- [ ] Export CSV",
    "updated_at": "2026-11-29T12:00:00Z",
}


def public_review():
    return Review(
        repository=REPO, pr_number=44, base_sha=BASE, head_sha=HEAD,
        repository_visibility=RepositoryVisibility.VERIFIED_PUBLIC,
        input_origin=ReviewInputOrigin.LIVE_PUBLIC_GITHUB, criteria_confirmed=True,
    )


def public_snapshot():
    return PullRequestSnapshot(
        repository=REPO, pr_number=44, title="Export", description=BODY, html_url="",
        base_sha=BASE, head_sha=HEAD, repository_visibility=RepositoryVisibility.VERIFIED_PUBLIC,
        fetched_at="2026-11-30T00:00:00Z",
    )


def api(*overrides, calls=None):
    """Strict, ordered fake responses bound to the expected API path."""
    queue = iter(overrides)

    def handler(request):
        assert request.method == "GET"
        assert "authorization" not in request.headers
        assert request.url.scheme == "https" and request.url.host == "api.github.com"
        path, response = next(queue)
        assert request.url.path == ROOT + path
        if calls is not None:
            calls.append(request.url)
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    return httpx.MockTransport(handler)


def public_api(path, response):
    return api(("/pulls/44", PR), (path, response), ("/pulls/44", PR))


def _repo_pr(repo_id):
    return dict(PR, base=dict(PR["base"], repo=dict(PUBLIC, id=repo_id)))


@pytest.mark.parametrize(("initial", "run_id", "final"), [
    (123, 456, 123), (123, None, 456), (None, 456, 123), (True, 1, 1),
])
def test_discovery_rejects_inconsistent_base_repository_ids(initial, run_id, final):
    run = dict(RUN, repository=dict(PUBLIC, id=run_id))
    with pytest.raises((GitHubIngestionError, ValueError)):
        discover_runs(public_review(), transport=api(
            ("/pulls/44", _repo_pr(initial)),
            ("/actions/runs", {"total_count": 1, "workflow_runs": [run]}),
            ("/pulls/44", _repo_pr(final)),
        ))


@pytest.mark.parametrize("selected_id", [456, None])
def test_inspection_checks_selected_and_observed_repository_against_pr(selected_id):
    row = dict(RUN, repository=dict(PUBLIC, id=selected_id))
    run, = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [row]},
    )).runs
    calls = []
    with pytest.raises(GitHubIngestionError, match="repository"):
        inspect_attempt(public_review(), run, 2, transport=api(
            ("/pulls/44", _repo_pr(123)),
            ("/actions/runs/77/attempts/2", dict(RUN, repository=dict(PUBLIC, id=456))),
            calls=calls,
        ))
    assert len(calls) == (1 if selected_id else 2)


@pytest.mark.parametrize(("repo_id", "usable"), [(123, True), (456, False)])
def test_artifact_repository_must_agree_with_pr_even_without_workflow_repo_id(repo_id, usable):
    run, = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    )).runs
    archive = {
        "id": 1, "name": "report", "expired": False, "size_in_bytes": 123,
        "digest": "sha256:" + "a" * 64,
        "workflow_run": {"repository_id": repo_id, "head_repository_id": 456},
    }
    result = inspect_attempt(public_review(), run, 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": 1, "artifacts": [archive]}),
        ("/pulls/44", _repo_pr(123)),
    ))
    assert bool(result.matching_artifacts("a" * 64)) == usable
    assert result.attempt.id == 77


@pytest.mark.parametrize("change", [{"body": "New scope"}, {"head": {"sha": "b" * 40}}])
def test_repository_conflicts_do_not_mask_a_changed_review_source(change):
    with pytest.raises(ChangedPullRequest):
        discover_runs(_description_review(), transport=api(
            ("/pulls/44", _repo_pr(123)),
            ("/actions/runs", {"total_count": 1, "workflow_runs": [RUN]}),
            ("/pulls/44", _repo_pr(456) | change),
        ))


@pytest.mark.parametrize(("field", "link"), [
    ("repository_url", "https://api.github.com/repos/another/project"),
    ("url", "https://api.github.com/repos/sample/project/issues/21"),
    ("html_url", "https://github.com/another/project/issues/12"),
    ("html_url", "https://github.com/sample/project/pull/12"),
    ("url", "https://elsewhere.invalid/repos/sample/project/issues/12"),
    ("url", None),
    ("repository_url", ["https://api.github.com/repos/sample/project"]),
])
def test_linked_issue_requires_consistent_identity_links(field, link):
    payload = dict(ISSUE, **{field: link})
    with pytest.raises(GitHubIngestionError, match="linked issue could not be matched"):
        fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", payload))


@pytest.mark.parametrize("invalid", [
    "2026-02-29T12:00:00Z", "2024-04-31T12:00:00Z", "2024-02-29T24:00:00Z",
    "2024-02-29T09:60:00Z", "2024-02-29T09:59:60Z", "\uff12024-02-29T12:00:00Z",
])
def test_issue_revision_requires_an_actual_utc_second(invalid):
    payload = dict(ISSUE, updated_at=invalid)
    with pytest.raises(ValueError, match="updated_at"):
        fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", payload))


@pytest.mark.parametrize("change", [
    {"state": "done"}, {"state": True}, {"state_reason": ["duplicate"]},
    {"state": "closed", "state_reason": "reopened"},
    {"state": "open", "state_reason": "completed"},
])
def test_issue_state_requires_recognized_values(change):
    with pytest.raises(ValueError, match="state"):
        fetch_linked_issue(
            public_snapshot(), 12, transport=public_api("/issues/12", dict(ISSUE, **change)),
        )


def test_linked_issue_accepts_canonical_links_without_retaining_urls():
    payload = dict(
        ISSUE, repository_url="https://api.github.com/repos/Sample/Project",
        url="https://api.github.com/repos/sample/Project/issues/12",
        html_url="https://github.com/Sample/project/issues/12",
    )
    issue = fetch_linked_issue(public_snapshot(), 12, transport=public_api("/issues/12", payload))
    assert issue.model_dump() == ISSUE


def test_issue_preview_rechecks_repository_identity():
    with pytest.raises(GitHubIngestionError, match="repository"):
        fetch_linked_issue(public_snapshot(), 12, transport=api(
            ("/pulls/44", _repo_pr(123)), ("/issues/12", ISSUE), ("/pulls/44", _repo_pr(456)),
        ))


def test_filter_public_runs_to_review_head_and_explicit_pr_only():
    calls = []
    runs = [
        RUN,
        dict(RUN, id=2, head_sha="c"*40),
        dict(RUN, id=3, pull_requests=[]),
        dict(RUN, id=4, pull_requests=[{"number": 45}]),
        dict(RUN, id=5, repository=dict(PUBLIC, full_name="another/source")),
        dict(RUN, id=6, repository=dict(PUBLIC, private=True)),
    ]
    preview = discover_runs(public_review(), transport=api(
        ("/pulls/44", PR), ("/actions/runs", {"total_count": 22, "workflow_runs": runs}),
        ("/pulls/44", PR), calls=calls,
    ))
    assert preview.incomplete
    assert [run.id for run in preview.runs] == [77]
    assert calls[1].params["head_sha"] == HEAD and calls[1].params["per_page"] == "20"
    assert "unexpected" not in preview.model_dump_json()


@pytest.mark.parametrize("update", [
    {"repository": "owner/.."}, {"repository": "owner/."}, {"head_sha": "missing"},
    {"criteria_confirmed": False}, {"input_origin": ReviewInputOrigin.CONSTRUCTED_DEMO},
    {"repository_visibility": RepositoryVisibility.UNVERIFIED},
])
def test_reject_unconfirmed_or_nonpublic_local_input_before_request(update):
    with pytest.raises(ValueError):
        discover_runs(public_review().model_copy(update=update), transport=api())


def test_explicit_nonpublic_and_changed_pr_are_not_silently_discarded():
    with pytest.raises(PrivateOrInaccessibleRepository) as caught:
        discover_runs(public_review(), transport=api(("/pulls/44", {
            **PR, "base": {"sha": BASE, "repo": dict(PUBLIC, private=True)},
        })))
    assert caught.value.observed_non_public
    with pytest.raises(ChangedPullRequest):
        discover_runs(public_review(), transport=api(
            ("/pulls/44", PR), ("/actions/runs", {"total_count": 1, "workflow_runs": [RUN]}),
            ("/pulls/44", dict(PR, head={"sha": "7"*40})),
        ))


@pytest.mark.parametrize("reply", [
    httpx.Response(302, headers={"location": "https://unexpected.example.invalid"}),
    httpx.Response(401), httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}),
    httpx.Response(500), httpx.Response(200, content=b"{"),
    httpx.Response(200, content=b" " * (2**20 + 1)),
    {"total_count": 2, "workflow_runs": [RUN, RUN]},
    {"total_count": 2, "workflow_runs": [RUN, dict(RUN, head_sha="e" * 40)]},
    {"total_count": 2, "workflow_runs": [dict(RUN, pull_requests=[]), RUN]},
    {"total_count": 0, "workflow_runs": [RUN]},
    {"total_count": 1, "workflow_runs": [dict(RUN, id=True)]},
])
def test_no_redirects_or_inferred_success_for_unavailable_or_ambiguous_metadata(reply):
    with pytest.raises((GitHubIngestionError, ValueError)):
        discover_runs(public_review(), transport=public_api("/actions/runs", reply))


def workflow():
    return discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    )).runs[0]


def _description_review():
    provenance = CriteriaSourceProvenance(
        source_uri=f"https://github.com/{REPO}/pull/44",
        source_revision=pr_description_revision(BODY),
        source_text_sha256="b" * 64, normalized_criteria_sha256="c" * 64,
        confirmed_by="Reviewer", confirmed_at="2026-11-30T00:00:00Z",
    )
    return public_review().model_copy(update={"criteria_source_provenance": provenance})


@pytest.mark.parametrize("body", ["Replaced requirements", None])
def test_description_changed_before_or_during_discovery(body):
    review = _description_review()
    changed = ("/pulls/44", dict(PR, body=body))
    calls = []
    with pytest.raises(ChangedPullRequest, match="PR description"):
        discover_runs(review, transport=api(changed, calls=calls))
    assert len(calls) == 1
    with pytest.raises(ChangedPullRequest, match="PR description"):
        inspect_attempt(review, workflow(), 2, transport=api(
            ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
            ("/actions/runs/77/artifacts", {"total_count": 0, "artifacts": []}),
            changed,
        ))


@pytest.mark.parametrize("metadata", [{}, {"body": 0}])
def test_description_unavailable_is_not_a_confirmed_source_conflict(metadata):
    pr = {k: v for k, v in PR.items() if k != "body"} | metadata
    with pytest.raises(GitHubIngestionError) as caught:
        discover_runs(_description_review(), transport=api(("/pulls/44", pr)))
    assert not isinstance(caught.value, ChangedPullRequest)


def test_attempt_has_its_own_result_and_artifacts_do_not_imply_an_attempt():
    attempt = inspect_attempt(public_review(), workflow(), 1, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/1", dict(
            RUN, run_attempt=1, conclusion="failure",
        )),
        ("/actions/runs/77/artifacts", {"total_count": 1, "artifacts": [{
            "id": 42, "name": "report", "expired": True, "size_in_bytes": 123,
            "archive_download_url": "https://unexpected.example.invalid/download",
        }]}),
        ("/pulls/44", PR),
    ))
    assert attempt.attempt.conclusion == "failure"
    assert attempt.files.artifacts[0].expired
    assert "unexpected" not in attempt.model_dump_json()
    assert "tested_sha" not in attempt.model_dump_json()


@pytest.mark.parametrize("update", [
    {"event": "push"}, {"workflow_id": 122}, {"run_number": 91}, {"workflow_id": None},
    {"repository": dict(PUBLIC, id=456)}, {"head_repository": {"id": 123}},
])
def test_attempt_must_preserve_workflow_identity_before_listing_artifacts(update):
    row = dict(
        RUN, event="pull_request", workflow_id=111, run_number=90,
        repository=dict(PUBLIC, id=123), head_repository={"id": 456},
    )
    selected, = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [row]},
    )).runs
    calls = []
    with pytest.raises(GitHubIngestionError, match="could not be matched"):
        inspect_attempt(public_review(), selected, 1, transport=api(
            ("/pulls/44", PR), ("/actions/runs/77/attempts/1", dict(row, run_attempt=1, **update)),
            calls=calls,
        ))
    assert len(calls) == 2


def test_attempt_must_match_selection_and_still_allow_missing_artifacts():
    with pytest.raises(ValueError):
        inspect_attempt(public_review(), workflow(), 3, transport=api())
    with pytest.raises(GitHubIngestionError):
        inspect_attempt(public_review(), workflow(), 1, transport=api(
            ("/pulls/44", PR), ("/actions/runs/77/attempts/1", RUN),
        ))
    attempt = inspect_attempt(public_review(), workflow(), 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", httpx.Response(403)), ("/pulls/44", PR),
    ))
    assert attempt.files is None


def test_visible_positive_closing_hints_keep_their_own_line_and_read_budget():
    from scopeproof_core.github.discovery import issue_reference_hints

    body = (
        "Does not fix #12. ~~Fixed #20~~ Closes #22.\r\n"
        "Does not change the API. Resolves: #12, fixes #22.\n"
        "Not only fixes #1 but closes #2 and closes #3. Fixes #4."
    )
    source = public_snapshot().model_copy(update={"description": body})
    assert issue_references(source) == (22, 12, 1, 2, 3)
    hints = issue_reference_hints(source)
    assert [(h.number, h.line, h.phrase) for h in hints[:2]] == [
        (22, 1, "Closes #22"), (12, 2, "Resolves: #12"),
    ]
    calls = []
    for excluded in (20, 4):
        with pytest.raises(ValueError, match="referenced"):
            fetch_linked_issue(source, excluded, transport=api(calls=calls))
    assert not calls


def test_colon_closing_references_remain_local_ordered_and_bounded():
    body = (
        "CLOSES: #12. Fixes: other/project#98. Also closed #12, Resolved: #21. "
        "Fix: #0. Fix: #03. Fix: #4abc. Closes:: #9. Resolves: #5, fixes #6. "
        "Fixed: #7. Close: #8."
    )
    snapshot = public_snapshot().model_copy(update={"description": body})
    assert issue_references(snapshot) == (12, 21, 5, 6, 7)
    current = dict(PR, body=body)
    assert fetch_linked_issue(snapshot, 12, transport=api(
        ("/pulls/44", current), ("/issues/12", ISSUE), ("/pulls/44", current),
    )).body == ISSUE["body"]
    for excluded in (98, 9, 8):
        with pytest.raises(ValueError, match="referenced"):
            fetch_linked_issue(snapshot, excluded, transport=api())
    with pytest.raises(ChangedPullRequest):
        fetch_linked_issue(snapshot, 12, transport=api(
            ("/pulls/44", current), ("/issues/12", ISSUE), ("/pulls/44", PR),
        ))


def test_issue_body_requires_same_repo_reference_and_current_pr():
    source = public_snapshot()
    assert issue_references(source) == (12, 21)
    assert fetch_linked_issue(
        source, 12, transport=public_api("/issues/12", ISSUE),
    ).body == ISSUE["body"]
    with pytest.raises(ValueError):
        fetch_linked_issue(source, 9, transport=api())
    with pytest.raises(GitHubIngestionError):
        fetch_linked_issue(source, 12, transport=public_api("/issues/12", dict(
            ISSUE, pull_request={},
        )))
    with pytest.raises(ChangedPullRequest, match="PR description"):
        fetch_linked_issue(
            source, 12, transport=api(("/pulls/44", dict(PR, body="No longer linked"))),
        )
    with pytest.raises(GitHubIngestionError) as caught:
        fetch_linked_issue(source, 12, transport=api(("/pulls/44", dict(PR, body=False))))
    assert not isinstance(caught.value, ChangedPullRequest)


@pytest.mark.parametrize("later", [
    {}, {"merge_commit_sha": None}, {"merge_commit_sha": "3" * 40},
    {"merge_commit_sha": "invalid"}, {"state": "closed"}, {"merged": True},
    {"mergeable": False}, {"merged": 0}, {"merge_commit_sha": HEAD},
])
def test_inspect_requires_a_consistent_open_pr_for_a_test_merge_hint(later):
    sha = "e" * 40
    pr = dict(PR, state="open", merged=False, mergeable=True, merge_commit_sha=sha)
    for first, last in ((pr, dict(pr, **later)), (dict(pr, **later), pr)):
        attempt = inspect_attempt(public_review(), workflow(), 2, transport=api(
            ("/pulls/44", first), ("/actions/runs/77/attempts/2", RUN),
            ("/actions/runs/77/artifacts", {"total_count": 0, "artifacts": []}),
            ("/pulls/44", last),
        ))
        assert attempt.attempt.head_sha == HEAD
        assert attempt.test_merge_sha == (None if later else sha)
        assert ("test_merge_sha" in attempt.model_dump()) == (not later)


def attempt_jobs(*, number=2, calls=None, response=None, after=PR, run=RUN):
    from scopeproof_core.github.discovery import inspect_jobs

    example = dict(
        id=41, name="Linux", run_id=77, head_sha=HEAD, status="completed", conclusion="success",
        run_url="https://api.github.com/repos/sample/project/actions/runs/77",
        steps=[{"name": "PRIVATE"}], runner_name="PRIVATE", html_url="PRIVATE",
    )
    jobs = [example, dict(example, id=42, name="Mac", conclusion="failure", run_attempt=number),
            dict(example, id=43, name="Windows", conclusion="skipped")]
    preview = _inspect_artifacts({"name": "report"})
    if number != 2:
        preview = preview.model_copy(update={
            "attempt": preview.attempt.model_copy(update={"run_attempt": number}),
        })
    root = f"/actions/runs/77/attempts/{number}"
    return inspect_jobs(public_review(), preview, transport=api(
        ("/pulls/44", PR), (root, dict(run, run_attempt=number)),
        (root + "/jobs", response or {"total_count": 38, "jobs": jobs}),
        ("/pulls/44", after), calls=calls,
    ))


def matrix_attempt():
    row = attempt_jobs().jobs.jobs[0].model_dump()
    jobs = [dict(row, id=i, conclusion="skipped" if i == 1 else "success") for i in range(1, 21)]
    return attempt_jobs(response={"total_count": 22, "jobs": jobs})


def next_matrix_page(*, calls=None, total=22, last=22, after=PR):
    row = matrix_attempt().jobs.jobs[0].model_dump()
    jobs = [dict(row, id=21, conclusion="success"), dict(row, id=last)]
    root = "/actions/runs/77/attempts/2"
    return api(
        ("/pulls/44", PR), (root, RUN),
        (root + "/jobs", {"total_count": total, "jobs": jobs}), ("/pulls/44", after), calls=calls,
    )


def artifact_matrix():
    digest = "sha256:" + "d" * 64
    base = dict(name="log", size_in_bytes=123, expired=False, digest=digest)
    files = [dict(base, id=i, name=f"job-{i}") for i in range(1, 21)]
    files[0]["workflow_run"] = {"repository_id": 31}
    return inspect_attempt(public_review(), workflow(), 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": 22, "artifacts": files}),
        ("/pulls/44", PR),
    ))


def later_artifacts(*, calls=None, total=22, after=PR, **extra):
    row = dict(id=21, name="junit-77-attempt-2", workflow_run={"id": 77, "repository_id": 31},
               expired=False, size_in_bytes=222, digest="sha256:" + "e" * 64)
    last = dict(row, id=22, name="unavailable", expired=True)
    return api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": total, "artifacts": [row | extra, last]}),
        ("/pulls/44", after), calls=calls,
    )


def test_later_artifacts_must_agree_across_pages_and_preserve_jobs():
    from scopeproof_core.github.discovery import inspect_more_artifacts

    preview = artifact_matrix()
    jobs = attempt_jobs()
    preview = preview.model_copy(update={
        "jobs": jobs.jobs, "jobs_checked_at": jobs.jobs_checked_at,
    })
    assert not preview.unmatched_zip_digests("a" * 64)
    calls = []
    result = inspect_more_artifacts(
        public_review(), preview, transport=later_artifacts(calls=calls),
    )
    assert calls[2].query == b"per_page=20&page=2" and len(calls) == 4
    assert result.jobs == jobs.jobs and result.jobs_checked_at == jobs.jobs_checked_at
    assert [a.id for a in result.matching_artifacts("e" * 64)] == [21]
    assert len(result.unmatched_zip_digests("a" * 64)) == 21
    assert len(preview.files.artifacts) == 20 and result.files.next_page is None
    with pytest.raises(ValueError):
        inspect_more_artifacts(public_review(), result, transport=api())
    for changes in ({"id": 1}, {"total": 23}, {"workflow_run": {"repository_id": 32}},
                    {"workflow_run": {"id": 78}}, {"workflow_run": {"head_sha": "b" * 40}}):
        with pytest.raises((ValueError, GitHubIngestionError)):
            inspect_more_artifacts(public_review(), preview, transport=later_artifacts(**changes))
    with pytest.raises(ChangedPullRequest):
        inspect_more_artifacts(public_review(), preview, transport=later_artifacts(
            after=dict(PR, head={"sha": "b" * 40}),
        ))


def test_follow_jobs_with_exact_attempt_and_revalidated_source():
    from scopeproof_core.github.discovery import inspect_jobs

    first = matrix_attempt()
    calls = []
    final = inspect_jobs(public_review(), first, transport=next_matrix_page(calls=calls))
    assert len(calls) == 4 and calls[2].query == b"per_page=20&page=2"
    assert [j.id for j in final.jobs.jobs if j.was_skipped] == [1, 22]
    assert len(first.jobs.jobs) == 20 and len(final.jobs.jobs) == 22
    assert first.files == final.files and final.jobs.next_page is None
    with pytest.raises(ValueError):
        inspect_jobs(public_review(), final, transport=api())
    with pytest.raises(ChangedPullRequest):
        inspect_jobs(public_review(), first, transport=next_matrix_page(
            after=dict(PR, head={"sha": "d" * 40}),
        ))
    for options in ({"total": 29}, {"last": 1}, {"last": 21}):
        with pytest.raises((GitHubIngestionError, ValueError)):
            inspect_jobs(public_review(), first, transport=next_matrix_page(**options))


def test_attempt_jobs_are_bounded_and_require_the_exact_public_source():
    calls = []
    preview = attempt_jobs(calls=calls)
    assert len(calls) == 4 and calls[2].query == b"per_page=20"
    assert preview.files.artifacts[0].name == "report"
    assert preview.jobs.total_count == 38
    assert [j.id for j in preview.jobs.jobs] == [41, 42, 43]
    assert "PRIVATE" not in preview.model_dump_json()
    row = preview.jobs.jobs[0].model_dump()
    for change in [
        {"run_id": 81}, {"run_attempt": 1}, {"head_sha": "c" * 40}, {"id": True},
        {"run_url": "https://api.github.com/repos/other/project/actions/runs/77"},
    ]:
        with pytest.raises((ValueError, GitHubIngestionError)):
            attempt_jobs(response={"total_count": 1, "jobs": [{**row, **change}]})
    for rows, count in [([row, row], 2), ([row], 0), ([dict(row, id=i+1) for i in range(21)], 21)]:
        with pytest.raises((ValueError, GitHubIngestionError)):
            attempt_jobs(response={"total_count": count, "jobs": rows})
    with pytest.raises(ChangedPullRequest):
        attempt_jobs(after=dict(PR, head={"sha": "a" * 40}))
    with pytest.raises(GitHubIngestionError):
        attempt_jobs(run=dict(RUN, id=78))


def _inspect_artifacts(*entries):
    base = {"name": "report", "expired": False, "size_in_bytes": 123}
    files = [{"id": index, **base, **entry} for index, entry in enumerate(entries, start=1)]
    return inspect_attempt(public_review(), workflow(), 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": len(files), "artifacts": files}),
        ("/pulls/44", PR),
    ))


@pytest.mark.parametrize(("metadata", "usable"), [
    ({"repository_id": 123, "head_repository_id": 456}, True),
    ({"repository_id": 456}, False), ({"head_repository_id": 123}, False),
    ({"repository_id": True}, False), ({"head_repository_id": "456"}, False),
    ({}, True),
])
def test_artifact_repository_ids_must_agree_without_conflating_a_fork(metadata, usable):
    run = dict(
        RUN, repository=dict(PUBLIC, id=123),
        head_repository={"id": 456, "name": "discarded-fork-name"},
    )
    selected, = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [run]},
    )).runs
    archive = {
        "id": 1, "name": "report", "expired": False, "size_in_bytes": 123,
        "digest": "sha256:" + "a" * 64,
        "workflow_run": {"id": 77, "head_sha": HEAD, **metadata},
    }
    attempt = inspect_attempt(public_review(), selected, 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", run),
        ("/actions/runs/77/artifacts", {"total_count": 1, "artifacts": [archive]}),
        ("/pulls/44", PR),
    ))
    assert (attempt.files is not None) == usable
    assert bool(attempt.matching_artifacts("a" * 64)) == usable
    assert bool(attempt.unmatched_zip_digests("b" * 64)) == usable
    assert attempt.attempt.id == 77 and "discarded-fork-name" not in attempt.model_dump_json()


@pytest.mark.parametrize("field", ["repository_id", "head_repository_id"])
def test_inconsistent_artifact_repository_ids_are_unusable_without_run_ids(field):
    result = _inspect_artifacts(
        {"workflow_run": {field: 123}, "digest": "sha256:" + "a" * 64},
        {"workflow_run": {field: 456}},
    )
    assert result.files is None and not result.matching_artifacts("a" * 64)


def test_inconsistent_artifact_count_cannot_supply_a_digest_match():
    archive = {
        "id": 1, "name": "report", "expired": False, "size_in_bytes": 123,
        "digest": "sha256:" + "a" * 64,
    }
    for count in (0, 2):
        attempt = inspect_attempt(public_review(), workflow(), 2, transport=api(
            ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
            ("/actions/runs/77/artifacts", {"total_count": count, "artifacts": [archive]}),
            ("/pulls/44", PR),
        ))
        assert attempt.attempt.id == 77
        assert (attempt.files is None) == (count == 0)
        assert attempt.artifact_conflict == (count == 0)
        if count == 2:
            with pytest.raises(ValueError, match="conflicting"):
                type(attempt).model_validate({**attempt.model_dump(), "artifact_conflict": True})
        assert bool(attempt.matching_artifacts("a" * 64)) == (count == 2)
        assert not attempt.unmatched_zip_digests("b" * 64)


def test_unmatched_zip_requires_a_complete_listing_with_all_live_digests():
    archive = {"digest": "sha256:" + "a" * 64}
    preview = _inspect_artifacts(archive, {**archive, "expired": True})
    assert preview.unmatched_zip_digests("b" * 64) == ((1, "a" * 64),)
    assert not preview.unmatched_zip_digests("a" * 64)
    assert not preview.unmatched_zip_digests(None)
    for incomplete in (
        _inspect_artifacts(), _inspect_artifacts({**archive, "expired": True}),
        _inspect_artifacts(archive, {"digest": "invalid"}),
        preview.model_copy(update={"files": None}),
        preview.model_copy(update={
            "files": preview.files.model_copy(update={"total_count": 3}),
        }),
    ):
        assert not incomplete.unmatched_zip_digests("b" * 64)


def test_attempt_hints_need_a_live_matching_digest_and_an_exact_workflow_name():
    digest = "a" * 64
    archive = {"digest": "sha256:" + digest}
    earlier = {**archive, "name": "junit-77-attempt-1"}
    preview = _inspect_artifacts(
        {**earlier, "expired": True}, {**earlier, "digest": "sha256:" + "b" * 64},
        {**archive, "name": "junit-77-attempt-2"}, earlier,
        {**archive, "name": "junit-77-attempt-1-extra"},
    )
    assert not preview.matching_artifacts(None)
    assert [a.id for a in preview.matching_artifacts(digest)] == [3, 4, 5]
    assert preview.conflicting_hints(digest) == [(4, 77, 1)]
    assert not preview.conflicting_hints("c" * 64)


def test_artifact_sha256_is_from_typed_digest_only_and_discarded_metadata_stays_private():
    attempt = _inspect_artifacts(
        {
            "digest": "sha256:" + "De02" * 16,
            "workflow_run": {"id": 77, "head_sha": HEAD, "url": "https://unexpected.invalid"},
            "archive_download_url": "https://unexpected.invalid/archive",
        },
        {"workflow_run": None, "sha256": "a" * 64},
        {"digest": "sha256:" + "b" * 64},
    )
    assert [a.sha256 for a in attempt.files.artifacts] == ["de02" * 16, None, "b" * 64]
    assert "unexpected" not in attempt.model_dump_json()


@pytest.mark.parametrize("digest", [
    None, 42, {"sha256": "a" * 64}, "a" * 64, "sha1:" + "f" * 64, "sha256:" + "0" * 63,
    "sha256:" + "Z" * 64, "sha256:" + "f" * 64 + "\n", "https://unexpected.invalid/",
])
def test_unusable_artifact_digest_preserves_metadata_without_an_identity(digest):
    attempt = _inspect_artifacts({"digest": digest})
    artifact, = attempt.files.artifacts
    assert attempt.attempt.id == 77 and artifact.name == "report"
    assert artifact.sha256 is None
    assert "unexpected" not in attempt.model_dump_json()


@pytest.mark.parametrize("extra", [
    {"workflow_run": {"id": 78}}, {"workflow_run": {"head_sha": "e" * 40}}, {"id": 1},
])
def test_conflicting_artifact_metadata_drops_listing_only(extra):
    attempt = _inspect_artifacts({"digest": "sha256:" + "d" * 64}, extra)
    assert attempt.files is None
    assert attempt.attempt.id == 77 and attempt.attempt.run_attempt == 2


def _fork_pr(head_id=456):
    return dict(_repo_pr(123), head={"sha": HEAD, "repo": {"id": head_id}})


def _association(base=123, head=456, *, number=44):
    return {
        "number": number,
        "base": {"sha": BASE, "repo": {"id": base}},
        "head": {"sha": HEAD, "repo": {"id": head, "name": "discard-fork-name"}},
    }


@pytest.mark.parametrize("link", [_association(base=999), _association(head=999)])
@pytest.mark.parametrize("late", [False, True])
def test_reject_mismatched_repositories_inside_run_pr_associations(link, late):
    run = dict(RUN, pull_requests=[{"number": 44}, link])
    with pytest.raises(GitHubIngestionError, match="repository"):
        discover_runs(public_review(), transport=api(
            ("/pulls/44", PR if late else _fork_pr()),
            ("/actions/runs", {"total_count": 1, "workflow_runs": [run]}),
            ("/pulls/44", _fork_pr()),
        ))


@pytest.mark.parametrize("link", [_association(base=999), _association(head=999)])
@pytest.mark.parametrize("source", ["selection", "pull", "observed"])
def test_attempt_reconciles_each_linked_repository_before_listing_artifacts(link, source):
    selected = dict(RUN, pull_requests=[_association()]) if source != "pull" else RUN
    run, = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [selected]},
    )).runs
    calls = []
    with pytest.raises(GitHubIngestionError, match="repository"):
        inspect_attempt(public_review(), run, 2, transport=api(
            ("/pulls/44", _fork_pr() if source == "pull" else PR),
            ("/actions/runs/77/attempts/2", dict(
                RUN, pull_requests=[link] if source != "observed" else [_association(), link],
            )),
            ("/actions/runs/77/artifacts", {"total_count": 0, "artifacts": []}),
            ("/pulls/44", PR), calls=calls,
        ))
    assert len(calls) == 2


@pytest.mark.parametrize("base,head,usable", [
    (123, 456, True), (456, 456, False), (123, 123, False),
])
@pytest.mark.parametrize("late", [False, True])
def test_linked_fork_and_base_ids_bind_partial_artifact_metadata(base, head, usable, late):
    run = dict(RUN, pull_requests=[_association(), _association(777, 888, number=45)])
    selected, = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN if late else run]},
    )).runs
    archive = {
        "id": 1, "name": "report", "expired": False, "size_in_bytes": 123,
        "digest": "sha256:" + "a" * 64,
        "workflow_run": {"repository_id": base, "head_repository_id": head},
    }
    result = inspect_attempt(public_review(), selected, 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": 1, "artifacts": [archive]}),
        ("/pulls/44", _fork_pr() if late else PR),
    ))
    assert result.attempt.id == 77 and (result.files is not None) == usable
    assert bool(result.matching_artifacts("a" * 64)) == usable
    assert "discard-fork-name" not in selected.model_dump_json()


@pytest.mark.parametrize("head", [True, "456", -1])
def test_non_numeric_or_invalid_embedded_repository_is_rejected(head):
    with pytest.raises(ValueError):
        discover_runs(public_review(), transport=public_api(
            "/actions/runs", {"total_count": 1, "workflow_runs": [
                dict(RUN, pull_requests=[_association(head=head)]),
            ]},
        ))


def test_stale_associations_do_not_bind_the_active_fork():
    old = dict(_association(head=999), head={"sha": "c" * 40, "repo": {"id": 999}})
    runs = [dict(RUN, id=76, pull_requests=[old]), dict(RUN, pull_requests=[_association()])]
    listed = discover_runs(public_review(), transport=api(
        ("/pulls/44", _fork_pr()), ("/actions/runs", {"total_count": 2, "workflow_runs": runs}),
        ("/pulls/44", _fork_pr()),
    ))
    assert [r.id for r in listed.runs] == [77] and listed.revision_conflicts == 1


@pytest.mark.parametrize("changed", [_fork_pr(999), _repo_pr(999)])
@pytest.mark.parametrize("origin", ["first", "last", "sibling"])
def test_inspection_keeps_repository_ids_learned_during_discovery(changed, origin):
    rows = [RUN]
    if origin == "sibling":
        rows.append(dict(RUN, id=78, pull_requests=[_association()]))
    listed = discover_runs(public_review(), transport=api(
        ("/pulls/44", _fork_pr() if origin == "first" else PR),
        ("/actions/runs", {"total_count": len(rows), "workflow_runs": rows}),
        ("/pulls/44", _fork_pr() if origin == "last" else PR),
    ))
    calls = []
    with pytest.raises(RepositoryIdentityConflict):
        inspect_attempt(public_review(), listed.runs[0], 2, transport=api(
            ("/pulls/44", changed), ("/actions/runs/77/attempts/2", RUN),
            ("/actions/runs/77/artifacts", {"total_count": 0, "artifacts": []}),
            ("/pulls/44", changed), calls=calls,
        ))
    assert len(calls) == 1


@pytest.mark.parametrize("artifact_id,usable", [(456, True), (999, False)])
def test_sparse_attempt_keeps_discovered_ids_separate_from_github_fields(artifact_id, usable):
    raw = dict(RUN, checked_repository_id=888, checked_head_repository_id=777)
    run, = discover_runs(public_review(), transport=api(
        ("/pulls/44", PR), ("/actions/runs", {"total_count": 1, "workflow_runs": [raw]}),
        ("/pulls/44", _fork_pr()),
    )).runs
    archive = {
        "id": 1, "name": "report", "expired": False, "size_in_bytes": 123,
        "digest": "sha256:" + "a" * 64, "workflow_run": {"head_repository_id": artifact_id},
    }
    result = inspect_attempt(public_review(), run, 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", raw),
        ("/actions/runs/77/artifacts", {"total_count": 1, "artifacts": [archive]}),
        ("/pulls/44", PR),
    ))
    assert bool(result.matching_artifacts("a" * 64)) == usable
    assert result.artifact_conflict != usable
    for item in (run, result.attempt):
        assert item.repository.id is None and item.head_repository_id is None
        assert (item.checked_repository_id, item.checked_head_repository_id) == (123, 456)


def test_inspection_cannot_overwrite_an_existing_fork_binding():
    def listing(head):
        return discover_runs(public_review(), transport=api(
            ("/pulls/44", _fork_pr(head)),
            ("/actions/runs", {"total_count": 1, "workflow_runs": [RUN]}),
            ("/pulls/44", _fork_pr(head)),
        ))

    current = listing(456)
    with pytest.raises(RepositoryIdentityConflict):
        current.with_inspected_repositories(listing(999).runs[0])
    assert current.runs[0].checked_head_repository_id == 456


def test_fork_identity_cannot_change_during_a_discovery_read():
    with pytest.raises(GitHubIngestionError, match="repository"):
        discover_runs(public_review(), transport=api(
            ("/pulls/44", _fork_pr()),
            ("/actions/runs", {"total_count": 1, "workflow_runs": [RUN]}),
            ("/pulls/44", _fork_pr(999)),
        ))


def test_run_discovery_rejects_conflicting_pr_revisions_without_trusting_other_associations():
    good = {
        "number": 44, "base": {"sha": BASE},
        "head": {"sha": HEAD, "ref": "discard-this-user-branch"},
    }
    stale = dict(good, head={"sha": "e" * 40})
    runs = [
        RUN, dict(RUN, id=78, pull_requests=[good, dict(stale, number=45)]),
        dict(RUN, id=79, pull_requests=[stale]),
        dict(RUN, id=80, pull_requests=[dict(good, base={"sha": "d" * 40})]),
        dict(RUN, id=81, pull_requests=[good, stale]),
        dict(RUN, id=82, repository=dict(PUBLIC, visibility="internal")),
    ]
    listed = discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": len(runs), "workflow_runs": runs},
    ))
    assert [run.id for run in listed.runs] == [77, 78]
    assert listed.incomplete and listed.revision_conflicts == 3
    assert "discard-this-user-branch" not in listed.model_dump_json()


@pytest.mark.parametrize("field", ["head", "base"])
def test_changed_embedded_pr_revision_stops_before_artifact_listing(field):
    calls = []
    changed = dict(RUN, pull_requests=[{"number": 44, field: {"sha": "e" * 40}}])
    with pytest.raises(GitHubIngestionError, match="could not be matched"):
        inspect_attempt(public_review(), workflow(), 2, transport=api(
            ("/pulls/44", PR), ("/actions/runs/77/attempts/2", changed), calls=calls,
        ))
    assert len(calls) == 2


@pytest.mark.parametrize("example", [
    "<!-- Fixes #1 -->",
    "~~Fixes #1~~",
    "Before ~Fixes #1~ after",
    "This does not fix #1.",
    "This won't close #1.",
    "Doesn\u2019t resolve #1.",
    "Does NOT yet resolve #1.",
    "Never fixed #1",
    "This cannot close #1.",
    "<del>Fixed #1</del>",
    "<STRIKE>\nFixes #1\n</strike>",
    '<pre class="sample">\nFixes #1\n</pre>',
    "Example <code>Closes #1</code>",
    "<!--\nCloses #1\n~~~\n-->",
    "Example ``with `Fixes #1` inside``",
    "Example `multi\nFixes #1`",
    "  ````md\n```\nResolves #1\n````",
    "~~~txt\n<!-- fixes #1\n~~~~",
    "> Fixes #1",
    "    Closes #1",
    "\tResolved #1",
    "Fixes\n#1",
])
def test_do_not_offer_or_read_closing_examples_in_pr_markup(example):
    body = f"{example}\r\nFixes #12, resolves #21"
    source = public_snapshot().model_copy(update={"description": body})
    assert issue_references(source) == (12, 21)
    with pytest.raises(ValueError, match="referenced"):
        fetch_linked_issue(source, 1, transport=api())
