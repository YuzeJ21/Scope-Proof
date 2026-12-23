"""Optional GitHub previews. Nothing here records evidence or approves requirements."""

from __future__ import annotations

from hashlib import sha256

import streamlit as st

from apps.web.source_attachment import block_source_context, observe_repository_visibility
from scopeproof_core.github.client import GitHubIngestionError, PrivateOrInaccessibleRepository
from scopeproof_core.github.discovery import (
    AttemptPreview,
    ChangedPullRequest,
    RunPreview,
    WorkflowRun,
    can_discover,
    discover_runs,
    fetch_linked_issue,
    inspect_attempt,
    issue_references,
)
from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES
from scopeproof_core.schemas.models import PullRequestSnapshot, Review, ReviewBundle


def render_linked_requirements(snapshot: PullRequestSnapshot) -> None:
    numbers = issue_references(snapshot)
    if not numbers:
        return
    identity = sha256(snapshot.model_dump_json().encode()).hexdigest()
    with st.expander("Preview requirements from a linked issue"):
        st.caption("Up to five same-repository closing references from the PR description.")
        number = st.selectbox("Referenced issue", numbers, key=f"linked_issue_{identity}")
        key = (identity, number)
        if st.button("Read public issue", key=f"read_issue_{identity}"):
            st.session_state.pop("issue_preview", None)
            try:
                issue = fetch_linked_issue(snapshot, number)
            except (GitHubIngestionError, ValueError) as error:
                if isinstance(error, ChangedPullRequest) or (
                    isinstance(error, PrivateOrInaccessibleRepository) and error.observed_non_public
                ):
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
        if not issue.body or not issue.body.strip():
            st.caption("This issue has no description. Enter the requirements below.")
            return
        st.code(issue.body, language=None, wrap_lines=True)
        if any(st.session_state.get(field) for field in (
            "criteria", "requirements_input", "criteria_source_reference",
            "criteria_source_revision", "criteria_source_confirmer",
        )):
            st.caption("Existing draft preserved. Copy relevant lines into your requirements.")
        elif st.button(
            "Use description as an unconfirmed draft",
            key=f"draft_issue_{identity}_{number}_{issue.updated_at}",
        ):
            source = {
                "criteria_source_reference": uri, "criteria_source_revision": issue.updated_at,
                "criteria_source_confirmer": "",
            }
            st.session_state.update(source)
            st.session_state["criteria_source_draft"] = source
            st.session_state["requirements_input"] = issue.body
            st.rerun()


def _refresh(
    review: Review, suffix: str, run: WorkflowRun | None = None, attempt: int = 1,
) -> None:
    # Streamlit callbacks run before the shared review store is locked for rendering.
    state = st.session_state.get("review_state")
    if state is not None and state.review != review:
        return
    st.session_state.pop("github_preview_error", None)
    st.session_state.pop("github_attempt", None)
    if run is None:
        st.session_state.pop("github_runs", None)
    try:
        if run is None:
            st.session_state["github_runs"] = (suffix, discover_runs(review))
        else:
            st.session_state["github_attempt"] = (suffix, inspect_attempt(review, run, attempt))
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
        if st.session_state.get("github_preview_error") == widget_suffix:
            st.warning(
                "GitHub metadata unavailable or no longer matches. Refresh the public source "
                "or use the manual upload below."
            )
        bound, preview = st.session_state.get("github_runs", (None, None))
        if bound != widget_suffix or not isinstance(preview, RunPreview):
            return
        stamp = preview.retrieved_at.isoformat()
        st.caption(f"Checked {stamp} · up to 20 runs with an explicit PR association.")
        if preview.incomplete:
            st.warning("Partial history. Additional runs or unmatched records were omitted.")
        if not preview.runs:
            st.info("No matching runs in this page. Other builds or runs may exist.")
            return
        by_id = {run.id: run for run in preview.runs}
        selected = st.selectbox(
            "Workflow run", list(by_id), index=None, key=f"run_{widget_suffix}_{stamp}",
            format_func=lambda i: (
                f"{i} · {by_id[i].name or 'Workflow'} · {by_id[i].run_attempt} attempt(s)"
            ),
        )
        if selected is None:
            return
        run = by_id[selected]
        attempt = st.number_input(
            "Attempt number", min_value=1, max_value=run.run_attempt,
            value=run.run_attempt, key=f"attempt_{widget_suffix}_{stamp}_{run.id}",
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


def _render_attempt(preview: AttemptPreview) -> None:
    run = preview.attempt
    url = attempt_url(run)
    st.link_button("Open attempt on GitHub", url)
    st.code(url, language=None, wrap_lines=True)
    st.text(f"Run {run.id} · attempt {run.run_attempt} · {run.conclusion or run.status}")
    st.caption(f"Attempt checked {preview.retrieved_at.isoformat(timespec='seconds')}")
    st.text(f"Reported workflow head · {run.head_sha}")
    st.warning(
        "The workflow may have tested a merge commit or another checkout. Verify the actual "
        "tested SHA independently before using the report. Include earlier attempts for "
        "a partial rerun."
    )
    st.caption("Artifacts cover the whole run. Verify each file belongs to the selected attempt.")
    if preview.files is None:
        st.caption("Artifact listing unavailable. Upload the original test report manually.")
    else:
        for artifact in preview.files.artifacts:
            state = "expired" if artifact.expired else f"{artifact.size_in_bytes} bytes"
            st.text(f"#{artifact.id} · {artifact.name} · {state}")
            if artifact.sha256 and not artifact.expired:
                st.code("sha256:" + artifact.sha256, language=None, wrap_lines=True)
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
