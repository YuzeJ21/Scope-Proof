"""Standalone HTML for externally supplied CI status for one reviewed build."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from hashlib import sha256
from html import escape
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from scopeproof_core.gates.validation import validated_review_bundle
from scopeproof_core.importers.ci_attempt import is_opaque_junit_id
from scopeproof_core.reviews.ci_history import (
    AttemptHistory,
    gaps_by_run_id,
    github_actions_link_label,
    reused_sources_by_run_id,
)
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    EXACT_HEAD_PATTERN,
    MAX_CI_STATUS_BYTES,
    MAX_GUIDED_ATTEMPTS,
    CIFollowUpSummary,
    CIStatusManifest,
    CIStatusRun,
    CIStatusRunReference,
    CITestStatus,
    CriterionCIStatus,
    MappingAudit,
    MappingChange,
    ReportFingerprints,
    changed_links_sha256,
    criterion_ci_statuses,
    identical_report_warnings,
    load_ci_status_manifest,
    outcome_gaps,
    project_ci_statuses,
    summarize_ci_follow_up,
)
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    Criterion,
    EvidenceLevel,
    ReviewBundle,
    normalized_criteria_sha256,
)

CIStatusSnapshotSource = Literal["manual-upload", "configured-local", "local-file"]
_SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_SOURCE_LABELS = {
    "manual-upload": "Manual upload",
    "configured-local": "Configured local folder",
    "local-file": "Local file",
}
_TITLE = "ScopeProof CI Status Snapshot"
_EVIDENCE_BOUNDARY = (
    "Externally supplied CI results. ScopeProof does not authenticate the manifest "
    "or run the tests. This snapshot does not record an acceptance decision."
)


class CIStatusSnapshotCriterion(CriterionCIStatus):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    criterion_text: str = Field(min_length=1)


def _cited_runs(
    statuses: list[CriterionCIStatus], manifest: CIStatusManifest,
) -> tuple[CIStatusRunReference, ...]:
    cited_ids = {run_id for status in statuses for test in status.tests for run_id in test.run_ids}
    return tuple(
        CIStatusRunReference(run_id=run.run_id, head_sha=run.head_sha, source_url=run.source_url)
        for run in sorted(manifest.runs, key=lambda run: run.run_id)
        if run.run_id in cited_ids
    )


class _SnapshotContext(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, hide_input_in_errors=True,
    )

    review_id: str = Field(min_length=1)
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    pr_number: int = Field(gt=0)
    reviewed_head_sha: str = Field(pattern=EXACT_HEAD_PATTERN)
    criteria_revision_number: Annotated[int, Field(gt=0)] | Literal["unknown"]
    criteria_sha256: _SHA256
    manifest_sha256: _SHA256
    source: CIStatusSnapshotSource


class CIStatusSnapshot(_SnapshotContext):
    criteria: tuple[CIStatusSnapshotCriterion, ...]
    cited_runs: tuple[CIStatusRunReference, ...]

    # Retain only the inputs needed to reproduce the projection, never the saved review.
    original_context: _SnapshotContext = Field(repr=False)
    confirmed_criteria: tuple[Criterion, ...] = Field(repr=False)
    manifest: CIStatusManifest = Field(repr=False)
    manifest_payload: bytes = Field(min_length=1, max_length=MAX_CI_STATUS_BYTES, repr=False)

    @model_validator(mode="after")
    def validate_projection(self) -> CIStatusSnapshot:
        if any(getattr(self, name) != value for name, value in self.original_context):
            raise ValueError("snapshot context differs from the original review or CI input")
        if (
            sha256(self.manifest_payload).hexdigest() != self.manifest_sha256
            or load_ci_status_manifest(self.manifest_payload) != self.manifest
        ):
            raise ValueError("snapshot digest or assertions differ from supplied manifest bytes")
        ids = [criterion.criterion_id for criterion in self.confirmed_criteria]
        if (
            self.manifest.repository.casefold() != self.repository.casefold()
            or self.manifest.pr_number != self.pr_number
            or self.manifest.criteria_sha256 != self.criteria_sha256
            or normalized_criteria_sha256(self.confirmed_criteria) != self.criteria_sha256
            or self.manifest.expected_tests.keys() - set(ids)
            or not any(run.head_sha == self.reviewed_head_sha for run in self.manifest.runs)
        ):
            raise ValueError("snapshot inputs do not match the reviewed build and criteria")
        statuses = project_ci_statuses(ids, self.reviewed_head_sha, self.manifest)
        if len(statuses) != len(self.criteria) or any(
            row.criterion_id != status.criterion_id or row.criterion_text != criterion.text
            or row.status != status.status or row.tests != status.tests
            for row, criterion, status in zip(
                self.criteria, self.confirmed_criteria, statuses, strict=True,
            )
        ):
            raise ValueError("snapshot results differ from the confirmed criteria or CI manifest")
        if self.cited_runs != _cited_runs(statuses, self.manifest):
            raise ValueError("snapshot CI run citations differ from the supplied manifest")
        return self


def build_ci_status_snapshot(
    bundle: ReviewBundle,
    manifest: CIStatusManifest,
    *,
    manifest_payload: bytes,
    source: CIStatusSnapshotSource,
) -> CIStatusSnapshot:
    """Project a validated manifest without changing the recorded review."""
    bundle = validated_review_bundle(bundle)
    manifest = CIStatusManifest.model_validate(manifest.model_dump())
    statuses = criterion_ci_statuses(bundle, manifest)
    review = bundle.review
    if not any(run.head_sha == review.head_sha for run in manifest.runs):
        raise ValueError("CI status snapshot requires an exact-head run")

    context = _SnapshotContext(
        review_id=review.review_id,
        repository=review.repository,
        pr_number=review.pr_number,
        reviewed_head_sha=review.head_sha,
        criteria_revision_number=bundle.criteria_revision_number,
        criteria_sha256=manifest.criteria_sha256,
        manifest_sha256=sha256(manifest_payload).hexdigest(),
        source=source,
    )
    return CIStatusSnapshot(
        **context.model_dump(),
        original_context=context,
        confirmed_criteria=tuple(bundle.criteria),
        manifest=manifest,
        manifest_payload=manifest_payload,
        criteria=tuple(
            CIStatusSnapshotCriterion(
                criterion_id=status.criterion_id,
                criterion_text=criterion.text,
                status=status.status,
                tests=status.tests,
            )
            for criterion, status in zip(bundle.criteria, statuses, strict=True)
        ),
        cited_runs=_cited_runs(statuses, manifest),
    )


def supplementary_skip_runs(
    manifest: CIStatusManifest, head: str,
) -> dict[str, tuple[str, ...]]:
    """Keep skip locations separate from same-commit pass and failure citations."""
    skips: dict[str, list[str]] = {}
    executed = set()
    for run in manifest.runs:
        if run.head_sha != head:
            continue
        for test, outcome in run.outcomes.items():
            if outcome == "skipped":
                skips.setdefault(test, []).append(run.run_id)
            else:
                executed.add(test)
    return {test: tuple(ids) for test, ids in skips.items() if test in executed}


def reported_skips(manifest: CIStatusManifest, head: str) -> Counter[str]:
    """Count skips alongside a reported pass or failure on the same commit."""
    runs = supplementary_skip_runs(manifest, head)
    return Counter({test: len(ids) for test, ids in runs.items()})


def ci_test_reason(test: CITestStatus, skips: Mapping[str, int]) -> str:
    """Explain skips outside an effective pass, failure or conflict without citing new runs."""
    count = skips.get(test.test_id, 0)
    if not count or test.status == "skipped" or not test.run_ids:
        return test.reason
    noun = "report" if count == 1 else "reports"
    return f"{test.reason} {count} other {noun} explicitly skipped this test on this commit."


def ci_run_label(test: CITestStatus, run: CIStatusRun, *, number: int | None = None) -> str:
    """Identify which side of a conflict a cited run reported for this test."""
    label = run.run_id if number is None else f"[{number}]"
    if test.status == "unknown" and test.run_ids:
        return f"{label} ({CI_STATUS_LABELS[run.outcomes[test.test_id]]})"
    return label


_NumberedRuns = dict[str, tuple[int, CIStatusRun]]


def _test_run_links(test: CITestStatus, runs: _NumberedRuns) -> str:
    links = []
    for run_id in test.run_ids:
        number, run = runs[run_id]
        label = ci_run_label(test, run, number=number)
        links.append(f'<a href="#ci-run-{number}">{escape(label)}</a>')
    return ", ".join(links) or "None"


def attempt_outcome_label(head: str, commit: str, outcome: str | None) -> str:
    """Preserve the commit boundary even when displaying one result out of context."""
    label = CI_STATUS_LABELS.get(outcome, "No result")
    return label if commit == head else f"Other commit ({label})"


def format_attempt_outcomes(
    test_ids: set[str], head: str, reports: Sequence[tuple[str, Mapping[str, str]]],
) -> dict[str, str]:
    """Number rows in supplied order, including skipped and absent observations."""
    labels = {}
    for test_id in test_ids:
        entries = []
        for index, (commit, outcomes) in enumerate(reports, 1):
            outcome = attempt_outcome_label(head, commit, outcomes.get(test_id))
            entries.append(f"#{index} {outcome}")
        labels[test_id] = " · ".join(entries) or "No reports"
    return labels


class AttemptReview(BaseModel, frozen=True):
    run_id: str
    warning: str
    observations: tuple[str, ...]


def attempts_to_inspect(manifest: CIStatusManifest, head: str) -> tuple[AttemptReview, ...]:
    """Explain exact-commit workflow warnings separately from effective result citations."""
    gaps = gaps_by_run_id(manifest, head)
    repeated = reused_sources_by_run_id(manifest, head)
    if not gaps and not repeated:
        return ()
    criteria: dict[str, list[str]] = {}
    for cid, tests in sorted(manifest.expected_tests.items()):
        for test in tests:
            criteria.setdefault(test, []).append(cid)
    details = []
    for run in manifest.runs:
        warnings = [notes[run.run_id] for notes in (gaps, repeated) if run.run_id in notes]
        if not warnings:
            continue
        details.append(AttemptReview(
            run_id=run.run_id, warning=" ".join(warnings),
            observations=tuple(
                f"{test} · {CI_STATUS_LABELS[outcome]} · {', '.join(criteria[test])}"
                for test, outcome in sorted(run.outcomes.items())
            ) or ("No tests reported",),
        ))
    return tuple(details)


def _attempts_html(snapshot: CIStatusSnapshot, runs: _NumberedRuns) -> list[str]:
    details = attempts_to_inspect(snapshot.manifest, snapshot.reviewed_head_sha)
    if not details:
        return []
    sources = {run.run_id: run.source_url for run in snapshot.manifest.runs}
    lines = [
        "<h2>Attempts to inspect</h2>",
        "<p>These reports explain workflow warnings. See each test's cited runs for its "
        "effective result.</p>",
        '<div class="table-scroll" role="region" tabindex="0" aria-label="Attempt reports">',
        '<table aria-label="Attempts to inspect"><thead><tr><th scope="col">Attempt</th>',
        '<th scope="col">Reported tests</th><th scope="col">Check</th></tr></thead><tbody>',
    ]
    for item in details:
        href = (f"#ci-run-{runs[item.run_id][0]}" if item.run_id in runs
                else sources[item.run_id])
        label = github_actions_link_label(sources[item.run_id])
        source = f"<br>GitHub Actions link · {escape(label)}" if label else ""
        observations = "<br>".join(map(escape, item.observations))
        lines.append(
            f'<tr><td><a href="{escape(href)}">{escape(item.run_id)}</a>{source}</td>'
            f"<td>{observations}</td><td>{escape(item.warning)}</td></tr>"
        )
    return [*lines, "</tbody></table></div>"]


def _follow_up_html(
    follow_up: CIFollowUpSummary, runs: _NumberedRuns, *, history: AttemptHistory,
    skips: Mapping[str, int], links_changed: bool, source_concerns: bool,
) -> list[str]:
    lines = ['<section aria-labelledby="ci-follow-up"><h2 id="ci-follow-up">CI follow-up</h2>']
    if links_changed:
        lines.append('<p><a href="#changed-links">Review the original test assignments</a>.</p>')
    if follow_up.tests:
        lines.extend([
            '<div class="table-scroll" role="region" tabindex="0" aria-label="CI follow-up table">',
            '<table aria-label="CI tests needing follow-up">',
            '<thead><tr><th scope="col">Expected test</th><th scope="col">Mapped criteria</th>',
            '<th scope="col">CI status</th><th scope="col">Why</th>',
            '<th scope="col">CI runs</th></tr></thead><tbody>',
        ])
        for test in follow_up.tests:
            criteria = escape(", ".join(test.criterion_ids))
            lines.append(
                f"<tr><td><code>{escape(test.test_id)}</code></td><td>{criteria}</td>"
                f'<td class="ci-status">{CI_STATUS_LABELS[test.status]}</td>'
                f"<td>{escape(ci_test_reason(test, skips))}</td>"
                f"<td>{_test_run_links(test, runs)}</td></tr>"
            )
        lines.append("</tbody></table></div>")
    elif not history.needs_review and not links_changed and not source_concerns:
        lines.append("<p>All mapped CI tests reported a pass for this commit.</p>")
    if history.guidance:
        lines.append(f"<p>{escape(history.guidance)}</p>")
    if follow_up.unmapped_criterion_ids:
        criteria = escape(", ".join(follow_up.unmapped_criterion_ids))
        lines.append(f"<p>No CI tests are mapped to {criteria}.</p>")
    lines.append("</section>")
    return lines


def _verification_requirements(criteria: tuple[Criterion, ...]) -> list[str]:
    """Show what the confirmed scope asks for without inferring any recorded decision."""
    rows = []
    for level, label in (
        (EvidenceLevel.E3, "recorded runtime verification"),
        (EvidenceLevel.E4, "explicit human acceptance"),
    ):
        links = [
            f'<a href="#criterion-{number}">{escape(criterion.criterion_id)}</a>'
            for number, criterion in enumerate(criteria, 1)
            if criterion.required_evidence_level is level
        ]
        if links:
            rows.append(f"<li>{level.value} requires {label} · {', '.join(links)}</li>")
    if not rows:
        return []
    return [
        "<h2>Verification requirements</h2>",
        "<p>A reported pass cannot establish these requirements. Check the saved review "
        "for observations and decisions on this commit.</p>",
        "<ul>", *rows, "</ul>",
    ]


def _criterion_html(
    criterion: CIStatusSnapshotCriterion, number: int, runs: _NumberedRuns,
    skips: Mapping[str, int], required: EvidenceLevel, *, show_positions: bool,
) -> list[str]:
    heading = f"criterion-{number}"
    lines = [
        f'<section aria-labelledby="{heading}">',
        f'<h2 id="{heading}">{escape(criterion.criterion_id)}</h2>',
        f'<p class="criterion-text">{escape(criterion.criterion_text)}</p>',
        f"<p>Required evidence · {required.value}</p>",
        f"<p>CI status <strong>{CI_STATUS_LABELS[criterion.status]}</strong></p>",
    ]
    if not criterion.tests:
        lines.extend([
            "<p>The manifest does not identify expected tests for this criterion.</p>",
            "</section>",
        ])
        return lines
    lines.extend([
        '<div class="table-scroll" role="region" tabindex="0" '
        f'aria-label="CI tests for {escape(criterion.criterion_id)}">',
        '<table aria-label="Expected CI tests">',
        '<thead><tr><th scope="col">Expected test</th><th scope="col">CI status</th>',
        '<th scope="col">Why</th><th scope="col">CI runs</th></tr></thead><tbody>',
    ])
    for index, test in enumerate(criterion.tests, 1):
        position = (
            f"<small>{escape(criterion.criterion_id)} #{index}</small><br>"
            if show_positions else ""
        )
        lines.append(
            f"<tr><td>{position}<code>{escape(test.test_id)}</code></td>"
            f'<td class="ci-status">{CI_STATUS_LABELS[test.status]}</td>'
            f"<td>{escape(ci_test_reason(test, skips))}</td>"
            f"<td>{_test_run_links(test, runs)}</td></tr>"
        )
    lines.extend(["</tbody></table></div>", "</section>"])
    return lines


def mapping_changes_html(changes: tuple[MappingChange, ...]) -> str:
    if not changes:
        return ""
    by_source: dict[str | None, list[MappingChange]] = {}
    for row in changes:
        by_source.setdefault(row.run_id, []).append(row)
    affected = sorted({cid for row in changes for cid in row.affected})
    lines = [
        '<section id="changed-links"><h2>Changed test links</h2>',
        f"<p>Changed links SHA-256 · <code>{changed_links_sha256(changes)}</code></p>",
        f"<p>Recheck {escape(', '.join(affected))} before relying on the selected links. "
        "Reassigning a test does not change its reported result. "
        "Only differences from the supplied sources are shown. Matching run details cannot "
        "authenticate an upload. The prepared JSON contains only the selected links.</p>",
    ]
    for source, rows in by_source.items():
        name = f"Report · {escape(source)}" if source else "Mapping template"
        lines.extend([
            f"<h3>{name}</h3><p>Input SHA-256 · <code>{rows[0].source_sha256}</code></p>",
            f'<div class="table-scroll" role="region" tabindex="0" aria-label="Links for {name}">',
            f'<table aria-label="Assignments from {name}"><thead><tr>',
            '<th scope="col">Test</th><th scope="col">Reported result</th>',
            '<th scope="col">Supplied links</th><th scope="col">Selected links</th>',
            "</tr></thead><tbody>",
        ])
        for row in rows:
            lines.append(
                f"<tr><td>{escape(row.test_id)}</td><td>{escape(row.result_label)}</td>"
                f"<td>{escape(', '.join(row.declared))}</td>"
                f"<td>{escape(', '.join(row.selected))}</td></tr>"
            )
        lines.append("</tbody></table></div>")
    return "".join(lines) + "</section>"


def shared_zip_sources(
    manifest: CIStatusManifest, sources: Mapping[str, str], *, select_previous: bool = False,
) -> dict[str, str]:
    """Explain shared archive bytes by row number, without exporting local ZIP details."""
    side = "previous" if select_previous else "current"
    rows: dict[str, list[str]] = {}
    for position, run in enumerate(manifest.runs, 1):
        if digest := sources.get(run.run_id):
            rows.setdefault(digest, []).append(str(position))
    return {
        digest: (
            f"Report rows {', '.join(group)} share the same ZIP in the {side} input. "
            "Check each report against the original job before counting separate executions."
        )
        for digest, group in rows.items() if len(group) > 1
    }


class ZipSourceWarnings(BaseModel, frozen=True, extra="forbid", strict=True):
    """Bounded historical warnings only. Exclude archive members and raw API responses."""

    review_id: str = Field(min_length=1)
    repository: str = Field(pattern=GITHUB_REPOSITORY_PATTERN)
    head_sha: str = Field(pattern=EXACT_HEAD_PATTERN)
    checked_at: AwareDatetime | None
    reports_sha256: _SHA256
    report_zips: tuple[tuple[Annotated[str, Field(min_length=1, max_length=160)], _SHA256], ...] = (
        Field(default=(), max_length=MAX_GUIDED_ATTEMPTS, repr=False)
    )
    notices: tuple[tuple[_SHA256, Annotated[str, Field(min_length=1, max_length=8192)]], ...] = (
        Field(max_length=2 * MAX_GUIDED_ATTEMPTS)
    )

    @property
    def affected_runs(self) -> frozenset[str]:
        return frozenset(run for run, _ in self.report_zips)

    @model_validator(mode="after")
    def validate_sources(self) -> ZipSourceWarnings:
        if bool(self.notices) != (self.checked_at is not None):
            raise ValueError("GitHub ZIP notices require their original inspection time.")
        if not self.notices and not self.report_zips:
            raise ValueError("A ZIP warning needs a source.")
        if len(self.affected_runs) != len(self.report_zips):
            raise ValueError("A report can have only one ZIP source.")
        counts = Counter(digest for _, digest in self.report_zips)
        inspected = {digest for digest, _ in self.notices}
        if counts and inspected - counts.keys():
            raise ValueError("An inspected ZIP is absent from the selected report sources.")
        if any(count < 2 and digest not in inspected for digest, count in counts.items()):
            raise ValueError("Local ZIP reuse needs at least two reports.")
        return self

    def html(self, snapshot: CIStatusSnapshot, reports: ReportFingerprints | None) -> str:
        checked = ZipSourceWarnings.model_validate(self.model_dump())
        if (
            checked.review_id != snapshot.review_id
            or checked.repository.casefold() != snapshot.repository.casefold()
            or checked.head_sha != snapshot.reviewed_head_sha
            or reports is None or reports.manifest_sha256 != snapshot.manifest_sha256
            or checked.reports_sha256 != sha256(reports.model_dump_json().encode()).hexdigest()
        ):
            raise ValueError("ZIP source warnings belong to another review or report selection.")
        current = {
            run.run_id for run in snapshot.manifest.runs if run.head_sha == checked.head_sha
        }
        if checked.affected_runs - (current & {r.run_id for r in reports.reports}):
            raise ValueError("ZIP references require checked reports for the reviewed commit.")
        shared = shared_zip_sources(snapshot.manifest, dict(checked.report_zips))
        items = "".join(f"<li>{escape(message)}</li>" for message in shared.values())
        items += "".join(
            f"<li>{escape(message)}<br>ZIP SHA-256 · <code>{digest}</code></li>"
            for digest, message in checked.notices
        )
        inspection = (
            f"GitHub metadata inspected at {checked.checked_at.isoformat()}. "
            if checked.checked_at else ""
        )
        return (
            f"<section><h2>ZIP source needs review</h2><p>{inspection}"
            "Check the original ZIP, attempt and tested commit before relying on a pass. "
            "These observations are historical and cannot establish execution.</p>"
            f"<ul>{items}</ul></section>"
        )


def checked_report_details(
    manifest: CIStatusManifest, digest: str, fingerprints: ReportFingerprints,
    changes: tuple[MappingChange, ...],
) -> tuple[tuple[str, str, str], ...]:
    """Return run ID, parser format and hash only for reports bound to this manifest."""
    digests = fingerprints.checked_digests(manifest, digest, changes)
    runs = {run.run_id: run for run in manifest.runs}
    details = []
    for row in fingerprints.reports:
        label = {True: "JUnit XML", False: "JSON", None: "Format unknown"}[row.junit]
        if row.junit and any(map(is_opaque_junit_id, runs[row.run_id].outcomes)):
            label = "JUnit XML with opaque IDs"
        details.append((row.run_id, label, digests[row.run_id]))
    return tuple(details)


def report_fingerprints_html(
    snapshot: CIStatusSnapshot, fingerprints: ReportFingerprints | None,
    changes: tuple[MappingChange, ...],
) -> str:
    if fingerprints is None:
        return ""
    details = checked_report_details(
        snapshot.manifest, snapshot.manifest_sha256, fingerprints, changes,
    )
    formats = {run: label for run, label, _ in details}
    digests = {run: digest for run, _, digest in details}
    notices = "".join(f"<p>{escape(w)}</p>" for w in identical_report_warnings(digests))
    notices += (
        "<p>Each # beside a requirement is the test position in the current manifest, "
        "starting at 1. Report order can differ.</p>"
    )
    zero = fingerprints.zero_assertion_checks(snapshot.manifest, snapshot.reviewed_head_sha)
    if zero:
        notices += (
            "<p>Reported passes with zero assertions. Inspect the tests and how the runner "
            "counts assertions.</p><ul>"
            + "".join(f"<li>{escape(', '.join(zero[cid]))}</li>" for cid in sorted(zero))
            + "</ul>"
        )
    junit_runs = {row.run_id for row in fingerprints.reports if row.junit}
    opaque = "JUnit XML with opaque IDs" in formats.values()
    readable = any(
        not is_opaque_junit_id(test) for run in snapshot.manifest.runs
        if run.run_id in junit_runs for test in run.outcomes
    )
    if readable:
        notices += (
            "<p>Local JUnit wording checks and source matches are excluded. "
            "Use <code>check-ci-report --check-junit-wording</code> with the matching XML "
            "and report hash, or reattach it under Check saved run reports. "
            "Inspect the assertions before relying on a pass.</p>"
        )
    if opaque:
        notices += (
            "<p>For opaque IDs, check the prepared XML directly. To reproduce it from the "
            "original JUnit report, use <code>check-ci-report</code> with "
            "<code>--opaque-ids</code>. Compare the report hash separately from the ZIP. "
            "Review each mapping against the original case.</p>"
        )
    rows = "".join(
        f'<tr><th scope="row">{escape(run.run_id)}</th><td>{formats.get(run.run_id, "—")}</td>'
        f'<td><code>{digests.get(run.run_id, "Saved manifest only")}</code></td></tr>'
        for run in snapshot.manifest.runs
    )
    return (
        "<section><h2>Report fingerprints</h2>"
        "<p>SHA-256 identifies the selected XML or JSON report, separate from its ZIP and "
        "the prepared manifest. It cannot establish origin or independent execution.</p>"
        f'{notices}<table aria-label="Report fingerprints"><thead><tr>'
        '<th scope="col">Run or attempt</th><th scope="col">Checked report</th>'
        '<th scope="col">Report SHA-256</th>'
        f"</tr></thead><tbody>{rows}</tbody></table></section>"
    )


def export_ci_status_snapshot_html(
    snapshot: CIStatusSnapshot, *, mapping_audit: MappingAudit | None = None,
    report_fingerprints: ReportFingerprints | None = None,
    zip_warnings: ZipSourceWarnings | None = None,
) -> str:
    """Render a validated offline snapshot with no automatically loaded resources."""
    snapshot = CIStatusSnapshot.model_validate(snapshot.model_dump())
    history = AttemptHistory.for_manifest(snapshot.manifest, snapshot.reviewed_head_sha)
    metadata = (
        ("Review ID", snapshot.review_id),
        ("Repository", snapshot.repository),
        ("Pull request", f"#{snapshot.pr_number}"),
        ("Reviewed commit", snapshot.reviewed_head_sha),
        ("Confirmed criteria revision", str(snapshot.criteria_revision_number)),
        ("Confirmed criteria SHA-256", snapshot.criteria_sha256),
        ("CI manifest SHA-256", snapshot.manifest_sha256),
        ("Manifest source", _SOURCE_LABELS[snapshot.source]),
    )
    lines = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_TITLE}</title>",
        "<style>body{font:1rem/1.55 system-ui,sans-serif;max-width:70rem;margin:auto;"
        "padding:1.25rem;overflow-wrap:anywhere}section{margin:2rem 0}"
        "table{width:100%;border-collapse:collapse}td,th{border:1px solid gray;"
        "padding:.4rem;text-align:left;vertical-align:top}"
        ".table-scroll th,.ci-status{overflow-wrap:normal}"
        "dt{font-weight:700}dd{margin:0 0 .5rem}"
        ".criterion-text{white-space:pre-wrap}"
        "@media screen and (max-width:42rem){.table-scroll{overflow-x:auto}"
        ".table-scroll table{min-width:36rem}}"
        "</style>",
        "</head><body><main>",
        f"<h1>{_TITLE}</h1><p>{_EVIDENCE_BOUNDARY}</p>",
        *(f"<p><strong>{escape(gap)}</strong></p>" for gap in outcome_gaps(
            snapshot.reviewed_head_sha, snapshot.manifest,
        )),
        *([zip_warnings.html(snapshot, report_fingerprints)] if zip_warnings else []),
        *(
            f"<p><strong>Incomplete attempt history</strong> · {escape(note)}</p>"
            for note in history.gaps
        ),
        *(
            f"<p><strong>Repeated source</strong> · {escape(note)}</p>"
            for note in history.source_warnings
        ),
        "<dl>",
        *(f"<dt>{label}</dt><dd>{escape(value)}</dd>" for label, value in metadata),
        "</dl>",
    ]
    changes = mapping_audit.checked_changes(
        snapshot.manifest, snapshot.manifest_sha256, {c.criterion_id for c in snapshot.criteria},
    ) if mapping_audit else ()
    if report_fingerprints:
        lines.append(report_fingerprints_html(snapshot, report_fingerprints, changes))
    if changes:
        lines.append(mapping_changes_html(changes))
    by_id = {run.run_id: run for run in snapshot.manifest.runs}
    runs = {
        ref.run_id: (index, by_id[ref.run_id]) for index, ref in enumerate(snapshot.cited_runs, 1)
    }
    skips = reported_skips(snapshot.manifest, snapshot.reviewed_head_sha)
    lines.extend(_follow_up_html(
        summarize_ci_follow_up(snapshot.criteria), runs, history=history, skips=skips,
        links_changed=bool(mapping_audit),
        source_concerns=bool(
            zip_warnings or (report_fingerprints and report_fingerprints.needs_inspection(
                snapshot.manifest, snapshot.reviewed_head_sha,
            ))
        ),
    ))
    lines.extend(_verification_requirements(snapshot.confirmed_criteria))
    if history.needs_review:
        lines.extend(_attempts_html(snapshot, runs))
    for index, (criterion, confirmed) in enumerate(
        zip(snapshot.criteria, snapshot.confirmed_criteria, strict=True), 1,
    ):
        lines.extend(_criterion_html(
            criterion, index, runs, skips, confirmed.required_evidence_level,
            show_positions=report_fingerprints is not None,
        ))
    lines.append('<section aria-labelledby="cited-runs"><h2 id="cited-runs">Cited CI runs</h2>')
    if snapshot.cited_runs:
        lines.append("<ol>")
        for index, run in enumerate(snapshot.cited_runs, 1):
            url = escape(run.source_url)
            label = github_actions_link_label(run.source_url)
            source = f"· GitHub Actions link · {escape(label)} " if label else ""
            lines.append(
                f'<li id="ci-run-{index}"><strong>{escape(run.run_id)}</strong> {source}'
                f'· Commit <code>{escape(run.head_sha)}</code> · <a href="{url}">{url}</a></li>'
            )
        lines.append("</ol>")
    else:
        lines.append("<p>No CI runs are cited by the displayed results.</p>")
    lines.extend(["</section>", "</main></body></html>"])
    return "\n".join(lines)
