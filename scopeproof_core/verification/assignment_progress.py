"""Track responses separately from current decisions. Never revive a stale worksheet plan."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.schemas.models import (
    HumanDecision,
    LocalReviewId,
    ReviewState,
    normalized_criteria_sha256,
)
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.session import (
    ObservationDraft,
    VerificationSheet,
    read_sheet,
    review_session,
)
from scopeproof_core.verification.sheet_pack import SheetPlan, assignment_checks, sheet_plan
from scopeproof_core.verification.worksheet_archive import WorksheetArchive


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class ObservationReview(_Row):
    """Compare submitted fields without inferring chronology or execution."""

    recorded_at: datetime
    final_acceptance_recorded: bool
    linked_to: Literal["Manual verification", "Change request", "No linked observation"]
    different_fields: tuple[str, ...]
    missing_fields: tuple[str, ...]
    planned_ci_inputs: int
    submitted: ObservationDraft | None = Field(default=None, exclude=True, repr=False)
    saved: dict[str, str] | None = Field(default=None, exclude=True, repr=False)

    def label(self) -> str:
        if self.linked_to == "No linked observation":
            return self.linked_to
        if self.different_fields:
            return "Different " + ", ".join(s.replace("_", " ") for s in self.different_fields)
        if self.missing_fields:
            return "Incomplete return"
        return "Matching fields only"


class TrackedCheck(_Row):
    observation_review: ObservationReview | None = Field(
        default=None, exclude_if=lambda v: v is None,
    )
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    files: tuple[int, ...]
    response: Literal[
        "Missing", "Unrequested", "Repeated", "Changed plan", "Blank", "Incomplete",
        "Observation supplied",
    ]
    current: Literal[
        "Open", "Restore CI inputs", "No longer open", "Context changed", "Review closed",
        "Different review context", "Outside assignment",
    ]
    decision: HumanDecision | None


class AssignmentProgress(_Row):
    format: Literal["scopeproof-assignment-progress-v1"] = "scopeproof-assignment-progress-v1"
    guidance: str = (
        "Compare the supplied blank ZIP with received files. File numbers follow return order. "
        "Neither the ZIP nor the returns authenticate the assignment. Current checks and "
        "decisions come from selected saved records only. A supplied observation does not "
        "establish verification or explain a decision. Differences are literal field comparisons "
        "to linked observations. Timing is unknown. No data is staged or reissued."
    )
    issued_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    saved_fingerprints: dict[LocalReviewId, str]
    checks: tuple[TrackedCheck, ...]

    def missing_open(self) -> list[tuple[str, str]]:
        return [
            (c.review_id, c.criterion_id) for c in self.checks
            if c.response == "Missing" and c.current in {"Open", "Restore CI inputs"}
        ]


def _current(
    state: ReviewState, reviewer: str, sheet: VerificationSheet,
) -> dict[str, tuple[str, HumanDecision | None]]:
    bundle = state.bundle
    context = sheet.context
    review = state.review
    if (
        not bundle or not review.can_analyze or review.review_id != context.review_id
        or review.repository != context.repository or review.pr_number != context.pr_number
        or review.head_sha != context.head_sha or state.criteria_revision.number != context.revision
        or normalized_criteria_sha256(bundle.criteria) != context.criteria_sha256
    ):
        return {}
    decisions = {r.criterion_id: r.decision for r in bundle.resolutions}
    if review.final_acceptance:
        criteria = {r.criterion_id for r in bundle.criteria}
        return {
            c.criterion_id: ("Review closed", decisions.get(c.criterion_id))
            for c in sheet.checks if c.criterion_id in criteria
        }
    try:
        result = review_session(bundle, reviewer, sheet.export().encode())
    except ValueError:
        return {}
    return {c.criterion_id: (c.status, decisions.get(c.criterion_id)) for c in result.checks}


def _compare_response(
    state: ReviewState, sheet: VerificationSheet, cid: str,
) -> ObservationReview | None:
    bundle = state.bundle
    check = next(c for c in sheet.checks if c.criterion_id == cid)
    criterion = next((c for c in bundle.criteria if c.criterion_id == cid), None)
    resolution = next((r for r in bundle.resolutions if r.criterion_id == cid), None)
    if (
        criterion is None or resolution is None
        or bundle.criteria_revision_number != sheet.context.revision
        or criterion.text != check.requirement
        or criterion.required_evidence_level != check.required_level
    ):
        return None
    submitted = check.observation
    missing = submitted.missing()
    saved = None
    link = "No linked observation"
    differences = []
    if resolution.observation_id:
        matches = [
            item for item in bundle.runtime_evidence
            if resolution.matches_observation(item)
            and item.repository == sheet.context.repository
            and item.pr_number == sheet.context.pr_number
            and item.head_sha == sheet.context.head_sha
        ]
        if len(matches) != 1:
            return None
        observation, = matches
        link = "Change request" if resolution.change_observation_id else "Manual verification"
        saved = {
            "artifact_reference": observation.artifact_reference,
            "scenario": observation.scenario, "environment": observation.environment,
            "result": observation.result, "limitations": "\n".join(observation.limitations),
        }
        for name, value in submitted.model_dump().items():
            if name in missing:
                continue
            if name == "limitations":
                # Match the workbench's line-by-line storage of limitations.
                value = "\n".join(line.strip() for line in value.splitlines() if line.strip())
            if saved[name] != value:
                differences.append(name)
    return ObservationReview(
        recorded_at=resolution.timestamp, final_acceptance_recorded=state.review.final_acceptance,
        linked_to=link, different_fields=tuple(differences), missing_fields=missing,
        planned_ci_inputs=len(sheet.planned_ci), submitted=submitted, saved=saved,
    )


def assignment_progress(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes, files: Sequence[bytes],
) -> AssignmentProgress:
    if not 1 <= len(sources) <= DISCOVERY_PAGE_SIZE or len(files) > DISCOVERY_PAGE_SIZE:
        raise ValueError("Choose up to ten saved records and ten returns.")
    originals = WorksheetArchive.read(issued, issued_only=True).sheets
    statuses = {}
    for sheet in originals:
        key = sheet.context.review_id
        if key not in sources or not sheet.for_reviewer(reviewer):
            raise ValueError("Choose the saved records in the ZIP and its original reviewer.")
        statuses[key] = _current(sources[key], reviewer, sheet)
    checks = []
    responses = {}
    labels = {"Open": "Blank", "Inspect observation": "Observation supplied"}
    for check in assignment_checks(originals, sources, reviewer, files):
        if check.status == "Unrequested":
            current, decision = "Outside assignment", None
        else:
            current, decision = statuses[check.review_id].get(
                check.criterion_id, ("Different review context", None),
            )
        comparison = None
        if decision is not None and check.status in ("Inspect observation", "Incomplete"):
            number, = check.files
            if number not in responses:
                responses[number] = read_sheet(files[number - 1])
            comparison = _compare_response(
                sources[check.review_id], responses[number], check.criterion_id,
            )
        checks.append(TrackedCheck(
            observation_review=comparison,
            review_id=check.review_id, criterion_id=check.criterion_id, files=check.files,
            response=labels.get(check.status, check.status), current=current, decision=decision,
        ))
    return AssignmentProgress(
        issued_sha256=sha256(issued).hexdigest(), checks=tuple(checks),
        saved_fingerprints={k: JsonReviewStore.state_fingerprint(sources[k]) for k in statuses},
    )


def follow_up_plan(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes, files: Sequence[bytes],
    *, choices: Sequence[tuple[str, str]] = (),
    manifests: Mapping[str, Sequence[bytes]] | None = None,
) -> SheetPlan:
    """Start a distinct plan for absent responses still open on these exact saved builds."""
    progress = assignment_progress(sources, reviewer, issued, files)
    eligible = progress.missing_open()
    if not eligible or len(set(choices)) != len(choices) or set(choices) - set(eligible):
        raise ValueError("Choose only missing responses for unchanged, still-open checks.")
    selected = [item for item in eligible if not choices or item in choices]
    originals = {
        s.context.review_id: s for s in WorksheetArchive.read(issued, issued_only=True).sheets
    }
    binding = sha256(b"assignment-follow-up-v1\0" + bytes.fromhex(progress.issued_sha256))
    for raw in files:
        binding.update(sha256(raw).digest())
    fresh = sheet_plan(sources, reviewer, selected, manifests=manifests)
    return fresh.match_assignment(sources, reviewer, originals, binding.hexdigest())
