"""Standalone HTML for externally supplied CI status for one reviewed build."""

from __future__ import annotations

from hashlib import sha256
from html import escape
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scopeproof_core.gates.validation import validated_review_bundle
from scopeproof_core.reviews.ci_history import AttemptHistory
from scopeproof_core.reviews.ci_status import (
    CI_STATUS_LABELS,
    EXACT_HEAD_PATTERN,
    MAX_CI_STATUS_BYTES,
    CIFollowUpSummary,
    CIStatusManifest,
    CIStatusRun,
    CIStatusRunReference,
    CITestStatus,
    CriterionCIStatus,
    criterion_ci_statuses,
    load_ci_status_manifest,
    project_ci_statuses,
    summarize_ci_follow_up,
)
from scopeproof_core.schemas.models import (
    GITHUB_REPOSITORY_PATTERN,
    Criterion,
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


def _follow_up_html(
    follow_up: CIFollowUpSummary, runs: _NumberedRuns, *, history: AttemptHistory,
) -> list[str]:
    lines = ['<section aria-labelledby="ci-follow-up"><h2 id="ci-follow-up">CI follow-up</h2>']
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
                f"<td>{escape(test.reason)}</td><td>{_test_run_links(test, runs)}</td></tr>"
            )
        lines.append("</tbody></table></div>")
    elif not history.needs_review:
        lines.append("<p>All mapped CI tests reported a pass for this commit.</p>")
    if history.guidance:
        lines.append(f"<p>{escape(history.guidance)}</p>")
    if follow_up.unmapped_criterion_ids:
        criteria = escape(", ".join(follow_up.unmapped_criterion_ids))
        lines.append(f"<p>No CI tests are mapped to {criteria}.</p>")
    lines.append("</section>")
    return lines


def _criterion_html(
    criterion: CIStatusSnapshotCriterion, number: int, runs: _NumberedRuns,
) -> list[str]:
    heading = f"criterion-{number}"
    lines = [
        f'<section aria-labelledby="{heading}">',
        f'<h2 id="{heading}">{escape(criterion.criterion_id)}</h2>',
        f'<p class="criterion-text">{escape(criterion.criterion_text)}</p>',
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
    for test in criterion.tests:
        lines.append(
            f"<tr><td><code>{escape(test.test_id)}</code></td>"
            f'<td class="ci-status">{CI_STATUS_LABELS[test.status]}</td>'
            f"<td>{escape(test.reason)}</td><td>{_test_run_links(test, runs)}</td></tr>"
        )
    lines.extend(["</tbody></table></div>", "</section>"])
    return lines


def export_ci_status_snapshot_html(snapshot: CIStatusSnapshot) -> str:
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
        *(
            f"<p><strong>Incomplete attempt history</strong> · {escape(note)}</p>"
            for note in (*history.gaps, *history.source_warnings)
        ),
        "<dl>",
        *(f"<dt>{label}</dt><dd>{escape(value)}</dd>" for label, value in metadata),
        "</dl>",
    ]
    by_id = {run.run_id: run for run in snapshot.manifest.runs}
    runs = {
        ref.run_id: (index, by_id[ref.run_id]) for index, ref in enumerate(snapshot.cited_runs, 1)
    }
    lines.extend(_follow_up_html(
        summarize_ci_follow_up(snapshot.criteria), runs, history=history,
    ))
    for index, criterion in enumerate(snapshot.criteria, 1):
        lines.extend(_criterion_html(criterion, index, runs))
    lines.append('<section aria-labelledby="cited-runs"><h2 id="cited-runs">Cited CI runs</h2>')
    if snapshot.cited_runs:
        lines.append("<ol>")
        for index, run in enumerate(snapshot.cited_runs, 1):
            url = escape(run.source_url)
            lines.append(
                f'<li id="ci-run-{index}"><strong>{escape(run.run_id)}</strong> '
                f'· Commit <code>{escape(run.head_sha)}</code> · <a href="{url}">{url}</a></li>'
            )
        lines.append("</ol>")
    else:
        lines.append("<p>No CI runs are cited by the displayed results.</p>")
    lines.extend(["</section>", "</main></body></html>"])
    return "\n".join(lines)
