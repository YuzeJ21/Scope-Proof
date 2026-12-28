"""Read-only public GitHub REST client with an explicit error taxonomy."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha1
from pathlib import PurePosixPath
from urllib.parse import parse_qsl, quote, urlparse

import httpx

from scopeproof_core.schemas.models import (
    ChangedFile,
    ChangedLine,
    CheckState,
    CIObservation,
    CommitInfo,
    IngestionState,
    LineChangeType,
    PullRequestSnapshot,
    RepositoryVisibility,
    RetrievedFile,
)
from scopeproof_core.source_lines import split_git_source_lines

_PR_PATH = re.compile(r"^/([^/]+)/([^/]+)/pull/(\d+)/?$")
_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_NO_NEWLINE_MARKER = "\\ No newline"
_FAILING_CONCLUSIONS = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
_PASSING_CONCLUSIONS = {"success"}
_NEXT_RELATION = re.compile(
    r'\brel\s*=\s*(?:"next"|next)(?=\s*(?:;|,|$))',
    flags=re.IGNORECASE,
)


class GitHubIngestionError(RuntimeError):
    """Base error for user-safe GitHub ingestion failures."""


class InvalidPullRequestUrl(GitHubIngestionError):
    pass


class PullRequestNotFound(GitHubIngestionError):
    pass


class PrivateOrInaccessibleRepository(GitHubIngestionError):
    """Keep explicit non-public metadata distinct from an ambiguous access failure."""

    def __init__(
        self, *args: object, observed_non_public: bool = False,
        observed_non_public_repository: str | None = None,
    ) -> None:
        super().__init__(*args)
        self.observed_non_public = observed_non_public
        self.observed_non_public_repository = observed_non_public_repository


class RepositoryVisibilityUnverified(GitHubIngestionError):
    pass


class GitHubRateLimited(GitHubIngestionError):
    def __init__(self, reset_at: str | None = None) -> None:
        self.reset_at = reset_at
        suffix = f" Reset timestamp: {reset_at}." if reset_at else ""
        super().__init__(f"GitHub rate limit reached.{suffix}")


class GitHubNetworkError(GitHubIngestionError):
    pass


class GitHubClientSetupError(GitHubNetworkError):
    """The local HTTP client could not start. No GitHub request was made."""


class DiffLimitExceeded(GitHubIngestionError):
    pass


class GitHubPaginationError(GitHubIngestionError):
    """A pagination target or traversal exceeded the supported trust boundary."""


@dataclass
class _FetchBudget:
    max_requests: int
    max_pages: int
    max_items: int
    max_response_bytes: int
    max_total_response_bytes: int
    requests_used: int = 0
    pages_used: int = 0
    items_used: int = 0
    total_response_bytes: int = 0

    def charge_request(self) -> None:
        if self.requests_used >= self.max_requests:
            raise GitHubPaginationError("GitHub request budget was exhausted.")
        self.requests_used += 1

    def charge_page(self) -> None:
        if self.pages_used >= self.max_pages:
            raise GitHubPaginationError("GitHub pagination page budget was exhausted.")
        self.pages_used += 1

    def charge_items(self, count: int) -> None:
        if self.items_used + count > self.max_items:
            raise GitHubPaginationError("GitHub pagination item budget was exhausted.")
        self.items_used += count

    def charge_response(self, response: httpx.Response) -> None:
        decoded_bytes = len(response.content)
        if decoded_bytes > self.max_response_bytes:
            raise GitHubPaginationError("GitHub decoded response byte budget was exhausted.")
        if self.total_response_bytes + decoded_bytes > self.max_total_response_bytes:
            raise GitHubPaginationError("GitHub total decoded response byte budget was exhausted.")
        self.total_response_bytes += decoded_bytes


@dataclass(frozen=True)
class _PaginatedResult:
    items: list[dict]
    truncated: bool = False


def _reported_total_note(payload: dict, label: str, valid_entry_count: int) -> str | None:
    """Return a fail-closed diagnostic when a supplied GitHub total is not exact."""
    if "total_count" not in payload:
        return None
    reported_total = payload["total_count"]
    if (
        not isinstance(reported_total, int)
        or isinstance(reported_total, bool)
        or reported_total < 0
    ):
        return f"GitHub reported an invalid {label} total count"
    if reported_total != valid_entry_count:
        return (
            f"GitHub reported {reported_total} {label} but "
            f"{valid_entry_count} valid entries were retrieved"
        )
    return None


def _ci_response_payload(response: httpx.Response, label: str) -> tuple[dict, str | None]:
    if not response.is_success:
        return {}, f"GitHub {label} endpoint was unavailable"
    try:
        payload = response.json()
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        return {}, f"GitHub {label} response was not a valid JSON object"
    return payload, None


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """Return owner, repository, and PR number for a canonical GitHub PR URL."""
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        raise InvalidPullRequestUrl("Expected https://github.com/OWNER/REPO/pull/NUMBER")
    match = _PR_PATH.fullmatch(parsed.path)
    if not match:
        raise InvalidPullRequestUrl("Expected https://github.com/OWNER/REPO/pull/NUMBER")
    owner, repository, number = match.groups()
    return owner, repository, int(number)


def _parse_patch(patch: str) -> list[ChangedLine]:
    lines: list[ChangedLine] = []
    old_line = 0
    new_line = 0
    records = split_git_source_lines(patch, strip_crlf=False)
    for index, raw in enumerate(records):
        no_final_newline = (
            index + 1 < len(records)
            and records[index + 1].startswith(_NO_NEWLINE_MARKER)
        )
        # GitHub may omit the final protocol LF even for a CRLF-terminated source.
        # The following Git marker, rather than patch termination, identifies EOF content.
        if not no_final_newline:
            raw = raw.removesuffix("\r")
        header = _HUNK_HEADER.match(raw)
        if header:
            old_line, new_line = int(header[1]), int(header[3])
            continue
        if raw.startswith(_NO_NEWLINE_MARKER):
            continue
        if raw.startswith("-"):
            lines.append(
                ChangedLine(
                    change_type=LineChangeType.REMOVED,
                    line_number=old_line,
                    content=raw[1:],
                )
            )
            old_line += 1
        elif raw.startswith("+"):
            lines.append(
                ChangedLine(
                    change_type=LineChangeType.ADDED,
                    line_number=new_line,
                    content=raw[1:],
                )
            )
            new_line += 1
        elif raw.startswith(" "):
            lines.append(
                ChangedLine(
                    change_type=LineChangeType.CONTEXT,
                    line_number=new_line,
                    content=raw[1:],
                )
            )
            old_line += 1
            new_line += 1
    return lines


def _api_patch_has_complete_hunks(
    patch: str, *, additions: object, deletions: object,
) -> bool:
    """Check the original API patch for missing hunk records or omitted changes."""
    old_remaining = new_remaining = 0
    observed_additions = observed_deletions = 0
    seen_hunk = False
    for record in split_git_source_lines(patch, strip_crlf=False):
        header = _HUNK_HEADER.match(record)
        if header:
            if old_remaining or new_remaining:
                return False
            try:
                old_start, new_start = int(header[1]), int(header[3])
                old_remaining, new_remaining = int(header[2] or "1"), int(header[4] or "1")
            except ValueError:
                return False
            if (old_remaining and not old_start) or (new_remaining and not new_start):
                return False
            seen_hunk = True
            continue
        if not seen_hunk:
            return False
        if record.startswith(_NO_NEWLINE_MARKER):
            continue
        if record.startswith("+"):
            new_remaining -= 1
            observed_additions += 1
        elif record.startswith("-"):
            old_remaining -= 1
            observed_deletions += 1
        elif record.startswith(" "):
            old_remaining -= 1
            new_remaining -= 1
        else:
            return False
        if old_remaining < 0 or new_remaining < 0:
            return False
    return (
        seen_hunk
        and old_remaining == new_remaining == 0
        and (additions is None or (type(additions) is int and additions == observed_additions))
        and (deletions is None or (type(deletions) is int and deletions == observed_deletions))
    )


def _complete_patch_prefix(encoded_patch: bytes, max_bytes: int) -> bytes:
    """Keep complete Git records within the budget, including any EOF annotation."""
    end = encoded_patch.rfind(b"\n", 0, max(0, max_bytes)) + 1
    if end and encoded_patch.startswith(_NO_NEWLINE_MARKER.encode("ascii"), end):
        # Without the marker the parser could interpret a literal trailing CR as CRLF.
        end = encoded_patch.rfind(b"\n", 0, end - 1) + 1
    return encoded_patch[:end]


class GitHubClient:
    """Fetch public PR context without persisting credentials or repository code."""

    def __init__(
        self,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
        *,
        max_files: int = 100,
        max_patch_bytes: int = 200_000,
        max_total_diff_bytes: int = 1_000_000,
        max_commits: int = 250,
        max_candidate_files: int = 8,
        max_candidate_bytes: int = 200_000,
        max_requests: int = 18,
        max_pagination_pages: int = 10,
        max_pagination_items: int = 1_000,
        max_response_bytes: int = 4 * 1024 * 1024,
        max_total_response_bytes: int = 16 * 1024 * 1024,
        timeout_seconds: float = 15.0,
    ) -> None:
        configured_limits = {
            "max_files": max_files,
            "max_commits": max_commits,
            "max_requests": max_requests,
            "max_pagination_pages": max_pagination_pages,
            "max_pagination_items": max_pagination_items,
            "max_response_bytes": max_response_bytes,
            "max_total_response_bytes": max_total_response_bytes,
        }
        invalid_limits = [name for name, value in configured_limits.items() if value <= 0]
        if invalid_limits:
            names = ", ".join(invalid_limits)
            raise ValueError(f"GitHub ingestion limits must be positive: {names}")
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ScopeProof/0.1",
        }
        if token and token.strip():
            headers["Authorization"] = f"Bearer {token.strip()}"
        try:
            self._client = httpx.Client(
                base_url="https://api.github.com",
                headers=headers,
                transport=transport,
                timeout=timeout_seconds,
            )
        except ImportError:
            raise GitHubClientSetupError(
                "GitHub connection setup needs an additional dependency. "
                "If you use a SOCKS proxy, install httpx[socks] in the ScopeProof environment."
            ) from None
        except (ValueError, OSError, httpx.InvalidURL):
            # Proxy URLs and local certificate paths may be present in the original error.
            raise GitHubClientSetupError(
                "Could not set up the GitHub connection. Check the local proxy and "
                "certificate settings, then retry."
            ) from None
        self.max_files = max_files
        self.max_commits = max_commits
        self.max_patch_bytes = max_patch_bytes
        self.max_total_diff_bytes = max_total_diff_bytes
        self.max_candidate_files = max_candidate_files
        self.max_candidate_bytes = max_candidate_bytes
        self.max_requests = max_requests
        self.max_pagination_pages = max_pagination_pages
        self.max_pagination_items = max_pagination_items
        self.max_response_bytes = max_response_bytes
        self.max_total_response_bytes = max_total_response_bytes
        self.last_request_authorized = "Authorization" in headers

    def _get(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
        budget: _FetchBudget | None = None,
    ) -> httpx.Response:
        if budget is not None:
            budget.charge_request()
        try:
            response = self._client.get(path, params=params)
        except httpx.HTTPError as error:
            message = "Could not reach GitHub. Retry without losing criteria."
            raise GitHubNetworkError(message) from error
        if budget is not None:
            budget.charge_response(response)
        return response

    @staticmethod
    def _raise_for_pr(response: httpx.Response) -> None:
        if response.status_code == 404:
            raise PullRequestNotFound("The public pull request was not found.")
        if response.status_code in {401, 403}:
            if response.headers.get("x-ratelimit-remaining") == "0":
                raise GitHubRateLimited(response.headers.get("x-ratelimit-reset"))
            raise PrivateOrInaccessibleRepository(
                "The repository is private, inaccessible, or does not allow anonymous access."
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise GitHubIngestionError(f"GitHub returned HTTP {response.status_code}.") from error

    @staticmethod
    def _verified_repository_visibility(
        pr_data: object,
        *,
        expected_repository: str,
    ) -> RepositoryVisibility:
        """Return verified-public only for complete, consistent GitHub metadata."""

        base = pr_data.get("base") if isinstance(pr_data, dict) else None
        repository = base.get("repo") if isinstance(base, dict) else None
        if not isinstance(repository, dict):
            raise RepositoryVisibilityUnverified(
                "GitHub did not provide enough metadata to verify public repository visibility."
            )

        full_name = repository.get("full_name")
        matches_repository = (
            isinstance(full_name, str) and full_name.casefold() == expected_repository.casefold()
        )
        private = repository.get("private")
        visibility = repository.get("visibility")
        if private is True or (
            isinstance(visibility, str) and visibility in {"private", "internal"}
        ):
            raise PrivateOrInaccessibleRepository(
                "ScopeProof accepts only a verified public GitHub repository.",
                observed_non_public=True,
                observed_non_public_repository=expected_repository if matches_repository else None,
            )
        if (
            not matches_repository
            or private is not False
            or visibility != "public"
        ):
            raise RepositoryVisibilityUnverified(
                "GitHub did not provide enough metadata to verify public repository visibility."
            )
        return RepositoryVisibility.VERIFIED_PUBLIC

    def _read_pull_metadata(
        self,
        response: httpx.Response,
        *,
        expected_repository: str,
        expected_pr_number: int,
    ) -> tuple[dict, RepositoryVisibility, str, str]:
        self._raise_for_pr(response)
        malformed = "GitHub returned malformed pull request metadata."
        try:
            payload = response.json()
        except (ValueError, RecursionError) as error:
            raise GitHubIngestionError(malformed) from error

        visibility = self._verified_repository_visibility(
            payload, expected_repository=expected_repository,
        )
        number = payload.get("number")
        if type(number) is not int or number <= 0:
            raise GitHubIngestionError(malformed)
        if number != expected_pr_number:
            raise GitHubIngestionError("GitHub returned metadata for a different pull request.")

        base_sha = payload["base"].get("sha")
        head = payload.get("head")
        head_sha = head.get("sha") if isinstance(head, dict) else None
        if any(
            not isinstance(sha, str) or not sha.isascii() or not sha.isalnum()
            for sha in (base_sha, head_sha)
        ):
            raise GitHubIngestionError(malformed)
        return payload, visibility, base_sha, head_sha

    @staticmethod
    def _next_link(response: httpx.Response) -> str | None:
        raw_link = ", ".join(response.headers.get_list("link"))
        if not raw_link:
            return None
        next_relation_count = len(_NEXT_RELATION.findall(raw_link))
        if next_relation_count > 1:
            raise GitHubPaginationError(
                "GitHub pagination response contained ambiguous next links."
            )
        try:
            parsed_links = response.links
            next_link = parsed_links.get("next", {}).get("url")
        except (KeyError, TypeError, ValueError) as error:
            raise GitHubPaginationError(
                "GitHub pagination response contained a malformed Link header."
            ) from error
        if next_relation_count == 0 and next_link is None:
            if not parsed_links or any(
                not isinstance(link.get("rel"), str)
                or not link["rel"]
                or not isinstance(link.get("url"), str)
                or not link["url"]
                for link in parsed_links.values()
            ):
                raise GitHubPaginationError(
                    "GitHub pagination response contained a malformed Link header."
                )
            return None
        if next_relation_count != 1 or not isinstance(next_link, str) or not next_link:
            raise GitHubPaginationError(
                "GitHub pagination response contained a malformed next link."
            )
        return next_link

    @staticmethod
    def _validated_pagination_target(
        target: str,
        *,
        expected_paths: frozenset[str],
        canonical_path: str,
        per_page: int,
    ) -> tuple[str, str]:
        try:
            parsed_target = urlparse(target)
            target_port = parsed_target.port
            query_items = parse_qsl(
                parsed_target.query,
                keep_blank_values=True,
                strict_parsing=True,
            )
        except ValueError as error:
            raise GitHubPaginationError("GitHub pagination target is malformed.") from error
        if (
            parsed_target.scheme != "https"
            or parsed_target.hostname != "api.github.com"
            or parsed_target.username is not None
            or parsed_target.password is not None
            or parsed_target.fragment
            or target_port not in {None, 443}
        ):
            raise GitHubPaginationError(
                "GitHub pagination target is outside the expected GitHub API origin."
            )
        if parsed_target.path not in expected_paths:
            raise GitHubPaginationError(
                "GitHub pagination target escaped the expected repository endpoint."
            )
        if len(query_items) != 2 or {name for name, _ in query_items} != {
            "page",
            "per_page",
        }:
            raise GitHubPaginationError("GitHub pagination target query is malformed or ambiguous.")
        query = dict(query_items)
        page_text = query.get("page", "")
        per_page_text = query.get("per_page", "")
        if not re.fullmatch(r"[1-9][0-9]*", page_text) or not re.fullmatch(
            r"[1-9][0-9]*", per_page_text
        ):
            raise GitHubPaginationError("GitHub pagination target query is malformed or ambiguous.")
        try:
            page = int(page_text)
            target_per_page = int(per_page_text)
        except (KeyError, ValueError) as error:
            raise GitHubPaginationError(
                "GitHub pagination target query is malformed or ambiguous."
            ) from error
        if page < 1 or target_per_page != per_page:
            raise GitHubPaginationError("GitHub pagination target query is malformed or ambiguous.")
        canonical_target = f"{canonical_path}?page={page}&per_page={per_page}"
        relative_target = f"{parsed_target.path}?page={page}&per_page={per_page}"
        return canonical_target, relative_target

    def _get_paginated(
        self,
        path: str,
        *,
        expected_paths: frozenset[str],
        canonical_path: str,
        per_page: int,
        retain_limit: int,
        budget: _FetchBudget,
    ) -> _PaginatedResult:
        """Return one ordered, lineage-bound collection with bounded overflow."""
        canonical_initial = f"{canonical_path}?page=1&per_page={per_page}"
        visited = {canonical_initial}
        response = self._get(
            path,
            params={"per_page": str(per_page)},
            budget=budget,
        )
        items: list[dict] = []
        while True:
            self._raise_for_pr(response)
            budget.charge_page()
            try:
                page_items = response.json()
            except ValueError as error:
                raise GitHubPaginationError(
                    "GitHub pagination response was not valid JSON."
                ) from error
            if not isinstance(page_items, list) or any(
                not isinstance(item, dict) for item in page_items
            ):
                raise GitHubPaginationError(
                    "GitHub pagination expected a list response of objects."
                )
            budget.charge_items(len(page_items))
            remaining = retain_limit + 1 - len(items)
            if remaining > 0:
                items.extend(page_items[:remaining])
            next_link = self._next_link(response)
            canonical_target: str | None = None
            relative_target: str | None = None
            if next_link is not None:
                canonical_target, relative_target = self._validated_pagination_target(
                    next_link,
                    expected_paths=expected_paths,
                    canonical_path=canonical_path,
                    per_page=per_page,
                )
                if canonical_target in visited:
                    raise GitHubPaginationError(
                        "GitHub pagination did not advance; a cycle or repeated target "
                        "was rejected."
                    )
            if len(items) > retain_limit:
                return _PaginatedResult(items=items, truncated=True)
            if next_link is None:
                return _PaginatedResult(items=items)
            if len(items) == retain_limit:
                return _PaginatedResult(items=items, truncated=True)
            assert canonical_target is not None
            assert relative_target is not None
            visited.add(canonical_target)
            response = self._get(relative_target, budget=budget)

    @staticmethod
    def _validate_candidate_path(path: str) -> str:
        candidate = PurePosixPath(path)
        if candidate.is_absolute() or ".." in candidate.parts or path != candidate.as_posix():
            raise ValueError("candidate paths must be repository-relative paths")
        return path

    def fetch_candidate_files(
        self, repository: str, head_sha: str, paths: list[str], *, allow_missing: bool = False,
    ) -> list[RetrievedFile]:
        """Read unchanged files at the reviewed head, optionally skipping missing paths."""
        if not re.fullmatch(r"[^/]+/[^/]+", repository):
            raise ValueError("repository must be owner/name")
        if len(paths) > self.max_candidate_files:
            raise DiffLimitExceeded("Candidate file count exceeds the configured safety limit.")
        if not paths:
            return []
        if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
            raise ValueError("head SHA must be a 40-character lowercase commit SHA")
        total_bytes = 0
        candidates: list[RetrievedFile] = []
        for path in paths:
            path = self._validate_candidate_path(path)
            encoded_path = quote(path, safe="/")
            response = self._get(
                f"/repos/{repository}/contents/{encoded_path}",
                params={"ref": head_sha},
            )
            expected_path = f"/repos/{repository}/contents/{encoded_path}".encode()
            request_path = response.request.url.raw_path.split(b"?", maxsplit=1)[0]
            request_params = response.request.url.params.multi_items()
            if request_path != expected_path or request_params != [("ref", head_sha)]:
                raise GitHubIngestionError(
                    f"Candidate {path} response is not anchored to the requested path and SHA."
                )
            if allow_missing and response.status_code == 404:
                continue
            self._raise_for_pr(response)
            try:
                payload = response.json()
                encoded_content = payload.get("content") if isinstance(payload, dict) else None
                if (
                    not isinstance(payload, dict)
                    or payload.get("type") != "file"
                    or payload.get("encoding") != "base64"
                    or not isinstance(encoded_content, str)
                ):
                    raise ValueError("unexpected GitHub contents payload")
                compact_content = "".join(encoded_content.split())
                raw_content = base64.b64decode(compact_content, validate=True)
                content = raw_content.decode("utf-8")
            except (TypeError, UnicodeDecodeError, ValueError) as error:
                raise GitHubIngestionError(
                    f"Candidate {path} is not a readable UTF-8 text file."
                ) from error
            if payload.get("path") != path:
                raise GitHubIngestionError(
                    f"GitHub's response for candidate {path} does not identify the requested file."
                )
            byte_count = len(raw_content)
            total_bytes += byte_count
            if total_bytes > self.max_candidate_bytes:
                raise DiffLimitExceeded("Candidate file bytes exceed the configured safety limit.")
            declared_size = payload.get("size")
            if "size" in payload and (
                type(declared_size) is not int or declared_size != byte_count
            ):
                raise GitHubIngestionError(
                    f"Candidate {path} has a contradictory declared byte size."
                )
            if "sha" in payload:
                blob_sha = sha1(f"blob {byte_count}\x00".encode(), usedforsecurity=False)
                blob_sha.update(raw_content)
                if payload["sha"] != blob_sha.hexdigest():
                    raise GitHubIngestionError(
                        f"Candidate {path} has a contradictory declared blob SHA."
                    )
            candidates.append(
                RetrievedFile(
                    path=path,
                    content=content,
                    commit_sha=head_sha,
                    retrieval_reason=f"Requested bounded unchanged candidate: {path}",
                )
            )
        return candidates

    @staticmethod
    def _check_observation(
        check_runs: dict,
        commit_status: dict,
        *,
        expected_head_sha: str | None = None,
        collection_notes: tuple[str, ...] = (),
    ) -> CIObservation:
        """Aggregate concrete GitHub workflow observations conservatively.

        The combined-status endpoint can report ``pending`` with zero statuses.
        Only its concrete ``statuses`` entries are therefore allowed to affect
        the aggregate.  Observed CI remains metadata, never runtime proof.
        """
        raw_runs = check_runs.get("check_runs", [])
        runs = raw_runs if isinstance(raw_runs, list) else []
        dictionary_runs = [run for run in runs if isinstance(run, dict)]
        counts = {
            "successful_check_runs": 0,
            "pending_check_runs": 0,
            "failing_check_runs": 0,
            "neutral_check_runs": 0,
            "skipped_check_runs": 0,
        }
        skipped_names: list[str] = []
        malformed_check_run = len(dictionary_runs) != len(runs)
        other_commit_run_count = 0
        for run in dictionary_runs:
            if (
                expected_head_sha is not None
                and run.get("head_sha", expected_head_sha) != expected_head_sha
            ):
                other_commit_run_count += 1
                continue
            conclusion = run.get("conclusion")
            status = run.get("status")
            normalized_status = (
                status.strip().casefold() if isinstance(status, str) and status.strip() else None
            )
            normalized_conclusion = (
                conclusion.strip().casefold()
                if isinstance(conclusion, str) and conclusion.strip()
                else None
            )
            structurally_valid = normalized_status is not None and (
                normalized_status != "completed" or normalized_conclusion is not None
            )
            if not structurally_valid:
                malformed_check_run = True

            if normalized_conclusion in _FAILING_CONCLUSIONS:
                counts["failing_check_runs"] += 1
            elif normalized_status is None:
                continue
            elif normalized_status != "completed":
                counts["pending_check_runs"] += 1
            elif normalized_conclusion is None:
                continue
            elif normalized_conclusion in _PASSING_CONCLUSIONS:
                counts["successful_check_runs"] += 1
            elif normalized_conclusion == "skipped":
                counts["skipped_check_runs"] += 1
                name = run.get("name")
                if (
                    isinstance(name, str)
                    and name.strip()
                    and name.strip() not in skipped_names
                    and len(skipped_names) < 8
                ):
                    skipped_names.append(name.strip())
            else:
                counts["neutral_check_runs"] += 1

        legacy_status_for_other_commit = (
            expected_head_sha is not None
            and commit_status.get("sha", expected_head_sha) != expected_head_sha
        )
        raw_legacy_statuses = (
            [] if legacy_status_for_other_commit else commit_status.get("statuses", [])
        )
        dictionary_legacy_statuses = (
            [status for status in raw_legacy_statuses if isinstance(status, dict)]
            if isinstance(raw_legacy_statuses, list)
            else []
        )
        legacy_counts = {
            "successful_legacy_statuses": 0,
            "pending_legacy_statuses": 0,
            "failing_legacy_statuses": 0,
            "neutral_legacy_statuses": 0,
        }
        malformed_legacy_status = len(dictionary_legacy_statuses) != len(
            raw_legacy_statuses if isinstance(raw_legacy_statuses, list) else []
        )
        for legacy_status in dictionary_legacy_statuses:
            raw_state = legacy_status.get("state")
            state_value = (
                raw_state.strip().casefold()
                if isinstance(raw_state, str) and raw_state.strip()
                else None
            )
            if state_value is None:
                malformed_legacy_status = True
                continue
            if state_value == "success":
                legacy_counts["successful_legacy_statuses"] += 1
            elif state_value == "pending":
                legacy_counts["pending_legacy_statuses"] += 1
            elif state_value in {"failure", "error"}:
                legacy_counts["failing_legacy_statuses"] += 1
            else:
                legacy_counts["neutral_legacy_statuses"] += 1
        concrete_legacy_status_count = sum(legacy_counts.values())
        incomplete_collections = list(collection_notes)
        if other_commit_run_count:
            incomplete_collections.append("GitHub returned check runs for a different commit")
        if legacy_status_for_other_commit:
            incomplete_collections.append(
                "GitHub legacy status response was for a different commit"
            )
        if not isinstance(raw_runs, list) or malformed_check_run:
            incomplete_collections.append("GitHub check-runs response contained malformed entries")
        if not isinstance(raw_legacy_statuses, list) or malformed_legacy_status:
            incomplete_collections.append(
                "GitHub legacy status response contained malformed entries"
            )
        categorized_check_run_count = sum(counts.values())
        check_run_total_note = _reported_total_note(
            check_runs, "check runs", categorized_check_run_count + other_commit_run_count
        )
        if check_run_total_note:
            incomplete_collections.append(check_run_total_note)
        if not legacy_status_for_other_commit:
            legacy_status_total_note = _reported_total_note(
                commit_status, "legacy statuses", concrete_legacy_status_count
            )
            if legacy_status_total_note:
                incomplete_collections.append(legacy_status_total_note)

        if counts["failing_check_runs"]:
            state = CheckState.FAILING
            reason = (
                f"Observed {counts['failing_check_runs']} failing check run"
                f"{'s' if counts['failing_check_runs'] != 1 else ''}."
            )
        elif legacy_counts["failing_legacy_statuses"]:
            state = CheckState.FAILING
            reason = (
                "Observed "
                f"{legacy_counts['failing_legacy_statuses']} concrete failing legacy status"
                f"{'es' if legacy_counts['failing_legacy_statuses'] != 1 else ''}."
            )
        elif counts["pending_check_runs"]:
            state = CheckState.PENDING
            reason = (
                f"Observed {counts['pending_check_runs']} pending check run"
                f"{'s' if counts['pending_check_runs'] != 1 else ''}."
            )
        elif legacy_counts["pending_legacy_statuses"]:
            state = CheckState.PENDING
            reason = (
                "Observed "
                f"{legacy_counts['pending_legacy_statuses']} concrete pending legacy status"
                f"{'es' if legacy_counts['pending_legacy_statuses'] != 1 else ''}."
            )
        elif counts["successful_check_runs"]:
            state = CheckState.PASSING
            suffix = "; no concrete legacy statuses." if not concrete_legacy_status_count else "."
            reason = (
                f"Observed {counts['successful_check_runs']} successful completed check run"
                f"{'s' if counts['successful_check_runs'] != 1 else ''}{suffix}"
            )
        elif legacy_counts["successful_legacy_statuses"]:
            state = CheckState.PASSING
            reason = (
                "Observed "
                f"{legacy_counts['successful_legacy_statuses']} concrete successful legacy status"
                f"{'es' if legacy_counts['successful_legacy_statuses'] != 1 else ''}."
            )
        elif not categorized_check_run_count and not concrete_legacy_status_count:
            state = CheckState.UNAVAILABLE
            reason = "No check runs or concrete legacy statuses were observed."
        else:
            state = CheckState.UNAVAILABLE
            reason = "Observed neutral or skipped checks; neither proves passing."

        collection_complete = not incomplete_collections
        if incomplete_collections:
            incomplete_reason = (
                "CI observation collection is incomplete: "
                + "; ".join(incomplete_collections)
                + "."
            )
            if state is CheckState.PASSING:
                state = CheckState.UNAVAILABLE
                reason = f"{incomplete_reason} Passing cannot be concluded."
            else:
                reason = f"{reason} {incomplete_reason}"

        return CIObservation(
            state=state,
            reason=reason,
            total_check_runs=categorized_check_run_count,
            concrete_legacy_status_count=concrete_legacy_status_count,
            skipped_check_names=skipped_names,
            collection_complete=collection_complete,
            collection_notes=incomplete_collections,
            **counts,
            **legacy_counts,
        )

    @staticmethod
    def _check_state(check_runs: dict, commit_status: dict) -> CheckState:
        """Compatibility wrapper for callers that only need the aggregate state."""
        return GitHubClient._check_observation(check_runs, commit_status).state

    @staticmethod
    def _verify_immutable_comparison(
        comparison: object,
        *,
        base_sha: str,
        files: _PaginatedResult,
        commits: _PaginatedResult,
    ) -> None:
        """Reject mutable PR lists that disagree with a SHA-addressed comparison."""
        mismatch = (
            "GitHub mutable PR data disagreed with the immutable comparison. Retry the review."
        )
        if not isinstance(comparison, dict):
            raise GitHubIngestionError(mismatch)
        base_commit = comparison.get("base_commit")
        comparison_files = comparison.get("files")
        comparison_commits = comparison.get("commits")
        total_commits = comparison.get("total_commits")
        if (
            not isinstance(base_commit, dict)
            or base_commit.get("sha") != base_sha
            or not isinstance(comparison_files, list)
            or not isinstance(comparison_commits, list)
            or not isinstance(total_commits, int)
            or isinstance(total_commits, bool)
            or total_commits < 0
            or total_commits > 250
            or len(comparison_commits) != total_commits
            or any(
                not isinstance(item, dict)
                or not isinstance(item.get("filename"), str)
                or not item["filename"]
                for item in comparison_files
            )
            or any(not isinstance(item, dict) for item in comparison_commits)
        ):
            raise GitHubIngestionError(mismatch)
        # GitHub resolves the endpoint path from these exact SHAs. The response
        # can have no ahead commits when the head is behind the selected base.

        def file_identity(item: dict) -> tuple[object, ...]:
            return tuple(
                item.get(key, default)
                for key, default in (
                    ("filename", None),
                    ("previous_filename", None),
                    ("status", "modified"),
                    ("patch", None),
                    ("additions", 0),
                    ("deletions", 0),
                    ("changes", 0),
                )
            )

        immutable_by_path = {item["filename"]: file_identity(item) for item in comparison_files}
        mutable_by_path = {item.get("filename"): file_identity(item) for item in files.items}
        if (
            len(immutable_by_path) != len(comparison_files)
            or len(mutable_by_path) != len(files.items)
            or any(immutable_by_path.get(path) != value for path, value in mutable_by_path.items())
            or (not files.truncated and immutable_by_path != mutable_by_path)
        ):
            raise GitHubIngestionError(mismatch)

        immutable_commit_ids = [item.get("sha") for item in comparison_commits]
        mutable_commit_ids = [item.get("sha") for item in commits.items]
        if immutable_commit_ids[: len(mutable_commit_ids)] != mutable_commit_ids or (
            not commits.truncated and immutable_commit_ids != mutable_commit_ids
        ):
            raise GitHubIngestionError(mismatch)

    @staticmethod
    def _pull_text(metadata: dict) -> tuple[str, str]:
        title = metadata.get("title", "")
        body = metadata.get("body")
        if not isinstance(title, str) or (body is not None and not isinstance(body, str)):
            raise GitHubIngestionError("GitHub returned malformed pull request metadata.")
        return title, body or ""

    def fetch_pull_request(self, url: str) -> PullRequestSnapshot:
        owner, repository, pr_number = parse_pr_url(url)
        full_repository = f"{owner}/{repository}"
        root = f"/repos/{full_repository}"
        pr_path = f"{root}/pulls/{pr_number}"
        budget = _FetchBudget(
            max_requests=self.max_requests,
            max_pages=self.max_pagination_pages,
            max_items=self.max_pagination_items,
            max_response_bytes=self.max_response_bytes,
            max_total_response_bytes=self.max_total_response_bytes,
        )
        pr_data, repository_visibility, base_sha, head_sha = self._read_pull_metadata(
            self._get(pr_path, budget=budget),
            expected_repository=full_repository,
            expected_pr_number=pr_number,
        )
        self._pull_text(pr_data)
        repository_id = pr_data["base"]["repo"].get("id")
        verified_repository_id = (
            repository_id
            if isinstance(repository_id, int)
            and not isinstance(repository_id, bool)
            and repository_id > 0
            else None
        )

        files_path = f"{pr_path}/files"
        file_paths = {files_path}
        if verified_repository_id is not None:
            file_paths.add(f"/repositories/{verified_repository_id}/pulls/{pr_number}/files")
        file_result = self._get_paginated(
            files_path,
            expected_paths=frozenset(file_paths),
            canonical_path=files_path,
            per_page=min(100, self.max_files + 1),
            retain_limit=self.max_files,
            budget=budget,
        )
        for item in file_result.items:
            filename = item.get("filename")
            if not isinstance(filename, str) or not filename:
                raise GitHubIngestionError("GitHub returned malformed file metadata.")
        raw_files = file_result.items[: self.max_files]
        observed_file_overflow = file_result.items[self.max_files :]

        commits_path = f"{pr_path}/commits"
        commit_paths = {commits_path}
        if verified_repository_id is not None:
            commit_paths.add(f"/repositories/{verified_repository_id}/pulls/{pr_number}/commits")
        commit_result = self._get_paginated(
            commits_path,
            expected_paths=frozenset(commit_paths),
            canonical_path=commits_path,
            per_page=min(100, self.max_commits + 1),
            retain_limit=self.max_commits,
            budget=budget,
        )
        all_commits: list[CommitInfo] = []
        for item in commit_result.items:
            sha = item.get("sha")
            commit = item.get("commit")
            message = commit.get("message") if isinstance(commit, dict) else None
            html_url = item.get("html_url")
            if (
                not isinstance(sha, str)
                or not sha
                or not isinstance(message, str)
                or not isinstance(html_url, str)
            ):
                raise GitHubIngestionError("GitHub returned malformed commit metadata.")
            all_commits.append(CommitInfo(sha=sha, message=message, html_url=html_url))

        check_response = self._get(
            f"{root}/commits/{head_sha}/check-runs",
            params={"per_page": "100"},
            budget=budget,
        )
        status_response = self._get(
            f"{root}/commits/{head_sha}/status",
            params={"per_page": "100"},
            budget=budget,
        )
        check_data, check_issue = _ci_response_payload(check_response, "check-runs")
        status_data, status_issue = _ci_response_payload(status_response, "legacy status")

        # The PR list endpoints can switch revisions between pages (even A→B→A).
        # Compare their retained data with GitHub's immutable base...head view.
        comparison_response = self._get(
            f"{root}/compare/{base_sha}...{head_sha}",
            budget=budget,
        )
        try:
            comparison_response.raise_for_status()
            comparison = comparison_response.json()
        except (httpx.HTTPStatusError, ValueError) as error:
            raise GitHubIngestionError(
                "GitHub immutable comparison was unavailable or malformed. Retry the review."
            ) from error
        self._verify_immutable_comparison(
            comparison,
            base_sha=base_sha,
            files=file_result,
            commits=commit_result,
        )

        warnings: list[str] = []
        skipped_files: list[str] = []
        ingestion_state = IngestionState.COMPLETE
        if file_result.truncated:
            for item in observed_file_overflow:
                filename = item.get("filename")
                if isinstance(filename, str) and filename:
                    skipped_files.append(filename)
            warnings.append("File limit reached; additional changed files were not retrieved.")
            ingestion_state = IngestionState.PARTIAL
        if commit_result.truncated:
            warnings.append("Commit history limit reached; additional commits were not retrieved.")
            ingestion_state = IngestionState.PARTIAL

        total_bytes = 0
        diff_limit_skipped_count = 0
        files: list[ChangedFile] = []
        for item in raw_files:
            filename = item["filename"]
            raw_patch = item.get("patch")
            if raw_patch is None or raw_patch == "":
                if filename not in skipped_files:
                    skipped_files.append(filename)
                warning = f"Patch unavailable for {filename}; file excluded from analysis."
                if warning not in warnings:
                    warnings.append(warning)
                ingestion_state = IngestionState.PARTIAL
                continue
            if not isinstance(raw_patch, str):
                raise GitHubIngestionError("GitHub returned malformed patch data.")
            encoded_patch = raw_patch.encode("utf-8")
            truncated = len(encoded_patch) > self.max_patch_bytes
            if truncated:
                encoded_patch = _complete_patch_prefix(encoded_patch, self.max_patch_bytes)
            if total_bytes + len(encoded_patch) > self.max_total_diff_bytes:
                if filename not in skipped_files:
                    skipped_files.append(filename)
                diff_limit_skipped_count += 1
                ingestion_state = IngestionState.PARTIAL
                continue
            if not _api_patch_has_complete_hunks(
                raw_patch, additions=item.get("additions"), deletions=item.get("deletions"),
            ):
                skipped_files.append(filename)
                warnings.append(
                    f"Patch incomplete or malformed for {filename}. The file was excluded."
                )
                ingestion_state = IngestionState.PARTIAL
                continue
            patch = raw_patch
            if truncated:
                patch = encoded_patch.decode("utf-8")
                warnings.append(f"Patch truncated for {filename}.")
                ingestion_state = IngestionState.PARTIAL
            total_bytes += len(encoded_patch)
            files.append(
                ChangedFile(
                    path=filename,
                    status=item.get("status", "modified"),
                    previous_path=item.get("previous_filename"),
                    additions=item.get("additions", 0),
                    deletions=item.get("deletions", 0),
                    changes=item.get("changes", 0),
                    patch=patch,
                    lines=_parse_patch(patch),
                    truncated=truncated,
                )
            )
        if diff_limit_skipped_count:
            warnings.append(
                f"Total diff limit reached; skipped {diff_limit_skipped_count} changed files."
            )

        skipped_paths = set(skipped_files)
        skipped_previous_paths = sorted({
            previous_path
            for item in file_result.items
            if item["filename"] in skipped_paths
            and isinstance(previous_path := item.get("previous_filename"), str)
            and previous_path
        })
        commits = all_commits[: self.max_commits]
        ci_observation = self._check_observation(
            check_data,
            status_data,
            expected_head_sha=head_sha,
            collection_notes=tuple(note for note in (check_issue, status_issue) if note),
        )
        final_pr, _, final_base_sha, final_head_sha = self._read_pull_metadata(
            self._get(pr_path, budget=budget),
            expected_repository=full_repository,
            expected_pr_number=pr_number,
        )
        if (final_base_sha, final_head_sha) != (base_sha, head_sha):
            raise GitHubIngestionError(
                "Pull request head or base changed during ingestion. Retry the review."
            )
        # A PR body can change independently of both SHAs. Use the last public read for
        # requirements and closing references. An explicit null clears the description.
        if "body" in pr_data and "body" not in final_pr:
            raise GitHubIngestionError("GitHub returned incomplete pull request metadata.")
        title, description = self._pull_text(final_pr)
        return PullRequestSnapshot(
            repository=full_repository,
            repository_visibility=repository_visibility,
            pr_number=pr_number,
            title=title,
            description=description,
            html_url=f"https://github.com/{full_repository}/pull/{pr_number}",
            base_sha=base_sha,
            head_sha=head_sha,
            check_state=ci_observation.state,
            ci_observation=ci_observation,
            ingestion_state=ingestion_state,
            fetched_at=datetime.now(UTC),
            files=files,
            changed_file_list_truncated=file_result.truncated,
            commits=commits,
            warnings=warnings,
            skipped_files=skipped_files,
            skipped_previous_paths=skipped_previous_paths,
        )
