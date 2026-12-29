"""Find the exact original inputs cited by final decisions across saved revisions."""

from collections import defaultdict
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.reporting.ci_comparison import note_result_warnings
from scopeproof_core.reporting.ci_snapshot import build_ci_status_snapshot
from scopeproof_core.resolution_events import acceptance_order_notes
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import (
    MAX_CI_CONTINUATION_BYTES,
    load_ci_continuation,
    parse_ci_continuation,
)
from scopeproof_core.reviews.ci_note import NoteReference, final_decision_label
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, load_ci_status_manifest
from scopeproof_core.reviews.historical_analysis import Fingerprint
from scopeproof_core.reviews.lifecycle import ResolutionEventStatus, resolution_event_statuses
from scopeproof_core.schemas.models import (
    LocalReviewId,
    ReviewBundle,
    ReviewState,
    normalized_criteria_sha256,
)
from scopeproof_core.storage.json_store import JsonReviewStore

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


class DecisionInputs(_Row):
    format: Literal["scopeproof-decision-inputs-v1"] = "scopeproof-decision-inputs-v1"
    guidance: Literal[_GUIDANCE] = _GUIDANCE
    review_id: LocalReviewId
    state_fingerprint: Fingerprint
    file_count: int = Field(gt=0, le=MAX_DECISION_FILES)
    events: tuple[DecisionLocation, ...]
    unreadable: tuple[_File, ...]
    unreferenced: tuple[_File, ...]

    def export(self) -> str:
        raw = self.model_dump_json() + "\n"
        if len(raw.encode()) > MAX_CI_STATUS_BYTES:
            raise ValueError("Decision input listing exceeds 1 MiB. Inspect events individually.")
        return raw


class _Files:
    """Never extract a saved comparison for use outside its own revision and input order."""

    def __init__(self, files: tuple[bytes, ...], analyses: dict[int, ReviewBundle]):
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
                except ValueError:
                    self.unreadable.append(n)
            else:
                self.manifests[sha256(raw).hexdigest()].append(n)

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


def locate_decision_inputs(state: ReviewState, files: tuple[bytes, ...]) -> DecisionInputs:
    if not 1 <= len(files) <= MAX_DECISION_FILES or any(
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
    index = _Files(files, analyses)
    order = acceptance_order_notes(state.resolution_events)
    statuses = resolution_event_statuses(state.resolution_events, current)
    rows = []
    prior = {}
    for n, event in enumerate(state.resolution_events, 1):
        if event.criterion_id is not None:
            continue
        revision = event.criteria_revision_number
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
        rows.append(DecisionLocation(
            event_number=n, revision=revision, history_position=retained.get(revision),
            status=statuses[n - 1], action=final_decision_label(event, prior.get(revision)),
            order_notice=order.get(n), **data,
        ))
        prior[revision] = event
    return DecisionInputs(
        review_id=state.review.review_id,
        state_fingerprint=JsonReviewStore.state_fingerprint(state),
        file_count=len(files), events=tuple(rows), unreadable=tuple(index.unreadable),
        unreferenced=tuple(n for n in range(1, len(files) + 1)
                           if n not in index.used and n not in index.unreadable),
    )
