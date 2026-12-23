"""Identify gaps in numbered attempts without interpreting file order as chronology."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from scopeproof_core.reviews.ci_status import (
    CIStatusManifest,
    CIStatusRun,
    github_actions_identity,
    github_actions_run,
)

HISTORY_GUIDANCE = "Check the missing attempt reports before relying on a pass."

SOURCE_GUIDANCE = "Supply a distinct source link for each attempt before relying on a pass."

_PREPARED_ID = re.compile(r"(.+)/attempts/([1-9][0-9]{0,5})")


def source_link_key(url: str) -> tuple[str, int, str, str, str]:
    """Compare validated HTTPS links without rewriting the reviewer's citation."""
    parsed = urlsplit(url)
    return (
        parsed.hostname or "", parsed.port or 443, parsed.path or "/",
        parsed.query, parsed.fragment,
    )


def numbered_attempt(run: CIStatusRun) -> tuple[tuple[str, str], int] | None:
    """Use an explicit Actions reference or the guided JUnit run ID within its host."""
    # A job URL can retain an explicit /attempts/N segment. The job ID alone is opaque.
    source = github_actions_identity(run.source_url, include_subpaths=True, run_id=run.run_id)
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


def reused_sources_by_run_id(manifest: CIStatusManifest, reviewed_head: str) -> dict[str, str]:
    """Qualify numbered workflows whose attempts share a link on the reviewed commit."""
    runs = [run for run in manifest.runs if run.head_sha == reviewed_head]
    counts = Counter(source_link_key(run.source_url) for run in runs)
    workflows: dict[tuple[str, str], list[str]] = defaultdict(list)
    repeated: dict[tuple[str, str], set[int]] = defaultdict(set)
    for run in runs:
        if identity := numbered_attempt(run):
            key, number = identity
            workflows[key].append(run.run_id)
            if counts[source_link_key(run.source_url)] > 1:
                repeated[key].add(number)

    notices = {}
    for key, attempts in sorted(repeated.items()):
        numbers = ", ".join(map(str, sorted(attempts)))
        noun = "attempt" if len(attempts) == 1 else "attempts"
        note = f"Run {key[1]} reuses a source link for {noun} {numbers}."
        notices.update(dict.fromkeys(workflows[key], note))
    return notices


class AttemptHistory(BaseModel, frozen=True):
    source_warnings: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    recovery: Literal["filled", "unconfirmed"] | None = None

    @classmethod
    def for_manifest(cls, manifest: CIStatusManifest, head: str) -> AttemptHistory:
        sources = reused_sources_by_run_id(manifest, head)
        return cls(
            gaps=attempt_history_gaps(manifest, head),
            source_warnings=tuple(dict.fromkeys(sources.values())),
        )

    @property
    def needs_review(self) -> bool:
        return bool(self.source_warnings) or (bool(self.gaps) and self.recovery != "filled")

    @property
    def guidance(self) -> str:
        source = SOURCE_GUIDANCE if self.source_warnings else ""
        return " ".join(filter(None, (self._gap_guidance(), source)))

    def _gap_guidance(self) -> str:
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


class AttemptLoss(BaseModel, frozen=True):
    notice: str
    missing_tests: frozenset[str]
    covered_by_current_gap: bool


def missing_attempt_results(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> tuple[AttemptLoss, ...]:
    """Identify earlier results missing from shared workflows on the reviewed commit."""
    latest: dict[tuple[str, str], int] = {}
    reported: dict[tuple[tuple[str, str], int], set[str]] = defaultdict(set)
    for run in current.runs:
        if run.head_sha != reviewed_head:
            continue
        if identity := numbered_attempt(run):
            key, number = identity
            latest[key] = max(latest.get(key, 0), number)
            # One attempt can distribute its tests across several cited jobs.
            reported[identity].update(run.outcomes)
        elif source := github_actions_run(run.source_url):
            # The same workflow is present, but a job ID alone confirms no attempt number.
            latest.setdefault(("github.com", source[1]), 0)

    losses = []
    for run in previous.runs:
        if run.head_sha != reviewed_head or not (identity := numbered_attempt(run)):
            continue
        key, number = identity
        if key not in latest:
            continue
        label = f"Run {key[1]} attempt {number} ({run.run_id})"
        results = reported.get(identity)
        missing = run.outcomes.keys() - (results or set())
        if not latest[key]:
            notice = f"{label} cannot be confirmed from unnumbered links in the current input."
        elif results is None:
            notice = f"{label} is absent from the current input."
        elif not missing:
            continue
        elif not results:
            notice = f"{label} has no reported results in the current input."
        else:
            names = ", ".join(sorted(missing)[:3])
            if len(missing) > 3:
                names += f" and {len(missing) - 3} more"
            notice = f"{label} no longer reports {names}."
        losses.append(AttemptLoss(
            notice=notice, missing_tests=frozenset(missing),
            covered_by_current_gap=not results and number <= latest[key],
        ))
    return tuple(losses)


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
    sources = Counter(source_link_key(run.source_url) for run in current.runs)
    remaining = gaps_by_run_id(current, reviewed_head)
    for run in current.runs:
        if run.head_sha != reviewed_head:
            continue
        invalid = (
            not run.outcomes or sources[source_link_key(run.source_url)] > 1
            or run.run_id in remaining
        )
        if invalid and (identity := numbered_attempt(run)):
            unresolved.add(identity[0])
    return {rid: affected[rid] for rid, key in originals.items() if key in unresolved}


def comparison_history(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> AttemptHistory:
    before = attempt_history_gaps(previous, reviewed_head)
    history = AttemptHistory.for_manifest(current, reviewed_head)
    after = history.gaps
    # The current summary already lists internal gaps and empty attempts once.
    losses = missing_attempt_results(previous, current, reviewed_head)
    if before == after:
        gaps = tuple("Both inputs · " + note for note in before)
    else:
        gaps = tuple("Previous · " + note for note in before) + tuple(
            "Current · " + note for note in after
        )
    gaps += tuple(
        "Previous · " + loss.notice for loss in losses if not loss.covered_by_current_gap
    )
    recovery = None
    if before and not after:
        if unconfirmed_previous_gaps(previous, current, reviewed_head):
            recovery = "unconfirmed"
        elif not losses:
            recovery = "filled"
    return AttemptHistory(gaps=gaps, recovery=recovery, source_warnings=history.source_warnings)


def comparison_history_gaps(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> tuple[str, ...]:
    return comparison_history(previous, current, reviewed_head).gaps
