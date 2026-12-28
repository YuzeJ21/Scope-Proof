"""Conservative line-level matching that never claims semantic proof."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from pathlib import PurePosixPath
from urllib.parse import quote

from scopeproof_core.schemas.models import (
    ChangedFile,
    ChangedLine,
    Criterion,
    CriterionRetrievalDiagnostic,
    EvidenceItem,
    EvidenceLevel,
    EvidenceRetrievalResult,
    EvidenceSourceScope,
    EvidenceType,
    LineChangeType,
    PullRequestSnapshot,
    RetrievalOutcome,
    RetrievedFile,
)
from scopeproof_core.source_lines import split_git_source_lines

# Match complete word tokens, including identifiers starting with an underscore.
_WORD = re.compile(r"\b[^\W\d]\w*\b")
_CANDIDATE_LIMIT = 8
_SCRIPT_TEST_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
_SUPPORT_DIRS = {"fixtures", "__fixtures__", "__mocks__", "__snapshots__", "node_modules",
                 "testdata", "vendor"}
_ORIGINAL_DOCUMENTATION_SUFFIXES = {".md", ".rst"}
_DOCUMENTATION_SUFFIXES = _ORIGINAL_DOCUMENTATION_SUFFIXES | {
    ".markdown", ".mdown", ".mkdn", ".mkd", ".mdwn", ".mdx", ".qmd", ".adoc", ".asciidoc",
}
_STOP_WORDS = {
    "a",
    "all",
    "an",
    "and",
    "as",
    "be",
    "can",
    "current",
    "if",
    "is",
    "of",
    "on",
    "should",
    "shows",
    "the",
    "to",
    "user",
    "users",
    "with",
}


def _stem(word: str) -> str:
    value = word.casefold()
    if len(value) > 5 and value.endswith("ing"):
        return value[:-3]
    if len(value) > 4 and value.endswith("ed"):
        return value[:-2]
    if len(value) > 4 and value.endswith("s"):
        return value[:-1]
    return value


def _criterion_terms(text: str) -> tuple[set[str], set[str]]:
    raw = [match.group(0).casefold() for match in _WORD.finditer(text)]
    identifiers = {token for token in raw if "_" in token and token.strip("_")}
    expanded: set[str] = set()
    for token in raw:
        for part in token.split("_"):
            normalized = _stem(part)
            if normalized not in _STOP_WORDS and len(normalized) > 1:
                expanded.add(normalized)
        if token in identifiers:
            expanded.add(token)
    return expanded, identifiers


def _line_terms(content: str) -> set[str]:
    terms: set[str] = set()
    for match in _WORD.finditer(content):
        token = match.group(0).casefold()
        terms.add(token)
        terms.update(_stem(part) for part in token.split("_"))
    return terms


def _matches_test_path(path: PurePosixPath) -> bool:
    name = path.name.casefold()
    return (
        any(part.casefold() in {"test", "tests", "eval", "evals"} for part in path.parts)
        or name.startswith("test_")
        or ".test." in name
        or ".spec." in name
    )


def _support_path(path: PurePosixPath) -> bool:
    return any(part.casefold() in _SUPPORT_DIRS for part in path.parts[:-1])


def _pytest_suffix(path: PurePosixPath) -> bool:
    return path.name.endswith("_test.py") and path.name != "_test.py"


def legacy_reference_type(path_value: str) -> EvidenceType | None:
    """Return only an earlier classification possible for this saved reference."""
    path = PurePosixPath(path_value)
    # .md and .rst files outside test paths were already documentation.
    if path.suffix.casefold() in _ORIGINAL_DOCUMENTATION_SUFFIXES and not _matches_test_path(path):
        return None
    prior = _path_evidence_type(path)
    # Pytest suffixes were recognized before support directories took precedence.
    if prior is not EvidenceType.DOCUMENTATION and _pytest_suffix(path) and _support_path(path):
        return EvidenceType.TEST
    return prior if prior is not classify_changed_path_evidence_type(path_value) else None


def _cypress_e2e_spec(path: PurePosixPath) -> bool:
    """Match the default Cypress E2E layout, including nested package roots."""
    if not path.name.endswith((".cy.js", ".cy.jsx", ".cy.ts", ".cy.tsx")):
        return False
    if path.name.startswith("."):
        return False
    directories = path.parts[:-1]
    if any(part.casefold() in {"support", "mocks", "helpers"} for part in directories):
        return False
    return any(
        directories[i:i + 2] == ("cypress", "e2e") for i in range(len(directories) - 1)
    )


def _conventional_test_source(path: PurePosixPath) -> bool:
    """Recognize test modules outside the original test and evaluation paths."""
    if _pytest_suffix(path):
        return True
    if path.suffix not in _SCRIPT_TEST_SUFFIXES and path.suffix != ".go":
        return False
    if path.suffix == ".go":
        return path.name.endswith("_test.go") and not path.name.startswith((".", "_"))
    return "__tests__" in path.parts[:-1] or _cypress_e2e_spec(path)


def _test_path_caution(path: PurePosixPath) -> str | None:
    if _support_path(path):
        return "Test-like name in a support directory. Check the role of this file."
    if path.suffix.casefold() == ".go" and not _conventional_test_source(path):
        return "Go test files must end in _test.go and cannot start with a dot or underscore."
    return None


def classify_changed_path_evidence_type(path_value: str) -> EvidenceType:
    """Classify a changed path using the retrieval rules."""
    path = PurePosixPath(path_value)
    if path.suffix.casefold() in _DOCUMENTATION_SUFFIXES:
        return EvidenceType.DOCUMENTATION
    kind = _path_evidence_type(path)
    if kind is EvidenceType.DOCUMENTATION:
        return kind
    # Type declarations and saved expectations do not define a test.
    if path.name.endswith((".d.ts", ".d.mts", ".d.cts")) or (
        path.suffix.casefold() == ".snap"
        and (kind is EvidenceType.TEST or "__snapshots__" in path.parts[:-1])
    ):
        return EvidenceType.CONTRACT
    if _test_path_caution(path):
        return _non_test_type(path)
    if _conventional_test_source(path):
        return EvidenceType.TEST
    return kind


def _path_evidence_type(path: PurePosixPath) -> EvidenceType:
    return EvidenceType.TEST if _matches_test_path(path) else _non_test_type(path)


def _non_test_type(path: PurePosixPath) -> EvidenceType:
    if any(part.casefold() == "docs" for part in path.parts):
        return EvidenceType.DOCUMENTATION
    lower_path = str(path).casefold()
    if "migration" in lower_path or "alembic" in lower_path:
        return EvidenceType.CONTRACT
    if any(marker in lower_path for marker in ("openapi", "schema", "contract")):
        return EvidenceType.CONTRACT
    return EvidenceType.IMPLEMENTATION


def _evidence_type(file: ChangedFile) -> EvidenceType:
    return classify_changed_path_evidence_type(file.path)


def _permalink(
    snapshot: PullRequestSnapshot, file_path: str, line_number: int, commit_sha: str
) -> str:
    repository = quote(snapshot.repository, safe="/")
    commit = quote(commit_sha, safe="")
    path = quote(file_path, safe="/")
    return f"https://github.com/{repository}/blob/{commit}/{path}#L{line_number}-L{line_number}"


def eligible_unchanged_candidate_paths(
    snapshot: PullRequestSnapshot, paths: Iterable[str],
) -> list[str]:
    """Keep requested paths outside all observed changes, in input order."""
    if snapshot.changed_file_list_truncated:
        return []
    excluded_paths = {
        *snapshot.skipped_files,
        *snapshot.skipped_previous_paths,
        *(file.path for file in snapshot.files),
        *(file.previous_path for file in snapshot.files if file.previous_path is not None),
    }
    return [path for path in paths if path not in excluded_paths]


def _eligible_unchanged_candidates(
    snapshot: PullRequestSnapshot, supplied: list[RetrievedFile] | None,
) -> list[RetrievedFile]:
    """Keep unambiguous full-file inputs for untouched paths at the reviewed head."""
    if not supplied:
        return []
    path_counts = Counter(file.path for file in supplied)
    eligible_paths = set(eligible_unchanged_candidate_paths(snapshot, path_counts))
    return [
        file for file in supplied
        if file.source_scope is EvidenceSourceScope.UNCHANGED_CANDIDATE
        and file.commit_sha == snapshot.head_sha
        and file.path in eligible_paths
        and path_counts[file.path] == 1
    ]


def _candidate_file(retrieved: RetrievedFile) -> ChangedFile:
    return ChangedFile(
        path=retrieved.path,
        status="unchanged_candidate",
        lines=[
            ChangedLine(change_type=LineChangeType.CONTEXT, line_number=index, content=content)
            for index, content in enumerate(split_git_source_lines(retrieved.content), start=1)
        ],
    )


def _context_excerpt(changed_file: ChangedFile, line_number: int) -> str:
    """Return the matched line and its available consecutive head lines."""

    inspectable = [
        line
        for line in changed_file.lines
        if line.change_type is not LineChangeType.REMOVED and line.line_number is not None
    ]
    match_index = next(
        index
        for index, line in enumerate(inspectable)
        if line.line_number == line_number
    )
    context = [inspectable[match_index].content]
    if match_index > 0:
        preceding = inspectable[match_index - 1]
        if preceding.line_number == line_number - 1:
            context.insert(0, preceding.content)
    if match_index + 1 < len(inspectable):
        following = inspectable[match_index + 1]
        if following.line_number == line_number + 1:
            context.append(following.content)
    return "\n".join(context)


def retrieve_evidence_with_diagnostics(
    snapshot: PullRequestSnapshot,
    criteria: list[Criterion],
    unchanged_files: list[RetrievedFile] | None = None,
) -> EvidenceRetrievalResult:
    """Return eligible evidence candidates and deterministic search metadata."""
    evidence: list[EvidenceItem] = []
    diagnostics: list[CriterionRetrievalDiagnostic] = []
    unchanged_candidates = _eligible_unchanged_candidates(snapshot, unchanged_files)
    inputs = [
        (file, EvidenceSourceScope.CHANGED_FILE, snapshot.head_sha)
        for file in snapshot.files
    ]
    inputs.extend(
        (_candidate_file(file), EvidenceSourceScope.UNCHANGED_CANDIDATE, file.commit_sha)
        for file in unchanged_candidates
    )
    searched_paths = sorted({changed_file.path for changed_file, _, _ in inputs})
    # Retain the original match threshold when a test-like path only qualifies for E1.
    path_cautions = {
        name: caution for name in searched_paths
        if (path := PurePosixPath(name)).suffix.casefold() not in _DOCUMENTATION_SUFFIXES
        and (_matches_test_path(path) or _pytest_suffix(path))
        and (caution := _test_path_caution(path))
    }
    searched_evidence_types = sorted(
        {_evidence_type(changed_file) for changed_file, _, _ in inputs},
        key=lambda item: item.value,
    )

    for criterion in criteria:
        criterion_terms, identifiers = _criterion_terms(criterion.text)
        inspectable_line_count = 0
        exact_identifier_match_line_count = 0
        term_overlap_line_count = 0
        below_threshold_line_count = 0
        matches: list[
            tuple[float, ChangedFile, int, str, set[str], bool, EvidenceSourceScope, str]
        ] = []
        for changed_file, source_scope, commit_sha in inputs:
            use_test_threshold = (
                _evidence_type(changed_file) is EvidenceType.TEST
                or changed_file.path in path_cautions
            )
            for line in changed_file.lines:
                if line.change_type is LineChangeType.REMOVED or line.line_number is None:
                    continue
                inspectable_line_count += 1
                line_terms = _line_terms(line.content)
                matched = criterion_terms & line_terms
                exact_identifier = bool(identifiers & line_terms)
                if exact_identifier:
                    exact_identifier_match_line_count += 1
                if matched:
                    term_overlap_line_count += 1
                if identifiers and not exact_identifier:
                    continue
                if not matched:
                    continue
                score = len(matched) / len(criterion_terms)
                if exact_identifier:
                    score = max(score, 0.9)
                if use_test_threshold and score < 0.4 and not exact_identifier:
                    below_threshold_line_count += 1
                    continue
                if score < 0.25:
                    below_threshold_line_count += 1
                    continue
                matches.append(
                    (
                        min(score, 1.0),
                        changed_file,
                        line.line_number,
                        line.content,
                        matched,
                        exact_identifier,
                        source_scope,
                        commit_sha,
                    )
                )
        matches.sort(key=lambda item: (-item[0], item[1].path, item[2]))
        selected_matches = []
        selected_types: set[EvidenceType] = set()
        for match in matches:
            kind = _evidence_type(match[1])
            if kind not in selected_types:
                selected_matches.append(match)
                selected_types.add(kind)
        for match in matches:
            if match not in selected_matches:
                selected_matches.append(match)
            if len(selected_matches) == _CANDIDATE_LIMIT:
                break

        for index, (
            score,
            changed_file,
            line_number,
            content,
            matched,
            exact,
            source_scope,
            commit_sha,
        ) in enumerate(
            selected_matches[:_CANDIDATE_LIMIT], start=1
        ):
            kind = _evidence_type(changed_file)
            level = EvidenceLevel.E2 if kind is EvidenceType.TEST else EvidenceLevel.E1
            limitations = ["Candidate evidence does not prove the criterion is satisfied"]
            if source_scope is EvidenceSourceScope.UNCHANGED_CANDIDATE:
                limitations.insert(0, "Evidence comes from a bounded unchanged candidate file")
            if caution := path_cautions.get(changed_file.path):
                limitations.append(caution)
            if kind is EvidenceType.TEST:
                limitations.append("Candidate test evidence requires reviewer confirmation")
                limitations.append(
                    "Candidate test/eval definition shows test intent, not execution"
                )
            evidence.append(
                EvidenceItem(
                    evidence_id=f"EV-{criterion.criterion_id}-{index:02d}",
                    criterion_id=criterion.criterion_id,
                    evidence_type=kind,
                    evidence_level=level,
                    source_scope=source_scope,
                    file_path=changed_file.path,
                    line_start=line_number,
                    line_end=line_number,
                    commit_sha=commit_sha,
                    permalink=_permalink(snapshot, changed_file.path, line_number, commit_sha),
                    excerpt=content.strip(),
                    context_excerpt=_context_excerpt(changed_file, line_number),
                    matching_rule="exact_identifier" if exact else "keyword_overlap",
                    relevance_reason=f"Matched terms: {', '.join(sorted(matched))}",
                    relevance_score=round(score, 3),
                    limitations=limitations,
                )
            )

        accepted_candidate_count = len(selected_matches[:_CANDIDATE_LIMIT])
        if accepted_candidate_count:
            outcome = RetrievalOutcome.CANDIDATES_FOUND
        elif not criterion_terms:
            outcome = RetrievalOutcome.NO_SEARCHABLE_TERMS
        elif inspectable_line_count == 0:
            outcome = RetrievalOutcome.NO_INSPECTABLE_LINES
        elif identifiers and exact_identifier_match_line_count == 0:
            outcome = RetrievalOutcome.EXACT_IDENTIFIER_NOT_FOUND
        elif term_overlap_line_count == 0:
            outcome = RetrievalOutcome.NO_TERM_OVERLAP
        else:
            outcome = RetrievalOutcome.BELOW_RELEVANCE_THRESHOLD

        diagnostics.append(
            CriterionRetrievalDiagnostic(
                criterion_id=criterion.criterion_id,
                outcome=outcome,
                searched_terms=sorted(criterion_terms),
                exact_identifiers=sorted(identifiers),
                searched_paths=searched_paths,
                searched_evidence_types=searched_evidence_types,
                changed_file_count=len(snapshot.files),
                unchanged_candidate_file_count=len(unchanged_candidates),
                inspectable_line_count=inspectable_line_count,
                exact_identifier_match_line_count=exact_identifier_match_line_count,
                term_overlap_line_count=term_overlap_line_count,
                below_threshold_line_count=below_threshold_line_count,
                accepted_candidate_count=accepted_candidate_count,
                eligible_candidate_count=len(matches),
                candidate_limit=_CANDIDATE_LIMIT,
                omitted_candidate_count=len(matches) - accepted_candidate_count,
            )
        )

    return EvidenceRetrievalResult(evidence=evidence, diagnostics=diagnostics)


def retrieve_evidence(
    snapshot: PullRequestSnapshot,
    criteria: list[Criterion],
    unchanged_files: list[RetrievedFile] | None = None,
) -> list[EvidenceItem]:
    """Compatibility wrapper returning the established ordered evidence candidates."""
    return retrieve_evidence_with_diagnostics(
        snapshot,
        criteria,
        unchanged_files=unchanged_files,
    ).evidence
