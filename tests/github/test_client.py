from __future__ import annotations

import json

import httpx
import pytest

from scopeproof_core.github.client import (
    GitHubClient,
    GitHubIngestionError,
    GitHubRateLimited,
    InvalidPullRequestUrl,
    PrivateOrInaccessibleRepository,
    PullRequestNotFound,
    parse_pr_url,
)
from scopeproof_core.retrieval.engine import retrieve_evidence
from scopeproof_core.schemas.models import (
    CheckState,
    CIObservation,
    Criterion,
    IngestionState,
    LineChangeType,
)

_DEFAULT_PULL_REPOSITORY = object()


def _response(status: int, data: object, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=data, headers=headers)


def fixture_transport(
    *,
    file_count: int = 1,
    files_override: list[dict] | None = None,
    pull_status: int = 200,
    pull_headers: dict[str, str] | None = None,
    check_data: dict | bytes | None = None,
    check_status: int = 200,
    status_data: dict | bytes | None = None,
    status_status: int = 200,
    requested_urls: list[httpx.URL] | None = None,
    pull_repository: object = _DEFAULT_PULL_REPOSITORY,
    head_shas: tuple[str, ...] = ("head123",),
    base_shas: tuple[str, ...] = ("base123",),
    compare_files_override: list[dict] | None = None,
    compare_commits_override: list[dict] | None = None,
    compare_status: int = 200,
) -> httpx.MockTransport:
    default_files = [
        {
            "filename": f"src/export_{index}.py",
            "status": "modified",
            "additions": 2,
            "deletions": 1,
            "changes": 3,
            "patch": (
                "@@ -10,2 +10,3 @@\n-old_export()\n+def export_csv():"
                "\n+    return filtered_rows\n context()"
            ),
        }
        for index in range(file_count)
    ]
    files = files_override if files_override is not None else default_files
    pull_reads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pull_reads
        if requested_urls is not None:
            requested_urls.append(request.url)
        path = request.url.path
        if path == "/repos/acme/widget/pulls/42":
            if pull_status != 200:
                return _response(pull_status, {"message": "request failed"}, pull_headers)
            base = {"sha": base_shas[min(pull_reads, len(base_shas) - 1)]}
            if pull_repository is _DEFAULT_PULL_REPOSITORY:
                base["repo"] = {
                    "full_name": "acme/widget",
                    "private": False,
                    "visibility": "public",
                }
            elif pull_repository is not None:
                base["repo"] = pull_repository
            head_sha = head_shas[min(pull_reads, len(head_shas) - 1)]
            pull_reads += 1
            return _response(
                200,
                {
                    "number": 42,
                    "title": "Export CSV",
                    "body": "Adds export",
                    "html_url": "https://github.com/acme/widget/pull/42",
                    "base": base,
                    "head": {"sha": head_sha},
                },
            )
        if path.endswith("/files"):
            return _response(200, files)
        if "/compare/" in path:
            immutable_files = (
                compare_files_override if compare_files_override is not None else files
            )
            immutable_commits = (
                compare_commits_override
                if compare_commits_override is not None
                else [{"sha": "head123"}]
            )
            return _response(
                compare_status,
                {
                    "base_commit": {"sha": base_shas[0]},
                    "total_commits": len(immutable_commits),
                    "commits": immutable_commits,
                    "files": immutable_files,
                },
            )
        if path.endswith("/commits"):
            return _response(
                200,
                [
                    {
                        "sha": "head123",
                        "commit": {"message": "Add export"},
                        "html_url": "https://github.com/acme/widget/commit/head123",
                    }
                ],
            )
        if path.endswith("/check-runs"):
            if isinstance(check_data, bytes):
                return httpx.Response(check_status, content=check_data)
            return _response(
                check_status,
                check_data
                if check_data is not None
                else {"check_runs": [{"status": "completed", "conclusion": "success"}]},
            )
        if path.endswith("/status"):
            if isinstance(status_data, bytes):
                return httpx.Response(status_status, content=status_data)
            return _response(
                status_status,
                status_data if status_data is not None else {"state": "success"},
            )
        return _response(404, {"message": f"Unhandled {path}"})

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("head_shas", "base_shas"),
    [
        (("head123", "newhead"), ("base123",)),
        (("head123",), ("base123", "newbase")),
    ],
)
def test_fetch_rejects_pr_revision_moving_during_ingestion(
    head_shas: tuple[str, ...], base_shas: tuple[str, ...]
) -> None:
    with pytest.raises(GitHubIngestionError, match="changed during ingestion"):
        GitHubClient(
            transport=fixture_transport(head_shas=head_shas, base_shas=base_shas)
        ).fetch_pull_request("https://github.com/acme/widget/pull/42")


def test_fetch_rejects_aba_revision_with_foreign_mutable_patch() -> None:
    immutable_file = {
        "filename": "src/revision_a.py",
        "status": "modified",
        "patch": "@@ -1 +1 @@\n+revision_a",
    }
    mutable_file = {
        "filename": "src/revision_b.py",
        "status": "modified",
        "patch": "@@ -1 +1 @@\n+revision_b",
    }
    with pytest.raises(GitHubIngestionError, match="immutable comparison"):
        GitHubClient(
            transport=fixture_transport(
                files_override=[mutable_file],
                compare_files_override=[immutable_file],
                head_shas=("head123", "head123"),
            )
        ).fetch_pull_request("https://github.com/acme/widget/pull/42")


def test_fetch_rejects_aba_revision_with_foreign_mutable_commit() -> None:
    with pytest.raises(GitHubIngestionError, match="immutable comparison"):
        GitHubClient(
            transport=fixture_transport(
                compare_commits_override=[{"sha": "revision_a"}],
            )
        ).fetch_pull_request("https://github.com/acme/widget/pull/42")


def test_fetch_fails_closed_when_immutable_comparison_is_unavailable() -> None:
    with pytest.raises(GitHubIngestionError, match="immutable comparison was unavailable"):
        GitHubClient(transport=fixture_transport(compare_status=503)).fetch_pull_request(
            "https://github.com/acme/widget/pull/42"
        )


@pytest.mark.parametrize(
    "invalid_name", [None, [], 42, ""], ids=["null", "list", "number", "empty"],
)
def test_fetch_rejects_malformed_files_in_a_truncated_immutable_comparison(
    invalid_name: object,
) -> None:
    files = [{"filename": f"src/export_{index}.py"} for index in range(3)]
    comparison = [*files[:2], {"filename": invalid_name}]
    client = GitHubClient(
        transport=fixture_transport(files_override=files, compare_files_override=comparison),
        max_files=1,
    )

    with pytest.raises(GitHubIngestionError, match="immutable comparison"):
        client.fetch_pull_request("https://github.com/acme/widget/pull/42")


def test_parse_pr_url_accepts_only_github_pull_urls() -> None:
    assert parse_pr_url("https://github.com/acme/widget/pull/42") == ("acme", "widget", 42)
    for invalid in (
        "https://example.com/acme/widget/pull/42",
        "https://github.com/acme/widget/issues/42",
        "not a URL",
    ):
        with pytest.raises(InvalidPullRequestUrl):
            parse_pr_url(invalid)


def test_client_uses_optional_token_without_placing_it_in_snapshot() -> None:
    client = GitHubClient(token="secret", transport=fixture_transport())
    snapshot = client.fetch_pull_request("https://github.com/acme/widget/pull/42")
    assert snapshot.repository == "acme/widget"
    assert snapshot.repository_visibility.value == "verified_public"
    assert "secret" not in snapshot.model_dump_json()
    assert client.last_request_authorized is True


def test_renamed_file_inventory_uses_current_path_and_retains_previous_path() -> None:
    files = [{
        "filename": "src/new_name.py",
        "previous_filename": "src/old_name.py",
        "status": "renamed",
        "additions": 1,
        "deletions": 1,
        "changes": 2,
        "patch": "@@ -1 +1 @@\n-old()\n+new()",
    }]
    snapshot = GitHubClient(transport=fixture_transport(files_override=files)).fetch_pull_request(
        "https://github.com/acme/widget/pull/42"
    )

    assert snapshot.files[0].previous_path == "src/old_name.py"
    assert snapshot.scope_inventory().files[0].path == "src/new_name.py"
    assert snapshot.scope_inventory().files[0].previous_path == "src/old_name.py"


def test_renamed_file_rejects_changed_source_path_between_github_views() -> None:
    immutable_file = {
        "filename": "src/new_name.py", "previous_filename": "src/old_name.py",
        "status": "renamed", "additions": 1, "deletions": 1, "changes": 2,
        "patch": "@@ -1 +1 @@\n-old()\n+new()",
    }
    mutable_file = {**immutable_file, "previous_filename": "src/unrelated.py"}
    with pytest.raises(GitHubIngestionError, match="immutable comparison"):
        GitHubClient(transport=fixture_transport(
            files_override=[mutable_file], compare_files_override=[immutable_file],
        )).fetch_pull_request("https://github.com/acme/widget/pull/42")


@pytest.mark.parametrize(
    "repository_metadata",
    [
        pytest.param(
            {"full_name": "acme/widget", "private": True, "visibility": "private"},
            id="private",
        ),
        pytest.param(
            {"full_name": "acme/widget", "private": False, "visibility": "internal"},
            id="internal",
        ),
        pytest.param(
            {"full_name": "acme/widget", "private": True, "visibility": "public"},
            id="contradictory-private",
        ),
    ],
)
def test_client_rejects_non_public_repository_before_secondary_fetches(
    repository_metadata: dict,
) -> None:
    requested_urls: list[httpx.URL] = []

    with pytest.raises(GitHubIngestionError, match="verified public"):
        GitHubClient(
            token="session-token",
            transport=fixture_transport(
                pull_repository=repository_metadata,
                requested_urls=requested_urls,
            ),
        ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert [url.path for url in requested_urls] == ["/repos/acme/widget/pulls/42"]


@pytest.mark.parametrize(
    "repository_metadata",
    [
        pytest.param(None, id="missing"),
        pytest.param([], id="non-object"),
        pytest.param(
            {"private": False, "visibility": "public"},
            id="missing-name",
        ),
        pytest.param(
            {
                "full_name": "acme/other",
                "private": False,
                "visibility": "public",
            },
            id="wrong-name",
        ),
        pytest.param(
            {"full_name": "acme/widget", "visibility": "public"},
            id="missing-private",
        ),
        pytest.param(
            {"full_name": "acme/widget", "private": 0, "visibility": "public"},
            id="non-boolean-private",
        ),
        pytest.param(
            {"full_name": "acme/widget", "private": False},
            id="missing-visibility",
        ),
        pytest.param(
            {"full_name": "acme/widget", "private": False, "visibility": "PUBLIC"},
            id="malformed-visibility",
        ),
        pytest.param(
            {"full_name": "acme/widget", "private": False, "visibility": []},
            id="unhashable-list-visibility",
        ),
        pytest.param(
            {"full_name": "acme/widget", "private": False, "visibility": {}},
            id="unhashable-object-visibility",
        ),
    ],
)
def test_client_rejects_ambiguous_repository_visibility_before_secondary_fetches(
    repository_metadata: object,
) -> None:
    requested_urls: list[httpx.URL] = []

    with pytest.raises(GitHubIngestionError, match="verify public repository visibility"):
        GitHubClient(
            transport=fixture_transport(
                pull_repository=repository_metadata,
                requested_urls=requested_urls,
            )
        ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert [url.path for url in requested_urls] == ["/repos/acme/widget/pulls/42"]


def test_client_maps_patch_lines_and_keeps_removed_lines_distinct() -> None:
    snapshot = GitHubClient(transport=fixture_transport()).fetch_pull_request(
        "https://github.com/acme/widget/pull/42"
    )
    lines = snapshot.files[0].lines
    assert [(line.change_type, line.line_number) for line in lines] == [
        (LineChangeType.REMOVED, 10),
        (LineChangeType.ADDED, 10),
        (LineChangeType.ADDED, 11),
        (LineChangeType.CONTEXT, 12),
    ]


@pytest.mark.parametrize("cut", ["after-lf", "inside-identifier", "inside-utf8"])
def test_patch_byte_limit_cannot_create_a_cited_identifier(cut: str) -> None:
    complete_lines = "@@ -1 +1,3 @@\n existing\n+audit_counters = 1\n"
    patch = complete_lines + "+track('batch_completed_v2')  # café"
    limits = {
        "after-lf": len(complete_lines.encode()),
        "inside-identifier": len((complete_lines + "+track('batch_completed").encode()),
        "inside-utf8": len(patch.encode()) - 1,
    }
    files = [{
        "filename": "src/processor.py",
        "status": "modified",
        "additions": 2,
        "changes": 2,
        "patch": patch,
    }]
    url = "https://github.com/acme/widget/pull/42"
    complete = GitHubClient(transport=fixture_transport(files_override=files)).fetch_pull_request(
        url
    )
    clipped = GitHubClient(
        transport=fixture_transport(files_override=files),
        max_patch_bytes=limits[cut],
    ).fetch_pull_request(url)
    criteria = [
        Criterion(criterion_id="AC-01", text="Track batch_completed"),
        Criterion(criterion_id="AC-02", text="Record audit_counters"),
    ]

    assert clipped.ingestion_state is IngestionState.PARTIAL
    assert clipped.warnings == ["Patch truncated for src/processor.py."]
    assert clipped.files[0].truncated
    expected, = retrieve_evidence(complete, criteria)
    observed, = retrieve_evidence(clipped, criteria)
    assert observed.criterion_id == expected.criterion_id == "AC-02"
    assert observed.permalink == expected.permalink
    assert observed.excerpt == expected.excerpt == "audit_counters = 1"
    assert clipped.files[0].patch == complete_lines


@pytest.mark.parametrize(
    ("remaining_bytes_offset", "retains_clipped_file"),
    [(0, True), (-1, False)],
    ids=["complete-prefix-fits", "one-byte-too-small"],
)
def test_total_diff_limit_is_charged_for_retained_patch_bytes(
    remaining_bytes_offset: int, retains_clipped_file: bool,
) -> None:
    first_patch = "@@ -8 +8 @@\n-old_export()\n+prepare_export()\n"
    retained_prefix = "@@ -20 +20,3 @@\n context()\n+audit_counters = 1\n"
    second_patch = retained_prefix + "+track('batch_completed_v2')  # café"
    files = [
        {
            "filename": "src/export.py",
            "status": "modified",
            "additions": 1,
            "deletions": 1,
            "changes": 2,
            "patch": first_patch,
        },
        {
            "filename": "src/processor.py",
            "status": "modified",
            "additions": 2,
            "deletions": 0,
            "changes": 2,
            "patch": second_patch,
        },
    ]
    total_cap = len((first_patch + retained_prefix).encode()) + remaining_bytes_offset
    snapshot = GitHubClient(
        transport=fixture_transport(files_override=files),
        max_patch_bytes=len(retained_prefix.encode()) + 8,
        max_total_diff_bytes=total_cap,
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.ingestion_state is IngestionState.PARTIAL
    retained_bytes = sum(len(file.patch.encode()) for file in snapshot.files)
    assert retained_bytes <= total_cap
    first, *remaining = snapshot.files
    assert first.path == "src/export.py" and first.patch == first_patch
    assert not first.truncated
    assert [(line.change_type, line.line_number, line.content) for line in first.lines] == [
        (LineChangeType.REMOVED, 8, "old_export()"),
        (LineChangeType.ADDED, 8, "prepare_export()"),
    ]

    if retains_clipped_file:
        second, = remaining
        assert second.path == "src/processor.py" and second.patch == retained_prefix
        assert second.truncated
        assert [(line.change_type, line.line_number, line.content) for line in second.lines] == [
            (LineChangeType.CONTEXT, 20, "context()"),
            (LineChangeType.ADDED, 21, "audit_counters = 1"),
        ]
        assert retained_bytes == total_cap
        assert snapshot.warnings == ["Patch truncated for src/processor.py."]
        assert snapshot.skipped_files == []
    else:
        assert remaining == []
        assert snapshot.warnings == ["Total diff limit reached; skipped 1 changed files."]
        assert snapshot.skipped_files == ["src/processor.py"]


@pytest.mark.parametrize(
    "processor_patch",
    [
        pytest.param(
            "@@ -10 +10,2 @@ process()\n-before()\n+track('batch_completed",
            id="incomplete-hunk",
        ),
        pytest.param(
            "@@ -10 +10 @@ process()\n-before()\n+track('batch_completed')",
            id="omitted-hunk",
        ),
    ],
)
def test_incomplete_api_patch_is_excluded_from_evidence(processor_patch: str) -> None:
    files = [
        {
            "filename": "src/processor.py",
            "status": "modified",
            "additions": 2,
            "deletions": 1,
            "changes": 3,
            "patch": processor_patch,
        },
        {
            "filename": "src/audit.py",
            "status": "modified",
            "additions": 2,
            "deletions": 2,
            "changes": 4,
            "patch": (
                "@@ -1,2 +1,2 @@ audit()\n context()\n-old_audit = 1\n+audit_counters = 1\n"
                "@@ -8 +8 @@ close()\n-close_old()\n+close_new()"
            ),
        },
    ]
    snapshot = GitHubClient(transport=fixture_transport(files_override=files)).fetch_pull_request(
        "https://github.com/acme/widget/pull/42"
    )

    assert snapshot.ingestion_state is IngestionState.PARTIAL
    assert snapshot.skipped_files == ["src/processor.py"]
    assert snapshot.warnings == [
        "Patch incomplete or malformed for src/processor.py. The file was excluded."
    ]
    assert [file.path for file in snapshot.files] == ["src/audit.py"]
    evidence, = retrieve_evidence(snapshot, [
        Criterion(criterion_id="AC-01", text="Track batch_completed"),
        Criterion(criterion_id="AC-02", text="Record audit_counters"),
    ])
    assert evidence.criterion_id == "AC-02"
    assert evidence.file_path == "src/audit.py"
    assert evidence.line_start == 2
    assert evidence.excerpt == "audit_counters = 1"


@pytest.mark.parametrize(
    ("boundary", "keep_last_line"),
    [("", False), ("\\ No new", False), ("\\ No newline at end of file\n", True)],
)
def test_patch_byte_limit_keeps_only_lines_with_original_endings(
    boundary: str, keep_last_line: bool,
) -> None:
    complete_lines = "@@ -1,2 +1,3 @@\n existing\r\n"
    annotated_line = "-last_line()\r\n"
    marker = "\\ No newline at end of file\n"
    patch = complete_lines + annotated_line + marker + "+audit_counters = 1\r\n+new"
    snapshot = GitHubClient(
        transport=fixture_transport(files_override=[{
            "filename": "src/processor.py",
            "status": "modified",
            "additions": 2,
            "deletions": 1,
            "changes": 3,
            "patch": patch,
        }]),
        max_patch_bytes=len((complete_lines + annotated_line + boundary).encode()),
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    changed_file, = snapshot.files
    expected_lines = ["existing"]
    if keep_last_line:
        expected_lines.append("last_line()\r")
    assert [line.content for line in changed_file.lines] == expected_lines
    assert changed_file.patch == (
        complete_lines + annotated_line + marker if keep_last_line else complete_lines
    )


@pytest.mark.parametrize(
    ("include_patch", "patch_value"),
    [
        pytest.param(False, None, id="missing"),
        pytest.param(True, None, id="null"),
        pytest.param(True, "", id="empty"),
    ],
)
def test_unavailable_patch_marks_snapshot_partial_and_names_path(
    include_patch: bool,
    patch_value: str | None,
) -> None:
    file_payload = {
        "filename": "assets/logo.bin",
        "status": "modified",
        "additions": 0,
        "deletions": 0,
        "changes": 0,
    }
    if include_patch:
        file_payload["patch"] = patch_value

    snapshot = GitHubClient(
        transport=fixture_transport(files_override=[file_payload])
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.ingestion_state is IngestionState.PARTIAL
    assert snapshot.files == []
    assert snapshot.skipped_files == ["assets/logo.bin"]
    assert snapshot.warnings == [
        "Patch unavailable for assets/logo.bin; file excluded from analysis."
    ]


def test_unavailable_patch_does_not_discard_available_text_patches() -> None:
    available_patch = {
        "filename": "src/export.py",
        "status": "modified",
        "additions": 2,
        "deletions": 0,
        "changes": 2,
        "patch": "@@ -0,0 +1,2 @@\n+def export_csv():\n+    return rows",
    }
    unavailable_patch = {
        "filename": "assets/logo.bin",
        "status": "modified",
        "additions": 0,
        "deletions": 0,
        "changes": 0,
    }

    snapshot = GitHubClient(
        transport=fixture_transport(files_override=[available_patch, unavailable_patch])
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.ingestion_state is IngestionState.PARTIAL
    assert [item.path for item in snapshot.files] == ["src/export.py"]
    assert snapshot.files[0].lines
    assert snapshot.skipped_files == ["assets/logo.bin"]
    assert snapshot.warnings == [
        "Patch unavailable for assets/logo.bin; file excluded from analysis."
    ]
    assert all("Total diff limit reached" not in item for item in snapshot.warnings)


def test_non_string_patch_fails_with_bounded_ingestion_error() -> None:
    malformed_patch = {
        "filename": "src/export.py",
        "status": "modified",
        "additions": 1,
        "deletions": 0,
        "changes": 1,
        "patch": [],
    }

    with pytest.raises(GitHubIngestionError, match="malformed patch data"):
        GitHubClient(
            transport=fixture_transport(files_override=[malformed_patch])
        ).fetch_pull_request("https://github.com/acme/widget/pull/42")


@pytest.mark.parametrize(
    "file_payload",
    [
        pytest.param({"patch": "@@ -1 +1 @@\n+safe"}, id="missing"),
        pytest.param({"filename": None, "patch": "@@ -1 +1 @@\n+safe"}, id="null"),
        pytest.param({"filename": "", "patch": "@@ -1 +1 @@\n+safe"}, id="empty"),
        pytest.param({"filename": 7, "patch": "@@ -1 +1 @@\n+safe"}, id="non-string"),
    ],
)
def test_malformed_filename_fails_with_bounded_ingestion_error(
    file_payload: dict,
) -> None:
    with pytest.raises(GitHubIngestionError, match="malformed file metadata"):
        GitHubClient(transport=fixture_transport(files_override=[file_payload])).fetch_pull_request(
            "https://github.com/acme/widget/pull/42"
        )


def test_check_runs_and_commit_status_aggregate_to_passing() -> None:
    snapshot = GitHubClient(transport=fixture_transport()).fetch_pull_request(
        "https://github.com/acme/widget/pull/42"
    )
    assert snapshot.check_state is CheckState.PASSING


@pytest.mark.parametrize("state", ["success", "failure"])
@pytest.mark.parametrize("lane", ["check runs", "legacy status response"])
def test_ci_from_another_commit_cannot_describe_the_reviewed_head(lane: str, state: str) -> None:
    use_check_runs = lane == "check runs"
    snapshot = GitHubClient(
        transport=fixture_transport(
            check_data={
                "total_count": int(use_check_runs),
                "check_runs": (
                    [{"head_sha": "other123", "status": "completed", "conclusion": state}]
                    if use_check_runs
                    else []
                ),
            },
            status_data={
                "sha": "head123" if use_check_runs else "other123",
                "total_count": int(not use_check_runs),
                "statuses": [] if use_check_runs else [{"state": state}],
            },
        )
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.head_sha == "head123"
    assert snapshot.check_state is CheckState.UNAVAILABLE
    assert snapshot.ingestion_state is IngestionState.COMPLETE
    observation = snapshot.ci_observation
    assert observation.collection_complete is False
    assert observation.total_check_runs == 0
    assert observation.concrete_legacy_status_count == 0
    assert len(observation.collection_notes) == 1
    assert lane in observation.collection_notes[0]
    assert "different commit" in observation.collection_notes[0]


@pytest.mark.parametrize(
    ("reviewed_conclusion", "other_conclusion", "expected_state"),
    [
        ("success", None, CheckState.PASSING),
        ("success", "failure", CheckState.UNAVAILABLE),
        ("failure", "success", CheckState.FAILING),
    ],
)
def test_ci_retains_only_observations_for_the_reviewed_head(
    reviewed_conclusion: str, other_conclusion: str | None, expected_state: CheckState
) -> None:
    check_runs = [
        {"head_sha": "head123", "status": "completed", "conclusion": reviewed_conclusion}
    ]
    if other_conclusion is not None:
        check_runs.append(
            {"head_sha": "other123", "status": "completed", "conclusion": other_conclusion}
        )
    snapshot = GitHubClient(
        transport=fixture_transport(
            check_data={"total_count": len(check_runs), "check_runs": check_runs},
            status_data={"sha": "head123", "total_count": 1, "statuses": [{"state": "success"}]},
        )
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.check_state is expected_state
    observation = snapshot.ci_observation
    assert observation.collection_complete is (other_conclusion is None)
    assert observation.total_check_runs == 1
    assert observation.successful_legacy_statuses == 1
    assert observation.successful_check_runs == int(reviewed_conclusion == "success")
    assert observation.failing_check_runs == int(reviewed_conclusion == "failure")


def test_client_requests_maximum_bounded_ci_observation_pages() -> None:
    requested_urls: list[httpx.URL] = []
    GitHubClient(transport=fixture_transport(requested_urls=requested_urls)).fetch_pull_request(
        "https://github.com/acme/widget/pull/42"
    )

    ci_queries = {
        url.path: url.params.get("per_page")
        for url in requested_urls
        if url.path.endswith(("/check-runs", "/status"))
    }
    assert ci_queries == {
        "/repos/acme/widget/commits/head123/check-runs": "100",
        "/repos/acme/widget/commits/head123/status": "100",
    }


@pytest.mark.parametrize(
    ("check_data", "expected_state", "must_include"),
    [
        (
            {
                "total_count": 2,
                "check_runs": [{"name": "verify", "status": "completed", "conclusion": "failure"}],
            },
            CheckState.FAILING,
            "failing check run",
        ),
        (
            {
                "total_count": 2,
                "check_runs": [{"name": "verify", "status": "in_progress", "conclusion": None}],
            },
            CheckState.PENDING,
            "pending check run",
        ),
        (
            {
                "total_count": 2,
                "check_runs": [{"name": "verify", "status": "completed", "conclusion": "success"}],
            },
            CheckState.UNAVAILABLE,
            "passing cannot be concluded",
        ),
    ],
)
def test_incomplete_check_run_collection_fails_closed_without_hiding_failure_or_pending(
    check_data: dict, expected_state: CheckState, must_include: str
) -> None:
    snapshot = GitHubClient(
        transport=fixture_transport(
            check_data=check_data,
            status_data={"state": "pending", "total_count": 0, "statuses": []},
        )
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.check_state is expected_state
    assert snapshot.ci_observation.collection_complete is False
    assert "collection is incomplete" in snapshot.ci_observation.reason.lower()
    assert must_include in snapshot.ci_observation.reason.lower()


def test_incomplete_legacy_status_collection_prevents_a_passing_observation() -> None:
    snapshot = GitHubClient(
        transport=fixture_transport(
            check_data={"total_count": 0, "check_runs": []},
            status_data={
                "state": "success",
                "total_count": 2,
                "statuses": [{"state": "success"}],
            },
        )
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.check_state is CheckState.UNAVAILABLE
    assert snapshot.ci_observation.collection_complete is False
    assert snapshot.ci_observation.reason == (
        "CI observation collection is incomplete. Passing cannot be concluded."
    )
    assert any(
        "legacy statuses" in note.lower() for note in snapshot.ci_observation.collection_notes
    )


@pytest.mark.parametrize(
    ("check_status", "status_status", "unavailable_endpoint"),
    [
        (503, 200, "check-runs endpoint was unavailable"),
        (200, 503, "legacy status endpoint was unavailable"),
    ],
)
def test_unavailable_ci_endpoint_fails_closed_when_remaining_endpoint_succeeds(
    check_status: int, status_status: int, unavailable_endpoint: str
) -> None:
    snapshot = GitHubClient(
        transport=fixture_transport(
            check_status=check_status,
            status_status=status_status,
            check_data={
                "total_count": 1,
                "check_runs": [{"name": "verify", "status": "completed", "conclusion": "success"}],
            },
            status_data={
                "state": "success",
                "total_count": 1,
                "statuses": [{"state": "success"}],
            },
        )
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.check_state is CheckState.UNAVAILABLE
    assert snapshot.ci_observation.collection_complete is False
    assert unavailable_endpoint in " ".join(snapshot.ci_observation.collection_notes).lower()
    assert snapshot.ci_observation.reason == (
        "CI observation collection is incomplete. Passing cannot be concluded."
    )
    assert "passing cannot be concluded" in snapshot.ci_observation.reason.lower()


@pytest.mark.parametrize("malformed_body", [b"{", b"null", b"[]"], ids=["json", "null", "list"])
@pytest.mark.parametrize("lane", ["check-runs", "legacy status"])
@pytest.mark.parametrize(
    ("other_state", "expected_state"),
    [
        ("success", CheckState.UNAVAILABLE),
        ("pending", CheckState.PENDING),
        ("failure", CheckState.FAILING),
    ],
)
def test_malformed_ci_response_preserves_pr_source_and_observed_peer_state(
    malformed_body: bytes, lane: str, other_state: str, expected_state: CheckState,
) -> None:
    pending = other_state == "pending"
    snapshot = GitHubClient(
        transport=fixture_transport(
            check_data=malformed_body if lane == "check-runs" else {
                "total_count": 1,
                "check_runs": [{
                    "head_sha": "head123",
                    "status": "in_progress" if pending else "completed",
                    "conclusion": None if pending else other_state,
                }],
            },
            status_data=malformed_body if lane == "legacy status" else {
                "sha": "head123", "total_count": 1, "statuses": [{"state": other_state}],
            },
        )
    ).fetch_pull_request("https://github.com/acme/widget/pull/42")

    assert snapshot.check_state is expected_state
    assert snapshot.ingestion_state is IngestionState.COMPLETE
    assert [file.path for file in snapshot.files] == ["src/export_0.py"]
    assert snapshot.ci_observation.collection_complete is False
    assert snapshot.ci_observation.collection_notes == [
        f"GitHub {lane} response was not a valid JSON object"
    ]


def test_empty_legacy_pending_does_not_override_completed_successful_check_run() -> None:
    observation = GitHubClient._check_observation(
        {"check_runs": [{"name": "verify", "status": "completed", "conclusion": "success"}]},
        {"state": "pending", "total_count": 0, "statuses": []},
    )

    assert observation == CIObservation(
        state=CheckState.PASSING,
        reason="Observed 1 successful completed check run; no concrete legacy statuses.",
        total_check_runs=1,
        successful_check_runs=1,
        concrete_legacy_status_count=0,
    )
    assert (
        GitHubClient._check_state(
            {"check_runs": [{"name": "verify", "status": "completed", "conclusion": "success"}]},
            {"state": "pending", "total_count": 0, "statuses": []},
        )
        is CheckState.PASSING
    )


@pytest.mark.parametrize("status", ["queued", "in_progress", "requested", "waiting", "pending"])
def test_nonterminal_check_status_prevents_a_successful_completed_run_from_passing(
    status: str,
) -> None:
    observation = GitHubClient._check_observation(
        {
            "check_runs": [
                {"name": "verify", "status": "completed", "conclusion": "success"},
                {"name": "delayed", "status": status, "conclusion": None},
            ]
        },
        {"state": "pending", "total_count": 0, "statuses": []},
    )

    assert observation.state is CheckState.PENDING
    assert observation.pending_check_runs == 1
    assert observation.successful_check_runs == 1
    assert observation.reason == "Observed 1 pending check run."


def test_unknown_nonterminal_check_status_fails_closed_as_pending() -> None:
    observation = GitHubClient._check_observation(
        {
            "check_runs": [
                {"name": "verify", "status": "completed", "conclusion": "success"},
                {"name": "future-check", "status": "awaiting_dispatch", "conclusion": None},
            ]
        },
        {"state": "pending", "total_count": 0, "statuses": []},
    )

    assert observation.state is CheckState.PENDING
    assert observation.pending_check_runs == 1
    assert observation.successful_check_runs == 1


@pytest.mark.parametrize("status", [None, ""])
def test_success_conclusion_without_completed_status_does_not_prove_passing(
    status: str | None,
) -> None:
    observation = GitHubClient._check_observation(
        {"check_runs": [{"name": "verify", "status": status, "conclusion": "success"}]},
        {"state": "pending", "total_count": 0, "statuses": []},
    )

    assert observation.state is CheckState.UNAVAILABLE
    assert observation.successful_check_runs == 0
    assert observation.neutral_check_runs == 0
    assert observation.collection_complete is False


def test_failure_conclusion_without_status_remains_failing() -> None:
    observation = GitHubClient._check_observation(
        {"check_runs": [{"name": "verify", "conclusion": "failure"}]},
        {"state": "pending", "total_count": 0, "statuses": []},
    )

    assert observation.state is CheckState.FAILING
    assert observation.failing_check_runs == 1


@pytest.mark.parametrize(
    ("check_data", "status_data"),
    [
        (
            {
                "total_count": 1,
                "check_runs": [
                    {"name": "verify", "status": "completed", "conclusion": "success"},
                    "malformed-check-run",
                ],
            },
            {"state": "pending", "total_count": 0, "statuses": []},
        ),
        (
            {"total_count": 0, "check_runs": []},
            {
                "state": "success",
                "total_count": 1,
                "statuses": [{"state": "success"}, "malformed-legacy-status"],
            },
        ),
    ],
)
def test_malformed_ci_entries_make_collection_incomplete_and_cannot_prove_passing(
    check_data: dict, status_data: dict
) -> None:
    observation = GitHubClient._check_observation(check_data, status_data)

    assert observation.state is CheckState.UNAVAILABLE
    assert observation.collection_complete is False


@pytest.mark.parametrize(
    ("check_data", "status_data"),
    [
        (
            {
                "total_count": 2,
                "check_runs": [
                    {"name": "verify", "status": "completed", "conclusion": "success"},
                    {"name": "broken", "status": None, "conclusion": None},
                ],
            },
            {"total_count": 0, "statuses": []},
        ),
        (
            {
                "total_count": 2,
                "check_runs": [
                    {"name": "verify", "status": "completed", "conclusion": "success"},
                    {"name": "broken", "status": "completed", "conclusion": None},
                ],
            },
            {"total_count": 0, "statuses": []},
        ),
        (
            {"total_count": 0, "check_runs": []},
            {
                "total_count": 2,
                "statuses": [{"state": "success"}, {"state": None}],
            },
        ),
    ],
)
def test_dictionary_shaped_malformed_ci_entries_fail_closed(
    check_data: dict, status_data: dict
) -> None:
    observation = GitHubClient._check_observation(check_data, status_data)

    assert observation.state is CheckState.UNAVAILABLE
    assert observation.collection_complete is False
    assert observation.collection_notes


@pytest.mark.parametrize(
    ("check_data", "status_data", "expected_state"),
    [
        (
            {"check_runs": [{"status": None, "conclusion": "failure"}]},
            {"statuses": []},
            CheckState.FAILING,
        ),
        (
            {"check_runs": [{"status": "in_progress", "conclusion": None}]},
            {"statuses": [{"state": None}]},
            CheckState.PENDING,
        ),
    ],
)
def test_malformed_ci_structure_preserves_failure_or_pending_precedence(
    check_data: dict, status_data: dict, expected_state: CheckState
) -> None:
    observation = GitHubClient._check_observation(check_data, status_data)

    assert observation.state is expected_state
    assert observation.collection_complete is False


@pytest.mark.parametrize(
    ("check_data", "status_data"),
    [
        (
            {
                "total_count": 0,
                "check_runs": [{"name": "verify", "status": "completed", "conclusion": "success"}],
            },
            {"total_count": 0, "statuses": []},
        ),
        (
            {"total_count": 0, "check_runs": []},
            {"total_count": 0, "statuses": [{"state": "success"}]},
        ),
        (
            {
                "total_count": "one",
                "check_runs": [{"name": "verify", "status": "completed", "conclusion": "success"}],
            },
            {"total_count": 0, "statuses": []},
        ),
        (
            {"total_count": True, "check_runs": []},
            {"total_count": 0, "statuses": []},
        ),
        (
            {"total_count": 0, "check_runs": []},
            {"total_count": -1, "statuses": []},
        ),
    ],
)
def test_invalid_or_mismatched_reported_ci_totals_fail_closed(
    check_data: dict, status_data: dict
) -> None:
    observation = GitHubClient._check_observation(check_data, status_data)

    assert observation.state is CheckState.UNAVAILABLE
    assert observation.collection_complete is False
    assert observation.collection_notes


@pytest.mark.parametrize(
    ("check_runs", "commit_status", "expected_state", "expected_reason"),
    [
        (
            {"check_runs": [{"name": "verify", "status": "in_progress", "conclusion": None}]},
            {"state": "success", "statuses": [{"state": "success"}]},
            CheckState.PENDING,
            "Observed 1 pending check run.",
        ),
        (
            {"check_runs": [{"name": "verify", "status": "completed", "conclusion": "success"}]},
            {"state": "pending", "statuses": [{"state": "pending"}]},
            CheckState.PENDING,
            "Observed 1 concrete pending legacy status.",
        ),
        (
            {"check_runs": [{"name": "verify", "status": "completed", "conclusion": "failure"}]},
            {"state": "pending", "statuses": [{"state": "pending"}]},
            CheckState.FAILING,
            "Observed 1 failing check run.",
        ),
    ],
)
def test_check_observation_prioritizes_failure_then_real_pending(
    check_runs: dict, commit_status: dict, expected_state: CheckState, expected_reason: str
) -> None:
    observation = GitHubClient._check_observation(check_runs, commit_status)

    assert observation.state is expected_state
    assert observation.reason == expected_reason


def test_check_observation_is_unavailable_without_real_observations() -> None:
    observation = GitHubClient._check_observation(
        {"check_runs": []}, {"state": "pending", "total_count": 0, "statuses": []}
    )

    assert observation.state is CheckState.UNAVAILABLE
    assert observation.reason == "No check runs or concrete legacy statuses were observed."


def test_neutral_and_skipped_checks_are_observed_without_proving_passing() -> None:
    observation = GitHubClient._check_observation(
        {
            "check_runs": [
                {"name": "lint", "status": "completed", "conclusion": "neutral"},
                {"name": "integration", "status": "completed", "conclusion": "skipped"},
            ]
        },
        {"state": "pending", "total_count": 0, "statuses": []},
    )

    assert observation.state is CheckState.UNAVAILABLE
    assert observation.neutral_check_runs == 1
    assert observation.skipped_check_runs == 1
    assert observation.skipped_check_names == ["integration"]


def test_skipped_check_names_are_bounded_and_unique() -> None:
    observation = GitHubClient._check_observation(
        {
            "check_runs": [
                {"name": "integration", "status": "completed", "conclusion": "skipped"},
                {"name": "integration", "status": "completed", "conclusion": "skipped"},
            ]
        },
        {"statuses": []},
    )

    assert observation.skipped_check_runs == 2
    assert observation.skipped_check_names == ["integration"]


@pytest.mark.parametrize("conclusion", ["neutral", "skipped"])
def test_neutral_or_skipped_checks_do_not_prove_observed_ci_passing(
    conclusion: str,
) -> None:
    state = GitHubClient._check_state(
        {"check_runs": [{"status": "completed", "conclusion": conclusion}]},
        {"state": None},
    )

    assert state is CheckState.UNAVAILABLE


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        (404, {}, PullRequestNotFound),
        (403, {"x-ratelimit-remaining": "10"}, PrivateOrInaccessibleRepository),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "123"}, GitHubRateLimited),
    ],
)
def test_client_classifies_github_errors(
    status: int, headers: dict[str, str], expected: type[Exception]
) -> None:
    client = GitHubClient(transport=fixture_transport(pull_status=status, pull_headers=headers))
    with pytest.raises(expected):
        client.fetch_pull_request("https://github.com/acme/widget/pull/42")


def test_file_limit_marks_snapshot_partial_and_lists_skipped_files() -> None:
    client = GitHubClient(transport=fixture_transport(file_count=3), max_files=1)
    snapshot = client.fetch_pull_request("https://github.com/acme/widget/pull/42")
    assert snapshot.ingestion_state is IngestionState.PARTIAL
    assert len(snapshot.files) == 1
    assert snapshot.skipped_files == ["src/export_1.py"]
    assert any(
        "additional changed files were not retrieved" in warning for warning in snapshot.warnings
    )


def test_snapshot_json_contains_no_authorization_header() -> None:
    snapshot = GitHubClient(token="ghp_private", transport=fixture_transport()).fetch_pull_request(
        "https://github.com/acme/widget/pull/42"
    )
    data = json.loads(snapshot.model_dump_json())
    assert "authorization" not in json.dumps(data).lower()
    assert "ghp_private" not in json.dumps(data)
