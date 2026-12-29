"""Render one saved requirement and its decisions as an inert, offline document."""

from html import escape

from scopeproof_core.gates.validation import validated_review_state
from scopeproof_core.reviews.history_catalog import build_decision_history
from scopeproof_core.schemas.models import Criterion, ReviewState
from scopeproof_core.verification.decision_brief import decision_brief

# Other derived checks can refer to arbitrary IDs mentioned in a private note.
_COMPARISONS = (
    "Decision order in revision ", "Requirement in confirmed revision ",
    "Changes since event ", "Observation comparison with event ", "Runtime evidence link",
    "Recheck context", "Acceptance order",
)


def criterion_definition(c: Criterion) -> str:
    return (
        f"<pre>{escape(c.text)}</pre><p>{escape(c.priority.value)} · "
        f"{escape(c.criterion_type.value)} · Required {c.required_evidence_level.value}</p>"
    )


def timeline_header(title: str) -> list[str]:
    return [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        """<meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">""",
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>ScopeProof · {escape(title)}</title>",
        """<style>body{max-width:52rem;margin:auto;padding:1.5rem;color:#192937;
        font:1rem/1.55 system-ui,sans-serif;overflow-wrap:anywhere}
        pre{font:inherit;white-space:pre-wrap;padding:1em;background:#eff5f7}
        article{border-top:1px solid #abc;break-inside:avoid}h2{color:#005850}
        @media print{article{break-inside:auto}}</style></head><body>""",
    ]


def export_requirement_timeline(
    state: ReviewState, *, criterion_id: str, expected_state_fingerprint: str,
    include_note: int | None = None,
) -> str:
    """Use validated records in append order. A matching ID need not mean the same scope."""
    if not isinstance(state, ReviewState) or not criterion_id or not expected_state_fingerprint:
        raise ValueError("Choose one criterion and the fingerprint of its saved review.")
    state = validated_review_state(state)
    history = build_decision_history(
        state, criterion_id=criterion_id, expected_state_fingerprint=expected_state_fingerprint,
    )
    if include_note is not None and (
        type(include_note) is not int
        or include_note not in {entry.event_number for entry in history.entries}
        or not state.resolution_events[include_note - 1].comment.strip()
    ):
        raise ValueError("Choose an event with a saved note for this requirement.")
    revision = state.criteria_revision
    if not revision.confirmed:
        raise ValueError("Confirm the current requirements before exporting a timeline.")
    current = next((c for c in revision.criteria if c.criterion_id == criterion_id), None)
    retained: dict[int, list[Criterion]] = {}
    for bundle in state.analysis_history:
        number = bundle.criteria_revision_number
        if number != "unknown" and bundle.review.can_analyze:
            retained.setdefault(number, []).extend(
                c for c in bundle.criteria if c.criterion_id == criterion_id
            )
    cid = escape(criterion_id)
    parts = [
        *timeline_header(f"{criterion_id} timeline"),
        f"<h1>{cid} decision timeline</h1>",
        f"<p>ScopeProof · {escape(history.review_id)} · "
        f"Saved state {history.state_fingerprint}</p>",
        f"<p>{escape(history.boundary)} A reused ID can describe different requirements.</p>",
        "<p>All reviewer notes omitted.</p>" if include_note is None else
        f"<p>Private content included · Original reviewer note for event {include_note} only.</p>",
        f"<h2>Current saved evidence · Revision {revision.number}</h2>",
    ]
    if current is None:
        parts.append(f"<p>{cid} is absent. No replacement inferred.</p>")
    else:
        try:
            brief = decision_brief(state.bundle, criterion_id) if state.bundle else None
        except ValueError:
            brief = None
        if brief:
            parts.append(f"<pre>{escape(brief.text())}</pre>")
        else:
            parts.extend((
                criterion_definition(current), "<p>Current evidence unavailable. Check the "
                "saved analysis, source commit and observation links.</p>",
            ))
    parts.append("<h2>Recorded events in saved order</h2>")
    last_revision = None
    for entry in history.entries:
        number = entry.criteria_revision_number
        if last_revision != number:
            parts.append(f"<h3>Requirement in revision {number}</h3>")
            candidates = [current] if number == revision.number and current else retained.get(
                number, [],
            )
            parts.append(criterion_definition(candidates[0]) if len(candidates) == 1 else
                         "<p>Definition unavailable or ambiguous. No match inferred.</p>")
            last_revision = number
        assert entry.decision is not None
        parts.extend((
            f"<article><h4>Event {entry.event_number} · {escape(entry.decision.value)} · "
            f"{escape(entry.status.value)}</h4>",
            f"<p>Revision {number} · {entry.recorded_at.isoformat()}</p>",
        ))
        for label, value in entry.checks.items():
            if label.startswith(_COMPARISONS):
                parts.append(f"<p>{escape(label)} · {escape(value)}</p>")
        if include_note == entry.event_number:
            note = state.resolution_events[include_note - 1].comment
            parts.append(f"<strong>Original reviewer note</strong><pre>{escape(note)}</pre>")
        parts.append("</article>")
    return "\n".join([*parts, "</body></html>"])
