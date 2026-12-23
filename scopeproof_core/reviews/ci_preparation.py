"""Compose supplied attempts without inferring execution, accepting tests or editing a review."""

from __future__ import annotations

import re
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scopeproof_core.importers.ci_attempt import ParsedCIAttempt, parse_ci_attempt
from scopeproof_core.reviews.ci_comparison import CIStatusComparison
from scopeproof_core.reviews.ci_history import (
    attempt_history_gaps,
    numbered_attempt,
    source_link_key,
)
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CIStatusRun,
    CIStatusRunReference,
    criterion_ci_statuses,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle, normalized_criteria_sha256

MAX_GUIDED_ATTEMPTS = 5


class SuppliedAttempt(BaseModel):
    """The exact input bytes plus reviewer-supplied identifiers only for unbound JUnit."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    payload: bytes = Field(min_length=1, max_length=MAX_CI_STATUS_BYTES)
    reference: CIStatusRunReference | None = None
    attempt_number: int | None = Field(default=None, ge=1, le=999999)

    def bind(self, bundle: ReviewBundle) -> tuple[ParsedCIAttempt, CIStatusRun]:
        parsed = parse_ci_attempt(self.payload)
        if parsed.format == "junit":
            if self.reference is None or self.attempt_number is None:
                raise ValueError("Supply the run ID, attempt number, tested commit and source URL.")
            url = urlsplit(self.reference.source_url)
            if url.hostname in {"github.com", "www.github.com"}:
                path = re.fullmatch(
                    r"/([^/]+/[^/]+)/actions/runs/([1-9][0-9]*)/attempts/([1-9][0-9]*)/?",
                    url.path,
                )
                if not path or (
                    path[1].casefold() != bundle.review.repository.casefold()
                    or path[2] != self.reference.run_id
                    or path[3] != str(self.attempt_number)
                ):
                    raise ValueError(
                        "Copy the exact GitHub Actions attempt URL for this repository, "
                        "run ID and attempt number."
                    )
            ref = self.reference.model_dump()
            ref["run_id"] = f"{self.reference.run_id}/attempts/{self.attempt_number}"
        else:
            if self.reference is not None or self.attempt_number is not None:
                raise ValueError("Use the run identity already recorded in the supplied file.")
            if (
                parsed.repository is None
                or parsed.repository.casefold() != bundle.review.repository.casefold()
                or parsed.pr_number != bundle.review.pr_number
                or parsed.criteria_sha256 != normalized_criteria_sha256(bundle.criteria)
                or parsed.suggested_mappings.keys() - {c.criterion_id for c in bundle.criteria}
            ):
                raise ValueError("Choose a file for this pull request and confirmed criteria.")
            ref = {
                "run_id": parsed.run_id, "head_sha": parsed.head_sha,
                "source_url": parsed.source_url,
            }
        if ref["head_sha"] != bundle.review.head_sha:
            raise ValueError(
                "The tested commit differs from the reviewed commit. Open its matching review. "
                "A merge commit cannot stand in for the pull request head."
            )
        try:
            return parsed, CIStatusRun.model_validate({**ref, "outcomes": parsed.outcomes})
        except ValidationError:
            raise ValueError("Check the run ID length, tested commit and HTTPS run URL.") from None


class MappingReviewItem(BaseModel, frozen=True):
    """Differences from a template. Outcomes come only from the new uploads."""

    test_id: str
    previous: tuple[str, ...]
    assignments: tuple[tuple[str, ...], ...]
    observation: Literal["reported", "skipped", "missing"]

    @property
    def changed(self) -> bool:
        return bool(self.previous) and any(
            cids and cids != self.previous for cids in self.assignments
        )


def _by_test(mapping: dict[str, list[str]]) -> dict[str, list[str]]:
    inverse: dict[str, list[str]] = {}
    for cid, tests in sorted(mapping.items()):
        for test in tests:
            inverse.setdefault(test, []).append(cid)
    return inverse


def conflicting_assignments(
    *mappings: dict[str, list[str]],
) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Compare all declared links per test. A targeted report may omit a test entirely."""
    sources = [_by_test(mapping) for mapping in mappings]
    conflicts = {}
    for test in sorted({test for source in sources for test in source}):
        assignments = tuple(tuple(source.get(test, ())) for source in sources)
        if len({ids for ids in assignments if ids}) > 1:
            conflicts[test] = assignments
    return conflicts


def review_mapping_reuse(
    template: CIStatusManifest, attempts: list[ParsedCIAttempt],
) -> tuple[MappingReviewItem, ...]:
    """Compare exact identifiers. An absent assignment in a partial run is not a move."""
    previous = _by_test(template.expected_tests)
    supplied = [_by_test(attempt.suggested_mappings) for attempt in attempts]
    ids = set(previous)
    for attempt, declared in zip(attempts, supplied, strict=True):
        ids.update(attempt.outcomes)
        ids.update(declared)
    differences = []
    for test in sorted(ids):
        outcomes = {a.outcomes[test] for a in attempts if test in a.outcomes}
        item = MappingReviewItem(
            test_id=test, previous=tuple(previous.get(test, ())),
            assignments=tuple(tuple(mapping.get(test, ())) for mapping in supplied),
            observation=(
                "missing" if not outcomes else "skipped" if outcomes == {"skipped"} else "reported"
            ),
        )
        if not item.previous or item.changed or item.observation != "reported":
            differences.append(item)
    return tuple(differences)


class CIPreparation(BaseModel):
    """A transient, review-bound preview. No review or acceptance state is written."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    initial: bytes
    combined: bytes
    artifact_hashes: tuple[str, ...]
    mapping_sha256: str | None
    warnings: tuple[str, ...]

    @property
    def fingerprint(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


def _manifest_bytes(
    bundle: ReviewBundle, runs: list[CIStatusRun], mapping: dict[str, list[str]],
) -> bytes:
    try:
        manifest = CIStatusManifest(
            schema_version="criterion-ci-status-v1",
            repository=bundle.review.repository,
            pr_number=bundle.review.pr_number,
            criteria_sha256=normalized_criteria_sha256(bundle.criteria),
            expected_tests=mapping, runs=runs,
        )
    except ValidationError:
        raise ValueError(
            "Check run identities and the test mappings for duplicate or invalid entries."
        ) from None
    payload = (manifest.model_dump_json(indent=2) + "\n").encode()
    criterion_ci_statuses(bundle, load_ci_status_manifest(payload))
    return payload


def prepare_ci_inputs(
    bundle: ReviewBundle, initial: SuppliedAttempt, rerun: SuppliedAttempt | None,
    *, expected_tests: dict[str, list[str]], mapping_source: bytes | None = None,
    additional_reruns: tuple[SuppliedAttempt, ...] = (),
) -> CIPreparation:
    """Validate the complete selection for preview. Neither order nor authorship is inferred."""
    criterion_ci_statuses(bundle)
    if not isinstance(additional_reruns, tuple):
        raise ValueError("Provide additional reruns as an ordered tuple.")
    if additional_reruns and rerun is None:
        raise ValueError("Select the first rerun before adding more attempts.")
    if len(additional_reruns) > MAX_GUIDED_ATTEMPTS - 2:
        raise ValueError(f"Select up to {MAX_GUIDED_ATTEMPTS} attempts, including the initial run.")
    selected = (initial,) if rerun is None else (initial, rerun, *additional_reruns)
    if any(not isinstance(item, SuppliedAttempt) for item in selected):
        raise ValueError("Choose a complete supplied attempt for every selected result.")
    selected = tuple(SuppliedAttempt.model_validate(item.model_dump()) for item in selected)
    parsed, runs = zip(*(item.bind(bundle) for item in selected), strict=True)
    if len({a.format for a in parsed}) > 1:
        raise ValueError("Use the same result format for all attempts so test IDs are comparable.")
    gaps = _check_attempt_history(runs)
    required = {test for attempt in parsed for test in attempt.outcomes}
    required.update(
        test for attempt in parsed
        for tests in attempt.suggested_mappings.values() for test in tests
    )
    if mapping_source is not None:
        template = load_ci_status_manifest(mapping_source)
        criterion_ci_statuses(bundle, template)
        required.update(test for ids in template.expected_tests.values() for test in ids)
    mapped = {test for test_ids in expected_tests.values() for test in test_ids}
    if required - mapped:
        raise ValueError("Map every supplied test to at least one confirmed requirement.")
    if mapped - required:
        raise ValueError("Choose only tests declared by these attempts.")
    warnings = [warning for attempt in parsed for warning in attempt.warnings]
    for run in runs:
        if required - run.outcomes.keys():
            warnings.append(
                f"{run.run_id} omits {len(required - run.outcomes.keys())} expected test(s). "
                "An omission supplies no result."
            )
    combined = _manifest_bytes(bundle, list(runs), expected_tests)
    if parsed[0].format == "junit":
        warnings.extend(
            f"{run_id} has missing earlier attempts. Verify the remaining history."
            for run_id in gaps
        )
    elif gaps:
        warnings.extend(attempt_history_gaps(
            load_ci_status_manifest(combined), bundle.review.head_sha,
        ))
    hashes = tuple(a.artifact_sha256 for a in parsed)
    if len(set(hashes)) < len(hashes):
        subject = "Both uploads" if len(hashes) == 2 else "Multiple uploads"
        warnings.append(f"{subject} have identical bytes. Check the source attempts.")
    return CIPreparation(
        initial=_manifest_bytes(bundle, [runs[0]], expected_tests),
        combined=combined,
        artifact_hashes=hashes,
        mapping_sha256=sha256(mapping_source).hexdigest() if mapping_source else None,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _check_attempt_history(runs: list[CIStatusRun] | tuple[CIStatusRun, ...]) -> list[str]:
    """Use the same source and ordering checks for new and reopened histories."""
    if len({r.run_id for r in runs}) != len(runs):
        raise ValueError("Select distinct run attempts. This run ID is already in the history.")
    sources: dict[tuple[str, int, str, str, str], int] = {}
    latest: dict[tuple[str, str], int] = {}
    gaps = []
    for position, run in enumerate(runs, 1):
        source = source_link_key(run.source_url)
        if source in sources:
            raise ValueError(
                f"Inputs {sources[source]} and {position} cite the same URL. "
                "Supply a distinct source link for each attempt in the history."
            )
        sources[source] = position
        identity = numbered_attempt(run)
        if identity is None:
            continue
        key, number = identity
        prior = latest.get(key, 0)
        if number <= prior:
            raise ValueError("Choose the earlier attempt first for this workflow run.")
        if number > prior + 1:
            gaps.append(run.run_id)
        latest[key] = number
    return gaps


def _mapping_pairs(mapping: dict[str, list[str]]) -> set[tuple[str, str]]:
    return {(criterion, test) for criterion, tests in mapping.items() for test in tests}


def _baseline_blocker(bundle: ReviewBundle, saved: CIStatusManifest) -> str | None:
    if not saved.runs or any(not run.outcomes for run in saved.runs):
        return "Choose a saved history with a reported result for every run."
    if len(saved.runs) >= MAX_GUIDED_ATTEMPTS:
        return f"A comparison can include up to {MAX_GUIDED_ATTEMPTS} attempts."
    if any(run.head_sha != bundle.review.head_sha for run in saved.runs):
        return "Every saved run must use the same tested commit as this review."
    try:
        _check_attempt_history(saved.runs)
    except ValueError as error:
        return str(error)
    return None


def append_blocker(comparison: CIStatusComparison) -> str | None:
    """Never roll a comparison forward if doing so would hide same-commit observations."""
    saved = comparison.current_manifest
    if reason := _baseline_blocker(comparison.bundle, saved):
        return reason
    head = comparison.bundle.review.head_sha
    for run in comparison.previous_manifest.runs:
        if run.head_sha == head and run not in saved.runs:
            return "The current input does not retain all previous runs on the reviewed commit."
    # Appending replaces the earlier input with the current one. An unchanged run
    # can still lose a requirement link or gain a retroactive assignment.
    earlier = _by_test(comparison.previous_manifest.expected_tests)
    current = _by_test(saved.expected_tests)
    if any(current.get(test) != ids for test, ids in earlier.items()):
        return (
            "Test assignments changed between the saved inputs. Check the mapping changes "
            "below and prepare a separate comparison with the intended assignments."
        )
    return None


def _gap_position(runs: list[CIStatusRun], incoming: CIStatusRun) -> int:
    """Insert before the next numbered attempt, preserving all saved relative order."""
    identity = numbered_attempt(incoming)
    if identity is not None:
        key, number = identity
        for index, run in enumerate(runs):
            saved = numbered_attempt(run)
            if saved and saved[0] == key:
                if saved[1] == number:
                    break
                if saved[1] > number:
                    return index
    raise ValueError(
        "Choose a missing attempt number from the same workflow run. "
        "Use Append a rerun for a later result."
    )


def append_ci_attempt(
    bundle: ReviewBundle, baseline: bytes, rerun: SuppliedAttempt, *,
    expected_tests: dict[str, list[str]], fill_gap: bool = False,
) -> CIPreparation:
    """Extend a saved manifest without retroactively assigning old results to new criteria.

    Refuse incoming suggestions that move saved tests. For new tests, keep the reviewer's
    explicit mapping and flag any departure from the incoming suggestions for confirmation.
    """
    if not isinstance(baseline, bytes) or not isinstance(rerun, SuppliedAttempt):
        raise ValueError("Choose a saved manifest and one complete rerun.")
    saved = load_ci_status_manifest(baseline)
    criterion_ci_statuses(bundle, saved)
    if reason := _baseline_blocker(bundle, saved):
        raise ValueError(reason)
    parsed, incoming = SuppliedAttempt.model_validate(rerun.model_dump()).bind(bundle)
    runs = list(saved.runs)
    position = _gap_position(runs, incoming) if fill_gap else len(runs)
    runs.insert(position, incoming)
    _check_attempt_history(runs)

    prior = _mapping_pairs(saved.expected_tests)
    old_tests = {test for _, test in prior}
    proposed = _mapping_pairs(parsed.suggested_mappings)
    selected = _mapping_pairs(expected_tests)
    if {(cid, test) for cid, test in selected if test in old_tests} != prior:
        raise ValueError("Keep each saved mapping unchanged. Assign only newly declared tests.")
    if conflicting_assignments(saved.expected_tests, parsed.suggested_mappings):
        raise ValueError(
            "The new report conflicts with a saved mapping. Check the requirement links "
            "or prepare a separate comparison if those links changed."
        )
    required = old_tests | set(incoming.outcomes) | {test for _, test in proposed}
    mapped = {test for _, test in selected}
    if required - mapped:
        raise ValueError("Map every new test to at least one confirmed requirement.")
    if mapped - required:
        raise ValueError("Choose only tests declared by the saved history or new attempt.")

    combined = _manifest_bytes(bundle, runs, expected_tests)
    warnings = list(parsed.warnings)
    if proposed and {pair for pair in proposed if pair[1] not in old_tests} != selected - prior:
        warnings.append("New mappings differ from the supplied suggestions. Verify each change.")
    warnings.extend(attempt_history_gaps(load_ci_status_manifest(combined), bundle.review.head_sha))
    for run in runs:
        declared = required if run is incoming else old_tests
        if missing := declared - run.outcomes.keys():
            warnings.append(
                f"{run.run_id} omits {len(missing)} expected test(s). "
                "An omission supplies no result."
            )
    return CIPreparation(
        initial=baseline, combined=combined, artifact_hashes=(parsed.artifact_sha256,),
        mapping_sha256=sha256(baseline).hexdigest(), warnings=tuple(dict.fromkeys(warnings)),
    )
