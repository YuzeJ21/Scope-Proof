"""Compose supplied attempts without inferring execution, accepting tests or editing a review."""

from __future__ import annotations

import re
from hashlib import sha256
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scopeproof_core.importers.ci_attempt import ParsedCIAttempt, parse_ci_attempt
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CIStatusRun,
    CIStatusRunReference,
    criterion_ci_statuses,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle, normalized_criteria_sha256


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
) -> CIPreparation:
    """Validate the complete selection for preview. Neither order nor authorship is inferred."""
    criterion_ci_statuses(bundle)
    selected = [initial] if rerun is None else [initial, rerun]
    parsed, runs = zip(*(item.bind(bundle) for item in selected), strict=True)
    if len({run.run_id for run in runs}) != len(runs):
        raise ValueError("Select distinct run attempts. The same run ID and attempt appear twice.")
    if len({a.format for a in parsed}) > 1:
        raise ValueError("Use the same result format for both attempts so test IDs are comparable.")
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
    for item, run in zip(selected, runs, strict=True):
        if required - run.outcomes.keys():
            warnings.append(
                f"{run.run_id} omits {len(required - run.outcomes.keys())} expected test(s). "
                "An omission supplies no result."
            )
        if item.attempt_number and item.attempt_number > 1:
            earlier = [
                a.attempt_number for a in selected if a.reference and item.reference
                and a.reference.run_id == item.reference.run_id
                and a.attempt_number and a.attempt_number < item.attempt_number
            ]
            if len(earlier) != item.attempt_number - 1:
                warnings.append(
                    f"{run.run_id} has missing earlier attempts. Verify the remaining history."
                )
    if rerun and initial.reference and rerun.reference and (
        initial.reference.run_id == rerun.reference.run_id
        and (initial.attempt_number or 0) >= (rerun.attempt_number or 0)
    ):
        raise ValueError("Choose the earlier attempt first for this workflow run.")
    if rerun and initial.payload == rerun.payload:
        warnings.append("Both uploads have identical bytes. Check the source attempts.")
    return CIPreparation(
        initial=_manifest_bytes(bundle, [runs[0]], expected_tests),
        combined=_manifest_bytes(bundle, list(runs), expected_tests),
        artifact_hashes=tuple(a.artifact_sha256 for a in parsed),
        mapping_sha256=sha256(mapping_source).hexdigest() if mapping_source else None,
        warnings=tuple(dict.fromkeys(warnings)),
    )
