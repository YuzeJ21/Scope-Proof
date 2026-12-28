"""Optional GitHub previews. Nothing here records evidence or approves requirements."""

from __future__ import annotations

from datetime import datetime
from difflib import unified_diff
from hashlib import sha256

import streamlit as st
from pydantic import BaseModel, Field

from apps.web.ci_note import invalidate_note_evidence
from apps.web.source_attachment import block_source_context, observe_repository_visibility
from scopeproof_core.criteria.checklist import (
    checklist_changes,
    has_acceptance_heading,
    restage_checklist,
)
from scopeproof_core.criteria.confirmation import pr_description_changed, pr_description_revision
from scopeproof_core.github.client import GitHubIngestionError, PrivateOrInaccessibleRepository
from scopeproof_core.github.discovery import (
    AttemptPreview,
    ChangedPullRequest,
    LinkedIssue,
    RepositoryIdentityConflict,
    RunPreview,
    WorkflowRun,
    can_discover,
    discover_runs,
    fetch_linked_issue,
    inspect_attempt,
    issue_reference_hints,
    public_pr_reference,
)
from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.schemas.models import (
    Criterion,
    EvidenceLevel,
    Priority,
    PullRequestSnapshot,
    Review,
    ReviewBundle,
    source_text_sha256,
)


def _has_draft() -> bool:
    return any(st.session_state.get(field) for field in (
        "criteria", "requirements_input", "criteria_source_reference",
        "criteria_source_revision", "criteria_source_confirmer",
    ))


class DescriptionDraft(BaseModel):
    uri: str
    revision: str
    body: str
    issue_number: int | None = None
    # Also bind replace/keep controls to title and status on the last explicit read.
    issue_preview_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def stage_description(description: DescriptionDraft) -> None:
    """Copy the selected public description and its revision without a confirmer."""
    source = {
        "criteria_source_reference": description.uri,
        "criteria_source_revision": description.revision,
        "criteria_source_confirmer": "",
    }
    st.session_state.update(source)
    st.session_state["criteria_source_draft"] = source
    # Compare later reads with the selected issue text, independently of local edits.
    st.session_state["staged_issue_identity"] = (
        description.uri.casefold(), description.revision, source_text_sha256(description.body),
    ) if description.issue_number is not None else None
    if description.body != st.session_state.get("requirements_input"):
        # Only a new, explicitly staged description selects the initial preview.
        st.session_state["checklist_mode"] = has_acceptance_heading(description.body)
    st.session_state["requirements_input"] = description.body


def render_pr_requirements(snapshot: PullRequestSnapshot) -> DescriptionDraft | None:
    """Offer the loaded description without following links or fetching anything."""
    uri = public_pr_reference(snapshot)
    if uri is None:
        return
    revision = pr_description_revision(snapshot.description)
    reference = st.session_state.get("criteria_source_reference", "").strip()
    previous = st.session_state.get("criteria_source_revision", "").strip()
    changed = pr_description_changed(snapshot, reference, previous)
    if changed:
        st.warning(
            "The PR description has changed. Your draft still references the earlier text. "
            "Review the requirements and source revision before confirming."
        )
    if not snapshot.description.strip():
        return
    with st.expander("Preview requirements from this PR"):
        st.code(snapshot.description, language=None, wrap_lines=True)
        description = DescriptionDraft(uri=uri, revision=revision, body=snapshot.description)
        if changed:
            return description
        if _has_draft():
            st.caption("Existing draft preserved. Copy relevant lines into your requirements.")
        elif st.button(
            "Use PR description as an unconfirmed draft",
            key=f"draft_pr_{sha256(snapshot.model_dump_json().encode()).hexdigest()}",
            help="Stage the PR URL and a fingerprint of its description for review.",
        ):
            stage_description(description)
            st.rerun()


def _newer_issue(issue: LinkedIssue, revision: str) -> bool:
    """Skip manual revision labels and older previews."""
    try:
        return datetime.strptime(issue.updated_at, "%Y-%m-%dT%H:%M:%SZ") > datetime.strptime(
            revision, "%Y-%m-%dT%H:%M:%SZ",
        )
    except ValueError:
        return False


def _show_issue_state(issue: LinkedIssue) -> None:
    """Explain the last explicit read without treating issue closure as evidence."""
    label = issue.state.capitalize() if issue.state else "State unavailable"
    if issue.state_reason:
        label += " · " + issue.state_reason.replace("_", " ").capitalize()
    elif issue.state == "closed":
        label += " · Reason unavailable"
    st.text(f"Issue #{issue.number} · {label}")
    if issue.state == "closed":
        if issue.state_reason == "duplicate":
            st.warning("Compare the original issue before using requirements from this duplicate.")
        elif issue.state_reason == "completed":
            st.warning("Closing an issue as completed does not verify this PR or its tests.")
        else:
            st.warning("Check whether these requirements are still in scope for this PR.")


def render_linked_requirements(snapshot: PullRequestSnapshot) -> DescriptionDraft | None:
    """Return a newer revision only for the issue linked to this draft."""
    reference = st.session_state.get("criteria_source_reference", "").strip().casefold()
    revision = st.session_state.get("criteria_source_revision", "").strip()
    staged = st.session_state.get("staged_issue_identity")
    if staged and staged[:2] != (reference, revision):
        st.session_state.pop("staged_issue_identity")
        staged = None
    hints = {hint.number: hint for hint in issue_reference_hints(snapshot)}
    if not hints:
        return
    identity = sha256(snapshot.model_dump_json().encode()).hexdigest()
    with st.expander("Preview requirements from a linked issue"):
        st.caption(
            "Up to five same-repository references from closing phrases in the PR description. "
            "Check that the issue applies to this review before using its requirements."
        )
        number = st.selectbox("Referenced issue", tuple(hints), key=f"linked_issue_{identity}")
        hint = hints[number]
        st.text(f"PR description · line {hint.line} · {hint.phrase}")
        key = (identity, number)
        if st.button("Read public issue", key=f"read_issue_{identity}_{number}"):
            st.session_state.pop("issue_preview", None)
            try:
                issue = fetch_linked_issue(snapshot, number)
            except (GitHubIngestionError, ValueError) as error:
                if isinstance(error, ChangedPullRequest) or (
                    isinstance(error, PrivateOrInaccessibleRepository) and error.observed_non_public
                ):
                    # Keep only the PR identity for draft replacement checks. This cannot
                    # authorize analysis or stand in for a fresh public snapshot.
                    st.session_state["invalidated_requirements_pr"] = (
                        snapshot.repository.casefold(), snapshot.pr_number,
                    )
                    st.session_state["snapshot"] = None
                    st.session_state["candidate_files"] = []
                    st.warning("The PR changed or lost public visibility. Reload a public PR.")
                    st.stop()
                st.warning("Issue unavailable. Reload the PR or enter requirements below.")
                return
            st.session_state["issue_preview"] = (key, issue)
        bound, issue = st.session_state.get("issue_preview", (None, None))
        if bound != key:
            return
        uri = f"https://github.com/{snapshot.repository}/issues/{number}"
        st.link_button("Open issue on GitHub", uri)
        st.text(f"{issue.title} · updated {issue.updated_at}")
        _show_issue_state(issue)
        if issue.body and issue.body.strip():
            st.code(issue.body, language=None, wrap_lines=True)
        else:
            st.caption("This issue has no description. Enter the requirements below.")
        description = DescriptionDraft(
            uri=uri, revision=issue.updated_at, body=issue.body or "", issue_number=number,
            issue_preview_sha256=sha256(issue.model_dump_json().encode()).hexdigest(),
        )
        changed_text = (
            staged is not None and revision == issue.updated_at
            and staged[2] != source_text_sha256(description.body)
        )
        if reference == uri.casefold() and (_newer_issue(issue, revision) or changed_text):
            return description
        if not issue.body or not issue.body.strip():
            return
        if _has_draft():
            st.caption("Existing draft preserved. Copy relevant lines into your requirements.")
        elif st.button(
            "Use description as an unconfirmed draft",
            key=f"draft_issue_{identity}_{description.issue_preview_sha256}",
        ):
            stage_description(description)
            st.rerun()


def _show_checklist_changes(draft: str, updated: str) -> None:
    def locations(items: tuple[tuple[int, str], ...]) -> str:
        return ", ".join(f"#{position} · {line}" for position, line in items) or "—"

    rows = []
    for text, earlier, current in checklist_changes(draft, updated):
        if not earlier:
            change = "Update only"
        elif not current:
            change = "Draft only"
        elif max(len(earlier), len(current)) > 1:
            change = "Repeated wording"
        else:
            change = "Position changed"
        rows.append({
            "Checklist wording": text, "Change": change,
            "Draft list": locations(earlier), "Updated list": locations(current),
        })
    if rows:
        st.caption(
            "Compare exact wording by list position (#) and source line (L). "
            "Reworded items appear separately. Check the surrounding text and your "
            "criterion edits before replacing the draft."
        )
        st.dataframe(rows, hide_index=True)


def criterion_editor_values(item: Criterion) -> tuple[str, Priority, EvidenceLevel]:
    """Use the same live values for the replacement preview and discard consent."""
    return (
        st.session_state.get(f"criterion_text_{item.criterion_id}", item.text),
        st.session_state.get(f"criterion_priority_{item.criterion_id}", item.priority),
        st.session_state.get(f"criterion_level_{item.criterion_id}", item.required_evidence_level),
    )


def _show_discarded_criteria(criteria: list[Criterion]) -> None:
    def entry(cid: str, text: str, priority: Priority, level: EvidenceLevel) -> str:
        label = priority.value.replace("_", " ").title()
        return f"{cid} · {label} · Requires {level.value}\n{text}"

    current, previous, pending = [], [], []
    for item in criteria:
        values = criterion_editor_values(item)
        current.append(entry(item.criterion_id, *values))
        prepared = (item.text, item.priority, item.required_evidence_level)
        if values != prepared:
            previous.append(entry(item.criterion_id, *prepared))
    if addition := st.session_state.get("new_criterion_text"):
        pending.append(f"Add criterion\n{addition}")
    if split := st.session_state.get("split_criterion_text"):
        pending.append(f"Split {st.session_state.get('split_criterion_id')}\n{split}")
    if current or pending:
        with st.expander("What replacement will discard"):
            st.caption("Copy any wording you need before replacing the draft. Levels are targets.")
            for label, rows in (
                ("Current editor", current),
                ("Before unconfirmed edits", previous),
                ("Unsubmitted inputs", pending),
            ):
                if rows:
                    st.caption(label)
                    st.code("\n\n".join(rows), language=None, wrap_lines=True)


def review_description_update(
    update: DescriptionDraft, draft: str, key: str,
) -> list[Criterion] | None:
    """Return criteria to keep, an empty list for replacement, or None without a click."""
    criteria = st.session_state["criteria"]
    kind = "PR" if update.issue_number is None else "issue"
    title = "PR description" if kind == "PR" else f"Issue #{update.issue_number}"
    if update.issue_number is not None:
        if update.revision == st.session_state["criteria_source_revision"].strip():
            st.warning(
                f"{title} has the same update time but different text from the staged issue. "
                "Compare the descriptions before using this revision."
            )
        else:
            st.warning(f"{title} has a newer update time. Your draft uses the earlier revision.")
    st.text(
        f"Draft revision · {st.session_state['criteria_source_revision']}\n"
        f"{title} revision · {update.revision}"
    )
    if not update.body.strip():
        return None
    changed = update.body != draft
    if changed:
        _show_checklist_changes(draft, update.body)
        # Keep line comparisons bounded for long or highly repetitive pasted requirements.
        if (
            max(len(draft), len(update.body)) <= 65536
            and max(draft.count("\n"), update.body.count("\n")) < 500
        ):
            changes = list(unified_diff(
                draft.split("\n"), update.body.split("\n"),
                fromfile="Draft", tofile=title, lineterm="",
            ))
            st.code("\n".join(changes), language="diff", wrap_lines=True)
        else:
            st.caption("Compare the full description in the preview with your draft below.")
        if draft == st.session_state["source_text"]:
            kept = restage_checklist(draft, update.body, criteria)
            if kept:
                st.caption(
                    "The checklist wording and order match. Review the surrounding changes. "
                    "You can keep your edits, update the source lines and confirm again."
                )
                if st.button("Update description and keep criterion edits", key=f"keep_{key}"):
                    return kept
        _show_discarded_criteria(criteria)
        consent = st.checkbox(
            "Replace my requirements with this description and discard criterion edits",
            key=key,
        )
    elif criteria and draft != st.session_state["source_text"]:
        # Discarding an unprepared paste restores the earlier source text and criteria.
        st.caption(
            "The description matches your draft, but the prepared criteria use earlier text. "
            "Prepare the draft before updating the revision, or discard the draft "
            "to keep the earlier source."
        )
        return None
    else:
        st.caption("The description matches your draft. Criterion edits will be kept.")
        consent = True
    if st.button(
        f"Stage updated {kind} description" if changed else "Update revision only",
        key=f"adopt_{kind.lower()}_revision_{key}", disabled=not consent,
        help="Clear the previous confirmation. Confirm the criteria again before analysis.",
    ) and consent:
        return [] if changed else criteria
    return None


def _invalidate_attempt_context() -> None:
    # Opening a decision note in the same render hides discovery. A normal
    # refresh rebuilds the binding and preserves confirmation for identical matches.
    # Returning to the same selection must not revive a previous copy action.
    st.session_state.pop("github_attempt", None)
    st.session_state.pop("ci_archive_confirmation", None)
    invalidate_note_evidence()


def _refresh(
    review: Review, suffix: str, run: WorkflowRun | None = None, attempt: int = 1,
) -> None:
    # Streamlit callbacks run before the shared review store is locked for rendering.
    state = st.session_state.get("review_state")
    if state is not None and state.review != review:
        return
    _invalidate_attempt_context()
    st.session_state.pop("github_preview_error", None)
    if run is None:
        st.session_state.pop("github_runs", None)
    try:
        if run is None:
            st.session_state["github_runs"] = (suffix, discover_runs(review))
        else:
            bound, listing = st.session_state.get("github_runs", (None, None))
            if bound != suffix or not isinstance(listing, RunPreview) or run not in listing.runs:
                return
            details = inspect_attempt(review, run, attempt)
            updated = listing.with_inspected_repositories(details.attempt)
            st.session_state["github_runs"] = (suffix, updated)
            st.session_state["github_attempt"] = (suffix, details)
    except RepositoryIdentityConflict:
        st.session_state.pop("github_runs", None)
        st.session_state["github_preview_error"] = (suffix, "repository")
    except (GitHubIngestionError, ValueError) as error:
        if isinstance(error, ChangedPullRequest) or (
            isinstance(error, PrivateOrInaccessibleRepository) and error.observed_non_public
        ):
            st.session_state.pop("github_runs", None)
            if state is not None:
                if isinstance(error, ChangedPullRequest):
                    block_source_context(state, detail=str(error))
                else:
                    observe_repository_visibility(state, error)
        st.session_state["github_preview_error"] = suffix


def render_ci_discovery(bundle: ReviewBundle, *, widget_suffix: str) -> AttemptPreview | None:
    review = bundle.review
    if not can_discover(review):
        return
    with st.expander("Find GitHub Actions attempts"):
        st.caption(
            "Read public metadata for this PR head on demand. Results do not verify a test, "
            "change acceptance or fill in the tested commit. You can also upload files below."
        )
        st.button(
            "Refresh GitHub runs", key=f"read_runs_{widget_suffix}",
            on_click=_refresh, args=(review, widget_suffix),
        )
        error = st.session_state.get("github_preview_error")
        if error == (widget_suffix, "repository"):
            st.warning(
                "GitHub returned conflicting repository IDs. The run selection was cleared. "
                "Check the PR base and source repository before refreshing GitHub runs."
            )
        elif error == widget_suffix:
            st.warning(
                "GitHub metadata unavailable or no longer matches. Refresh the public source "
                "or use the manual upload below."
            )
        bound, preview = st.session_state.get("github_runs", (None, None))
        if bound != widget_suffix or not isinstance(preview, RunPreview):
            return
        stamp = preview.retrieved_at.isoformat()
        st.caption(f"Checked {stamp} · up to 20 runs with an explicit PR association.")
        if preview.revision_conflicts:
            count = preview.revision_conflicts
            st.warning(
                f"Partial history. Excluded {count} {'run' if count == 1 else 'runs'} with "
                "a different linked PR head or base. Other runs may also be absent. "
                "Check the reviewed commits before choosing a report."
            )
        elif preview.incomplete:
            st.warning("Partial history. Additional runs or unmatched records were omitted.")
        if not preview.runs:
            st.info("No matching runs in this page. Other builds or runs may exist.")
            return
        by_id = {run.id: run for run in preview.runs}
        selected = st.selectbox(
            "Workflow run", list(by_id), index=None, key=f"run_{widget_suffix}_{stamp}",
            on_change=_invalidate_attempt_context,
            format_func=lambda i: (
                f"{i} · {by_id[i].name or 'Workflow'}"
                + (f" #{by_id[i].run_number}" if by_id[i].run_number else "")
                + f" · {by_id[i].run_attempt} attempt(s)"
                + f" · Latest attempt · {by_id[i].conclusion or by_id[i].status}"
            ),
        )
        if selected is None:
            return
        run = by_id[selected]
        attempt = st.number_input(
            "Attempt number", min_value=1, max_value=run.run_attempt,
            value=run.run_attempt, key=f"attempt_{widget_suffix}_{stamp}_{run.id}",
            on_change=_invalidate_attempt_context,
        )
        st.button(
            "Inspect attempt", key=f"inspect_{widget_suffix}_{stamp}_{selected}_{attempt}",
            on_click=_refresh, args=(review, widget_suffix, run, attempt),
        )
        binding, details = st.session_state.get("github_attempt", (None, None))
        if (
            binding == widget_suffix and isinstance(details, AttemptPreview)
            and (details.attempt.id, details.attempt.run_attempt) == (selected, attempt)
        ):
            _render_attempt(details)
            return details
    return None


def attempt_url(run: WorkflowRun) -> str:
    return (
        f"https://github.com/{run.repository.full_name}/actions/runs/{run.id}"
        f"/attempts/{run.run_attempt}"
    )


def _artifact_hint(hint: tuple[int, int] | None, run: WorkflowRun) -> str:
    if not hint:
        return "Unknown"
    workflow, number = hint
    if workflow != run.id:
        return f"Other run · {workflow}"
    kind = "Selected" if number == run.run_attempt else "Other"
    return f"{kind} attempt · {number}"


def _render_artifacts(preview: AttemptPreview) -> None:
    """Keep run-wide metadata separate from the local archive and source checks."""
    if not preview.files or not preview.files.artifacts:
        return
    limit = f"{MAX_CI_ARTIFACT_BYTES // 2**20} MiB"
    by_digest: dict[str, list[str]] = {}
    for item in preview.files.artifacts:
        if not item.expired and item.sha256:
            by_digest.setdefault(item.sha256, []).append(f"#{item.id}")
    rows = []
    for item in preview.files.artifacts:
        label = f"#{item.id}"
        if item.expired:
            size = "Expired"
        elif not item.size_in_bytes:
            size = "Empty"
        elif item.size_in_bytes > MAX_CI_ARTIFACT_BYTES:
            size = f"Over {limit}"
        else:
            size = f"Within {limit}"
        digest = "—" if item.expired else "Unavailable"
        if not item.expired and item.sha256:
            others = [ref for ref in by_digest[item.sha256] if ref != label]
            digest = "Same as " + ", ".join(others) if others else "Available"
        head = item.mentions_commit(preview.attempt.head_sha)
        merge = item.mentions_commit(preview.test_merge_sha)
        rows.append({
            "Artifact ID": label, "Name": item.name, "Name hint": (
                "—" if item.expired else
                "PR head SHA and test merge SHA" if head and merge else
                "Test merge SHA" if merge else
                "PR head SHA" if head else
                _artifact_hint(item.junit_attempt_hint, preview.attempt)
            ),
            "ZIP size check": size, "Reported bytes": str(item.size_in_bytes),
            "ZIP digest": digest,
        })
    st.dataframe(rows, hide_index=True)
    st.caption(
        "Names can mention a commit or follow the example workflow. "
        "Verify the job summary and tested commit. "
        "Archive contents and expanded size are checked on upload."
    )
    for digest, labels in by_digest.items():
        ids = ", ".join(labels)
        if len(labels) > 1:
            st.warning(
                f"Artifacts {ids} share the same ZIP digest. Check their original jobs "
                "before treating them as separate executions."
            )
        st.caption(f"ZIP SHA-256 · {ids}")
        st.code("sha256:" + digest, language=None, wrap_lines=True)


def _render_attempt(preview: AttemptPreview) -> None:
    run = preview.attempt
    url = attempt_url(run)
    st.link_button("Open attempt on GitHub", url)
    st.code(url, language=None, wrap_lines=True)
    st.text(f"Run {run.id} · attempt {run.run_attempt} · {run.conclusion or run.status}")
    if run.was_skipped:
        st.warning(
            f"GitHub marked run {run.id}, attempt {run.run_attempt} as skipped. "
            "Files listed for the run may come from another attempt. "
            "Inspect the producing job before entering a report source."
        )
    st.caption(f"Attempt checked {preview.retrieved_at.isoformat(timespec='seconds')}")
    details = []
    if run.workflow_id:
        details.append(f"Workflow ID {run.workflow_id}")
    if run.event:
        details.append(f"Trigger · {run.event}")
    if details:
        st.text(" · ".join(details))
    st.text(f"Reported workflow head · {run.head_sha}")
    if preview.test_merge_sha:
        st.text(f"GitHub test merge · {preview.test_merge_sha}")
        st.caption(
            "GitHub reported this test merge during inspection. It can change. "
            "Neither SHA establishes the checkout used by an earlier job."
        )
    risk = {
        "pull_request": "For pull requests, GITHUB_SHA can identify a merge commit.",
        "pull_request_target": "For this trigger, GITHUB_SHA can point to the default branch.",
    }.get(run.event, "The workflow may have tested a merge commit or another checkout.")
    st.warning(
        f"{risk} Verify the commit checked out by the test job before using the report. "
        "Include earlier attempts for a partial rerun."
    )
    st.caption("Artifacts cover the whole run. Verify each file belongs to the selected attempt.")
    if preview.artifact_conflict:
        st.warning(
            "Artifact metadata conflicts with this run or is internally inconsistent. "
            "No files or digests from this listing will be used. Check the producing job "
            "and commit on GitHub before selecting a report."
        )
    elif preview.files is None:
        st.caption("Artifact listing unavailable. Upload the original test report manually.")
    else:
        _render_artifacts(preview)
        available = [a for a in preview.files.artifacts if not a.expired]
        oversized = [f"#{a.id}" for a in available if a.size_in_bytes > MAX_CI_ARTIFACT_BYTES]
        if oversized:
            st.warning(
                f"GitHub reports sizes above the {MAX_CI_ARTIFACT_BYTES // 2**20} MiB ZIP limit "
                f"for {', '.join(oversized)}. If available, upload the individual JUnit XML or "
                f"single-run JSON report up to {MAX_CI_STATUS_BYTES // 2**20} MiB. "
                "The ZIP digest applies only to the original archive."
            )
        if preview.files.artifacts and not available:
            st.caption(
                "All visible artifacts have expired. Use a retained report from this attempt "
                "or supply a fresh run with its own source."
            )
        if preview.files.total_count != len(preview.files.artifacts):
            st.caption("Only part of the run's artifact list is shown.")
        elif not preview.files.artifacts:
            st.caption("GitHub returned no artifacts for this run.")
