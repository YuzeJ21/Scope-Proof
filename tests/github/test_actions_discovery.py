"""Exercise opt-in discovery without contacting GitHub."""

import httpx
import pytest

from scopeproof_core.github.client import GitHubIngestionError, PrivateOrInaccessibleRepository
from scopeproof_core.github.discovery import (
    ChangedPullRequest,
    discover_runs,
    fetch_linked_issue,
    inspect_attempt,
    issue_references,
)
from scopeproof_core.schemas.models import (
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
    {"total_count": 1, "workflow_runs": [dict(RUN, id=True)]},
])
def test_no_redirects_or_inferred_success_for_unavailable_or_ambiguous_metadata(reply):
    with pytest.raises((GitHubIngestionError, ValueError)):
        discover_runs(public_review(), transport=public_api("/actions/runs", reply))


def workflow():
    return discover_runs(public_review(), transport=public_api(
        "/actions/runs", {"total_count": 1, "workflow_runs": [RUN]},
    )).runs[0]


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
    with pytest.raises(GitHubIngestionError):
        fetch_linked_issue(
            source, 12, transport=api(("/pulls/44", dict(PR, body="No longer linked"))),
        )


def _inspect_artifacts(*entries):
    base = {"name": "report", "expired": False, "size_in_bytes": 123}
    files = [{"id": index, **base, **entry} for index, entry in enumerate(entries, start=1)]
    return inspect_attempt(public_review(), workflow(), 2, transport=api(
        ("/pulls/44", PR), ("/actions/runs/77/attempts/2", RUN),
        ("/actions/runs/77/artifacts", {"total_count": len(files), "artifacts": files}),
        ("/pulls/44", PR),
    ))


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
