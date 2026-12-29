"""Match offline checks to explicitly selected local records without exposing observations."""

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, Field

from scopeproof_core.reporting.ci_snapshot import build_ci_status_snapshot
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, load_ci_status_manifest
from scopeproof_core.schemas.models import LocalReviewId, ReviewState
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import (
    MAX_CHECKS,
    CheckProgress,
    ObservationDraft,
    SessionContextChanged,
    VerificationSheet,
    read_sheet,
    review_session,
)


class PlannedInput(BaseModel, strict=True, frozen=True, extra="forbid"):
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    file_number: int | None = Field(ge=1, le=2 * DISCOVERY_PAGE_SIZE)


class ReviewReturn(BaseModel, strict=True, frozen=True, extra="forbid"):
    review_id: LocalReviewId
    file_number: int | None = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    status: Literal[
        "No return", "Reviewer differs", "Review changed", "Review closed", "Review checks",
    ]
    checks: tuple[CheckProgress, ...] = Field(default=(), max_length=MAX_CHECKS)
    planned_inputs: tuple[PlannedInput, ...] = Field(default=(), max_length=2)

    check_files: tuple[int, ...] = Field(
        default=(), max_length=MAX_CHECKS, exclude_if=lambda rows: not rows,
    )
    combine_sha256: str | None = Field(
        default=None, pattern=r"^[a-f0-9]{64}$", exclude_if=lambda value: value is None,
    )
    combined: VerificationSheet | None = Field(default=None, exclude=True, repr=False)

    def export_combined(self, expected: str) -> str:
        if not self.combined or not self.combine_sha256 or expected != self.combine_sha256:
            raise ValueError("Preview these files and the current review again before combining.")
        return self.combined.export()

    def original_files(self, manifests: Sequence[bytes]) -> tuple[bytes, ...]:
        """Never promote a partial pair to a current input."""
        numbers = [row.file_number for row in self.planned_inputs if row.file_number is not None]
        if not numbers or len(numbers) != len(self.planned_inputs):
            return ()
        if max(numbers) > len(manifests):
            raise ValueError("Select the original CI manifests again.")
        files = tuple(manifests[n - 1] for n in numbers)
        if any(
            sha256(data).hexdigest() != row.sha256
            for data, row in zip(files, self.planned_inputs, strict=True)
        ):
            raise ValueError("Select the original CI manifests again.")
        return files


class ReferenceUse(BaseModel, strict=True, frozen=True, extra="forbid"):
    file_number: int = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")


class SharedReference(BaseModel, strict=True, frozen=True, extra="forbid"):
    checks: tuple[ReferenceUse, ...] = Field(
        min_length=2, max_length=DISCOVERY_PAGE_SIZE * MAX_CHECKS,
    )
    different_builds: bool
    different_results: bool

    def message(self) -> str:
        locations = ", ".join(
            f"File {c.file_number} · {c.criterion_id}" for c in self.checks[:5]
        )
        if len(self.checks) > 5:
            locations += f" and {len(self.checks) - 5} more"
        scope = " across builds" if self.different_builds else ""
        difference = " Result text differs." if self.different_results else ""
        return (
            f"Shared artifact reference{scope} · {locations}.{difference} "
            "Confirm the cited execution covers each check. Shared text alone cannot show reuse."
        )


def shared_references(
    sheets: Sequence[VerificationSheet], *, eligible: set[tuple[int, str]] | None = None,
) -> tuple[SharedReference, ...]:
    """Compare literal, nonempty references locally. Keep values and their hashes out of reports."""
    groups: dict[str, list[tuple[ReferenceUse, tuple[str, int, str], str]]] = {}
    for n, sheet in enumerate(sheets, 1):
        context = sheet.context
        build = context.repository.casefold(), context.pr_number, context.head_sha
        for check in sheet.checks:
            cid = check.criterion_id
            reference = check.observation.artifact_reference.strip()
            if not reference or (eligible is not None and (n, cid) not in eligible):
                continue
            use = ReferenceUse(file_number=n, criterion_id=cid)
            groups.setdefault(reference, []).append((use, build, check.observation.result.strip()))
    return tuple(
        SharedReference(
            checks=tuple(use for use, _, _ in rows),
            different_builds=len({build for _, build, _ in rows}) > 1,
            different_results=len({result for _, _, result in rows if result}) > 1,
        )
        for rows in groups.values() if len(rows) > 1
    )


class ReturnSummary(BaseModel, strict=True, frozen=True, extra="forbid"):
    shared_references: tuple[SharedReference, ...] = Field(
        default=(), exclude_if=lambda groups: not groups,
    )
    reviews: tuple[ReviewReturn, ...] = Field(min_length=1, max_length=DISCOVERY_PAGE_SIZE)
    unmatched_manifests: tuple[int, ...] = Field(default=(), max_length=2 * DISCOVERY_PAGE_SIZE)
    guidance: str = (
        "File numbers follow input order. A match does not authenticate the reviewer or "
        "verify the result. Inspect observations in the matching local review before staging."
    )


class Overlap(BaseModel, strict=True, frozen=True, extra="forbid"):
    criterion_id: str
    files: tuple[int, ...] = Field(min_length=2, max_length=DISCOVERY_PAGE_SIZE)
    differing_fields: tuple[str, ...]
    observations: tuple[ObservationDraft, ...] = Field(exclude=True, repr=False)
    blank: VerificationSheet = Field(exclude=True, repr=False)


class ReturnComparison(BaseModel, strict=True, frozen=True, extra="forbid"):
    review_id: LocalReviewId
    preview_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    overlaps: tuple[Overlap, ...] = Field(min_length=1)
    guidance: str = (
        "Field differences include blank values. Identical notes do not verify a result. "
        "Keep both originals. A repeat starts blank and selects no earlier outcome."
    )

    def repeat(self, criterion_id: str, expected: str) -> str:
        if expected == self.preview_sha256:
            for row in self.overlaps:
                if row.criterion_id == criterion_id:
                    return row.blank.export()
        raise ValueError("Choose one repeated check from the current comparison.")


def compare_returns(
    state: ReviewState, reviewer: str, files: Sequence[bytes], *, manifests: Sequence[bytes] = (),
) -> ReturnComparison:
    """Compare literal fields only after independently matching each original plan."""
    if state.bundle is None or not 2 <= len(files) <= DISCOVERY_PAGE_SIZE:
        raise ValueError("Choose two or more sheets from one active review.")
    key = state.review.review_id
    # Validate planned CI bytes once. The exact same ordered hashes must apply to every file.
    first, = reconcile_returns(
        {key: state}, reviewer, files[:1], manifests=manifests,
    ).reviews
    plan = read_sheet(files[0])
    if (
        first.status != "Review checks"
        or len(first.original_files(manifests)) != len(plan.planned_ci)
        or len(manifests) != len(set(plan.planned_ci))
    ):
        raise ValueError("Use the same reviewer and supply the original planned CI files.")
    pin = sha256(b"compare-returns-v1\0")
    pin.update(JsonReviewStore.state_fingerprint(state).encode())
    grouped: dict[str, list[tuple[int, int, VerificationSheet]]] = {}
    for number, payload in enumerate(files, 1):
        sheet = read_sheet(payload)
        if sheet.context != plan.context or sheet.planned_ci != plan.planned_ci:
            raise ValueError("Keep different review contexts, reviewers and CI plans separate.")
        progress = first.checks if number == 1 else review_session(
            state.bundle, reviewer, payload, supplied_ci=plan.planned_ci,
        ).checks
        for index, item in enumerate(progress):
            if item.status not in {"Open", "Incomplete", "Inspect observation"}:
                raise ValueError("Use current, open checks with matching CI and original plans.")
            grouped.setdefault(item.criterion_id, []).append((number, index, sheet))
        pin.update(sha256(payload).digest())
    overlaps = []
    for cid, seen in grouped.items():
        if len(seen) < 2:
            continue
        if len({s.checks[i].plan_sha256 for _, i, s in seen}) != 1:
            raise ValueError("Compare only returns with the same questions and case selections.")
        observations = tuple(s.checks[i].observation for _, i, s in seen)
        differences = tuple(
            name for name in ObservationDraft.model_fields
            if len({getattr(draft, name) for draft in observations}) > 1
        )
        _, index, source = seen[0]
        overlaps.append(Overlap(
            criterion_id=cid, files=tuple(n for n, _, _ in seen), differing_fields=differences,
            observations=observations, blank=source.blank_repeat(index),
        ))
    if not overlaps:
        raise ValueError("No checks overlap. Inspect the separate returns together.")
    return ReturnComparison(
        review_id=key, preview_sha256=pin.hexdigest(), overlaps=tuple(overlaps),
    )


def reconcile_returns(
    sources: Mapping[str, ReviewState], reviewer: str, files: Sequence[bytes], *,
    manifests: Sequence[bytes] = (),
) -> ReturnSummary:
    """Only the locked local selection supplies review IDs. Never open a path from a file."""
    if not reviewer.strip():
        raise ValueError("Enter the reviewer used to prepare the verification sheets.")
    if not 1 <= len(files) <= DISCOVERY_PAGE_SIZE or not 1 <= len(sources) <= DISCOVERY_PAGE_SIZE:
        raise ValueError(f"Select up to {DISCOVERY_PAGE_SIZE} sheets and saved reviews.")
    if len(manifests) > 2 * len(files):
        raise ValueError("Choose at most two CI manifests per returned sheet.")
    by_digest = {}
    for number, payload in enumerate(manifests, 1):
        if not 0 < len(payload) <= MAX_CI_STATUS_BYTES:
            raise ValueError(f"Manifest {number} must be nonempty and at most 1 MiB.")
        digest = sha256(payload).hexdigest()
        if digest in by_digest:
            raise ValueError("Supply each distinct manifest only once.")
        by_digest[digest] = number
    unused = set(by_digest.values())
    positions: dict[str, list[tuple[int, VerificationSheet]]] = {}
    ordered = []
    eligible: set[tuple[int, str]] = set()
    for number, payload in enumerate(files, 1):
        try:
            sheet = read_sheet(payload)
        except ValueError:
            raise ValueError(f"Check file {number}. Use the sheet format up to 512 KiB.") from None
        key = sheet.context.review_id
        if key not in sources or sources[key].review.review_id != key:
            raise ValueError(f"File {number} is outside the selected reviews.")
        positions.setdefault(key, []).append((number, sheet))
        ordered.append(sheet)

    rows = []
    for key, state in sources.items():
        if key not in positions:
            rows.append(ReviewReturn(review_id=key, file_number=None, status="No return"))
            continue
        parts = positions[key]
        number, first = parts[0]
        planned = first.planned_ci
        combined = None
        check_files = ()
        pin = None
        if len(parts) > 1:
            combined = VerificationSheet.combine([sheet for _, sheet in parts])
            check_files = tuple(n for n, sheet in parts for _ in sheet.checks)
        payload = files[number - 1] if combined is None else combined.export().encode()
        inputs = ()
        checks = ()
        if not first.for_reviewer(reviewer):
            status = "Reviewer differs"
        elif state.review.final_acceptance:
            status = "Review closed"
        elif not state.bundle or not state.review.criteria_confirmed:
            status = "Review changed"
        else:
            supplied = planned if all(d in by_digest for d in planned) else ()
            try:
                summary = review_session(
                    state.bundle, reviewer, payload, supplied_ci=supplied,
                )
            except SessionContextChanged:
                status = "Review changed"
            else:
                status = "Review checks"
                checks = tuple(
                    CheckProgress(
                        criterion_id=c.criterion_id, status=c.status,
                        missing=c.missing, case_notes=c.case_notes,
                    )
                    for c in summary.checks
                )
                for index, check in enumerate(checks):
                    if check.status in {"Inspect observation", "Incomplete"}:
                        origin = check_files[index] if check_files else number
                        eligible.add((origin, check.criterion_id))
                if any(c.status not in {"No longer open", "Context changed"} for c in checks):
                    inputs = tuple(
                        PlannedInput(sha256=d, file_number=by_digest.get(d)) for d in planned
                    )
                    for item in inputs:
                        if item.file_number is None:
                            continue
                        data = manifests[item.file_number - 1]
                        try:
                            build_ci_status_snapshot(
                                state.bundle, load_ci_status_manifest(data), manifest_payload=data,
                                source="local-file",
                            )
                        except ValueError:
                            raise ValueError(
                                f"Check manifest {item.file_number} against the PR, confirmed "
                                "criteria and reviewed commit."
                            ) from None
                        unused.discard(item.file_number)
        if combined is not None:
            if status != "Review checks" or any(
                c.status in {"No longer open", "Context changed"} for c in checks
            ):
                raise ValueError("Review changed or checks are closed. Inspect files separately.")
            if all(item.file_number is not None for item in inputs):
                identity = sha256(b"combine-returns-v1\0")
                identity.update(JsonReviewStore.state_fingerprint(state).encode())
                for n, _ in parts:
                    identity.update(sha256(files[n - 1]).digest())
                pin = identity.hexdigest()
        rows.append(ReviewReturn(
            review_id=key, file_number=number, status=status, checks=checks, planned_inputs=inputs,
            check_files=check_files, combine_sha256=pin, combined=combined,
        ))
    return ReturnSummary(
        reviews=tuple(rows), unmatched_manifests=tuple(sorted(unused)),
        shared_references=shared_references(ordered, eligible=eligible),
    )
