"""Compare declared test links for two independently selected requirements of one PR."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.reporting.ci_snapshot import CIStatusSnapshot, build_ci_status_snapshot
from scopeproof_core.reviews.ci_shared_sources import ReportSet, SharedCISource, shared_sources
from scopeproof_core.reviews.ci_status import (
    MAX_CI_STATUS_BYTES,
    CITestStatus,
    load_ci_status_manifest,
    saved_test_positions,
)
from scopeproof_core.reviews.historical_analysis import Fingerprint, historical_analysis_fingerprint
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    GITHUB_REPOSITORY_PATTERN,
    LocalReviewId,
    ReviewBundle,
    ReviewInputOrigin,
)

_Criterion = Annotated[str, Field(pattern=r"^AC-[0-9]{2,}$", max_length=40)]
_Row = Annotated[int, Field(ge=1, le=100)]
_GUIDANCE = (
    "A and B are separately chosen requirements. A shared test ID cannot establish the same "
    "behavior or coverage. Positions refer to expected_tests and numbered runs in each file. "
    "Results are supplied claims. No mapping, observation or decision transfers."
)


class _Entry(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class LinkSource(_Entry):
    review_id: LocalReviewId
    head: str = Field(pattern=EXACT_HEAD_PATTERN)
    revision: Annotated[int, Field(gt=0)] | Literal["unknown"]
    analysis_sha256: Fingerprint
    criteria_sha256: Fingerprint
    manifest_sha256: Fingerprint
    criterion_id: _Criterion


class Observation(_Entry):
    positions: dict[_Criterion, Annotated[int, Field(ge=1, le=512)]] = Field(min_length=1)
    status: Literal["passed", "failed", "skipped", "stale", "unknown", "conflict"]
    passed: tuple[_Row, ...]
    failed: tuple[_Row, ...]
    skipped: tuple[_Row, ...]
    other_head: tuple[_Row, ...]


class LinkRow(_Entry):
    change: Literal["retained", "elsewhere", "absent", "added"]
    a: Observation | None
    b: Observation | None
    # Only the interactive view can reveal identifiers, on explicit request.
    local_test: str | None = Field(default=None, repr=False, exclude=True)


class LinkComparison(_Entry):
    format: Literal["scopeproof-requirement-links-v1"] = "scopeproof-requirement-links-v1"
    guidance: Literal[_GUIDANCE] = _GUIDANCE
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    pr_number: int = Field(gt=0)
    input_origin: ReviewInputOrigin
    a: LinkSource
    b: LinkSource
    wording_changed: bool
    rows: tuple[LinkRow, ...] = Field(max_length=1024)
    shared: tuple[SharedCISource, ...]

    def export(self) -> str:
        output = self.model_dump_json() + "\n"
        if len(output.encode()) > MAX_CI_STATUS_BYTES:
            raise ValueError("This test comparison exceeds 1 MiB. Inspect the original inputs.")
        return output


def _inspect(
    bundle: ReviewBundle, cid: str, raw: bytes, side: str,
) -> tuple[LinkSource, CIStatusSnapshot, str]:
    try:
        if not bundle.review.can_analyze or not bundle.review.criteria_source_provenance:
            raise ValueError
        snapshot = build_ci_status_snapshot(
            bundle, load_ci_status_manifest(raw), manifest_payload=raw, source="local-file",
        )
        criterion = next((c for c in snapshot.criteria if c.criterion_id == cid), None)
        if criterion is None:
            raise ValueError
        source = LinkSource(
            review_id=snapshot.review_id, head=snapshot.reviewed_head_sha,
            revision=snapshot.criteria_revision_number, criterion_id=cid,
            analysis_sha256=historical_analysis_fingerprint(bundle),
            criteria_sha256=snapshot.criteria_sha256, manifest_sha256=snapshot.manifest_sha256,
        )
    except ValueError:
        raise ValueError(
            f"Check {side}. Choose a confirmed requirement and the matching PR manifest "
            "with identical criteria and a run on its exact commit."
        ) from None
    return source, snapshot, criterion.criterion_text


def observations_by_test(
    snapshot: CIStatusSnapshot, selected: set[str],
) -> dict[str, Observation]:
    manifest = snapshot.manifest
    positions = saved_test_positions(manifest.expected_tests)
    tests: dict[str, CITestStatus] = {
        test.test_id: test for row in snapshot.criteria for test in row.tests
        if test.test_id in selected
    }
    results = {}
    for name, test in tests.items():
        rows = {"passed": [], "failed": [], "skipped": [], "other_head": []}
        for number, run in enumerate(manifest.runs, 1):
            if outcome := run.outcomes.get(name):
                key = outcome if run.head_sha == snapshot.reviewed_head_sha else "other_head"
                rows[key].append(number)
        results[name] = Observation(
            positions=positions[name],
            status="conflict" if rows["passed"] and rows["failed"] else test.status,
            **{key: tuple(numbers) for key, numbers in rows.items()},
        )
    return results


def compare_test_links(
    first: ReviewBundle, first_id: str, first_raw: bytes,
    second: ReviewBundle, second_id: str, second_raw: bytes,
) -> LinkComparison:
    """Inspect exact ID overlap without sending either report through the other review."""
    a, left, before = _inspect(first, first_id, first_raw, "A")
    b, right, after = _inspect(second, second_id, second_raw, "B")
    origin = first.review.input_origin
    if (
        a.review_id == b.review_id or left.repository.casefold() != right.repository.casefold()
        or left.pr_number != right.pr_number or origin != second.review.input_origin
    ):
        raise ValueError("Select different saved reviews from the same PR and input origin.")
    old = left.manifest.expected_tests.get(first_id, [])
    new = right.manifest.expected_tests.get(second_id, [])
    names = dict.fromkeys([*old, *new])
    prior = observations_by_test(left, set(names))
    current = observations_by_test(right, set(names))
    rows = []
    for name in names:
        if name not in old:
            change = "added"
        elif name in new:
            change = "retained"
        elif name in current:
            change = "elsewhere"
        else:
            change = "absent"
        rows.append(LinkRow(
            change=change, a=prior.get(name), b=current.get(name), local_test=name,
        ))
    return LinkComparison(
        repository=left.repository, pr_number=left.pr_number, input_origin=origin, a=a, b=b,
        wording_changed=before != after, rows=tuple(rows),
        shared=shared_sources((
            ReportSet(a.review_id, a.head, left.manifest, origin=origin),
            ReportSet(b.review_id, b.head, right.manifest, origin=origin),
        )),
    )
