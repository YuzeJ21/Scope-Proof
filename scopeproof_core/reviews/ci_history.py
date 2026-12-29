"""Identify gaps in numbered attempts without interpreting file order as chronology."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field

from scopeproof_core.reviews.ci_status import (
    PREPARED_ACTIONS_JOB_ID,
    CIStatusManifest,
    CIStatusRun,
    github_actions_identity,
    github_actions_job_id,
    github_actions_run,
    is_github_actions_host,
)

HISTORY_GUIDANCE = "Check the missing attempt reports before relying on a pass."

SOURCE_GUIDANCE = "Supply a distinct source link for each attempt before relying on a pass."

_PREPARED_ID = re.compile(r"(.+)/attempts/([1-9][0-9]{0,5})")


@dataclass(frozen=True)
class ActionsJob:
    repository: str
    job_id: str


AttemptSourceKey = ActionsJob | tuple[str, int, str, str, str]


def has_relative_path(source_url: str) -> bool:
    """A browser can remove dot segments and change the apparent run, attempt or job."""
    return any(part in {".", ".."} for part in unquote(urlsplit(source_url).path).split("/"))


def source_link_warning(run: CIStatusRun) -> str | None:
    """Keep historical reports readable without counting ambiguous sources as attempts."""
    if has_relative_path(run.source_url):
        return (
            f"Use a direct source link for {run.run_id}. "
            "Relative path segments can point to a different attempt."
        )
    if not github_actions_run(run.source_url):
        if PREPARED_ACTIONS_JOB_ID.fullmatch(run.run_id):
            return f"Use the numbered GitHub Actions job link for {run.run_id}."
        # A numbered claim on an unrelated GitHub page must not become a generic CI run.
        if _PREPARED_ID.fullmatch(run.run_id) and is_github_actions_host(
            urlsplit(run.source_url).hostname
        ):
            return f"Use a direct GitHub Actions run, attempt or job link for {run.run_id}."
        return None
    source = github_actions_identity(run.source_url, include_subpaths=True, run_id=run.run_id)
    if source is None:
        if github_actions_identity(run.source_url, include_subpaths=True) is not None:
            return (
                f"The GitHub Actions link does not match report {run.run_id}. "
                "Check the run, attempt and job numbers."
            )
        return f"Use a direct GitHub Actions run, attempt or job link for {run.run_id}."
    if source[2] is None and _PREPARED_ID.fullmatch(run.run_id):
        return (
            f"Use a numbered attempt link for GitHub Actions run {source[1]}. "
            f"The report label {run.run_id} cannot establish its attempt."
        )
    return None


def github_actions_link_label(source_url: str) -> str:
    """Describe only the supplied link, independent of row order and report ID."""
    source = github_actions_identity(source_url, include_subpaths=True)
    if source is None:
        return ""
    url = urlsplit(source_url)
    if url.port not in (None, 443) or has_relative_path(source_url):
        return ""
    _, run, attempt = source
    label = f"Run {run} · " + (f"Attempt {attempt}" if attempt else "Attempt absent from link")
    job = github_actions_job_id(url.path)
    return f"{label} · Job {job}" if job else label


def attempt_source_key(run: CIStatusRun) -> AttemptSourceKey:
    """Compare validated HTTPS links without changing original citations or report selectors."""
    url = urlsplit(run.source_url)
    # GitHub addresses a job by repository and job ID. Attempt prefixes and step
    # anchors can change the link, but they cannot establish a second execution.
    if (source := github_actions_run(run.source_url)) and (job := github_actions_job_id(url.path)):
        return ActionsJob(source[0].casefold(), job)
    return url.hostname or "", url.port or 443, url.path or "/", url.query, url.fragment


def numbered_attempt(run: CIStatusRun) -> tuple[tuple[str, str], int] | None:
    """Scope numbered attempts to one HTTPS origin and workflow provider."""
    if source_link_warning(run):
        return None
    url = urlsplit(run.source_url)
    port = url.port or 443
    # A job URL can retain an explicit /attempts/N segment. The job ID alone is opaque.
    source = github_actions_identity(run.source_url, include_subpaths=True, run_id=run.run_id)
    if source is not None:
        # Never group distinct Actions runs by a shared provider label.
        if source[2] is None:
            return None
        return (f"github.com:{port}/actions", source[1]), source[2]
    if match := _PREPARED_ID.fullmatch(run.run_id):
        return (f"{url.hostname}:{port}", match[1]), int(match[2])
    return None


def _missing_intervals(observed: Iterable[int]) -> tuple[tuple[int, int], ...]:
    """Bound the work by supplied report count, never by an untrusted attempt number."""
    intervals = []
    previous = 0
    for number in sorted(set(observed)):
        if previous + 1 < number:
            intervals.append((previous + 1, number - 1))
        previous = number
    return tuple(intervals)


class ActionsGap(BaseModel, frozen=True, extra="forbid"):
    """Locate an absent report without assigning it tests, coverage or a result."""

    run_id: str = Field(pattern=r"^[1-9][0-9]*$")
    first: int = Field(gt=0)
    last: int = Field(gt=0)
    latest_saved: int = Field(gt=0)
    reported_criteria: tuple[str, ...]

    def describe(self) -> str:
        numbers = (
            f"attempt {self.first}" if self.first == self.last
            else f"attempts {self.first} through {self.last}"
        )
        return f"Run {self.run_id} · Missing {numbers}"


class SavedActionsRun(BaseModel, frozen=True, extra="forbid"):
    """Citations from explicit numbered links, including contiguous histories."""

    run_id: str = Field(pattern=r"^[1-9][0-9]*$")
    attempts: tuple[int, ...] = Field(min_length=1)
    report_rows: tuple[int, ...] = Field(min_length=1)
    reported_criteria: tuple[str, ...]

    @property
    def latest_saved(self) -> int:
        return max(self.attempts)


def saved_actions_runs(
    manifest: CIStatusManifest, reviewed_head: str,
) -> tuple[SavedActionsRun, ...]:
    """Only group direct public Actions citations on the selected commit and input."""
    observed: dict[str, set[int]] = defaultdict(set)
    rows: dict[str, list[int]] = defaultdict(list)
    tests: dict[str, set[str]] = defaultdict(set)
    for index, run in enumerate(manifest.runs, 1):
        if run.head_sha != reviewed_head:
            continue
        identity = numbered_attempt(run)
        if not identity or identity[0][0] != "github.com:443/actions":
            continue
        (_, run_id), number = identity
        observed[run_id].add(number)
        rows[run_id].append(index)
        tests[run_id].update(run.outcomes)

    return tuple(
        SavedActionsRun(
            run_id=run_id, attempts=tuple(sorted(numbers)), report_rows=tuple(rows[run_id]),
            reported_criteria=tuple(sorted(
                cid for cid, ids in manifest.expected_tests.items()
                if not tests[run_id].isdisjoint(ids)
            )),
        )
        for run_id, numbers in observed.items()
    )


def missing_actions_attempts(
    manifest: CIStatusManifest, reviewed_head: str,
) -> tuple[ActionsGap, ...]:
    return tuple(
        ActionsGap(
            run_id=run.run_id, first=start, last=end, latest_saved=run.latest_saved,
            reported_criteria=run.reported_criteria,
        )
        for run in saved_actions_runs(manifest, reviewed_head)
        for start, end in _missing_intervals(run.attempts)
    )


def gaps_by_run_id(manifest: CIStatusManifest, reviewed_head: str) -> dict[str, str]:
    """Tie each missing interval to the supplied runs from that workflow and commit."""
    observed: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    reported: dict[tuple[str, str], set[int]] = defaultdict(set)
    notices = {}
    for run in manifest.runs:
        if run.head_sha != reviewed_head:
            continue
        if identity := numbered_attempt(run):
            key, number = identity
            observed[key][run.run_id] = number
            if run.outcomes:
                reported[key].add(number)
        elif warning := source_link_warning(run):
            notices[run.run_id] = warning

    for key, runs in sorted(observed.items()):
        _, name = key
        missing = [
            str(start) if start == end else f"{start} through {end}"
            for start, end in _missing_intervals(runs.values())
        ]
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


def _job_citations(
    manifest: CIStatusManifest,
) -> Iterable[tuple[ActionsJob, CIStatusRun, str, int | None]]:
    for run in manifest.runs:
        key = attempt_source_key(run)
        if isinstance(key, ActionsJob):
            source = github_actions_identity(
                run.source_url, include_subpaths=True, run_id=run.run_id,
            )
            if source:
                yield key, run, source[1], source[2]


def _mixed_commit_jobs(manifest: CIStatusManifest, head: str) -> dict[str, str]:
    """Keep other checkouts out of results while checking shared job identities."""
    other: dict[ActionsJob, set[str]] = defaultdict(set)
    current: dict[str, tuple[ActionsJob, str]] = {}
    for key, run, number, _ in _job_citations(manifest):
        claim = f"run {number} at {run.head_sha}"
        if run.head_sha == head:
            current[run.run_id] = key, claim
        else:
            other[key].add(claim)
    return {
        rid: (
            f"GitHub Actions job {job.job_id} is cited for {claim} and "
            f"{_short_names(other[job])}. Check which commits the job actually tested."
        )
        for rid, (job, claim) in current.items() if job in other
    }


def changed_job_sources(
    previous: CIStatusManifest, current: CIStatusManifest, head: str, *,
    select_previous: bool = False,
) -> dict[str, str]:
    """Return conflicts keyed by the selected input, retaining the supplied chronology."""
    selected, other = (previous, current) if select_previous else (current, previous)
    claims: dict[ActionsJob, set[tuple[str, int | None, str]]] = defaultdict(set)
    for key, run, number, attempt in _job_citations(other):
        claims[key].add((number, attempt, run.head_sha))
    if not claims:
        return {}

    def describe(number: str, attempt: int | None, commit: str) -> str:
        label = f", attempt {attempt}" if attempt else ""
        return f"run {number}{label} at {commit}"

    notices = {}
    for key, run, number, attempt in _job_citations(selected):
        if run.head_sha != head or key not in claims:
            continue
        # Absence of an explicit attempt number is not a conflicting assertion.
        if any(
            prior == number and tested == head
            and (old is None or attempt is None or old == attempt)
            for prior, old, tested in claims[key]
        ):
            continue
        before = _short_names({describe(*claim) for claim in claims[key]})
        after = describe(number, attempt, head)
        if select_previous:
            before, after = after, before
        notices[run.run_id] = (
            f"GitHub Actions job {key.job_id} has different source details across inputs. "
            f"Previous · {before}. Current · {after}. "
            "Check the original job and tested checkout."
        )
    return notices


def _job_results(
    manifest: CIStatusManifest, head: str,
) -> dict[ActionsJob, tuple[CIStatusRun, str, int | None]]:
    # A duplicate source within an input already has its own warning. Do not
    # arbitrarily choose a report for that job based on its input position.
    jobs = {}
    repeated = set()
    for key, run, number, attempt in _job_citations(manifest):
        if run.head_sha != head or source_link_warning(run):
            continue
        if key in jobs:
            repeated.add(key)
        jobs[key] = run, number, attempt
    return {key: value for key, value in jobs.items() if key not in repeated}


def job_result_notices(
    previous: CIStatusManifest, current: CIStatusManifest, head: str, *, by_criterion: bool,
) -> dict[str, list[str]]:
    """Compare overlapping tests in one cited execution, independently of effective results."""
    earlier = _job_results(previous, head)
    if not earlier:
        return {}
    criteria: dict[str, set[str]] = defaultdict(set)
    if by_criterion:
        for manifest in (previous, current):
            for cid, tests in manifest.expected_tests.items():
                for test in tests:
                    criteria[test].add(cid)
    notices: dict[str, list[str]] = defaultdict(list)
    for key, (run, number, attempt) in _job_results(current, head).items():
        if key not in earlier:
            continue
        prior, old_number, old_attempt = earlier[key]
        if number != old_number or (attempt and old_attempt and attempt != old_attempt):
            continue
        changes: dict[str, set[str]] = defaultdict(set)
        for test, new in run.outcomes.items():
            old = prior.outcomes.get(test)
            if old and old != new:
                for group in criteria[test] if by_criterion else (run.run_id,):
                    changes[group].add(f"{test} ({old} → {new})")
        for group, items in changes.items():
            notices[group].append(
                f"GitHub Actions job {key.job_id} reports different results across inputs · "
                f"{_short_names(items)}. Check the previous report ({prior.run_id}) and current "
                f"report ({run.run_id}) against the original job before relying on a retest."
            )
    return dict(notices)


class DisputedJobReport(BaseModel, frozen=True, extra="forbid"):
    side: Literal["previous", "current"]
    job_id: str
    run_id: str
    link_label: str
    head_sha: str
    criteria: tuple[str, ...]


def disputed_job_reports(
    previous: CIStatusManifest, current: CIStatusManifest, head: str,
) -> tuple[DisputedJobReport, ...]:
    """Locate both sides of each disputed job, using only that input's mappings."""
    disputed = changed_job_sources(previous, current, head)
    if not disputed:
        return ()
    jobs = {key for key, run, _, _ in _job_citations(current) if run.run_id in disputed}
    rows = []
    for side, manifest in (("previous", previous), ("current", current)):
        by_test: dict[str, set[str]] = defaultdict(set)
        for cid, tests in manifest.expected_tests.items():
            for test in tests:
                by_test[test].add(cid)
        for key, run, _, _ in _job_citations(manifest):
            if key not in jobs or (side == "current" and run.run_id not in disputed):
                continue
            rows.append(DisputedJobReport(
                side=side, job_id=key.job_id, run_id=run.run_id, head_sha=run.head_sha,
                link_label=github_actions_link_label(run.source_url),
                criteria=tuple(sorted({cid for test in run.outcomes for cid in by_test[test]})),
            ))
    return tuple(sorted(rows, key=lambda row: row.job_id))


def selected_report_manifest(
    current: CIStatusManifest, previous: CIStatusManifest | None, *, select_previous: bool,
) -> CIStatusManifest:
    """Require an explicit pair before inspecting the earlier input."""
    if not select_previous:
        return current
    if previous is None:
        raise ValueError("Selecting the previous input requires a comparison.")
    return previous


def reused_sources_by_run_id(
    manifest: CIStatusManifest, reviewed_head: str, *, previous: CIStatusManifest | None = None,
    select_previous: bool = False,
) -> dict[str, str]:
    """Flag shared report links and repeated GitHub jobs on the reviewed commit."""
    current = manifest
    manifest = selected_report_manifest(current, previous, select_previous=select_previous)
    runs = [run for run in manifest.runs if run.head_sha == reviewed_head]
    sources = {run.run_id: attempt_source_key(run) for run in runs}
    citations: dict[AttemptSourceKey, set[str]] = defaultdict(set)
    for run_id, source in sources.items():
        citations[source].add(run_id)
    workflows: dict[tuple[str, str], list[str]] = defaultdict(list)
    repeated: dict[tuple[tuple[str, str], str], set[int]] = defaultdict(set)
    whole_attempts: set[tuple[tuple[str, str], int]] = set()
    job_attempts: set[tuple[tuple[str, str], int]] = set()
    notices = {}
    for run in runs:
        source = sources[run.run_id]
        identity = numbered_attempt(run)
        if identity:
            workflows[identity[0]].append(run.run_id)
            if isinstance(source, ActionsJob):
                job_attempts.add(identity)
            elif github_actions_run(run.source_url):
                whole_attempts.add(identity)
        if len(citations[source]) < 2:
            continue
        if identity:
            key, number = identity
            label = (
                f"GitHub Actions job {source.job_id}"
                if isinstance(source, ActionsJob) else "a source link"
            )
            repeated[key, label].add(number)
        elif isinstance(source, ActionsJob):
            notices[run.run_id] = f"GitHub Actions job {source.job_id} appears more than once."
        else:
            reports = _short_names(citations[source])
            notices[run.run_id] = f"Reports {reports} cite the same source link."

    notes: dict[tuple[str, str], list[str]] = defaultdict(list)
    # As in guided preparation, parallel reports need separate job citations.
    for key, number in sorted(whole_attempts & job_attempts):
        notes[key].append(
            f"Run {key[1]} attempt {number} cites both the whole attempt and individual jobs. "
            "Keep a single attempt report or cite distinct GitHub Actions jobs."
        )
    for (key, label), attempts in sorted(repeated.items()):
        numbers = ", ".join(map(str, sorted(attempts)))
        noun = "attempt" if len(attempts) == 1 else "attempts"
        notes[key].append(f"Run {key[1]} reuses {label} for {noun} {numbers}.")
    for key, items in notes.items():
        notices.update(dict.fromkeys(workflows[key], " ".join(items)))
    extra = []
    if len(runs) != len(manifest.runs):
        extra.append(_mixed_commit_jobs(manifest, reviewed_head))
    if previous is not None:
        extra.append(changed_job_sources(
            previous, current, reviewed_head, select_previous=select_previous,
        ))
    for warnings in extra:
        for rid, warning in warnings.items():
            notices[rid] = f"{notices[rid]} {warning}" if rid in notices else warning
    return notices


def previous_source_notices(previous: Iterable[str], current: Iterable[str]) -> tuple[str, ...]:
    """Keep prior source issues visible without treating them as current evidence gaps."""
    return tuple(f"Previous input · {note}" for note in sorted(set(previous).difference(current)))


class AttemptHistory(BaseModel, frozen=True):
    source_warnings: tuple[str, ...] = ()
    previous_sources: tuple[str, ...] = ()
    job_changes: tuple[str, ...] = ()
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
        return bool(self.source_warnings or self.job_changes) or (
            bool(self.gaps) and self.recovery != "filled"
        )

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
    previous_row: int = Field(gt=0, strict=True)
    current_rows: tuple[int, ...]
    skip_only: bool = False
    notice: str
    missing_tests: frozenset[str]
    covered_by_current_gap: bool


def _short_names(items: set[str]) -> str:
    names = ", ".join(sorted(items)[:3])
    return f"{names} and {len(items) - 3} more" if len(items) > 3 else names


def _unnumbered_job_losses(
    previous: CIStatusManifest, current: CIStatusManifest, head: str,
) -> dict[str, tuple[str, frozenset[str], int]]:
    """Use the cited job when a link lacks an attempt. Never infer a retry number."""
    earlier = _job_results(previous, head)
    if not earlier:
        return {}
    losses = {}
    positions = {run.run_id: i for i, run in enumerate(current.runs, 1)}
    for job, (run, number, attempt) in _job_results(current, head).items():
        if job not in earlier:
            continue
        prior, previous_number, previous_attempt = earlier[job]
        if number != previous_number or (attempt is not None and previous_attempt is not None):
            continue
        missing = prior.outcomes.keys() - run.outcomes.keys()
        if missing:
            label = f"Run {number} job {job.job_id} ({prior.run_id})"
            losses[prior.run_id] = (
                f"{label} no longer reports {_short_names(missing)}.", frozenset(missing),
                positions[run.run_id],
            )
    return losses


def missing_attempt_results(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> tuple[AttemptLoss, ...]:
    """Identify earlier results missing from shared workflows on the reviewed commit."""
    latest: dict[tuple[str, str], int] = {}
    reported: dict[tuple[tuple[str, str], int], set[str]] = defaultdict(set)
    executed: dict[tuple[tuple[str, str], int], set[str]] = defaultdict(set)
    attempt_rows: dict[tuple[tuple[str, str], int], list[int]] = defaultdict(list)
    for row, run in enumerate(current.runs, 1):
        if run.head_sha != reviewed_head:
            continue
        if identity := numbered_attempt(run):
            attempt_rows[identity].append(row)
            key, number = identity
            latest[key] = max(latest.get(key, 0), number)
            # One attempt can distribute its tests across several cited jobs.
            reported[identity].update(run.outcomes)
            executed[identity].update(
                test for test, outcome in run.outcomes.items() if outcome != "skipped"
            )

    job_losses = _unnumbered_job_losses(previous, current, reviewed_head)
    losses = []
    for position, run in enumerate(previous.runs, 1):
        if run.head_sha != reviewed_head:
            continue
        job_loss = job_losses.get(run.run_id)
        if job_loss:
            notice, lost, current_row = job_loss
            losses.append(AttemptLoss(
                previous_row=position, notice=notice, missing_tests=lost,
                current_rows=(current_row,), covered_by_current_gap=False,
            ))
        identity = numbered_attempt(run)
        if identity is None or identity[0] not in latest:
            continue
        key, number = identity
        label = f"Run {key[1]} attempt {number} ({run.run_id})"
        results = reported.get(identity)
        if results:
            # A skip is a reported observation, but cannot replace an execution
            # previously cited for this exact attempt. A new targeted retry is separate.
            skipped = {
                test for test, outcome in run.outcomes.items()
                if outcome != "skipped" and test in results and test not in executed[identity]
            }
            if skipped:
                losses.append(AttemptLoss(
                    previous_row=position, current_rows=tuple(attempt_rows[identity]),
                    skip_only=True,
                    notice=f"{label} now reports only a skip for {_short_names(skipped)}.",
                    missing_tests=frozenset(skipped), covered_by_current_gap=False,
                ))
        missing = run.outcomes.keys() - (results or set())
        if job_loss:
            # Do not count the same dropped observation again at attempt level.
            missing.difference_update(job_loss[1])
            if not missing:
                continue
        if results is None:
            notice = f"{label} is absent from the current input."
        elif not missing:
            continue
        elif not results:
            notice = f"{label} has no reported results in the current input."
        else:
            notice = f"{label} no longer reports {_short_names(missing)}."
        losses.append(AttemptLoss(
            previous_row=position, notice=notice, missing_tests=frozenset(missing),
            current_rows=tuple(attempt_rows[identity]),
            covered_by_current_gap=not results and number <= latest[key],
        ))
    return tuple(losses)


def unconfirmed_previous_gaps(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
    *, disputed_reports: frozenset[str] = frozenset(),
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
    # up to a supplied attempt number. A distinct link is insufficient if the job
    # previously described a different run, attempt or tested commit.
    disputed = reused_sources_by_run_id(current, reviewed_head, previous=previous)
    sources = Counter(attempt_source_key(run) for run in current.runs)
    remaining = gaps_by_run_id(current, reviewed_head)
    for run in current.runs:
        if run.head_sha != reviewed_head:
            continue
        invalid = (
            not run.outcomes or sources[attempt_source_key(run)] > 1
            or run.run_id in remaining or run.run_id in disputed or run.run_id in disputed_reports
        )
        if invalid and (identity := numbered_attempt(run)):
            unresolved.add(identity[0])
    # An ambiguous link has no reliable original workflow identity.
    return {
        rid: note for rid, note in affected.items()
        if rid not in originals or originals[rid] in unresolved
    }


def comparison_history(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
    *, disputed_reports: frozenset[str] = frozenset(),
) -> AttemptHistory:
    before = attempt_history_gaps(previous, reviewed_head)
    sources = reused_sources_by_run_id(current, reviewed_head, previous=previous)
    source_warnings = tuple(dict.fromkeys(sources.values()))
    after = attempt_history_gaps(current, reviewed_head)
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
        if unconfirmed_previous_gaps(
            previous, current, reviewed_head, disputed_reports=disputed_reports,
        ):
            recovery = "unconfirmed"
        elif not losses:
            recovery = "filled"
    return AttemptHistory(
        gaps=gaps, recovery=recovery, source_warnings=source_warnings,
        job_changes=tuple(
            note for notes in job_result_notices(
                previous, current, reviewed_head, by_criterion=False,
            ).values() for note in notes
        ),
        previous_sources=previous_source_notices(
            reused_sources_by_run_id(previous, reviewed_head).values(), source_warnings,
        ),
    )


def comparison_history_gaps(
    previous: CIStatusManifest, current: CIStatusManifest, reviewed_head: str,
) -> tuple[str, ...]:
    return comparison_history(previous, current, reviewed_head).gaps
