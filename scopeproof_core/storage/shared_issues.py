"""Offline review of confirmed issue wording across independently decided PRs."""

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from scopeproof_core.github.discovery import saved_issue_number
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    CriterionType,
    LocalReviewId,
    Priority,
    ReviewState,
)
from scopeproof_core.storage.ci_queue import CIQueue, ci_queue
from scopeproof_core.storage.discovery import DISCOVERY_PAGE_SIZE
from scopeproof_core.storage.evidence_reuse import SelectedBuild
from scopeproof_core.storage.review_handoff import (
    MAX_HANDOFF_BYTES,
    HandoffCriterion,
    HandoffRecord,
    ReviewHandoff,
    handoff_from_sources,
)
from scopeproof_core.verification.rule_pairs import RuleSearch


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class IssueBuild(SelectedBuild):
    issue_revision: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
    source_group: int = Field(gt=0)
    criteria_group: int = Field(gt=0)
    unassigned_report_issues: int = Field(ge=0)
    has_cautions: bool


class IssueMatch(_Row):
    review_id: LocalReviewId
    priority: Priority
    criterion_type: CriterionType
    check: HandoffCriterion


class IssueRule(_Row):
    matches: tuple[IssueMatch, ...] = Field(min_length=1)
    missing_verbatim: tuple[LocalReviewId, ...]
    definitions_differ: bool
    decisions_differ: bool


class SharedIssue(_Row):
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    issue_number: int = Field(gt=0)
    builds: tuple[IssueBuild, ...] = Field(min_length=2, max_length=DISCOVERY_PAGE_SIZE)
    rules: tuple[IssueRule, ...] = Field(min_length=1)


class SharedIssues(_Row):
    format: Literal["scopeproof-shared-issues-v1"] = "scopeproof-shared-issues-v1"
    issues: tuple[SharedIssue, ...]
    excluded: tuple[LocalReviewId, ...]
    scope: str = (
        "Saved analyses of distinct PRs citing the same dated GitHub issue. Group numbers "
        "compare saved source text and confirmed criteria within one issue, in no time order. "
        "Exact wording is a lead only. A missing match may be rewritten or out of scope. "
        "Decisions and evidence apply separately to each build. Check current issue, head "
        "and CI independently."
    )

    ci: CIQueue | None = Field(default=None, exclude_if=lambda v: v is None)

    def with_ci(
        self, sources: Mapping[str, ReviewState], reports: Mapping[str, Sequence[bytes]],
    ) -> "SharedIssues":
        """Keep one CI queue across groups, keyed by exact saved review and local check ID."""
        builds = {b.review_id: b for issue in self.issues for b in issue.builds}
        selected = {key: value for key, value in sources.items() if key in builds}
        if selected.keys() != builds.keys() or reports.keys() - selected.keys():
            raise ValueError("Choose CI files only for the reviews sharing a saved issue.")
        queue = ci_queue(selected, reports)
        if any(r.fingerprint != builds[r.review_id].state_fingerprint for r in queue.reviews):
            raise ValueError("Reload the selected issue reviews before comparing CI.")
        return self.model_copy(update={"ci": queue})

    def export(self) -> str:
        text = self.model_dump_json(indent=2)
        if len(text.encode()) + 1 > MAX_HANDOFF_BYTES:
            raise ValueError("Issue comparison exceeds 1 MiB. Choose fewer saved reviews.")
        return text


def _rule(matches: list[IssueMatch], builds: list[IssueBuild]) -> IssueRule:
    present = {m.review_id for m in matches}
    definitions = {(m.priority, m.criterion_type, m.check.required_level) for m in matches}
    recorded = {m.check.decision for m in matches if m.check.decision is not None}
    return IssueRule(
        matches=tuple(matches),
        missing_verbatim=tuple(b.review_id for b in builds if b.review_id not in present),
        definitions_differ=len(definitions) > 1, decisions_differ=len(recorded) > 1,
    )


def _compare(
    number: int, rows: list[HandoffRecord], sources: Mapping[str, ReviewState],
) -> SharedIssue:
    # Equality groups avoid exporting text or searchable hashes of the wording.
    texts: dict[str, int] = {}
    definitions: dict[str, int] = {}
    rules: dict[str, list[IssueMatch]] = {}
    builds = []
    for row in rows:
        state = sources[row.review_id]
        origin = state.review.criteria_source_provenance
        if not state.bundle or not origin or not origin.source_revision:
            raise ValueError("Reload confirmed issue analyses.")
        builds.append(IssueBuild(
            review_id=row.review_id, repository=row.repository, pr_number=row.pr_number,
            revision=row.criteria_revision_number, head_sha=row.head_sha,
            state_fingerprint=row.state_fingerprint, input_origin=row.input_origin,
            recorded_final_acceptance=row.recorded_final_acceptance,
            issue_revision=origin.source_revision,
            unassigned_report_issues=len(row.unassigned_reports),
            has_cautions=bool(row.cautions),
            source_group=texts.setdefault(origin.source_text_sha256, len(texts) + 1),
            criteria_group=definitions.setdefault(
                origin.normalized_criteria_sha256, len(definitions) + 1,
            ),
        ))
        for criterion, check in zip(state.bundle.criteria, row.criteria, strict=True):
            rules.setdefault(criterion.text, []).append(IssueMatch(
                review_id=row.review_id, priority=criterion.priority,
                criterion_type=criterion.criterion_type, check=check,
            ))
    return SharedIssue(
        repository=rows[0].repository, issue_number=number, builds=tuple(builds),
        rules=tuple(_rule(matches, builds) for matches in rules.values()),
    )


def shared_issues(packet: ReviewHandoff, sources: Mapping[str, ReviewState]) -> SharedIssues:
    """Read only the selected saved confirmations. Do not infer a live link or shared scope."""
    packet.export()
    expected = {r.review_id: r.state_fingerprint for r in packet.records}
    current = handoff_from_sources(sources, expected)
    groups: dict[tuple[str, int], list[HandoffRecord]] = {}
    for row in sorted(current.records, key=lambda r: (r.pr_number, r.review_id)):
        issue = saved_issue_number(sources[row.review_id].review)
        if issue and row.criteria:
            groups.setdefault((row.repository.casefold(), issue), []).append(row)
    issues = tuple(
        _compare(number, rows, sources)
        for (_, number), rows in sorted(groups.items())
        if len({r.pr_number for r in rows}) > 1
    )
    included = {b.review_id for issue in issues for b in issue.builds}
    return SharedIssues(issues=issues, excluded=tuple(sorted(expected.keys() - included)))


def issue_rewrites(
    packet: ReviewHandoff, sources: Mapping[str, ReviewState], anchor: str, cid: str,
    reviewer: str,
) -> tuple[RuleSearch, tuple[tuple[str, str], ...]]:
    """Search only missing exact matches from different PRs sharing the confirmed issue."""
    comparison = shared_issues(packet, sources)
    for issue in comparison.issues:
        origin = next((b for b in issue.builds if b.review_id == anchor), None)
        if origin is None:
            continue
        rule = next((r for r in issue.rules if any(
            m.review_id == anchor and m.check.criterion_id == cid for m in r.matches
        )), None)
        if not rule:
            break
        wording = {}
        positions = []
        for build in issue.builds:
            rid = build.review_id
            if rid not in rule.missing_verbatim or build.pr_number == origin.pr_number:
                continue
            for c in sources[rid].bundle.criteria:
                wording[f"PR #{build.pr_number} · {rid} · {c.criterion_id}"] = c.text
                positions.append((rid, c.criterion_id))
        if not wording:
            break
        source = next(c.text for c in sources[anchor].bundle.criteria if c.criterion_id == cid)
        pin = sha256(comparison.export().encode()).hexdigest()
        search = RuleSearch.for_build(
            source, wording, selection=f"issue:{pin}:{anchor}:{cid}",
            other="missing-exact-wording", reviewer=reviewer,
        )
        return search, tuple(positions)
    raise ValueError("Choose wording missing from another PR citing the same issue.")
