"""Read-only resolution-event presentation shared by workbench and readable reports."""

from collections.abc import Iterator
from itertools import pairwise

from scopeproof_core.resolution_events import acceptance_order_notes
from scopeproof_core.reviews.ci_note import (
    NoteReference,
    candidate_mentions,
    check_draft_requirements,
    describe_note_changes,
    final_decision_label,
    final_decision_positions,
    requirement_mentions,
)
from scopeproof_core.reviews.criteria_comparison import changed_criterion_fields
from scopeproof_core.reviews.junit_audit import (
    SavedJUnitCase,
    junit_case_mentions,
    locate_junit_cases,
)
from scopeproof_core.reviews.lifecycle import ResolutionEventStatus, resolution_event_statuses
from scopeproof_core.reviews.related_source import saved_test_cautions
from scopeproof_core.schemas.models import (
    Criterion,
    EvidenceItem,
    HumanDecision,
    ResolutionEvent,
    ReviewBundle,
    ReviewState,
    RuntimeEvidence,
    normalized_criteria_sha256,
)

SAVED_CASES = "Saved JUnit case references"
_CASES_PER_EVENT = 5
OUTSIDE_REVISION = "IDs outside this criteria revision"
MISSING_CANDIDATES = "Candidate IDs absent from current findings"
LEGACY_RUNTIME_LINK = "Legacy unlinked; re-record at the active head"
RESOLUTION_HISTORY_EMPTY = "No resolution events were recorded for this saved review."
RESOLUTION_HISTORY_BOUNDARY = (
    "Current events are the latest recorded inputs for their target in the active criteria "
    "revision. Superseded and prior-revision events remain audit history and do not "
    "independently control the gate. Reviewer names and timestamps are recorded assertions, "
    "not authenticated identity or runtime verification. Events do not record historical "
    "heads or criteria-source provenance; none is inferred here. Review-level flags are "
    "shown only as recorded values."
)


def _recorded_resolution_value(value: str | None) -> str:
    if value is None:
        return "Not recorded"
    return value if value else "Empty value recorded"


def _outcome(event: ResolutionEvent) -> str:
    if event.criterion_id is None:
        return f"final_acceptance={str(event.final_acceptance).lower()}"
    assert event.decision is not None
    return event.decision.value


def _changes(previous: ResolutionEvent, current: ResolutionEvent) -> str:
    before, after = _outcome(previous), _outcome(current)
    outcome = "Outcome unchanged" if before == after else f"{before} → {after}"
    fields = [
        label for attr, label in (
            ("reviewer", "reviewer"), ("comment", "note"), ("evidence_url", "evidence URL"),
            ("claimed_evidence_level", "claimed level"), ("runtime_evidence_id", "runtime link"),
            ("change_observation_id", "change request observation"),
        ) if getattr(previous, attr) != getattr(current, attr)
    ]
    return outcome + (" · " + ", ".join(fields) if fields else "")


def current_change_observation(bundle: ReviewBundle, criterion_id: str) -> RuntimeEvidence | None:
    """Locate only an explicit current change request link in a validated bundle."""
    link = next((
        r.change_observation_id for r in bundle.resolutions if r.criterion_id == criterion_id
    ), None)
    if not link:
        return None
    return next((
        item for item in bundle.runtime_evidence
        if item.criterion_id == criterion_id and item.runtime_evidence_id == link
    ), None)


def recheck_cautions(
    previous: RuntimeEvidence, *, artifact_reference: str, scenario: str, environment: str,
) -> tuple[str, ...]:
    """Compare the supplied setup to a failed check without claiming another execution."""
    cautions = []
    if artifact_reference.strip() == previous.artifact_reference.strip():
        cautions.append(
            "Same artifact reference as the change request. "
            "Check whether the reference identifies a separate execution."
        )
    if scenario.strip() and scenario.strip() != previous.scenario.strip():
        cautions.append("Scenario changed. Check that the original failure is still covered.")
    if environment.strip() and environment.strip() != previous.environment.strip():
        cautions.append("Environment changed. Check whether the results are comparable.")
    return tuple(cautions)


def _recheck_context(previous: RuntimeEvidence, current: RuntimeEvidence) -> str:
    return " ".join(recheck_cautions(
        previous, artifact_reference=current.artifact_reference,
        scenario=current.scenario, environment=current.environment,
    ))


def current_recheck_warnings(state: ReviewState | None) -> tuple[str, ...]:
    """Keep only current verification immediately following a linked request for this target."""
    if not state or not state.bundle or not state.criteria_revision.confirmed:
        return ()
    if not any(r.change_observation_id for r in state.resolution_events):
        return ()
    observations = {
        item.runtime_evidence_id: item for item in state.bundle.runtime_evidence
        if item.runtime_evidence_id
    }
    pending: dict[str, tuple[int, RuntimeEvidence]] = {}
    warnings: dict[str, str] = {}
    for position, event in enumerate(state.resolution_events, 1):
        cid = event.criterion_id
        if cid is None or event.criteria_revision_number != state.criteria_revision.number:
            continue
        warnings.pop(cid, None)
        request = pending.pop(cid, None)
        if event.change_observation_id and event.change_observation_id in observations:
            pending[cid] = position, observations[event.change_observation_id]
        elif (
            request and event.decision is HumanDecision.MANUALLY_VERIFIED
            and event.runtime_evidence_id and event.runtime_evidence_id in observations
        ):
            prior_position, previous = request
            if note := _recheck_context(previous, observations[event.runtime_evidence_id]):
                warnings[cid] = (
                    f"{cid} · Change request at event {prior_position} "
                    f"and verification at event {position}. {note}"
                )
    return tuple(warnings.values())


def _observation_change(
    previous: RuntimeEvidence | None, current: RuntimeEvidence | None,
) -> str:
    """Contrast explicitly linked records, never infer a retest from a timestamp."""
    if previous is None or current is None:
        return "Cannot compare observations · missing observation link."
    if previous.runtime_evidence_id == current.runtime_evidence_id:
        return "Both events link to the same observation."
    changes = [
        field.replace("_", " ") for field in (
            "artifact_reference", "scenario", "environment", "result", "reviewer",
            "evidence_level", "limitations",
        ) if getattr(previous, field) != getattr(current, field)
    ]
    if changes:
        return "Changed details · " + ", ".join(changes)
    return (
        "Same recorded details apart from identity or time. "
        "Distinct records cannot establish a separate execution."
    )


def _reference_notice(
    state: ReviewState, event: ResolutionEvent, prior: tuple[int, ResolutionEvent] | None,
    ref: NoteReference | None, retained_digest: str | None,
) -> str:
    """Only the recorded revision belongs to the event. Never infer a historical checkout."""
    if not NoteReference.has_marker(event.comment):
        if prior and NoteReference.from_comment(prior[1].comment):
            return f"No CI fingerprints in this note. See event {prior[0]} for earlier references."
        return ""
    if ref is None:
        return "Check for a partial or repeated CI paragraph. No input comparison is available."
    if state.bundle and event.criteria_revision_number == state.criteria_revision.number:
        changes = ref.review_differences(
            state.review.head_sha, event.criteria_revision_number,
            normalized_criteria_sha256(state.bundle.criteria),
        )
        if changes:
            return "Differs from the active review · " + ", ".join(changes)
    elif ref.revision != event.criteria_revision_number:
        return "The cited criteria revision differs from this decision event."
    elif retained_digest is not None and ref.criteria != retained_digest:
        return (
            f"The cited criteria fingerprint differs from retained revision {ref.revision}. "
            f"Retained SHA-256 · {retained_digest}"
        )
    return ""


def _requirement_change(
    target: str, prior: Criterion | None, current: Criterion | None,
) -> str:
    """An event identifies its own revision only. Do not match on similar wording."""
    if prior is None:
        return "Earlier definition unavailable for this event. No match inferred."
    if current is None:
        return f"{target} is absent. No replacement inferred."
    fields = changed_criterion_fields(prior, current)
    if not fields:
        return ""
    labels = {
        "priority": "Priority", "criterion_type": "Type", "criterion_source": "Source",
        "required_evidence_level": "Required evidence",
    }
    details = []
    for field in fields:
        if field in labels:
            before = getattr(prior, field).value.replace("_", " ")
            after = getattr(current, field).value.replace("_", " ")
            details.append(f"{labels[field]} {before} → {after}")
        elif field == "text":
            details.append("Wording changed")
        else:
            details.append(f"{field.replace('_', ' ').capitalize()} changed")
    return " · ".join(details) + f". Reassess {target} against the confirmed requirement."


def _scope_change(prior: dict[str, Criterion] | None, current: dict[str, Criterion]) -> str:
    """Report ID membership and literal field differences, never infer replacements."""
    if prior is None:
        return "Earlier requirement set unavailable. No comparison inferred."
    added = [cid for cid in current if cid not in prior]
    changed = [
        cid for cid in current
        if cid in prior and changed_criterion_fields(prior[cid], current[cid])
    ]
    removed = [cid for cid in prior if cid not in current]
    if not (added or removed or changed):
        for position, (old, new) in enumerate(zip(prior, current, strict=True), 1):
            if old != new:
                return (
                    "Criterion definitions are unchanged. The new order changes the criteria "
                    f"fingerprint. Position {position} previously held {old} and now holds {new}."
                )
        return ""
    return " | ".join(
        f"{label} · {', '.join(ids)}"
        for label, ids in (
            ("New IDs", added), ("Changed definitions", changed), ("Absent IDs", removed),
        ) if ids
    )


def _cited_candidates(bundle: ReviewBundle) -> dict[str, EvidenceItem]:
    cited = {eid for finding in bundle.findings for eid in finding.evidence_ids}
    return {item.evidence_id: item for item in bundle.evidence if item.evidence_id in cited}


def _candidate_changes(
    ids: tuple[str, ...], previous: dict[str, EvidenceItem], current: dict[str, EvidenceItem],
    *, citation_label: str = "Current citation",
) -> str:
    """Compare retained findings only. A mention cannot identify the event's checkout."""
    changes = []
    for eid in ids:
        old, new = previous.get(eid), current.get(eid)
        if old is None:
            changes.append(f"{eid} · Absent from retained findings")
        elif new is None:
            changes.append(f"{eid} · Absent from current findings")
        else:
            fields = [
                label for label, changed in (
                    ("requirement", old.criterion_id != new.criterion_id),
                    ("type", old.evidence_type != new.evidence_type),
                    ("level", old.evidence_level != new.evidence_level),
                    ("commit", old.commit_sha != new.commit_sha),
                    ("source scope", old.source_scope != new.source_scope),
                    ("file", old.file_path != new.file_path),
                    ("line range", (
                        old.line_start != new.line_start or old.line_end != new.line_end
                    )),
                    ("excerpt", old.excerpt != new.excerpt),
                    ("recorded context", old.context_excerpt != new.context_excerpt),
                    ("limitations", old.limitations != new.limitations),
                ) if changed
            ]
            if fields:
                notice = f"{eid} · Changed {', '.join(fields)}"
                if cautions := saved_test_cautions(new):
                    notice += f". {citation_label} · " + " ".join(cautions)
                elif saved_test_cautions(old):
                    notice += (
                        ". The earlier test warning is absent from the current citation. "
                        "Check execution separately in the original report."
                    )
                changes.append(notice)
    return " | ".join(changes)


def draft_case_changes(
    state: ReviewState, current: dict[str, list[SavedJUnitCase]],
) -> tuple[str, ...]:
    """Compare positions only within the same artifact. Import IDs can change on reimport."""
    if not current or not state.analysis_history or not state.bundle:
        return ()
    prior = state.analysis_history[-1]
    revision = prior.criteria_revision_number
    if revision == "unknown" or not state.bundle.review.can_analyze:
        return ()
    earlier = locate_junit_cases(prior, tuple(current))
    changes = _case_changes(revision, earlier, current)
    return tuple(f"{key} · {detail}" for key, detail in changes.items())


def _case_changes(
    revision: int, earlier: dict[str, list[SavedJUnitCase]],
    current: dict[str, list[SavedJUnitCase]],
) -> dict[str, str]:
    """A shared position can identify different cases in different artifacts."""
    changes = {}
    for key, rows in earlier.items():
        if not rows or not current.get(key):
            continue
        before = {row.artifact_sha256: row for row in rows}
        after = {row.artifact_sha256: row for row in current[key]}
        if before.keys() != after.keys():
            detail = "Different set of JUnit artifacts"
        elif any(
            (row.status, row.counts_differ, row.assertion_warning)
            != (after[digest].status, after[digest].counts_differ, after[digest].assertion_warning)
            for digest, row in before.items()
        ):
            detail = "Saved result or warning differs for the same JUnit artifact"
        elif any(
            (row.active, row.criterion_id) != (after[digest].active, after[digest].criterion_id)
            for digest, row in before.items()
        ):
            detail = "JUnit assignment changed"
        else:
            continue
        changes[key] = f"{detail} since retained revision {revision}"
    return changes


def draft_candidate_changes(state: ReviewState, ids: tuple[str, ...]) -> tuple[str, ...]:
    """Compare shared citations in the two latest analyses without inferring draft intent."""
    current = state.bundle
    if not ids or not current or not current.review.can_analyze or not state.analysis_history:
        return ()
    prior = state.analysis_history[-1]
    if prior.criteria_revision_number == "unknown" or not prior.review.can_analyze:
        return ()
    changes = _shared_candidate_changes(
        ids, _cited_candidates(prior), _cited_candidates(current),
        {c.criterion_id: c for c in prior.criteria}, {c.criterion_id: c for c in current.criteria},
    )
    if not changes:
        return ()
    return (
        f"Candidate changes since retained revision {prior.criteria_revision_number} · "
        f"Current revision {current.criteria_revision_number}",
        *changes,
    )


def _shared_candidate_changes(
    ids: tuple[str, ...], old: dict[str, EvidenceItem], new: dict[str, EvidenceItem],
    before: dict[str, Criterion], after: dict[str, Criterion], *,
    citation_label: str = "Current citation",
) -> tuple[str, ...]:
    """Compare only IDs cited by both analyses, without inferring the note's intended source."""
    shared = tuple(eid for eid in dict.fromkeys(ids) if eid in old and eid in new)
    if not shared:
        return ()
    changes = []
    if differences := _candidate_changes(shared, old, new, citation_label=citation_label):
        changes.append(differences)
    for cid in dict.fromkeys(new[eid].criterion_id for eid in shared):
        if cid in before and (detail := _requirement_change(cid, before[cid], after[cid])):
            changes.append(detail)
    return tuple(changes)


def _prior_replacements(state: ReviewState) -> dict[int, int]:
    """Link successive decisions by recorded position, never by timestamp or reused ID."""
    latest: dict[tuple[int, str | None], int] = {}
    replacements = {}
    for position, event in enumerate(state.resolution_events, start=1):
        if event.criteria_revision_number >= state.criteria_revision.number:
            continue
        key = event.criteria_revision_number, event.criterion_id
        if key in latest:
            replacements[latest[key]] = position
        latest[key] = position
    return replacements


def _case_notice(
    number: int, current: int, ids: tuple[str, ...], matches: dict[str, list[SavedJUnitCase]],
    changes: dict[str, str],
) -> str:
    if not matches:
        return "Saved revision unavailable. Check the original reports for this decision."
    scope = "Current" if number == current else "Retained"
    parts = [
        f"{scope} revision {number} · Reported outcomes and last saved links. "
        "Import availability and links at decision time are unknown."
    ]
    for key in ids[:_CASES_PER_EVENT]:
        cases = matches[key]
        if not cases:
            parts.append(f"{key} · No saved case")
            continue
        details = []
        for case in cases:
            link = (case.criterion_id or "Unassigned") if case.active else "Withdrawn"
            caution = f" · {check}" if (check := case.report_check) else ""
            details.append(f"{case.import_id} · {case.status.value} · {link}{caution}")
        prefix = "Multiple imports · " if len(cases) > 1 else ""
        parts.append(f"{key} · {prefix}" + " / ".join(details))
        if key in changes:
            parts[-1] += f" · {changes[key]}. A shared case ID cannot establish a rerun."
    if len(ids) > _CASES_PER_EVENT:
        count = len(ids) - _CASES_PER_EVENT
        noun = "ID" if count == 1 else "IDs"
        parts.append(f"Check {count} more case {noun} in the original reports.")
    return " | ".join(parts)


def _case_notices(
    state: ReviewState, active_criterion_id: str | None,
) -> dict[int, str]:
    """Scan each requested revision once. Imports and decisions have no shared clock."""
    if not state.criteria_revision.confirmed:
        return {}
    current = state.criteria_revision.number
    by_revision: dict[int, dict[int, tuple[str, ...]]] = {}
    for index, event in enumerate(state.resolution_events):
        number = event.criteria_revision_number
        if active_criterion_id is not None and (
            number != current or event.criterion_id != active_criterion_id
        ):
            continue
        if "suite-" in event.comment and (ids := junit_case_mentions(event.comment)):
            by_revision.setdefault(number, {})[index] = ids
    if not by_revision:
        return {}
    # Look ahead one revision so each import is scanned at most once. A later
    # citation can ask about an earlier position, never supply an earlier outcome.
    keys = {
        n: dict.fromkeys(k for ids in events.values() for k in ids[:_CASES_PER_EVENT])
        for n, events in by_revision.items()
    }
    revisions = [(b.criteria_revision_number, b) for b in state.analysis_history]
    if state.bundle is not None:
        revisions.append((current, state.bundle))
    notices = {}
    previous = None
    earlier: dict[str, list[SavedJUnitCase]] = {}
    for i, (number, bundle) in enumerate(revisions):
        if number == "unknown":
            previous, earlier = None, {}
            continue
        requested = keys.get(number, {})
        if i + 1 < len(revisions):
            following, _ = revisions[i + 1]
            if following != "unknown":
                requested = requested | keys.get(following, {})
        matches = locate_junit_cases(bundle, tuple(requested)) if requested else {}
        if number in by_revision:
            changes = _case_changes(previous, earlier, matches) if previous is not None else {}
            for index, ids in by_revision.pop(number).items():
                notices[index] = _case_notice(number, current, ids, matches, changes)
        previous, earlier = number, matches
    for number, events in by_revision.items():
        for index, ids in events.items():
            notices[index] = _case_notice(number, current, ids, {}, {})
    return notices


def acceptance_order_warning(state: ReviewState | None) -> str:
    """Only the active review-level decision can need a current reminder."""
    if state is None or not state.review.final_acceptance:
        return ""
    positions = final_decision_positions(state)
    if not positions:
        return ""
    note = acceptance_order_notes(state.resolution_events).get(positions[0])
    return f"{note} Check later decisions before relying on this acceptance." if note else ""


def resolution_history_rows(
    state: ReviewState, *, active_criterion_id: str | None = None,
) -> Iterator[tuple[int, ResolutionEvent, list[tuple[str, str]]]]:
    """Include recorded notes and actor details only in the full presentation."""
    for position, event, status, checks in resolution_history_checks(
        state, active_criterion_id=active_criterion_id,
    ):
        yield position, event, resolution_history_event_fields(event, status) + checks


def resolution_history_checks(
    state: ReviewState, *, active_criterion_id: str | None = None,
) -> Iterator[tuple[int, ResolutionEvent, ResolutionEventStatus, list[tuple[str, str]]]]:
    """Keep derived comparisons separate from the recorded free-text fields."""
    revision = state.criteria_revision.number
    history = state.analysis_history if active_criterion_id is None else state.analysis_history[-1:]
    compare = bool(state.criteria_revision.confirmed and history)
    retained = {
        bundle.criteria_revision_number: bundle for bundle in history
        if bundle.criteria_revision_number != "unknown" and bundle.review.criteria_confirmed
    } if compare else {}
    prior = {
        number: {c.criterion_id: c for c in bundle.criteria}
        for number, bundle in retained.items()
    }
    # Preserve the pair that informed a draft after its revision becomes historical.
    # An unknown or unavailable revision breaks the chain.
    preceding = {
        later: earlier
        for earlier, later in pairwise([b.criteria_revision_number for b in history] + [revision])
        if earlier in retained and later != "unknown"
    }
    order_notes = acceptance_order_notes(state.resolution_events)
    case_notices = _case_notices(state, active_criterion_id)
    observations: dict[int, dict[str, RuntimeEvidence]] = {}
    last_observation: dict[tuple[int, str], tuple[int, RuntimeEvidence | None]] = {}
    scopes: dict[int, str] = {}
    retained_digests: dict[int, str] = {}
    candidates: dict[int, dict[str, EvidenceItem]] = {}
    current = {c.criterion_id: c for c in state.criteria_revision.criteria} if compare else {}

    def cited(number: int, bundle: ReviewBundle) -> dict[str, EvidenceItem]:
        if number not in candidates:
            candidates[number] = _cited_candidates(bundle)
        return candidates[number]

    statuses = resolution_event_statuses(state.resolution_events, revision)
    replacements = _prior_replacements(state) if active_criterion_id is None else {}
    latest: dict[tuple[int, str | None], tuple[int, ResolutionEvent]] = {}
    for index, event in enumerate(state.resolution_events):
        key = event.criteria_revision_number, event.criterion_id
        if active_criterion_id is not None and key != (revision, active_criterion_id):
            continue
        fields: list[tuple[str, str]] = []
        if index + 1 in order_notes:
            fields.append(("Acceptance order", order_notes[index + 1]))
        if index in case_notices:
            fields.append((SAVED_CASES, case_notices[index]))
        earlier, target = key
        if (
            state.criteria_revision.confirmed and target is not None
            and (event.decision is HumanDecision.MANUALLY_VERIFIED or event.change_observation_id)
        ):
            bundle = state.bundle if earlier == revision else retained.get(earlier)
            if bundle and bundle.review.can_analyze:
                if earlier not in observations:
                    observations[earlier] = {
                        item.runtime_evidence_id: item for item in bundle.runtime_evidence
                        if item.runtime_evidence_id is not None
                    }
                observation = observations[earlier].get(
                    event.change_observation_id or event.runtime_evidence_id or "",
                )
                if (earlier, target) in last_observation:
                    prior_position, prior_observation = last_observation[earlier, target]
                    fields.append((
                        f"Observation comparison with event {prior_position}",
                        _observation_change(prior_observation, observation),
                    ))
                    if (
                        observation and prior_observation and key in latest
                        and latest[key][1].change_observation_id
                        == prior_observation.runtime_evidence_id
                        and (note := _recheck_context(prior_observation, observation))
                    ):
                        fields.append(("Recheck context", note))
                last_observation[earlier, target] = index + 1, observation
        if earlier < revision:
            replacement = replacements.get(index + 1)
            fields.append((
                f"Decision order in revision {earlier}",
                f"Replaced by event {replacement} for this target" if replacement
                else "Last recorded decision for this target",
            ))
        mentions = (
            candidate_mentions(event.comment) if compare and "ev-ac-" in event.comment.lower()
            else ()
        )
        baseline = preceding.get(earlier)
        if mentions and baseline is not None:
            analysis = state.bundle if earlier == revision else retained.get(earlier)
            if analysis and analysis.review.can_analyze and retained[baseline].review.can_analyze:
                changes = _shared_candidate_changes(
                    mentions, cited(baseline, retained[baseline]), cited(earlier, analysis),
                    prior[baseline],
                    current if earlier == revision else prior[earlier],
                    citation_label=f"Revision {earlier} citation",
                )
                if changes:
                    fields.append((
                        f"Candidate changes from retained revision {baseline} "
                        f"to decision revision {earlier}", " | ".join(changes),
                    ))
        if compare and earlier < revision:
            if target is None:
                if earlier not in scopes:
                    scopes[earlier] = _scope_change(prior.get(earlier), current)
                    if (
                        not scopes[earlier] and earlier in retained
                        and retained[earlier].source_text != state.criteria_revision.source_text
                    ):
                        scopes[earlier] = (
                            "The requirements source text differs between these revisions. "
                            "Confirmed criterion definitions and order are unchanged."
                        )
                if scopes[earlier]:
                    fields.append((
                        f"Scope from revision {earlier} to confirmed revision {revision}",
                        scopes[earlier],
                    ))
            elif change := _requirement_change(
                target, prior.get(earlier, {}).get(target), current.get(target),
            ):
                fields.append((f"Requirement in confirmed revision {revision}", change))
            if earlier in retained and retained[earlier].review.can_analyze:
                outside = [
                    cid for cid in requirement_mentions(event.comment) if cid not in prior[earlier]
                ]
                if outside:
                    fields.append((f"IDs outside recorded revision {earlier}", ", ".join(outside)))
            if (
                state.bundle and earlier in retained and mentions
                and (differences := _candidate_changes(
                    mentions, cited(earlier, retained[earlier]), cited(revision, state.bundle),
                ))
            ):
                fields.append((
                    f"Candidate references from revision {earlier} "
                    f"to confirmed revision {revision}",
                    differences,
                ))
        if (
            earlier == revision and state.criteria_revision.confirmed and state.bundle
            and "ac-" in event.comment.lower()
        ):
            check = check_draft_requirements(state.bundle, event.comment, ())
            if check.outside_revision:
                fields.append((OUTSIDE_REVISION, ", ".join(check.outside_revision)))
            if check.missing_candidates:
                fields.append((MISSING_CANDIDATES, ", ".join(check.missing_candidates)))
        if key in latest:
            position, previous = latest[key]
            fields.append((f"Changes since event {position}", _changes(previous, event)))
            if event.criterion_id is None:
                delta = describe_note_changes(previous.comment, event.comment)
                if delta:
                    fields.append((f"CI fingerprints in notes since event {position}", delta))
        if target is None:
            prior_final = latest[key][1] if key in latest else None
            fields.append(("Final action", final_decision_label(event, prior_final)))
            if (
                earlier in prior and earlier not in retained_digests
                and NoteReference.has_marker(event.comment)
            ):
                # The retained criteria preserve confirmed order. Only their fingerprint
                # can be checked here, never the head at the time of a historical decision.
                ordered = list(prior[earlier].values())
                retained_digests[earlier] = normalized_criteria_sha256(ordered)
            ref = NoteReference.from_comment(event.comment)
            if ref:
                fields.append(("CI inputs to locate", ref.inputs_to_locate()))
            notice = _reference_notice(
                state, event, latest.get(key), ref, retained_digests.get(earlier),
            )
            if notice:
                fields.append(("CI reference check", notice))
        latest[key] = index + 1, event
        yield index + 1, event, statuses[index], fields


def resolution_history_event_fields(
    event: ResolutionEvent, status: ResolutionEventStatus,
) -> list[tuple[str, str]]:
    """Project only recorded fields from events in an already validated review state."""
    recorded_at = event.timestamp.isoformat()
    if event.timestamp.utcoffset() is None:
        recorded_at += " (timezone not recorded)"
    criterion_target = event.criterion_id is not None
    additional_fields: list[tuple[str, str]] = []
    if not criterion_target and event.decision is not None:
        additional_fields.append((
            "Additional decision field (not applied to this target)", event.decision.value,
        ))
    if criterion_target and event.final_acceptance is not None:
        additional_fields.append((
            "Additional final-acceptance field (not applied to this target)",
            str(event.final_acceptance).lower(),
        ))
    context_suffix = (
        " (not applied to this target)"
        if not criterion_target and event.decision is HumanDecision.MANUALLY_VERIFIED else ""
    )
    runtime_link = (
        LEGACY_RUNTIME_LINK
        if criterion_target and event.decision is HumanDecision.MANUALLY_VERIFIED
        and event.runtime_evidence_id is None
        else _recorded_resolution_value(event.runtime_evidence_id)
    )
    status_label = {
        ResolutionEventStatus.CURRENT: "Current",
        ResolutionEventStatus.SUPERSEDED: "Superseded",
        ResolutionEventStatus.PRIOR_REVISION: "Prior revision",
    }[status]
    return [
        ("Event ID", event.event_id),
        ("Event status", status_label),
        ("Criteria revision", str(event.criteria_revision_number)),
        ("Target", event.criterion_id if event.criterion_id is not None else "Final acceptance"),
        ("Recorded outcome", _outcome(event)),
        *additional_fields,
        ("Asserted reviewer", event.reviewer),
        ("Recorded at (as recorded)", recorded_at),
        ("Reviewer note", _recorded_resolution_value(event.comment)),
        ("Evidence URL (as recorded)", _recorded_resolution_value(event.evidence_url)),
        ("Claimed evidence level" + context_suffix, _recorded_resolution_value(
            event.claimed_evidence_level.value
            if event.claimed_evidence_level is not None else None,
        )),
        ("Change request observation", event.change_observation_id)
        if event.change_observation_id
        else ("Runtime evidence link" + context_suffix, runtime_link),
    ]
