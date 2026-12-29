"""Compare editable CI fingerprints without treating a note as verified evidence."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.resolution_events import acceptance_order_notes
from scopeproof_core.schemas.models import (
    EXACT_HEAD_PATTERN,
    ResolutionEvent,
    ReviewBundle,
    ReviewState,
    normalized_criteria_sha256,
)

if TYPE_CHECKING:
    from scopeproof_core.reviews.history_catalog import DecisionHistoryEntry

_HEADER = "Historical CI inputs · criteria revision "
_LINKS = "Changed links SHA-256 · "
# Only recognize generated labels at the start of a line. Reviewers may
# mention these fields in prose without citing a second report.
_FINGERPRINT_FIELD = re.compile(
    rf"^[ \t]*(?:{re.escape(_HEADER.rstrip())}(?=[ \t]|\r?$)|"
    r"(?:Reviewed commit|"
    r"(?:Criteria|Changed links|(?:Previous|Current|Supplied) input) SHA-256) ·)",
    re.MULTILINE,
)
_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class NoteReference(BaseModel):
    """Only allow commit, revision and input identities into an editable reviewer note."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    head: str = Field(pattern=EXACT_HEAD_PATTERN)
    revision: int = Field(gt=0)
    criteria: _Digest
    inputs: tuple[_Digest, ...] = Field(min_length=1, max_length=2)
    links_sha256: _Digest | None = None

    def inputs_to_locate(self) -> str:
        """Describe what to retrieve without revealing hashes or asserting a match."""
        if len(self.inputs) == 1:
            message = "One original manifest."
        else:
            message = "Previous and current manifests in order, or their saved comparison."
            if self.inputs[0] == self.inputs[1]:
                message += " Both positions cite the same fingerprint."
        if self.links_sha256:
            message += " Also locate the reports or mapping template for changed test links."
        return message

    def text(self) -> str:
        labels = ("Previous", "Current") if len(self.inputs) == 2 else ("Supplied",)
        return "\n".join((
            f"{_HEADER}{self.revision}",
            f"Reviewed commit · {self.head}",
            f"Criteria SHA-256 · {self.criteria}",
            *(f"{label} input SHA-256 · {digest}"
              for label, digest in zip(labels, self.inputs, strict=True)),
            *((_LINKS + self.links_sha256,) if self.links_sha256 else ()),
        ))

    @classmethod
    def for_inputs(
        cls, bundle: ReviewBundle, inputs: tuple[str, ...], *, links_sha256: str | None = None,
    ) -> NoteReference:
        return cls(
            head=bundle.review.head_sha, revision=bundle.criteria_revision_number,
            criteria=normalized_criteria_sha256(bundle.criteria), inputs=inputs,
            links_sha256=links_sha256,
        )

    @staticmethod
    def has_marker(comment: str) -> bool:
        """An edited or repeated paragraph can be recognizable without being valid."""
        return _HEADER in comment or _LINKS in comment or bool(_FINGERPRINT_FIELD.search(comment))

    @classmethod
    def from_comment(cls, comment: str) -> NoteReference | None:
        """Recognize only a single complete paragraph in the original insertion format."""
        if comment.count(_HEADER) != 1:
            return None
        paragraphs = re.split(r"\n{2,}", comment.replace("\r\n", "\n"))
        block = next((p for p in paragraphs if p.startswith(_HEADER)), "")
        if any(_FINGERPRINT_FIELD.search(p) for p in paragraphs if p != block):
            return None
        lines = block.split("\n")
        links = None
        if lines[-1].startswith(_LINKS):
            links = lines.pop().removeprefix(_LINKS)
        if len(lines) not in (4, 5) or comment.count(_LINKS) != int(links is not None):
            return None
        try:
            ref = cls(
                revision=int(lines[0].removeprefix(_HEADER)), links_sha256=links,
                head=lines[1].rpartition(" · ")[2], criteria=lines[2].rpartition(" · ")[2],
                inputs=tuple(line.rpartition(" · ")[2] for line in lines[3:]),
            )
        except ValueError:
            return None
        return ref if block == ref.text() else None

    def review_differences(
        self, head: str, revision: int | str | None, criteria: str,
    ) -> tuple[str, ...]:
        """Compare the known review fields even when the CI files are absent."""
        return tuple(
            label for label, old, new in (
                ("reviewed commit", self.head, head),
                ("criteria revision", self.revision, revision),
                ("criteria fingerprint", self.criteria, criteria),
            ) if old != new
        )

    def differences(self, attached: NoteReference) -> tuple[str, ...]:
        changes = list(self.review_differences(attached.head, attached.revision, attached.criteria))
        if len(self.inputs) != len(attached.inputs):
            changes.append(f"input count ({len(self.inputs)} → {len(attached.inputs)})")
        elif len(self.inputs) == 1:
            if self.inputs != attached.inputs:
                changes.append("supplied input")
        else:
            if self.inputs[0] != attached.inputs[0]:
                changes.append("previous input")
            if self.inputs[1] != attached.inputs[1]:
                changes.append("current input")
        if self.links_sha256 != attached.links_sha256:
            changes.append("test link fingerprint")
        return tuple(changes)


def _input_change(before: tuple[str, ...], after: tuple[str, ...]) -> tuple[str, str]:
    """Describe file roles independently of the outcomes. Keep upload advice out of history."""
    if before == after:
        return "", ""
    if len(before) == len(after) == 2:
        if after[0] == after[1]:
            common = "both inputs have the same file fingerprint"
            if after[0] == before[0]:
                return f"{common} as the first cited report", "Replace the current file."
            if after[0] == before[1]:
                return f"{common} as the second cited report", "Replace the previous file."
            return f"{common}, matching neither earlier input", "Check both original files."
        if before == after[::-1]:
            return "previous and current inputs switched places", "Check the order of both reports."
        if before[1] == after[0] and before[0] != after[0]:
            return "earlier current input is now the baseline", ""
    elif len(before) == 2:
        if before[0] == before[1] == after[0]:
            return "the single file matches both reports in the pair", ""
        if after[0] == before[0]:
            return (
                "the single file matches the previous report in the pair",
                "Use this file as the previous report and attach the current one.",
            )
        if after[0] == before[1]:
            return (
                "the single file matches the current report in the pair",
                "Add the previous report.",
            )
        return "the single file matches neither report in the pair", ""
    elif len(after) == 2:
        if after[0] == after[1] == before[0]:
            return "both inputs match the earlier single input", ""
        if before[0] not in after:
            return "neither input matches the earlier single input", ""
        role = "previous" if after[0] == before[0] else "current"
        return f"the {role} input matches the earlier single input", ""
    return "", ""


def describe_note_changes(previous: str, current: str) -> str:
    """Describe the identifiers written in two notes without reconstructing test results."""
    before = NoteReference.from_comment(previous)
    after = NoteReference.from_comment(current)
    if not before or not after:
        return ""
    changes = before.differences(after)
    if not changes:
        return "Unchanged"
    summary = "Changed · " + ", ".join(changes)
    roles, _ = _input_change(before.inputs, after.inputs)
    return f"{summary} · {roles}" if roles else summary


_DRAFT_ID = re.compile(r"(?<![\w-])AC-[0-9]{2,}(?![\w-])", re.IGNORECASE)
_CANDIDATE_ID = re.compile(r"(?<![\w-])EV-AC-[0-9]{2,}-[0-9]{2,}(?![\w-])", re.IGNORECASE)


def note_without_urls(note: str) -> str:
    """Ignore pasted web addresses when scanning IDs. Retain visible Markdown link labels."""
    return re.sub(r"\bhttps?://[^\s<>]+", " ", note, flags=re.IGNORECASE)


def requirement_mentions(note: str) -> tuple[str, ...]:
    """Read whole requirement IDs in first-mention order, excluding candidate IDs."""
    mentions = _DRAFT_ID.findall(note_without_urls(note))
    return tuple(dict.fromkeys(match.upper() for match in mentions))


def candidate_mentions(note: str) -> tuple[str, ...]:
    """Recognize whole generated identifiers. Preserve exact spelling for lookup."""
    return tuple(dict.fromkeys(_CANDIDATE_ID.findall(note_without_urls(note))))


class DraftRequirements(BaseModel, frozen=True, extra="forbid"):
    """An ID mention does not resolve a recheck or establish a rationale."""

    outside_revision: tuple[str, ...] = ()
    unnamed_rechecks: tuple[str, ...] = ()
    candidate_ids: tuple[str, ...] = ()
    missing_candidates: tuple[str, ...] = ()


def check_draft_requirements(
    bundle: ReviewBundle, draft: str, rechecks: tuple[str, ...],
) -> DraftRequirements:
    """Check the submitted text against current IDs without retaining it."""
    text = draft.strip().replace("\r\n", "\n")
    if not bundle.review.can_analyze or not text:
        return DraftRequirements()
    reference = NoteReference.from_comment(text)
    if reference and reference.text() == text:
        return DraftRequirements()
    mentioned = requirement_mentions(text)
    current = {c.criterion_id for c in bundle.criteria}
    candidates = candidate_mentions(text)
    cited = {
        eid for finding in bundle.findings for eid in finding.evidence_ids
    } if candidates else set()
    return DraftRequirements(
        candidate_ids=tuple(eid for eid in candidates if eid in cited),
        missing_candidates=tuple(eid for eid in candidates if eid not in cited),
        outside_revision=tuple(cid for cid in mentioned if cid not in current),
        unnamed_rechecks=tuple(
            cid for cid in dict.fromkeys(rechecks) if cid in current and cid not in mentioned
        ),
    )


class NoteCheck(BaseModel):
    """Only compare identifiers. No decision text, supplied outcomes or authority travel here."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    status: Literal["match", "different", "unavailable"]
    message: str

    def with_order(self, note: str | None) -> NoteCheck:
        """A later criterion decision changes neither the fingerprints nor their match."""
        if not note:
            return self
        return NoteCheck(status=self.status, message=f"{self.message} {note}")


def compare_latest_note(
    state: ReviewState, inputs: tuple[str, ...], *, covers_commit: bool,
) -> str:
    """Keep optional workbench feedback quiet when there is no comparable note."""
    check = check_decision_note(state, inputs, covers_commit=covers_commit)
    return "" if check.status == "unavailable" else check.message


def final_decision_positions(state: ReviewState) -> tuple[int, ...]:
    """One-based positions from resolution history, latest first, within this revision."""
    if not state.bundle:
        return ()
    return _positions_for_revision(state, state.bundle.criteria_revision_number)


def _positions_for_revision(state: ReviewState, revision: int) -> tuple[int, ...]:
    return tuple(
        index + 1 for index in reversed(range(len(state.resolution_events)))
        if (event := state.resolution_events[index]).criterion_id is None
        and event.criteria_revision_number == revision
    )


def final_decision_label(
    event: ResolutionEvent | DecisionHistoryEntry,
    previous: ResolutionEvent | DecisionHistoryEntry | None,
) -> str:
    """Only the preceding final acceptance in this revision can be revoked."""
    if event.final_acceptance:
        return "acceptance"
    if (
        previous is not None and previous.criterion_id is None
        and previous.criteria_revision_number == event.criteria_revision_number
        and previous.final_acceptance
    ):
        return "revocation"
    return "final acceptance flag set to false"


def final_decision_labels(state: ReviewState) -> dict[int, str]:
    """Present active-revision final decisions latest first."""
    if not state.bundle:
        return {}
    return revision_decision_labels(state, state.bundle.criteria_revision_number)


def revision_decision_labels(state: ReviewState, revision: int) -> dict[int, str]:
    """Keep recorded order and distinguish standalone flags in this revision only."""
    positions = _positions_for_revision(state, revision)
    labels = {}
    for index, position in enumerate(positions):
        previous = (
            state.resolution_events[positions[index + 1] - 1]
            if index + 1 < len(positions) else None
        )
        labels[position] = final_decision_label(state.resolution_events[position - 1], previous)
    return labels


def retained_ci_analysis(
    state: ReviewState, history_position: int, decision_event: int,
) -> ReviewBundle:
    """Select only a confirmed historical analysis owning the named final event."""
    if (
        type(history_position) is not int
        or not 1 <= history_position <= len(state.analysis_history)
    ):
        raise ValueError("Choose a retained analysis from decision-history.")
    bundle = state.analysis_history[history_position - 1]
    revision = bundle.criteria_revision_number
    if (
        revision == "unknown" or not bundle.review.can_analyze
        or bundle.review.review_id != state.review.review_id
    ):
        raise ValueError("A known, confirmed retained revision of this review is required.")
    if (
        type(decision_event) is not int or not 1 <= decision_event <= len(state.resolution_events)
        or (event := state.resolution_events[decision_event - 1]).criterion_id is not None
        or event.criteria_revision_number != revision
    ):
        raise ValueError("Choose a final decision event belonging to the retained revision.")
    return bundle


def check_retained_decision_note(
    state: ReviewState, inputs: tuple[str, ...], *, history_position: int, decision_event: int,
    links_sha256: str | None = None,
) -> NoteCheck:
    """Compare already validated exact-commit CI inputs against one retained decision."""
    bundle = retained_ci_analysis(state, history_position, decision_event)
    event = state.resolution_events[decision_event - 1]
    labels = revision_decision_labels(state, event.criteria_revision_number)
    check = _check_event(
        event, decision_event, NoteReference.for_inputs(bundle, inputs, links_sha256=links_sha256),
        outcome=labels[decision_event], latest=decision_event == next(iter(labels)),
        covers_commit=True,
    ).with_order(acceptance_order_notes(state.resolution_events).get(decision_event))
    return NoteCheck(
        status=check.status,
        message=(
            f"Historical only · Retained analysis {history_position} · "
            f"revision {event.criteria_revision_number} · Event {decision_event}. "
            "The decision-time checkout is unknown. This cannot establish current acceptance. "
            + check.message
        ),
    )


def check_decision_note(
    state: ReviewState, inputs: tuple[str, ...], *, covers_commit: bool,
    decision_event: int | None = None, links_sha256: str | None = None,
) -> NoteCheck:
    """Use the latest final decision unless an earlier event was explicitly chosen."""
    bundle = state.bundle
    if not bundle or not inputs:
        return NoteCheck(status="unavailable", message="An active review and inputs are required.")
    labels = final_decision_labels(state)
    if decision_event is not None and (
        type(decision_event) is not int or decision_event not in labels
    ):
        raise ValueError("Choose a final decision event in the active criteria revision.")
    if not labels:
        return NoteCheck(
            status="unavailable", message="No final decision exists for this criteria revision.",
        )
    latest = next(iter(labels))
    position = decision_event if decision_event is not None else latest
    return _check_event(
        state.resolution_events[position - 1], position,
        NoteReference.for_inputs(bundle, inputs, links_sha256=links_sha256),
        outcome=labels[position], latest=position == latest, covers_commit=covers_commit,
    ).with_order(acceptance_order_notes(state.resolution_events).get(position))


def check_decision_history(
    state: ReviewState, inputs: tuple[str, ...], *, covers_commit: bool,
    links_sha256: str | None = None,
) -> tuple[NoteCheck, ...]:
    """Check the current revision in reverse append order without exposing reviewer text."""
    labels = final_decision_labels(state)
    if not state.bundle or not inputs or not labels:
        return ()
    attached = NoteReference.for_inputs(state.bundle, inputs, links_sha256=links_sha256)
    checks = []
    order = acceptance_order_notes(state.resolution_events)
    for position, outcome in labels.items():
        event = state.resolution_events[position - 1]
        result = _check_event(
            event, position, attached, outcome=outcome, latest=not checks,
            covers_commit=covers_commit,
        ).with_order(order.get(position))
        checks.append(NoteCheck(
            status=result.status,
            message=f"Event {position} · revision {event.criteria_revision_number} · "
            f"{event.timestamp.isoformat()} · {result.message}",
        ))
    return tuple(checks)


def attachment_changes(
    cited: NoteReference, attached: NoteReference, *, covers_commit: bool,
) -> tuple[str, str]:
    """Explain file roles and the next check for a saved or in-progress note."""
    inputs = attached.inputs
    changed = cited.differences(attached)
    if not changed:
        return "", ""
    detail = ", ".join(changed)
    if len(cited.inputs) != len(inputs):
        count = "two inputs" if len(cited.inputs) == 2 else "one input"
        detail += f" · expected {count}"
    roles, action = _input_change(cited.inputs, inputs)
    if roles:
        detail += f" · {roles}"
    if not covers_commit:
        action = "No supplied run covers the reviewed commit."
    elif (
        cited.head != attached.head or cited.revision != attached.revision
        or cited.criteria != attached.criteria
    ):
        action = "Check the commit and criteria before comparing these files."
    elif cited.links_sha256 and cited.inputs != inputs:
        # Historical link sources can only be checked after the original inputs match.
        action = action or "Check the original files before comparing the changed test links."
    elif cited.links_sha256 and not attached.links_sha256:
        action = "Reattach the reports or template that supplied the changed test links."
    elif attached.links_sha256 and not cited.links_sha256:
        action = "This note has no fingerprint for the changed test links."
    return detail, action


def _check_event(
    event: ResolutionEvent, position: int, attached: NoteReference, *,
    outcome: str, latest: bool, covers_commit: bool,
) -> NoteCheck:
    decision = f"{'Latest' if latest else 'Superseded'} {outcome}"
    cited = NoteReference.from_comment(event.comment)
    if cited is None:
        which = "latest" if latest else "selected"
        message = (
            f"{decision} · The {which} final decision has no usable CI fingerprint paragraph."
        )
        if NoteReference.has_marker(event.comment):
            message += f" Check event {position} for a partial, edited or repeated paragraph."
        return NoteCheck(status="unavailable", message=message)
    label = f"{decision} · CI fingerprints in final decision note {position}"
    detail, action = attachment_changes(cited, attached, covers_commit=covers_commit)
    if detail:
        return NoteCheck(
            status="different",
            message=f"{label} differ · {detail}. {action or 'Check the original reports.'}",
        )
    if not covers_commit:
        return NoteCheck(
            status="different",
            message=f"{label} identify these files. "
            "No supplied run covers the reviewed commit.",
        )
    return NoteCheck(
        status="match",
        message=f"{label} match the attached inputs. This comparison uses editable note text "
        "and cannot verify execution or acceptance.",
    )
