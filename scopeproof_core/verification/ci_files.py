"""Route original reports and saved CI comparisons inside one explicit local selection."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256

from scopeproof_core.reviews.ci_continuation import (
    MAX_CI_CONTINUATION_BYTES,
    selected_ci_continuation,
)
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, load_ci_status_manifest
from scopeproof_core.schemas.models import ReviewState
from scopeproof_core.verification.session import read_sheet
from scopeproof_core.verification.sheet_pack import worksheet_manifest_targets


@dataclass(frozen=True)
class MatchedCIFile:
    """Transient only. Two payloads always mean an already ordered comparison."""

    targets: tuple[str, ...]
    reports: tuple[bytes, ...] = field(repr=False)


def _reports(
    sources: Mapping[str, ReviewState], payload: bytes, number: int,
) -> tuple[str | None, tuple[bytes, ...]]:
    try:
        load_ci_status_manifest(payload)
    except ValueError:
        try:
            pair = selected_ci_continuation(sources, payload)
            if pair.previous_sha256 == pair.current_sha256:
                raise ValueError
            return pair.bundle.review.review_id, (pair.previous_payload, pair.current_payload)
        except ValueError:
            raise ValueError(
                f"Check CI file {number}. Use a status manifest up to 1 MiB or a saved "
                "comparison for the original selected review, commit and criteria revision."
            ) from None
    return None, (payload,)


def check_upload_sizes(sizes: Sequence[int], count: int) -> None:
    if (
        len(sizes) > 2 * count or sum(sizes) > count * MAX_CI_CONTINUATION_BYTES
        or any(not 0 < size <= MAX_CI_CONTINUATION_BYTES for size in sizes)
    ):
        raise ValueError("Choose one comparison or up to two 1 MiB manifests per review.")


def match_ci_files(
    sources: Mapping[str, ReviewState], files: Sequence[bytes],
) -> tuple[MatchedCIFile, ...]:
    check_upload_sizes([len(raw) for raw in files], len(sources))
    results = []
    for index, raw in enumerate(files, 1):
        key, reports = _reports(sources, raw, index)
        # Both halves still have to include a run on the reviewed head.
        selected = sources if key is None else {key: sources[key]}
        try:
            targets = worksheet_manifest_targets(selected, reports)
        except ValueError:
            raise ValueError(
                f"CI file {index} has no matching PR, reviewed commit and confirmed requirements."
            ) from None
        results.append(MatchedCIFile(targets[0], reports))
    if sum(len(f.reports) for f in results) > 2 * len(sources):
        raise ValueError("A comparison already supplies both inputs for a review.")
    return tuple(results)


def planned_ci_files(
    sources: Mapping[str, ReviewState], uploads: Mapping[str, Sequence[bytes]],
) -> dict[str, list[bytes]]:
    result = {}
    for key, files in uploads.items():
        if key not in sources:
            raise ValueError("Choose only selected reviews for CI inputs.")
        matches = match_ci_files({key: sources[key]}, files)
        result[key] = [report for match in matches for report in match.reports]
    return result


def restored_ci_files(
    sources: Mapping[str, ReviewState], returns: Sequence[bytes], files: Sequence[bytes],
) -> tuple[bytes, ...]:
    """Preserve numbering for loose files. Never split a pair across two returned plans."""
    check_upload_sizes([len(raw) for raw in files], len(returns))
    reports = []
    sheets = [read_sheet(data) for data in returns] if files else []
    for number, raw in enumerate(files, 1):
        key, inputs = _reports(sources, raw, number)
        if key is not None:
            pins = tuple(sha256(data).hexdigest() for data in inputs)
            own = [s for s in sheets if s.context.review_id == key]
            if (
                not own or any(s.planned_ci != pins for s in own)
                or any(set(s.planned_ci).intersection(pins)
                       for s in sheets if s.context.review_id != key)
            ):
                raise ValueError(
                    f"CI comparison {number} must match one review's planned inputs in order. "
                    "For shared inputs use the original manifests separately."
                )
        reports.extend(inputs)
    if len(reports) > 2 * len(returns) or any(len(r) > MAX_CI_STATUS_BYTES for r in reports):
        raise ValueError("Use at most two original manifests per returned worksheet.")
    return tuple(reports)
