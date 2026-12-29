"""Find the exact original inputs cited by final decisions across saved revisions."""

import re
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.reporting.ci_comparison import note_result_warnings
from scopeproof_core.reporting.ci_snapshot import CIStatusSnapshot, build_ci_status_snapshot
from scopeproof_core.resolution_events import acceptance_order_notes
from scopeproof_core.reviews.ci_comparison import CIStatusComparison, compare_ci_status
from scopeproof_core.reviews.ci_continuation import (
    MAX_CI_CONTINUATION_BYTES,
    load_ci_continuation,
    parse_ci_continuation,
)
from scopeproof_core.reviews.ci_note import NoteReference, final_decision_label
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, load_ci_status_manifest
from scopeproof_core.reviews.criteria_comparison import changed_criterion_fields
from scopeproof_core.reviews.historical_analysis import Fingerprint
from scopeproof_core.reviews.lifecycle import ResolutionEventStatus, resolution_event_statuses
from scopeproof_core.reviews.requirement_links import Observation, observations_by_test
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    HumanDecision,
    LocalReviewId,
    ReviewBundle,
    ReviewState,
    normalized_criteria_sha256,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.rule_pairs import RuleSearch

MAX_DECISION_FILES = 10
_File = Annotated[int, Field(ge=1, le=MAX_DECISION_FILES)]
_Result = Literal[
    "located", "mapping_sources_required", "missing_inputs", "invalid_reports",
    "context_mismatch", "no_analysis", "no_reference", "edited_reference",
]
_GUIDANCE = (
    "File positions start at 1 in the supplied order. Original manifests and saved pairs are "
    "listed separately. Located means the cited inputs fit that revision. Editable notes and "
    "file matches cannot prove execution, the checkout at decision time or current acceptance."
)


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class InputLocation(_Row):
    role: Literal["previous", "current", "supplied"]
    files: tuple[_File, ...]


class ReportPositions(_Row):
    role: Literal["previous", "current", "supplied"]
    tests: tuple[Observation, ...] = Field(max_length=512)
    disputed: tuple[Annotated[int, Field(ge=1, le=512)], ...]


class RequirementAtDecision(_Row):
    criterion_id: str = Field(pattern=r"^AC-[0-9]{2,}$")
    recorded_at: datetime
    head: Annotated[str, Field(pattern=EXACT_HEAD_PATTERN)] | None
    definition: Literal[
        "unavailable", "absent_in_revision", "active_revision", "current_unconfirmed",
        "removed", "changed", "same_fields",
    ]
    changed_fields: tuple[str, ...]
    decision_event: Annotated[int, Field(gt=0)] | None
    decision: HumanDecision | None
    reports: tuple[ReportPositions, ...] = Field(max_length=2)
    guidance: str = (
        "Saved order within this revision. The analysis head is not proof of the tested "
        "checkout. Test positions restart in each file. A reused ID can mean something else."
    )


def _positions(
    source: CIStatusComparison | CIStatusSnapshot, cid: str,
) -> tuple[ReportPositions, ...]:
    if isinstance(source, CIStatusComparison):
        reports = (("previous", source.previous_snapshot), ("current", source.current_snapshot))
        conflicts = {item.test_id for item in source.conflicting_observations()}
    else:
        reports = (("supplied", source),)
        conflicts = set()
    result = []
    for role, snapshot in reports:
        names = snapshot.manifest.expected_tests.get(cid, ())
        tests = observations_by_test(snapshot, set(names))
        result.append(ReportPositions(
            role=role, tests=tuple(
                tests[name].model_copy(update={"status": "conflict"}) if name in conflicts
                else tests[name] for name in names
            ),
            disputed=tuple(
                n for n, name in enumerate(names, 1)
                if name in conflicts or tests[name].status == "conflict"
            ),
        ))
    return tuple(result)


class PreviousCheck(_Row):
    revision: int = Field(ge=0)
    criterion_id: str = Field(pattern=r"^AC-[0-9]{2,}$")
    changed_fields: tuple[str, ...]
    selected: bool = False

    def label(self) -> str:
        wording = "Different wording" if "text" in self.changed_fields else "Same wording"
        return f"Revision {self.revision} · {self.criterion_id} · {wording}"


class DecisionLocation(_Row):
    event_number: int = Field(gt=0)
    revision: int = Field(ge=0)
    history_position: Annotated[int, Field(gt=0)] | None
    status: ResolutionEventStatus
    action: Literal["acceptance", "revocation", "final acceptance flag set to false"]
    order_notice: str | None
    lookup: _Result
    inputs: tuple[InputLocation, ...] = ()
    comparisons: tuple[_File, ...] = ()
    warnings: tuple[str, ...] = ()
    trace: RequirementAtDecision | None = Field(default=None, exclude_if=lambda v: v is None)
    compared: RequirementAtDecision | None = Field(default=None, exclude_if=lambda v: v is None)


class DecisionInputs(_Row):
    format: Literal[
        "scopeproof-decision-inputs-v1", "scopeproof-decision-inputs-v2",
        "scopeproof-decision-inputs-v3",
    ]
    previous_checks: tuple[PreviousCheck, ...] | None = Field(
        default=None, exclude_if=lambda v: v is None,
    )
    guidance: Literal[_GUIDANCE] = _GUIDANCE
    review_id: LocalReviewId
    state_fingerprint: Fingerprint
    file_count: int = Field(ge=0, le=MAX_DECISION_FILES)
    events: tuple[DecisionLocation, ...]
    unreadable: tuple[_File, ...]
    unreferenced: tuple[_File, ...]

    @model_validator(mode="after")
    def _trace_scope(self) -> "DecisionInputs":
        traced = self.format != "scopeproof-decision-inputs-v1"
        comparing = self.format == "scopeproof-decision-inputs-v3"
        if not self.file_count and (
            not comparing or self.unreadable or self.unreferenced
            or any(
                e.lookup in {"located", "mapping_sources_required", "invalid_reports"}
                or e.comparisons or e.warnings or any(i.files for i in e.inputs)
                for e in self.events
            )
        ):
            raise ValueError("An index without files cannot establish any report results.")
        if comparing != (self.previous_checks is not None):
            raise ValueError("Earlier ID choices require the comparison index.")
        if any((event.trace is not None) != traced for event in self.events):
            raise ValueError("Keep the selected trace on every event in this index.")
        if len({e.trace.criterion_id for e in self.events if e.trace}) > 1:
            raise ValueError("Choose one requirement ID across all events.")
        selected = {}
        options = set()
        retained = {e.revision for e in self.events if e.history_position is not None}
        for item in self.previous_checks or ():
            key = item.revision, item.criterion_id
            if (
                key in options or item.revision not in retained
                or "criterion_id" not in item.changed_fields
                or item.criterion_id == self.events[0].trace.criterion_id
            ):
                raise ValueError("Choose a distinct check from a retained revision.")
            options.add(key)
            if item.selected:
                if item.revision in selected:
                    raise ValueError("Choose at most one other ID per revision.")
                selected[item.revision] = item
        for event in self.events:
            expected = selected.get(event.revision)
            other = event.compared
            if bool(expected) != bool(other) or (other and (
                other.criterion_id != expected.criterion_id
                or other.changed_fields != expected.changed_fields
                or other.definition != "changed" or other.head != event.trace.head
                or other.recorded_at != event.trace.recorded_at
                or (other.decision_event and other.decision_event >= event.event_number)
            )):
                raise ValueError("Keep each chosen comparison on its own historical events.")
            if event.lookup != "located" and any(
                trace and trace.reports for trace in (event.trace, other)
            ):
                raise ValueError("Report positions require complete cited inputs.")
        return self

    def export(self) -> str:
        # The same large report may be cited repeatedly. Bound expansion before joining.
        if self.format != "scopeproof-decision-inputs-v1":
            remaining = MAX_CI_STATUS_BYTES
            for event in self.events:
                remaining -= len(event.model_dump_json().encode())
                if remaining < 0:
                    raise ValueError("Trace exceeds 1 MiB. Inspect decisions separately.")
        raw = self.model_dump_json() + "\n"
        if len(raw.encode()) > MAX_CI_STATUS_BYTES:
            raise ValueError("Decision input listing exceeds 1 MiB. Inspect events individually.")
        return raw


class _Files:
    """Never extract a saved comparison for use outside its own revision and input order."""

    def __init__(
        self, files: tuple[bytes, ...], analyses: dict[int, ReviewBundle], cid: str | None,
        selected: dict[int, str],
    ):
        self.cid = cid
        self.selected = selected
        self.positions = {}
        self.manifests = defaultdict(list)
        self.comparisons = defaultdict(list)
        self.unreadable = []
        self.used = set()
        self.warnings = {}
        self.files = files
        for n, raw in enumerate(files, 1):
            try:
                load_ci_status_manifest(raw)
            except ValueError:
                try:
                    revision = parse_ci_continuation(raw).review.criteria_revision_number
                    if revision not in analyses:
                        raise ValueError
                    pair = load_ci_continuation(analyses[revision], raw)
                    key = revision, (pair.previous_sha256, pair.current_sha256)
                    self.comparisons[key].append(n)
                    self.warnings[key] = note_result_warnings(pair)
                    self._index_positions(key, pair)
                except ValueError:
                    self.unreadable.append(n)
            else:
                self.manifests[sha256(raw).hexdigest()].append(n)

    def _index_positions(
        self, key: tuple, source: CIStatusComparison | CIStatusSnapshot,
    ) -> None:
        for cid in (self.cid, self.selected.get(key[0])):
            if cid:
                self.positions[key, cid] = _positions(source, cid)

    def locate(self, ref: NoteReference, bundle: ReviewBundle) -> dict:
        key = ref.revision, ref.inputs
        roles = ("previous", "current") if len(ref.inputs) == 2 else ("supplied",)
        inputs = tuple(
            InputLocation(role=role, files=tuple(self.manifests.get(digest, ())))
            for role, digest in zip(roles, ref.inputs, strict=True)
        )
        pairs = tuple(self.comparisons.get(key, ()))
        self.used.update(pairs)
        for item in inputs:
            self.used.update(item.files)
        result = {"inputs": inputs, "comparisons": pairs}
        if key not in self.warnings:
            if not all(item.files for item in inputs):
                return dict(result, lookup="missing_inputs")
            reports = [self.files[item.files[0] - 1] for item in inputs]
            try:
                if len(reports) == 2:
                    source = compare_ci_status(bundle, *reports)
                else:
                    source = build_ci_status_snapshot(
                        bundle, load_ci_status_manifest(reports[0]),
                        manifest_payload=reports[0], source="local-file",
                    )
                self.warnings[key] = note_result_warnings(source)
                self._index_positions(key, source)
            except ValueError:
                self.warnings[key] = None
        if self.warnings[key] is None:
            return dict(result, lookup="invalid_reports")
        notices = self.warnings[key]
        if len(ref.inputs) == 2 and ref.inputs[0] == ref.inputs[1]:
            notices += ("Both roles cite identical bytes. Check the original comparison.",)
        return dict(
            result, lookup="mapping_sources_required" if ref.links_sha256 else "located",
            warnings=notices,
        )


def traceable_ids(state: ReviewState) -> tuple[str, ...]:
    bundles = ([state.bundle] if state.bundle else []) + list(reversed(state.analysis_history))
    return tuple(dict.fromkeys(
        c.criterion_id for bundle in bundles
        if bundle.review.can_analyze and bundle.criteria_revision_number != "unknown"
        for c in bundle.criteria
    ))


def earlier_checks(state: ReviewState, cid: str) -> tuple[PreviousCheck, ...]:
    """List leads only. Never infer continuity from a reused ID or matching wording."""
    anchor = next((c for c in state.criteria_revision.criteria if c.criterion_id == cid), None)
    if not (anchor and state.criteria_revision.confirmed and state.bundle
            and state.bundle.review.can_analyze):
        return ()
    revisions = {e.criteria_revision_number for e in state.resolution_events
                 if e.criterion_id is None}
    rows = [
        PreviousCheck(
            revision=b.criteria_revision_number, criterion_id=c.criterion_id,
            changed_fields=tuple(changed_criterion_fields(c, anchor)),
        )
        for b in state.analysis_history
        if b.review.can_analyze and b.review.review_id == state.review.review_id
        and b.criteria_revision_number != "unknown" and b.criteria_revision_number in revisions
        and b.criteria_revision_number != state.criteria_revision.number
        for c in b.criteria if c.criterion_id != cid
    ]
    return tuple(sorted(rows, key=lambda r: ("text" in r.changed_fields, -r.revision)))


def earlier_wording(
    state: ReviewState, cid: str, revision: int, reviewer: str,
) -> RuleSearch:
    """Offer sentence pointers without providing decisions or CI to the assistant."""
    if revision not in {row.revision for row in earlier_checks(state, cid)}:
        raise ValueError("Choose an earlier revision from the available comparison options.")
    prior = next(
        b for b in state.analysis_history if b.criteria_revision_number == revision
        and b.review.review_id == state.review.review_id and b.review.can_analyze
    )
    anchor = next(c for c in state.criteria_revision.criteria if c.criterion_id == cid)
    return RuleSearch.for_build(
        anchor.text, {c.criterion_id: c.text for c in prior.criteria},
        selection=f"decision-history:{JsonReviewStore.state_fingerprint(state)}:{cid}",
        other=str(revision), reviewer=reviewer,
    )


def _trace(
    state: ReviewState, cid: str, n: int, bundle: ReviewBundle | None, previous: int | None,
    reports: tuple[ReportPositions, ...], *, anchor: str,
) -> RequirementAtDecision:
    final = state.resolution_events[n - 1]
    changes = ()
    current = next(
        (c for c in state.criteria_revision.criteria if c.criterion_id == anchor), None,
    )
    if bundle is None:
        definition = "unavailable"
    elif not (earlier := next((c for c in bundle.criteria if c.criterion_id == cid), None)):
        definition = "absent_in_revision"
    elif final.criteria_revision_number == state.criteria_revision.number:
        definition = "active_revision"
    elif not state.criteria_revision.confirmed:
        definition = "current_unconfirmed"
    elif current is None:
        definition = "removed"
    else:
        changes = tuple(changed_criterion_fields(earlier, current))
        definition = "changed" if changes else "same_fields"
    return RequirementAtDecision(
        criterion_id=cid, recorded_at=final.timestamp,
        head=bundle.review.head_sha if (
            bundle and re.fullmatch(EXACT_HEAD_PATTERN, bundle.review.head_sha)
        ) else None,
        definition=definition, changed_fields=changes,
        decision_event=previous,
        decision=state.resolution_events[previous - 1].decision if previous else None,
        reports=() if definition in ("unavailable", "absent_in_revision") else reports,
    )


def locate_decision_inputs(
    state: ReviewState, files: tuple[bytes, ...], *, criterion_id: str | None = None,
    previous_options: bool = False, revision_checks: tuple[tuple[int, str], ...] = (),
) -> DecisionInputs:
    if not files:
        if not criterion_id:
            raise ValueError("Select a current criterion to trace a decision without CI files.")
        previous_options = True
    if len(files) > MAX_DECISION_FILES or any(
        len(raw) > MAX_CI_CONTINUATION_BYTES for raw in files
    ):
        raise ValueError("Choose up to ten original CI manifests or saved comparisons.")
    state = validated_review_state(state)
    current = state.criteria_revision.number
    retained = {
        bundle.criteria_revision_number: n for n, bundle in enumerate(state.analysis_history, 1)
        if bundle.criteria_revision_number != "unknown" and bundle.review.can_analyze
        and bundle.review.review_id == state.review.review_id
    }
    analyses = {rev: state.analysis_history[n - 1] for rev, n in retained.items()}
    if state.bundle and state.criteria_revision.confirmed and state.bundle.review.can_analyze:
        analyses[current] = state.bundle
    if criterion_id is not None and criterion_id not in traceable_ids(state):
        raise ValueError("Choose an ID from a confirmed current or retained analysis.")
    choices = None
    selected = dict(revision_checks)
    if previous_options or revision_checks:
        if current not in analyses or criterion_id not in {
            c.criterion_id for c in state.criteria_revision.criteria
        }:
            raise ValueError("Choose a criterion from the confirmed current analysis.")
        candidates = earlier_checks(state, criterion_id)
        if len(selected) != len(revision_checks) or not set(revision_checks) <= {
            (r.revision, r.criterion_id) for r in candidates
        }:
            raise ValueError("Choose one different ID per retained revision with a final event.")
        choices = tuple(r.model_copy(update={
            "selected": selected.get(r.revision) == r.criterion_id,
        }) for r in candidates)
    index = _Files(files, analyses, criterion_id, selected)
    decisions = {}
    order = acceptance_order_notes(state.resolution_events)
    statuses = resolution_event_statuses(state.resolution_events, current)
    rows = []
    prior = {}
    for n, event in enumerate(state.resolution_events, 1):
        revision = event.criteria_revision_number
        if event.criterion_id is not None:
            if event.criterion_id in (criterion_id, selected.get(revision)):
                decisions[revision, event.criterion_id] = n
            continue
        bundle = analyses.get(revision)
        ref = NoteReference.from_comment(event.comment)
        if ref is None:
            edited = NoteReference.has_marker(event.comment)
            data = {"lookup": "edited_reference" if edited else "no_reference"}
        elif bundle is None or bundle.criteria_revision_number != revision:
            data = {"lookup": "no_analysis"}
        elif ref.review_differences(
            bundle.review.head_sha, revision, normalized_criteria_sha256(bundle.criteria),
        ):
            data = {"lookup": "context_mismatch"}
        else:
            data = index.locate(ref, bundle)
        if criterion_id:
            for name, cid in (("trace", criterion_id), ("compared", selected.get(revision))):
                if cid:
                    positions = ()
                    if ref and data["lookup"] == "located":
                        positions = index.positions[(revision, ref.inputs), cid]
                    data[name] = _trace(
                        state, cid, n, bundle, decisions.get((revision, cid)), positions,
                        anchor=criterion_id,
                    )
        rows.append(DecisionLocation(
            event_number=n, revision=revision, history_position=retained.get(revision),
            status=statuses[n - 1], action=final_decision_label(event, prior.get(revision)),
            order_notice=order.get(n), **data,
        ))
        prior[revision] = event
    return DecisionInputs(
        format=(
            "scopeproof-decision-inputs-v3" if choices is not None
            else "scopeproof-decision-inputs-v2" if criterion_id
            else "scopeproof-decision-inputs-v1"
        ),
        previous_checks=choices,
        review_id=state.review.review_id,
        state_fingerprint=JsonReviewStore.state_fingerprint(state),
        file_count=len(files), events=tuple(rows), unreadable=tuple(index.unreadable),
        unreferenced=tuple(n for n in range(1, len(files) + 1)
                           if n not in index.used and n not in index.unreadable),
    )
