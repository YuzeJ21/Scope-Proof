from __future__ import annotations

import base64

import httpx
import pytest

from scopeproof_core.github.client import GitHubClient, GitHubIngestionError, PullRequestNotFound
from scopeproof_core.retrieval.engine import retrieve_evidence_with_diagnostics
from scopeproof_core.schemas.models import Criterion, EvidenceSourceScope, RetrievedFile

HEAD_SHA = "b" * 40
PR_URL = "https://github.com/acme/widget/pull/42"
REPOSITORY_ID = 12_345


def _pull_payload() -> dict:
    return {
        "number": 42,
        "title": "Paged export",
        "body": "",
        "html_url": PR_URL,
        "base": {
            "sha": "a" * 40,
            "repo": {
                "full_name": "acme/widget",
                "id": REPOSITORY_ID,
                "private": False,
                "visibility": "public",
            },
        },
        "head": {"sha": HEAD_SHA},
    }


def pagination_transport(
    *,
    file_pages: dict[int, object] | None = None,
    file_links: dict[int, str] | None = None,
    commit_pages: dict[int, object] | None = None,
    commit_links: dict[int, str] | None = None,
    pull_payload: dict | None = None,
    pull_payloads: list[dict] | None = None,
    compare_files: list[dict] | None = None,
) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    requests: list[httpx.Request] = []
    file_pages = file_pages or {1: []}
    file_links = file_links or {}
    commit_pages = commit_pages or {1: []}
    commit_links = commit_links or {}
    pull_reads = 0

    def response(
        data: object,
        *,
        link: str | None = None,
    ) -> httpx.Response:
        headers = {"Link": link} if link is not None else None
        return httpx.Response(200, json=data, headers=headers)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pull_reads
        requests.append(request)
        path = request.url.path
        page = int(request.url.params.get("page", "1"))
        if path == "/repos/acme/widget/pulls/42":
            if pull_payloads is not None:
                payload = pull_payloads[min(pull_reads, len(pull_payloads) - 1)]
                pull_reads += 1
                return response(payload)
            return response(pull_payload or _pull_payload())
        if "/compare/" in path:
            selected_pull = pull_payload or _pull_payload()
            immutable_files = (
                compare_files
                if compare_files is not None
                else [item for number in sorted(file_pages) for item in file_pages[number]]
            )
            immutable_commits = [
                item for number in sorted(commit_pages) for item in commit_pages[number]
            ]
            return response(
                {
                    "base_commit": {"sha": selected_pull["base"]["sha"]},
                    "total_commits": len(immutable_commits),
                    "commits": immutable_commits,
                    "files": immutable_files,
                }
            )
        if path in {
            "/repos/acme/widget/pulls/42/files",
            f"/repositories/{REPOSITORY_ID}/pulls/42/files",
        }:
            return response(file_pages.get(page, []), link=file_links.get(page))
        if path in {
            "/repos/acme/widget/pulls/42/commits",
            f"/repositories/{REPOSITORY_ID}/pulls/42/commits",
        }:
            return response(commit_pages.get(page, []), link=commit_links.get(page))
        if path == f"/repos/acme/widget/commits/{HEAD_SHA}/check-runs":
            return response({"check_runs": []})
        if path == f"/repos/acme/widget/commits/{HEAD_SHA}/status":
            return response({"state": "success"})
        return httpx.Response(404, json={"message": path})

    return httpx.MockTransport(handler), requests


@pytest.mark.parametrize("final_response", [False, True], ids=["initial", "final"])
def test_pull_metadata_rejects_a_different_pr_number(final_response: bool) -> None:
    payloads = [_pull_payload(), _pull_payload()]
    payloads[int(final_response)]["number"] = 43
    transport, requests = pagination_transport(pull_payloads=payloads)

    with pytest.raises(GitHubIngestionError, match="different pull request"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    pull_path = "/repos/acme/widget/pulls/42"
    paths = [request.url.path for request in requests]
    if final_response:
        assert paths[0] == paths[-1] == pull_path
        assert paths.count(pull_path) == 2
    else:
        assert paths == [pull_path]


@pytest.mark.parametrize("field", ["base", "head", "number"])
def test_incomplete_initial_pull_identity_stops_before_related_requests(field: str) -> None:
    payload = _pull_payload()
    if field == "number":
        del payload[field]
    else:
        del payload[field]["sha"]
    transport, requests = pagination_transport(pull_payloads=[payload])

    with pytest.raises(GitHubIngestionError, match="malformed pull request metadata"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert [request.url.path for request in requests] == ["/repos/acme/widget/pulls/42"]


@pytest.mark.parametrize("body", ["Fixes #23\n- [ ] Include totals", "", None])
def test_pull_snapshot_uses_final_requirements_on_an_unchanged_commit(body):
    from scopeproof_core.criteria.confirmation import pr_description_revision
    from scopeproof_core.github.discovery import issue_references

    first = dict(_pull_payload(), body="Closes #9")
    last = dict(first, title="Updated requirements", body=body)
    transport, requests = pagination_transport(pull_payloads=[first, last])
    snapshot = GitHubClient(transport=transport).fetch_pull_request(PR_URL)
    assert snapshot.description == (body or "")
    assert snapshot.title == last["title"]
    assert issue_references(snapshot) == ((23,) if body else ())
    assert pr_description_revision(snapshot.description) != pr_description_revision(first["body"])
    assert sum(r.url.path == "/repos/acme/widget/pulls/42" for r in requests) == 2


@pytest.mark.parametrize("field", ["missing", "body", "title"])
def test_final_pull_metadata_cannot_silently_restore_old_requirements(field):
    first = dict(_pull_payload(), body="Closes #9")
    last = dict(first)
    if field == "missing":
        del last["body"]
    else:
        last[field] = ["discarded private content"]
    transport, _ = pagination_transport(pull_payloads=[first, last])
    with pytest.raises(GitHubIngestionError, match="pull request metadata") as error:
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)
    assert "private" not in str(error.value)


def test_pull_snapshot_uses_canonical_url_for_the_requested_pr() -> None:
    payload = _pull_payload()
    payload["html_url"] = "https://github.com/acme/widget/pull/43"
    transport, _ = pagination_transport(pull_payload=payload)

    snapshot = GitHubClient(transport=transport).fetch_pull_request(f"{PR_URL}/?view=all")

    assert snapshot.pr_number == 42
    assert snapshot.html_url == PR_URL


def test_malformed_initial_pull_json_raises_an_ingestion_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/widget/pulls/42"
        return httpx.Response(200, content=b"{")

    with pytest.raises(GitHubIngestionError, match="malformed pull request metadata"):
        GitHubClient(transport=httpx.MockTransport(handler)).fetch_pull_request(PR_URL)


def test_movement_after_paginated_files_is_rejected() -> None:
    first_page = [{"filename": "src/first.py", "patch": "@@ -1 +1 @@\n+first"}]
    second_page = [{"filename": "src/second.py", "patch": "@@ -1 +1 @@\n+second"}]
    changed = _pull_payload()
    changed["head"] = {"sha": "c" * 40}
    transport, requests = pagination_transport(
        file_pages={1: first_page, 2: second_page},
        file_links={
            1: (
                "<https://api.github.com/repos/acme/widget/pulls/42/"
                'files?page=2&per_page=100>; rel="next"'
            )
        },
        pull_payloads=[_pull_payload(), changed],
    )

    with pytest.raises(GitHubIngestionError, match="changed during ingestion"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert any(request.url.params.get("page") == "2" for request in requests)


def test_aba_movement_between_file_pages_is_rejected_by_immutable_comparison() -> None:
    first_page = [{"filename": "src/revision_a.py", "patch": "@@ -1 +1 @@\n+one"}]
    foreign_page = [{"filename": "src/revision_b.py", "patch": "@@ -1 +1 @@\n+two"}]
    transport, requests = pagination_transport(
        file_pages={1: first_page, 2: foreign_page},
        file_links={
            1: (
                '<https://api.github.com/repos/acme/widget/pulls/42/'
                'files?page=2&per_page=100>; rel="next"'
            )
        },
        compare_files=first_page,
    )

    with pytest.raises(GitHubIngestionError, match="immutable comparison"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert any(request.url.params.get("page") == "2" for request in requests)


def paged_transport() -> httpx.MockTransport:
    def response(data: object, *, headers: dict[str, str] | None = None) -> httpx.Response:
        return httpx.Response(200, json=data, headers=headers)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        page = request.url.params.get("page", "1")
        if path == "/repos/acme/widget/pulls/42":
            return response(
                {
                    "number": 42,
                    "title": "Paged export",
                    "body": "",
                    "html_url": "https://github.com/acme/widget/pull/42",
                    "base": {
                        "sha": "base",
                        "repo": {
                            "full_name": "acme/widget",
                            "private": False,
                            "visibility": "public",
                        },
                    },
                    "head": {"sha": "head"},
                }
            )
        if "/compare/" in path:
            return response(
                {
                    "base_commit": {"sha": "base"},
                    "total_commits": 0,
                    "commits": [],
                    "files": [
                        {
                            "filename": "src/first.py",
                            "status": "modified",
                            "patch": "@@ -0,0 +1 @@\n+first",
                        },
                        {
                            "filename": "src/second.py",
                            "status": "modified",
                            "patch": "@@ -0,0 +1 @@\n+second",
                        },
                    ],
                }
            )
        if path.endswith("/files") and page == "1":
            return response(
                [
                    {
                        "filename": "src/first.py",
                        "status": "modified",
                        "patch": "@@ -0,0 +1 @@\n+first",
                    }
                ],
                headers={
                    "Link": (
                        "<https://api.github.com/repos/acme/widget/pulls/42/"
                        'files?page=2&per_page=100>; rel="next"'
                    )
                },
            )
        if path.endswith("/files") and page == "2":
            return response(
                [
                    {
                        "filename": "src/second.py",
                        "status": "modified",
                        "patch": "@@ -0,0 +1 @@\n+second",
                    }
                ]
            )
        if path.endswith("/commits"):
            return response([])
        if path.endswith("/check-runs"):
            return response({"check_runs": []})
        if path.endswith("/status"):
            return response({"state": "success"})
        if path == "/repos/acme/widget/contents/src/export.py":
            content = base64.b64encode(b"def export_csv(rows):\n    return rows\n").decode()
            return response({
                "type": "file", "path": "src/export.py", "encoding": "base64", "content": content,
            })
        return httpx.Response(404, json={"message": path})

    return httpx.MockTransport(handler)


def test_files_pagination_continues_until_no_next_page() -> None:
    snapshot = GitHubClient(transport=paged_transport()).fetch_pull_request(
        "https://github.com/acme/widget/pull/42"
    )
    assert [file.path for file in snapshot.files] == ["src/first.py", "src/second.py"]
    assert snapshot.skipped_files == []


def test_pagination_rejects_off_origin_before_forwarding_token() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/repos/acme/widget/pulls/42":
            return httpx.Response(200, json=_pull_payload())
        if request.url.path.endswith("/files") and request.url.host == "api.github.com":
            return httpx.Response(
                200,
                json=[],
                headers={
                    "Link": (
                        "<https://attacker.invalid/repos/acme/widget/pulls/42/"
                        'files?page=2&per_page=100>; rel="next"'
                    )
                },
            )
        if request.url.host == "attacker.invalid":
            return httpx.Response(200, json=[])
        if request.url.path.endswith("/commits"):
            return httpx.Response(200, json=[])
        if request.url.path.endswith("/check-runs"):
            return httpx.Response(200, json={"check_runs": []})
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"state": "success"})
        return httpx.Response(404, json={"message": request.url.path})

    client = GitHubClient(
        token="session-secret",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(GitHubIngestionError, match="expected GitHub API origin"):
        client.fetch_pull_request(PR_URL)

    assert [request.url.host for request in requests] == [
        "api.github.com",
        "api.github.com",
    ]
    assert all(request.url.host != "attacker.invalid" for request in requests)


@pytest.mark.parametrize("collection", ["files", "commits"])
def test_pagination_accepts_github_numeric_repository_canonical_path(
    collection: str,
) -> None:
    item = (
        {
            "filename": "src/second.py",
            "status": "modified",
            "patch": "@@ -0,0 +1 @@\n+second",
        }
        if collection == "files"
        else {
            "sha": "2" * 40,
            "commit": {"message": "Second"},
            "html_url": "https://github.com/acme/widget/commit/2",
        }
    )
    next_link = (
        f"https://api.github.com/repositories/{REPOSITORY_ID}/pulls/42/"
        f"{collection}?per_page=100&page=2"
    )
    transport_kwargs = (
        {
            "file_pages": {1: [], 2: [item]},
            "file_links": {1: f'<{next_link}>; rel="next"'},
        }
        if collection == "files"
        else {
            "commit_pages": {1: [], 2: [item]},
            "commit_links": {1: f'<{next_link}>; rel="next"'},
        }
    )
    transport, requests = pagination_transport(**transport_kwargs)

    snapshot = GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    observed = snapshot.files if collection == "files" else snapshot.commits
    assert len(observed) == 1
    assert any(
        request.url.path.startswith(f"/repositories/{REPOSITORY_ID}/") for request in requests
    )


def test_pagination_rejects_numeric_canonical_path_for_another_repository() -> None:
    escaped_link = "https://api.github.com/repositories/999999/pulls/42/files?per_page=100&page=2"
    transport, requests = pagination_transport(
        file_links={1: f'<{escaped_link}>; rel="next"'},
    )

    with pytest.raises(GitHubIngestionError, match="expected repository endpoint"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert len(requests) == 2


def test_pagination_validates_unfollowed_next_link_at_overflow_boundary() -> None:
    files = [
        {
            "filename": f"src/{index}.py",
            "status": "modified",
            "patch": f"@@ -1 +1 @@\n+value = {index}",
        }
        for index in range(2)
    ]
    transport, requests = pagination_transport(
        file_pages={1: files},
        file_links={
            1: (
                "<https://attacker.invalid/repos/acme/widget/pulls/42/"
                'files?page=2&per_page=2>; rel="next"'
            )
        },
    )

    with pytest.raises(GitHubIngestionError, match="expected GitHub API origin"):
        GitHubClient(transport=transport, max_files=1).fetch_pull_request(PR_URL)

    assert len(requests) == 2


@pytest.mark.parametrize(
    "next_link",
    [
        "http://api.github.com/repos/acme/widget/pulls/42/files?page=2&per_page=100",
        "https://attacker.invalid/repos/acme/widget/pulls/42/files?page=2&per_page=100",
        "https://api.github.com/repos/other/widget/pulls/42/files?page=2&per_page=100",
        "https://api.github.com/repos/acme/widget/pulls/43/files?page=2&per_page=100",
        "https://api.github.com/repos/acme/widget/pulls/42/commits?page=2&per_page=100",
        "https://api.github.com/repos/acme/widget/pulls/42/files?page=2&per_page=100&extra=1",
        "https://api.github.com/repos/acme/widget/pulls/42/files?page=2&page=3&per_page=100",
        "https://api.github.com/repos/acme/widget/pulls/42/files?page=2",
        "https://api.github.com/repos/acme/widget/pulls/42/files?page=+2&per_page=100",
        "https://api.github.com/repos/acme/widget/pulls/42/files?page=02&per_page=100",
        "https://api.github.com/repos/acme/widget/pulls/42/files?page=2&per_page=0100",
    ],
)
def test_pagination_rejects_downgrade_escape_and_ambiguous_queries(
    next_link: str,
) -> None:
    transport, requests = pagination_transport(
        file_links={1: f'<{next_link}>; rel="next"'},
    )

    with pytest.raises(GitHubIngestionError, match="pagination target"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert len(requests) == 2


def test_pagination_rejects_multiple_next_relations() -> None:
    transport, requests = pagination_transport(
        file_links={
            1: (
                "<https://api.github.com/repos/acme/widget/pulls/42/"
                'files?page=2&per_page=100>; rel="next", '
                "<https://api.github.com/repos/acme/widget/pulls/42/"
                'files?page=3&per_page=100>; rel="next"'
            )
        },
    )

    with pytest.raises(GitHubIngestionError, match="ambiguous"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert len(requests) == 2


def test_pagination_allows_terminal_link_header_without_next_relation() -> None:
    transport, _ = pagination_transport(
        file_links={
            1: (
                "<https://api.github.com/repos/acme/widget/pulls/42/"
                'files?page=1&per_page=100>; rel="first", '
                "<https://api.github.com/repos/acme/widget/pulls/42/"
                'files?page=1&per_page=100>; rel="last"'
            )
        },
    )

    snapshot = GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert snapshot.files == []


def test_pagination_rejects_malformed_link_header_without_relation() -> None:
    transport, _ = pagination_transport(file_links={1: "not-a-link-header"})

    with pytest.raises(GitHubIngestionError, match="malformed Link header"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)


def test_pagination_rejects_two_page_cycle_before_repeating_request() -> None:
    second_page = "https://api.github.com/repos/acme/widget/pulls/42/files?page=2&per_page=100"
    first_page = "https://api.github.com/repos/acme/widget/pulls/42/files?page=1&per_page=100"
    transport, requests = pagination_transport(
        file_pages={1: [], 2: []},
        file_links={
            1: f'<{second_page}>; rel="next"',
            2: f'<{first_page}>; rel="next"',
        },
    )

    with pytest.raises(GitHubIngestionError, match=r"cycle|repeated"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert [request.url.params.get("page") for request in requests] == [None, None, "2"]


def test_pagination_rejects_non_advancing_page_sequence() -> None:
    second_page = "https://api.github.com/repos/acme/widget/pulls/42/files?page=2&per_page=100"
    earlier_page = "https://api.github.com/repos/acme/widget/pulls/42/files?page=1&per_page=100"
    transport, requests = pagination_transport(
        file_pages={1: [], 2: []},
        file_links={
            1: f'<{second_page}>; rel="next"',
            2: f'<{earlier_page}>; rel="next"',
        },
    )

    with pytest.raises(GitHubIngestionError, match="advance"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)

    assert [request.url.params.get("page") for request in requests] == [None, None, "2"]


@pytest.mark.parametrize(
    ("client_kwargs", "expected_message"),
    [
        ({"max_requests": 1}, "request budget"),
        ({"max_pagination_pages": 1}, "page budget"),
        ({"max_pagination_items": 1}, "item budget"),
        ({"max_response_bytes": 64}, "decoded response byte budget"),
    ],
)
def test_pagination_enforces_independent_budgets(
    client_kwargs: dict[str, int],
    expected_message: str,
) -> None:
    item = {
        "filename": "src/first.py",
        "status": "modified",
        "patch": "@@ -1 +1 @@\n+first",
    }
    second_page = "https://api.github.com/repos/acme/widget/pulls/42/files?page=2&per_page=100"
    transport, _ = pagination_transport(
        file_pages={1: [item], 2: [item]},
        file_links={1: f'<{second_page}>; rel="next"'},
    )

    with pytest.raises(GitHubIngestionError, match=expected_message):
        GitHubClient(transport=transport, **client_kwargs).fetch_pull_request(PR_URL)


def test_pagination_enforces_cumulative_decoded_response_budget() -> None:
    payload = _pull_payload()
    payload["body"] = "p" * 5_000
    file_item = {
        "filename": "src/large.py",
        "status": "modified",
        "patch": "x" * 5_000,
    }
    transport, _ = pagination_transport(
        pull_payload=payload,
        file_pages={1: [file_item]},
    )

    with pytest.raises(GitHubIngestionError, match="total decoded response byte budget"):
        GitHubClient(
            transport=transport,
            max_response_bytes=7_000,
            max_total_response_bytes=9_000,
        ).fetch_pull_request(PR_URL)


def test_pagination_rejects_non_list_collection_payload() -> None:
    transport, _ = pagination_transport(file_pages={1: {"filename": "src/not-a-list.py"}})

    with pytest.raises(GitHubIngestionError, match="list response"):
        GitHubClient(transport=transport).fetch_pull_request(PR_URL)


@pytest.mark.parametrize("collection", ["files", "commits"])
def test_pagination_rejects_malformed_observed_overflow_item(collection: str) -> None:
    file_item = {
        "filename": "src/valid.py",
        "status": "modified",
        "patch": "@@ -1 +1 @@\n+valid = True",
    }
    commit_item = {
        "sha": "1" * 40,
        "commit": {"message": "Valid"},
        "html_url": "https://github.com/acme/widget/commit/1",
    }
    kwargs: dict[str, object] = {"max_files": 1, "max_commits": 1}
    transport_kwargs = (
        {"file_pages": {1: [file_item, {}]}}
        if collection == "files"
        else {"commit_pages": {1: [commit_item, {}]}}
    )
    transport, _ = pagination_transport(**transport_kwargs)

    with pytest.raises(GitHubIngestionError, match=f"malformed {collection[:-1]} metadata"):
        GitHubClient(transport=transport, **kwargs).fetch_pull_request(PR_URL)


def test_file_ingestion_stops_after_smallest_observed_overflow() -> None:
    files = [
        {
            "filename": f"src/{index:03d}.py",
            "status": "modified",
            "patch": f"@@ -0,0 +1 @@\n+value = {index}",
        }
        for index in range(3)
    ]
    second_page = "https://api.github.com/repos/acme/widget/pulls/42/files?page=2&per_page=2"
    transport, requests = pagination_transport(
        file_pages={1: files[:2], 2: files[2:]},
        file_links={1: f'<{second_page}>; rel="next"'},
    )

    snapshot = GitHubClient(transport=transport, max_files=1).fetch_pull_request(PR_URL)

    assert [item.path for item in snapshot.files] == ["src/000.py"]
    assert snapshot.skipped_files == ["src/001.py"]
    assert snapshot.ingestion_state.value == "partial"
    assert any(
        "additional changed files were not retrieved" in warning for warning in snapshot.warnings
    )
    file_requests = [request for request in requests if request.url.path.endswith("/files")]
    assert [request.url.params.get("page") for request in file_requests] == [None]

    result = retrieve_evidence_with_diagnostics(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Track `value`")],
        unchanged_files=[RetrievedFile(
            path="src/002.py",
            content="value = 2\n",
            commit_sha=snapshot.head_sha,
            retrieval_reason="Explicit full-file candidate at the reviewed head",
        )],
    )
    assert [(item.file_path, item.source_scope) for item in result.evidence] == [
        ("src/000.py", EvidenceSourceScope.CHANGED_FILE),
    ]
    diagnostic, = result.diagnostics
    assert diagnostic.searched_paths == ["src/000.py"]
    assert diagnostic.unchanged_candidate_file_count == 0
    assert snapshot.changed_file_list_truncated is True


def test_patchless_rename_origin_cannot_supply_unchanged_evidence() -> None:
    files = [
        {
            "filename": "src/retained.py",
            "status": "modified",
            "patch": "@@ -0,0 +1 @@\n+value = 1",
        },
        {
            "filename": "src/renamed.py",
            "previous_filename": "src/old.py",
            "status": "renamed",
            "additions": 0,
            "deletions": 0,
            "changes": 0,
        },
    ]
    transport, _ = pagination_transport(file_pages={1: files})
    snapshot = GitHubClient(transport=transport).fetch_pull_request(PR_URL)
    assert snapshot.ingestion_state.value == "partial"
    assert not snapshot.changed_file_list_truncated
    assert snapshot.skipped_files == ["src/renamed.py"]

    result = retrieve_evidence_with_diagnostics(
        snapshot,
        [Criterion(criterion_id="AC-01", text="Track `value`")],
        unchanged_files=[
            RetrievedFile(
                path="src/old.py",
                content="value = 2\n",
                commit_sha=snapshot.head_sha,
                retrieval_reason="Requested candidate path",
            ),
            RetrievedFile(
                path="src/untouched.py",
                content="value = 3\n",
                commit_sha=snapshot.head_sha,
                retrieval_reason="Requested candidate path",
            ),
        ],
    )

    assert {(item.file_path, item.source_scope) for item in result.evidence} == {
        ("src/retained.py", EvidenceSourceScope.CHANGED_FILE),
        ("src/untouched.py", EvidenceSourceScope.UNCHANGED_CANDIDATE),
    }
    diagnostic, = result.diagnostics
    assert diagnostic.searched_paths == ["src/retained.py", "src/untouched.py"]
    assert diagnostic.unchanged_candidate_file_count == 1
    assert snapshot.skipped_previous_paths == ["src/old.py"]


def test_commit_ingestion_is_bounded_and_preserves_source_order() -> None:
    commits = [
        {
            "sha": str(index) * 40,
            "commit": {"message": f"Commit {index}"},
            "html_url": f"https://github.com/acme/widget/commit/{index}",
        }
        for index in range(1, 5)
    ]
    second_page = "https://api.github.com/repos/acme/widget/pulls/42/commits?page=2&per_page=3"
    transport, requests = pagination_transport(
        commit_pages={1: commits[:3], 2: commits[3:]},
        commit_links={1: f'<{second_page}>; rel="next"'},
    )

    snapshot = GitHubClient(transport=transport, max_commits=2).fetch_pull_request(PR_URL)

    assert [item.sha for item in snapshot.commits] == ["1" * 40, "2" * 40]
    assert snapshot.ingestion_state.value == "partial"
    assert any("commit history" in warning.lower() for warning in snapshot.warnings)
    commit_requests = [request for request in requests if request.url.path.endswith("/commits")]
    assert [request.url.params.get("page") for request in commit_requests] == [None]


def test_paginated_files_and_commits_keep_github_order() -> None:
    first_file = {
        "filename": "src/first.py",
        "status": "modified",
        "patch": "@@ -0,0 +1 @@\n+first",
    }
    second_file = {
        "filename": "src/second.py",
        "status": "modified",
        "patch": "@@ -0,0 +1 @@\n+second",
    }
    commits = [
        {
            "sha": character * 40,
            "commit": {"message": character},
            "html_url": f"https://github.com/acme/widget/commit/{character}",
        }
        for character in ("a", "b")
    ]
    transport, _ = pagination_transport(
        file_pages={1: [first_file], 2: [second_file]},
        file_links={
            1: (
                "<https://api.github.com/repos/acme/widget/pulls/42/"
                'files?page=2&per_page=6>; rel="next"'
            )
        },
        commit_pages={1: commits[:1], 2: commits[1:]},
        commit_links={
            1: (
                "<https://api.github.com/repos/acme/widget/pulls/42/"
                'commits?page=2&per_page=6>; rel="next"'
            )
        },
    )

    snapshot = GitHubClient(
        transport=transport,
        max_files=5,
        max_commits=5,
    ).fetch_pull_request(PR_URL)

    assert [item.path for item in snapshot.files] == ["src/first.py", "src/second.py"]
    assert [item.sha for item in snapshot.commits] == ["a" * 40, "b" * 40]


def test_candidate_file_is_bounded_and_anchored_to_head_sha() -> None:
    client = GitHubClient(
        transport=paged_transport(), max_candidate_files=1, max_candidate_bytes=128
    )
    candidates = client.fetch_candidate_files("acme/widget", HEAD_SHA, ["src/export.py"])
    assert candidates[0].path == "src/export.py"
    assert candidates[0].commit_sha == HEAD_SHA
    assert candidates[0].source_scope == "unchanged_candidate"
    assert candidates[0].content.startswith("def export_csv")


def test_optional_candidate_fetch_keeps_files_before_and_after_a_missing_path() -> None:
    paths = ["src/first.py", "src/absent.py", "src/last.py"]
    observed: list[tuple[str, list[tuple[str, str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/repos/acme/widget/contents/")
        observed.append((path, request.url.params.multi_items()))
        if path == "src/absent.py":
            return httpx.Response(404, json={"message": "Not found"})
        content = base64.b64encode(b"value = 1\n").decode()
        return httpx.Response(
            200, json={"type": "file", "path": path, "encoding": "base64", "content": content},
        )

    client = GitHubClient(transport=httpx.MockTransport(handler))
    with pytest.raises(PullRequestNotFound):
        client.fetch_candidate_files("acme/widget", HEAD_SHA, paths)
    assert observed == [(path, [("ref", HEAD_SHA)]) for path in paths[:2]]
    observed.clear()

    candidates = client.fetch_candidate_files("acme/widget", HEAD_SHA, paths, allow_missing=True)

    assert observed == [(path, [("ref", HEAD_SHA)]) for path in paths]
    assert [(file.path, file.commit_sha, file.content) for file in candidates] == [
        ("src/first.py", HEAD_SHA, "value = 1\n"),
        ("src/last.py", HEAD_SHA, "value = 1\n"),
    ]


def test_optional_candidate_fetch_still_rejects_other_http_errors() -> None:
    client = GitHubClient(transport=httpx.MockTransport(lambda request: httpx.Response(503)))

    with pytest.raises(GitHubIngestionError, match="HTTP 503"):
        client.fetch_candidate_files("acme/widget", HEAD_SHA, ["src/export.py"], allow_missing=True)


def test_empty_candidate_request_needs_no_commit_anchor() -> None:
    client = GitHubClient(transport=paged_transport())

    assert client.fetch_candidate_files("acme/widget", "unused", []) == []


@pytest.mark.parametrize("path", ["/etc/passwd", "../secret.txt", "src/../secret.txt"])
def test_candidate_file_rejects_paths_outside_repository(path: str) -> None:
    client = GitHubClient(transport=paged_transport())

    with pytest.raises(ValueError, match="repository-relative"):
        client.fetch_candidate_files("acme/widget", HEAD_SHA, [path])


@pytest.mark.parametrize(
    ("path", "encoded_path"),
    [
        ("src/probe.py?mode=default", b"src/probe.py%3Fmode%3Ddefault"),
        ("src/hash#fragment.py", b"src/hash%23fragment.py"),
        ("src/percent%file.py", b"src/percent%25file.py"),
        ("src/space file.py", b"src/space%20file.py"),
        ("src/\u65e5\u672c\u8a9e.py", b"src/%E6%97%A5%E6%9C%AC%E8%AA%9E.py"),
    ],
)
def test_candidate_file_encodes_path_and_transmits_exact_head_ref(
    path: str, encoded_path: bytes
) -> None:
    observed_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed_requests.append(request)
        content = base64.b64encode(b"candidate = True\n").decode()
        return httpx.Response(
            200,
            json={"type": "file", "path": path, "encoding": "base64", "content": content},
        )

    client = GitHubClient(transport=httpx.MockTransport(handler))

    candidates = client.fetch_candidate_files("acme/widget", HEAD_SHA, [path])

    assert len(observed_requests) == 1
    request = observed_requests[0]
    assert request.url.raw_path.split(b"?", maxsplit=1)[0].endswith(encoded_path)
    assert request.url.params.multi_items() == [("ref", HEAD_SHA)]
    assert candidates[0].path == path
    assert candidates[0].commit_sha == HEAD_SHA


@pytest.mark.parametrize(
    "head_sha",
    ["head", "a" * 39, "a" * 41, "A" * 40, "g" * 40],
)
def test_candidate_file_rejects_non_exact_commit_sha(head_sha: str) -> None:
    client = GitHubClient(transport=paged_transport())

    with pytest.raises(ValueError, match="40-character lowercase commit SHA"):
        client.fetch_candidate_files("acme/widget", head_sha, ["src/export.py"])


def test_candidate_file_rejects_response_not_anchored_to_request() -> None:
    other_sha = "c" * 40

    class UnanchoredResponseClient(GitHubClient):
        def _get(self, path: str, *, params: dict[str, str] | None = None) -> httpx.Response:
            content = base64.b64encode(b"candidate = True\n").decode()
            return httpx.Response(
                200,
                request=httpx.Request(
                    "GET",
                    "https://api.github.com/repos/acme/widget/contents/"
                    f"src/export.py?ref={other_sha}",
                ),
                json={"type": "file", "encoding": "base64", "content": content},
            )

    client = UnanchoredResponseClient()

    with pytest.raises(GitHubIngestionError, match="not anchored to the requested path and SHA"):
        client.fetch_candidate_files("acme/widget", HEAD_SHA, ["src/export.py"])


def test_optional_candidate_fetch_does_not_skip_an_unanchored_404() -> None:
    class UnanchoredMissingCandidateClient(GitHubClient):
        def _get(self, path: str, *, params: dict[str, str] | None = None) -> httpx.Response:
            return httpx.Response(
                404, request=httpx.Request("GET", f"https://api.github.com{path}?ref={'c' * 40}"),
            )

    client = UnanchoredMissingCandidateClient()
    with pytest.raises(GitHubIngestionError, match="not anchored to the requested path and SHA"):
        client.fetch_candidate_files("acme/widget", HEAD_SHA, ["src/export.py"], allow_missing=True)


@pytest.mark.parametrize(
    "path_fields", [{}, {"path": "src/other.py"}, {"path": "src/Export.py"}, {"path": None}],
)
@pytest.mark.parametrize("allow_missing", [False, True])
def test_candidate_response_must_identify_the_requested_file(
    path_fields: dict[str, str | None], allow_missing: bool,
) -> None:
    payload = {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(b"export_csv()\n").decode(),
        **path_fields,
    }
    client = GitHubClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    )

    with pytest.raises(GitHubIngestionError, match="does not identify the requested file"):
        client.fetch_candidate_files(
            "acme/widget", HEAD_SHA, ["src/export.py"], allow_missing=allow_missing
        )


@pytest.mark.parametrize(
    ("metadata", "diagnostic"),
    [
        ({"size": 6}, "declared byte size"),
        ({"sha": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"}, "declared blob SHA"),
    ],
    ids=["size", "blob-sha"],
)
def test_candidate_response_rejects_contradictory_content_metadata(
    metadata: dict[str, int | str], diagnostic: str,
) -> None:
    path = "src/export.py"
    payload = {
        "type": "file",
        "path": path,
        "encoding": "base64",
        "content": base64.b64encode("caf\u00e9\r\n".encode()).decode(),
        **metadata,
    }
    client = GitHubClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    )

    with pytest.raises(GitHubIngestionError, match=diagnostic):
        client.fetch_candidate_files("acme/widget", HEAD_SHA, [path], allow_missing=True)


@pytest.mark.parametrize(
    ("content", "size", "blob_sha"),
    [
        ("caf\u00e9\r\n", 7, "c0631715d745523f80b7e7aedb7ec53df9268442"),
        ("", 0, "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"),
    ],
    ids=["utf8-crlf", "empty"],
)
def test_candidate_response_accepts_matching_byte_size_and_git_blob_sha(
    content: str, size: int, blob_sha: str,
) -> None:
    path = "src/export.py"
    payload = {
        "type": "file",
        "path": path,
        "encoding": "base64",
        "content": base64.b64encode(content.encode()).decode(),
        "size": size,
        "sha": blob_sha,
    }
    client = GitHubClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        max_candidate_bytes=7,
    )

    candidate, = client.fetch_candidate_files("acme/widget", HEAD_SHA, [path])

    assert (candidate.path, candidate.commit_sha, candidate.content) == (path, HEAD_SHA, content)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"type": "dir", "encoding": "base64", "content": ""},
        {"type": "file", "encoding": "base64", "content": None},
        {"type": "file", "encoding": "base64", "content": "%%%not-base64%%%"},
    ],
)
def test_candidate_file_rejects_malformed_content_response(payload: object) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request, json=payload)

    client = GitHubClient(transport=httpx.MockTransport(handler))

    with pytest.raises(GitHubIngestionError, match="not a readable UTF-8 text file"):
        client.fetch_candidate_files("acme/widget", HEAD_SHA, ["src/export.py"])
