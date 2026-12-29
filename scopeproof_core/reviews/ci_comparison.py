"""Read-only comparison of supplied CI assertions for one confirmed reviewed commit."""

from __future__ import annotations

from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from scopeproof_core.gates.validation import validated_review_bundle
from scopeproof_core.reporting.ci_snapshot import CIStatusSnapshot, build_ci_status_snapshot
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CIStatusManifest,
    CIStatusRun,
    CITestStatus,
    load_ci_status_manifest,
)
from scopeproof_core.schemas.models import ReviewBundle

_Payload = Annotated[bytes, Field(min_length=1, max_length=MAX_CI_STATUS_BYTES)]
_Change = Literal["added", "removed", "changed", "unchanged"]


def comparison_boundary(last: Literal["Current", "Baseline"]) -> str:
    return (
        f"Externally supplied CI context. Previous/{last.lower()} reflect supplied file order, "
        "not verified chronology. ScopeProof does not authenticate these manifests, run tests, "
        "or change the saved review, evidence or acceptance decision."
    )


CI_COMPARISON_BOUNDARY = comparison_boundary("Current")


class CITestComparison(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    test_id: str
    change: _Change
    previous_criterion_ids: tuple[str, ...]
    current_criterion_ids: tuple[str, ...]
    previous: CITestStatus | None
    current: CITestStatus | None
    source_changed: bool = False
    metadata_changed: bool = False
    assertion_changed: bool = False
    previous_other_commit_skip_ids: tuple[str, ...] = ()
    other_commit_skip_ids: tuple[str, ...] = ()

    @property
    def retest_citations(self) -> tuple[str, ...]:
        """Keep off-commit skip references separate from effective result citations."""
        return (self.current.run_ids or self.other_commit_skip_ids) if self.current else ()

    @property
    def outcome_changed(self) -> bool:
        """Only compare the effective status of a test mapped in both inputs."""
        return (
            self.previous is not None and self.current is not None
            and self.previous.status != self.current.status
        )

    @property
    def missing_retest(self) -> str | None:
        """A previously failed test no longer has any exact-commit pass or failure."""
        if self.previous is None or self.previous.status != "failed":
            return None
        if self.current is None:
            return "Mapping removed"
        if self.current.status == "skipped":
            return "Explicitly skipped"
        if self.current.status == "stale":
            return "Different commit only"
        if self.current.status == "unknown" and not self.current.run_ids:
            if self.other_commit_skip_ids:
                return "Skipped only on a different commit"
            return "No result supplied"
        return None

    @property
    def mapping_changed(self) -> bool:
        return self.previous_criterion_ids != self.current_criterion_ids


class ConflictingObservation(BaseModel, frozen=True):
    """One side of a pass/fail disagreement, scoped to the review's tested commit."""

    test_id: str
    criterion_ids: tuple[str, ...]
    side: Literal["previous", "current"]
    outcome: Literal["passed", "failed"]
    run_id: str
    source_url: str


class CIRunComparison(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    run_id: str
    change: _Change
    previous: CIStatusRun | None
    current: CIStatusRun | None


def _change(previous: object | None, current: object | None) -> _Change:
    if previous is None:
        return "added"
    if current is None:
        return "removed"
    return "unchanged" if previous == current else "changed"


def _parse_manifest(payload: bytes) -> CIStatusManifest:
    try:
        return load_ci_status_manifest(payload)
    except ValidationError:
        raise ValueError("CI comparison input does not match the manifest format") from None


def _other_commit_skips(manifest: CIStatusManifest, head: str) -> dict[str, list[str]]:
    """Keep observations in report order and outside the effective test result."""
    skips: dict[str, list[str]] = {}
    for run in manifest.runs:
        if run.head_sha != head:
            for test, outcome in run.outcomes.items():
                if outcome == "skipped":
                    skips.setdefault(test, []).append(run.run_id)
    return skips


def _tests(
    snapshot: CIStatusSnapshot,
) -> tuple[dict[str, CITestStatus], dict[str, tuple[str, ...]]]:
    tests: dict[str, CITestStatus] = {}
    criteria: dict[str, list[str]] = {}
    for criterion in snapshot.criteria:
        for test in criterion.tests:
            if test != tests.setdefault(test.test_id, test):
                raise ValueError("inconsistent supplied status for a shared test")
            criteria.setdefault(test.test_id, []).append(criterion.criterion_id)
    return tests, {test: tuple(ids) for test, ids in criteria.items()}


def report_conflicts(
    previous: CIStatusManifest, current: CIStatusManifest, head: str,
) -> tuple[ConflictingObservation, ...]:
    """Compare reports already bound to the same reviewed head, including removed mappings."""
    observed: dict[str, set[str]] = {}
    for manifest in (previous, current):
        for run in manifest.runs:
            if run.head_sha == head:
                for test, outcome in run.outcomes.items():
                    if outcome != "skipped":
                        observed.setdefault(test, set()).add(outcome)
    conflicts = {test for test, outcomes in observed.items() if len(outcomes) > 1}
    if not conflicts:
        return ()
    records = []
    for side, manifest in (("previous", previous), ("current", current)):
        criteria: dict[str, list[str]] = {}
        for cid, tests in sorted(manifest.expected_tests.items()):
            for test in tests:
                criteria.setdefault(test, []).append(cid)
        for run in manifest.runs:
            if run.head_sha != head:
                continue
            for test, outcome in run.outcomes.items():
                if test in conflicts and outcome != "skipped":
                    records.append(ConflictingObservation(
                        test_id=test, criterion_ids=tuple(criteria[test]), side=side,
                        outcome=outcome, run_id=run.run_id, source_url=run.source_url,
                    ))
    # Stable ordering within each test preserves supplied file and run order.
    return tuple(sorted(records, key=lambda item: item.test_id))


class CIStatusComparison(BaseModel):
    """Validated inputs; all comparison rows are derived rather than trusted on import."""

    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, hide_input_in_errors=True,
    )

    schema_version: Literal["criterion-ci-comparison-v1"] = "criterion-ci-comparison-v1"
    bundle: ReviewBundle
    previous_manifest: CIStatusManifest
    current_manifest: CIStatusManifest
    previous_payload: _Payload
    current_payload: _Payload

    @field_validator("bundle")
    @classmethod
    def validate_bundle(cls, value: ReviewBundle) -> ReviewBundle:
        return validated_review_bundle(value)

    @field_validator("previous_manifest", "current_manifest", mode="before")
    @classmethod
    def revalidate_manifest(cls, value: object) -> object:
        if isinstance(value, CIStatusManifest):
            return CIStatusManifest.model_validate(value.model_dump(mode="python"))
        return value

    @model_validator(mode="after")
    def validate_both_contexts(self) -> CIStatusComparison:
        previous, current = self._bound_manifests()
        build_ci_status_snapshot(
            self.bundle, previous, manifest_payload=self.previous_payload, source="local-file",
        )
        build_ci_status_snapshot(
            self.bundle, current, manifest_payload=self.current_payload, source="local-file",
        )
        return self

    def _bound_manifests(self) -> tuple[CIStatusManifest, CIStatusManifest]:
        previous = _parse_manifest(self.previous_payload)
        current = _parse_manifest(self.current_payload)
        if previous != self.previous_manifest or current != self.current_manifest:
            raise ValueError("CI comparison assertions differ from their supplied input bytes")
        return previous, current

    @property
    def previous_sha256(self) -> str:
        return sha256(self.previous_payload).hexdigest()

    @property
    def current_sha256(self) -> str:
        return sha256(self.current_payload).hexdigest()

    @property
    def previous_snapshot(self) -> CIStatusSnapshot:
        previous, _ = self._bound_manifests()
        return build_ci_status_snapshot(
            self.bundle, previous,
            manifest_payload=self.previous_payload, source="local-file",
        )

    @property
    def current_snapshot(self) -> CIStatusSnapshot:
        _, current = self._bound_manifests()
        return build_ci_status_snapshot(
            self.bundle, current,
            manifest_payload=self.current_payload, source="local-file",
        )

    def conflicting_observations(self) -> tuple[ConflictingObservation, ...]:
        """Keep conflicting assertions visible even if a replacement input drops one side."""
        previous, current = self._bound_manifests()
        return report_conflicts(previous, current, self.bundle.review.head_sha)

    def run_changes(self) -> tuple[CIRunComparison, ...]:
        previous_manifest, current_manifest = self._bound_manifests()
        previous = {run.run_id: run for run in previous_manifest.runs}
        current = {run.run_id: run for run in current_manifest.runs}
        return tuple(
            CIRunComparison(
                run_id=run_id, previous=previous.get(run_id), current=current.get(run_id),
                change=_change(previous.get(run_id), current.get(run_id)),
            )
            for run_id in sorted(previous.keys() | current.keys())
        )

    def test_changes(self) -> tuple[CITestComparison, ...]:
        previous_manifest, current_manifest = self._bound_manifests()
        previous, previous_criteria = _tests(self.previous_snapshot)
        current, current_criteria = _tests(self.current_snapshot)
        previous_runs = {run.run_id: run for run in previous_manifest.runs}
        current_runs = {run.run_id: run for run in current_manifest.runs}
        head = self.bundle.review.head_sha
        prior_skips = _other_commit_skips(previous_manifest, head)
        other_skips = _other_commit_skips(current_manifest, head)
        rows = []
        for test_id in sorted(previous.keys() | current.keys()):
            before, after = previous.get(test_id), current.get(test_id)
            change = _change(before, after)
            before_ids = previous_criteria.get(test_id, ())
            after_ids = current_criteria.get(test_id, ())
            source = metadata = assertion = False
            if before is not None and after is not None:
                # Compare shared citations by ID. A different source is not by
                # itself a new outcome or a change to the tested commit.
                source = before.run_ids != after.run_ids
                for run_id in set(before.run_ids).intersection(after.run_ids):
                    old, new = previous_runs[run_id], current_runs[run_id]
                    source |= old.source_url != new.source_url
                    metadata |= old.head_sha != new.head_sha
                    assertion |= old.outcomes[test_id] != new.outcomes[test_id]
                if before_ids != after_ids or source or metadata or assertion:
                    change = "changed"
            rows.append(CITestComparison(
                test_id=test_id, change=change,
                previous_criterion_ids=before_ids, current_criterion_ids=after_ids,
                previous=before, current=after,
                source_changed=source, metadata_changed=metadata, assertion_changed=assertion,
                previous_other_commit_skip_ids=tuple(prior_skips.get(test_id, ())),
                other_commit_skip_ids=tuple(other_skips.get(test_id, ())),
            ))
        return tuple(rows)


def compare_ci_status(
    bundle: ReviewBundle, previous_payload: bytes, current_payload: bytes,
) -> CIStatusComparison:
    return CIStatusComparison(
        bundle=bundle,
        previous_manifest=_parse_manifest(previous_payload),
        current_manifest=_parse_manifest(current_payload),
        previous_payload=previous_payload, current_payload=current_payload,
    )
