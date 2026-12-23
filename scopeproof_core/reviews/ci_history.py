"""Identify gaps in numbered attempts without interpreting file order as chronology."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from scopeproof_core.reviews.ci_status import CIStatusManifest, CIStatusRun, github_actions_identity

HISTORY_GUIDANCE = "Check the missing attempt reports before relying on a pass."

_PREPARED_ID = re.compile(r"(.+)/attempts/([1-9][0-9]{0,5})")


def numbered_attempt(run: CIStatusRun) -> tuple[tuple[str, str], int] | None:
    """Use an explicit Actions reference or the guided JUnit run ID within its host."""
    source = github_actions_identity(run.source_url)
    if source is not None and source[2] is not None:
        return ("github.com", source[1]), source[2]
    if match := _PREPARED_ID.fullmatch(run.run_id):
        return (urlsplit(run.source_url).hostname or "", match[1]), int(match[2])
    return None


def gaps_by_run_id(manifest: CIStatusManifest, reviewed_head: str) -> dict[str, str]:
    """Tie each missing interval to the supplied runs from that workflow and commit."""
    observed: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    reported: dict[tuple[str, str], set[int]] = defaultdict(set)
    for run in manifest.runs:
        if run.head_sha != reviewed_head:
            continue
        if identity := numbered_attempt(run):
            key, number = identity
            observed[key][run.run_id] = number
            if run.outcomes:
                reported[key].add(number)

    notices = {}
    for key, runs in sorted(observed.items()):
        _, name = key
        # The maximum reported attempt is untrusted. Walk only the supplied records.
        previous = 0
        missing = []
        for number in sorted(set(runs.values())):
            if previous + 1 < number:
                start, end = previous + 1, number - 1
                missing.append(str(start) if start == end else f"{start} through {end}")
            previous = number
        notes = []
        if missing:
            noun = "attempt" if len(missing) == 1 and missing[0].isdigit() else "attempts"
            notes.append(f"Run {name} is missing {noun} {', '.join(missing)} for this commit.")
        # An empty report supplies no observation. An explicit skip is still a result.
        empty = sorted(set(runs.values()) - reported[key])
        if empty:
            noun = "attempt" if len(empty) == 1 else "attempts"
            numbers = ", ".join(map(str, empty))
            notes.append(f"Run {name} has no reported results for {noun} {numbers} on this commit.")
        if notes:
            notices.update(dict.fromkeys(runs, " ".join(notes)))
    return notices


def attempt_history_gaps(manifest: CIStatusManifest, reviewed_head: str) -> tuple[str, ...]:
    """Report each incomplete workflow once, regardless of its number of cited attempts."""
    return tuple(dict.fromkeys(gaps_by_run_id(manifest, reviewed_head).values()))


class AttemptHistory(BaseModel, frozen=True):
    gaps: tuple[str, ...] = ()
    recovery: Literal["filled", "unconfirmed"] | None = None

    @property
    def needs_review(self) -> bool:
        return bool(self.gaps) and self.recovery != "filled"

    @property
    def guidance(self) -> str:
        if self.recovery == "filled":
            return (
                "The current input fills the earlier gaps and retains the original attempts "
                "for those runs. Check the newly supplied results."
            )
        if self.recovery == "unconfirmed":
            return (
                "The earlier gaps remain unconfirmed. Compare the original attempts and "
                "supply a distinct report for each missing result."
            )
        return HISTORY_GUIDANCE if self.gaps else ""


def unconfirmed_previous_gaps(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> dict[str, str]:
    """Keep earlier citations for each incomplete workflow that was dropped or rewritten."""
    affected = gaps_by_run_id(previous, reviewed_head)
    if not affected:
        return {}
    originals = {
        run.run_id: identity[0] for run in previous.runs
        if run.run_id in affected and (identity := numbered_attempt(run)) is not None
    }
    by_id = {run.run_id: run for run in current.runs}
    unresolved = {
        originals[run.run_id] for run in previous.runs
        if run.run_id in originals and by_id.get(run.run_id) != run
    }
    # Retention plus continuous numbering establishes coverage without iterating
    # up to a supplied attempt number. A repeated link or empty report is insufficient.
    sources = Counter(run.source_url for run in current.runs)
    remaining = gaps_by_run_id(current, reviewed_head)
    for run in current.runs:
        if run.head_sha != reviewed_head:
            continue
        invalid = not run.outcomes or sources[run.source_url] > 1 or run.run_id in remaining
        if invalid and (identity := numbered_attempt(run)):
            unresolved.add(identity[0])
    return {rid: affected[rid] for rid, key in originals.items() if key in unresolved}


def comparison_history(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> AttemptHistory:
    before = attempt_history_gaps(previous, reviewed_head)
    after = attempt_history_gaps(current, reviewed_head)
    if before == after:
        return AttemptHistory(gaps=tuple("Both inputs · " + note for note in before))
    gaps = tuple("Previous · " + note for note in before) + tuple(
        "Current · " + note for note in after
    )
    if after:
        return AttemptHistory(gaps=gaps)
    unresolved = unconfirmed_previous_gaps(previous, current, reviewed_head)
    return AttemptHistory(gaps=gaps, recovery="unconfirmed" if unresolved else "filled")


def comparison_history_gaps(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> tuple[str, ...]:
    return comparison_history(previous, current, reviewed_head).gaps
