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
from scopeproof_core.verification.reassessment_trace import ReassessmentTrace, trace_reassessment
from scopeproof_core.verification.session import (
    ObservationDraft,
    VerificationSheet,
    read_sheet,
    review_session,
)
from scopeproof_core.verification.sheet_pack import SheetPlan, assignment_checks, sheet_plan
from scopeproof_core.verification.worksheet_archive import WorksheetArchive
from scopeproof_core.verification.worksheet_ci import (
    RerunChoice,
    WorkbookReruns,
    compare_workbook_reruns,
    workbook_inputs,
)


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


class AssignmentRerun(_Row):
    reviewer_selected: bool = Field(default=False, exclude_if=lambda value: not value)
    sheet_number: int = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    file_number: int | None = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    action: Literal[
        "Revisit recorded acceptance", "Revisit saved decision", "Historical assignment",
        "Inspect proposed report", "Check assignment",
    ]
    signals: tuple[str, ...]

    def label(self) -> str:
        selection = ("Reviewer selected",) if self.reviewer_selected else ()
        return " · ".join((self.action, *selection, *self.signals))


ResponseStatus = Literal[
    "Missing", "Unrequested", "Repeated", "Changed plan", "Blank", "Incomplete",
    "Observation supplied",
]
CurrentStatus = Literal[
    "Open", "Restore CI inputs", "No longer open", "Context changed", "Review closed",
    "Different review context", "Outside assignment",
]


class TrackedCheck(_Row):
    rerun: AssignmentRerun | None = Field(default=None, exclude_if=lambda v: v is None)
    observation_review: ObservationReview | None = Field(
        default=None, exclude_if=lambda v: v is None,
    )
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    files: tuple[int, ...]
    response: ResponseStatus
    current: CurrentStatus
    decision: HumanDecision | None


class AssignmentProgress(_Row):
    reassessment: ReassessmentTrace | None = Field(default=None, exclude_if=lambda v: v is None)
    reruns: WorkbookReruns | None = Field(default=None, exclude_if=lambda v: v is None)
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

    def resumable(self) -> tuple[TrackedCheck, ...]:
        return tuple(
            c for c in self.checks if c.current in {"Open", "Restore CI inputs"}
            and c.response in {"Missing", "Blank", "Incomplete"}
        )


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
        criteria = {r.criterion_id: r for r in bundle.criteria}
        return {
            c.criterion_id: (
                "Review closed" if c.matches_definition(criteria[c.criterion_id])
                else "Context changed",
                decisions.get(c.criterion_id),
            )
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
        resolution is None or not check.matches_definition(criterion)
        or bundle.criteria_revision_number != sheet.context.revision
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


def _track_reruns(
    book: WorksheetArchive, sources: Mapping[str, ReviewState], checks: Sequence[TrackedCheck],
    comparison: WorkbookReruns,
) -> list[TrackedCheck]:
    """Join on the issued review and criterion, never on response order or supplied text."""
    shared, opposed, same = set(), set(), set()
    for group in comparison.shared_sources:
        for use in group.uses:
            if group.across_builds:
                shared.update((use.sheet_number, cid) for cid in use.criterion_ids)
            same.update((use.sheet_number, cid) for cid in use.same_build_opposed_criteria)
            opposed.update((use.sheet_number, cid) for cid in use.opposed_criteria)
    matches = {m.sheet_number: m for m in comparison.matches}
    tracked = {(c.review_id, c.criterion_id): c for c in checks}
    for n, sheet in enumerate(book.sheets, 1):
        key = sheet.context.review_id
        bundle = sources[key].bundle
        criteria = {c.criterion_id: c for c in bundle.criteria} if bundle else {}
        match = matches.get(n)
        reports = {r.criterion_id: r for r in match.report.checks} if match else {}
        follow_up = match.report.next_retests if match else None
        reused_passes = {
            link.split(".")[0] for item in follow_up.tests
            if "No distinct pass source" in item.reasons for link in item.links
        } if follow_up else set()
        for original in sheet.checks:
            cid = original.criterion_id
            row = tracked[key, cid]
            signals = []
            if (n, cid) in same:
                signals.append("Opposing results on the same build")
            if (n, cid) in opposed:
                signals.append("Opposing results across builds")
            elif (n, cid) in shared:
                signals.append("Shared source across builds")
            if match:
                r = reports[cid]
                signals.extend(label for flag, label in (
                    (r.conflicts or r.assigned_conflicts, "Conflicting outcomes"),
                    (r.failed, "Failure"), (r.skipped, "Skipped"),
                    (r.missing, "Missing execution"), (r.lost_rows, "Assigned results absent"),
                    (not r.proposed_to_assigned, "No proposed mapping"),
                    (r.removed or r.added, "Changed mapping"),
                    (r.attempt_gaps, "Missing attempts"),
                    (cid in reused_passes, "No distinct pass source"),
                    (match.report.check_sources, "Check report sources"),
                ) if flag)
            revisit = bool(signals)
            if not match:
                if n in comparison.no_ci_planned:
                    signals.append("No CI planned")
                elif n in comparison.missing_originals:
                    signals.append("Missing original CI")
                else:
                    signals.append("No proposed report")
            criterion = criteria.get(cid)
            if (
                row.current in ("Different review context", "Context changed")
                or criterion is None or criterion.text != original.requirement
                or criterion.required_evidence_level != original.required_level
            ):
                action = "Historical assignment"
            elif revisit and row.current == "Review closed":
                action = "Revisit recorded acceptance"
            elif revisit and row.decision is not None:
                action = "Revisit saved decision"
            else:
                action = "Inspect proposed report" if match else "Check assignment"
            link = AssignmentRerun(
                sheet_number=n, file_number=match.file_number if match else None,
                action=action, signals=tuple(signals),
                reviewer_selected=bool(match and match.reviewer_selected),
            )
            tracked[key, cid] = row.model_copy(update={"rerun": link})
    return list(tracked.values())


def assignment_progress(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes, files: Sequence[bytes],
    *, manifests: Sequence[bytes] = (), reruns: Sequence[bytes] = (),
    reassessment_plan: bytes | None = None, choices: Sequence[RerunChoice] = (),
) -> AssignmentProgress:
    if not 1 <= len(sources) <= DISCOVERY_PAGE_SIZE or len(files) > DISCOVERY_PAGE_SIZE:
        raise ValueError("Choose up to ten saved records and ten returns.")
    if bool(manifests) != bool(reruns) or (choices and not reruns):
        raise ValueError("Choose the original assignment CI files and proposed reruns together.")
    book = WorksheetArchive.read(issued, issued_only=True)
    originals = book.sheets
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
    comparison = None
    if reruns:
        comparison = compare_workbook_reruns(
            book, workbook_inputs(book, manifests), reruns, choices=choices,
        )
        checks = _track_reruns(book, sources, checks, comparison)
    return AssignmentProgress(
        reassessment=trace_reassessment(sources, reviewer, reassessment_plan, issued, book)
        if reassessment_plan is not None else None,
        reruns=comparison,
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
    return _original_plan(sources, reviewer, issued, files, progress, selected, manifests)


def _original_plan(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes, files: Sequence[bytes],
    progress: AssignmentProgress, selected: Sequence[tuple[str, str]],
    manifests: Mapping[str, Sequence[bytes]] | None,
) -> SheetPlan:
    originals = {
        s.context.review_id: s for s in WorksheetArchive.read(issued, issued_only=True).sheets
    }
    binding = sha256(b"assignment-follow-up-v1\0" + bytes.fromhex(progress.issued_sha256))
    for raw in files:
        binding.update(sha256(raw).digest())
    fresh = sheet_plan(sources, reviewer, selected, manifests=manifests)
    return fresh.match_assignment(sources, reviewer, originals, binding.hexdigest())


class ResumeCheck(_Row):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    response: Literal["Missing", "Blank", "Incomplete"]
    files: tuple[int, ...] = Field(max_length=1)


class PrivateReturn(_Row):
    """Private data stays in the in-memory return ZIP, outside the preview."""

    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    workbook: WorksheetArchive | None = Field(default=None, exclude=True, repr=False)

    def archive(self, expected: str) -> bytes:
        if self.workbook is None or self.preview_sha256 != expected:
            raise ValueError("Preview the selected checks, original assignment and returns again.")
        return self.workbook.return_zip()


class AssignmentResume(PrivateReturn):
    format: Literal["scopeproof-resume-assignment-v1"] = "scopeproof-resume-assignment-v1"
    checks: tuple[ResumeCheck, ...] = Field(min_length=1)
    guidance: str = (
        "Private working copy. Incomplete checks include the exact returned draft. Missing "
        "and blank checks start empty. Use Fill a verification file to continue. Keep the "
        "originals. Compare each finished check once, replacing its earlier partial response. "
        "No observation was verified and no decision was recorded."
    )


def resume_assignment(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes, files: Sequence[bytes],
    *, choices: Sequence[tuple[str, str]] = (),
    manifests: Mapping[str, Sequence[bytes]] | None = None,
) -> AssignmentResume:
    """Resume one undisputed partial response per check, on the original current build only."""
    progress = assignment_progress(sources, reviewer, issued, files)
    eligible = {(r.review_id, r.criterion_id): r for r in progress.resumable()}
    if not eligible or len(set(choices)) != len(choices) or set(choices) - eligible.keys():
        raise ValueError("Choose unchanged open checks with missing, blank or incomplete returns.")
    selected = [pair for pair in eligible if not choices or pair in choices]
    plan = _original_plan(sources, reviewer, issued, files, progress, selected, manifests)
    drafts: dict[int, dict[str, ObservationDraft]] = {}
    checks = []
    sheets = []
    for entry in plan.sheets:
        sheet = entry.sheet
        for index, check in enumerate(sheet.checks):
            row = eligible[entry.review_id, check.criterion_id]
            checks.append(ResumeCheck(
                review_id=row.review_id, criterion_id=row.criterion_id,
                response=row.response, files=row.files,
            ))
            if row.response == "Incomplete":
                number, = row.files
                if number not in drafts:
                    returned = read_sheet(files[number - 1])
                    drafts[number] = {c.criterion_id: c.observation for c in returned.checks}
                sheet = sheet.with_observation(index, drafts[number][row.criterion_id])
        sheets.append(sheet)
    workbook = WorksheetArchive(sheets=tuple(sheets))
    # The original plan binds every return in order, even when only excluded fields change.
    pin = sha256(b"assignment-resume-v1\0" + bytes.fromhex(plan.preview_sha256))
    pin.update(workbook.return_zip())
    return AssignmentResume(checks=tuple(checks), preview_sha256=pin.hexdigest(), workbook=workbook)


class UpdatedCheck(_Row):
    retained_after_conflict: bool = Field(default=False, exclude_if=lambda v: not v)
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    earlier_file: int | None = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    updated_file: int | None = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    source: Literal["Earlier", "Updated"]
    added_fields: tuple[str, ...]
    missing_fields: tuple[str, ...]


class AssignmentUpdate(PrivateReturn):
    format: Literal["scopeproof-reconciled-return-v1"] = "scopeproof-reconciled-return-v1"
    checks: tuple[UpdatedCheck, ...] = Field(min_length=1)
    excluded_closed: int = Field(ge=0)
    guidance: str = (
        "Only open checks are included. Each observation comes from one whole file. "
        "Earlier and updated file numbers follow their respective selections. "
        "Review the combined return on its own. Keep both originals. "
        "No timing, verification or acceptance is inferred."
    )


class ResponseConflict(_Row):
    review_id: LocalReviewId
    criterion_id: str = Field(pattern=r"^AC-\d{2,}$")
    earlier_file: int = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    updated_file: int = Field(ge=1, le=DISCOVERY_PAGE_SIZE)
    earlier_complete: bool
    changed_fields: tuple[str, ...]
    cleared_fields: tuple[str, ...]
    set_aside_fields: tuple[str, ...]
    earlier: ObservationDraft = Field(exclude=True, repr=False)
    updated: ObservationDraft = Field(exclude=True, repr=False)

    def label(self) -> str:
        parts = [self.review_id, self.criterion_id]
        if self.earlier_complete:
            parts.append("Complete earlier response")
        for label, fields in (
            ("Changed", self.changed_fields), ("Cleared", self.cleared_fields),
            ("New fields set aside", self.set_aside_fields),
        ):
            if fields:
                parts.append(f"{label} " + ", ".join(fields))
        return " · ".join(parts)


class AssignmentUpdateReview(_Row):
    format: Literal["scopeproof-return-conflicts-v1"] = "scopeproof-return-conflicts-v1"
    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    conflicts: tuple[ResponseConflict, ...]
    independent_additions: int = Field(ge=0)
    guidance: str = (
        "Keep both originals. Retaining an earlier response sets aside the entire update "
        "for that check, including new fields. Only independent additions can be combined."
    )
    candidate: AssignmentUpdate = Field(exclude=True, repr=False)

    def confirm(self, retained: Sequence[tuple[str, str, str]] = ()) -> AssignmentUpdate:
        required = {(c.review_id, c.criterion_id, self.preview_sha256) for c in self.conflicts}
        if len(retained) != len(required) or set(retained) != required:
            raise ValueError(
                "Review all conflicts with --inspect-conflicts. Keep each earlier response "
                "explicitly using the current preview or inspect both originals separately."
            )
        if not self.independent_additions:
            raise ValueError("No newly filled fields on these open checks.")
        return self.candidate


def reconcile_assignment(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes,
    files: Sequence[bytes], updates: Sequence[bytes], *,
    manifests: Mapping[str, Sequence[bytes]] | None = None,
) -> AssignmentUpdate:
    """Without an explicit review, continue to reject every conflict."""
    return inspect_assignment_update(
        sources, reviewer, issued, files, updates, manifests=manifests,
    ).confirm()


def inspect_assignment_update(
    sources: Mapping[str, ReviewState], reviewer: str, issued: bytes,
    files: Sequence[bytes], updates: Sequence[bytes], *,
    manifests: Mapping[str, Sequence[bytes]] | None = None,
) -> AssignmentUpdateReview:
    """Identify all conflicting answers without merging fields or replacing any response."""
    if not files or not updates:
        raise ValueError("Supply both the earlier returns and the updated working copy.")
    prior = assignment_progress(sources, reviewer, issued, files)
    revised = assignment_progress(sources, reviewer, issued, updates)
    invalid = {"Changed plan", "Repeated", "Unrequested"}
    for row in (*prior.checks, *revised.checks):
        if row.response in invalid:
            raise ValueError(
                f"{row.review_id} · {row.criterion_id} · {row.response}. Inspect separately."
            )
    earlier = [read_sheet(raw) for raw in files]
    later = [read_sheet(raw) for raw in updates]

    def observation(sheets: list[VerificationSheet], row: TrackedCheck) -> ObservationDraft | None:
        if not row.files:
            return None
        number, = row.files
        return next(c.observation for c in sheets[number - 1].checks
                    if c.criterion_id == row.criterion_id)

    selected = {}
    checks = []
    conflicts = []
    excluded = 0
    for old, new in zip(prior.checks, revised.checks, strict=True):
        key = old.review_id, old.criterion_id
        if key != (new.review_id, new.criterion_id):
            raise ValueError("Check the original assignment and the selected responses.")
        if not old.files and not new.files:
            continue
        if old.current not in {"Open", "Restore CI inputs"}:
            if new.files or old.current not in {"Review closed", "No longer open"}:
                raise ValueError(f"{key[0]} · {key[1]} is closed or changed. Inspect separately.")
            excluded += 1
            continue
        before = observation(earlier, old)
        after = observation(later, new)
        added, changed, cleared = [], [], []
        if after is not None:
            for name, value in after.model_dump().items():
                original = getattr(before, name) if before else ""
                if original.strip() and value != original:
                    (changed if value.strip() else cleared).append(name)
                if value.strip() and not original.strip():
                    added.append(name)
        complete = old.response == "Observation supplied"
        retained = False
        if before and after and (complete or changed or cleared):
            conflicts.append(ResponseConflict(
                review_id=key[0], criterion_id=key[1],
                earlier_file=old.files[0], updated_file=new.files[0], earlier_complete=complete,
                changed_fields=tuple(changed), cleared_fields=tuple(cleared),
                set_aside_fields=tuple(added), earlier=before, updated=after,
            ))
            retained = True
            added = []
        chosen = after if added or before is None else before
        if chosen is None:
            raise ValueError("Choose a response for this assignment.")
        selected[key] = chosen
        checks.append(UpdatedCheck(
            review_id=key[0], criterion_id=key[1],
            earlier_file=old.files[0] if old.files else None,
            updated_file=new.files[0] if new.files else None,
            source="Updated" if chosen is after else "Earlier",
            added_fields=tuple(added), missing_fields=chosen.missing(),
            retained_after_conflict=retained,
        ))
    if not checks:
        raise ValueError("No newly filled fields on these open checks.")
    plan = _original_plan(sources, reviewer, issued, files, prior, list(selected), manifests)
    sheets = []
    for entry in plan.sheets:
        sheet = entry.sheet
        for index, check in enumerate(sheet.checks):
            sheet = sheet.with_observation(index, selected[entry.review_id, check.criterion_id])
        sheets.append(sheet)
    workbook = WorksheetArchive(sheets=tuple(sheets))
    pin = sha256(b"assignment-update-v1\0" + bytes.fromhex(plan.preview_sha256))
    for raw in updates:
        pin.update(sha256(raw).digest())
    pin.update(workbook.return_zip())
    return AssignmentUpdateReview(
        preview_sha256=sha256(b"return-conflicts-v1\0" + pin.digest()).hexdigest(),
        conflicts=tuple(conflicts), independent_additions=sum(bool(c.added_fields) for c in checks),
        candidate=AssignmentUpdate(
            checks=tuple(checks), preview_sha256=pin.hexdigest(), workbook=workbook,
            excluded_closed=excluded,
        ),
    )
