"""Optional GitHub previews. Nothing here records evidence or approves requirements."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from difflib import unified_diff
from hashlib import sha256
from uuid import uuid4

import streamlit as st
from pydantic import BaseModel, Field

from apps.web.ci_note import invalidate_note_evidence
from apps.web.deferred_exports import DeferredExportUnavailable
from apps.web.source_attachment import block_source_context, observe_repository_visibility
from scopeproof_core.criteria.checklist import (
    ChecklistPreview,
    checklist_changes,
    has_acceptance_heading,
    preview_checklist,
    restage_checklist,
)
from scopeproof_core.criteria.confirmation import pr_description_changed, pr_description_revision
from scopeproof_core.criteria.reconciliation import ChecklistReconciliation, reconcile_previews
from scopeproof_core.criteria.scope_questions import compare_sources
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
    inspect_jobs,
    inspect_more_artifacts,
    inspect_recovery_attempt,
    issue_reference_hints,
    lookup_cited_run,
    public_pr_reference,
)
from scopeproof_core.importers.ci_artifact import MAX_CI_ARTIFACT_BYTES
from scopeproof_core.reviews.ci_history import (
    ActionsGap,
    missing_actions_attempts,
    saved_actions_runs,
)
from scopeproof_core.reviews.ci_preparation import saved_parallel_jobs
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, CIStatusManifest
from scopeproof_core.schemas.models import (
    Criterion,
    EvidenceLevel,
    Priority,
    PullRequestSnapshot,
    Review,
    ReviewBundle,
    ReviewState,
    source_text_sha256,
)
from scopeproof_core.storage.json_store import JsonReviewStore
from scopeproof_core.verification.recovery import RecoveryChecklist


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


class IssueBaseline(BaseModel):
    """Distinguish a saved requirement from an observed issue body in this session."""

    reference: str
    revision: str
    body_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    pending_issue: tuple[int, str] | None = None
    saved_review_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def stage_description(description: DescriptionDraft, *, keep_wording: bool = False) -> None:
    """Bind later reads to the observed description without inheriting confirmation."""
    source = {
        "criteria_source_reference": description.uri,
        "criteria_source_revision": description.revision,
        "criteria_source_confirmer": "",
    }
    st.session_state.update(source)
    st.session_state["criteria_source_draft"] = source
    st.session_state.pop("issue_revision_change", None)
    # Compare later reads with the selected issue text, independently of local edits.
    st.session_state["staged_issue_identity"] = IssueBaseline(
        reference=description.uri.casefold(), revision=description.revision,
        body_sha256=source_text_sha256(description.body),
    ) if description.issue_number is not None else None
    if keep_wording:
        return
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


class _IssueChange(BaseModel):
    """Session-only observation. Keep neither a second description nor a raw response."""

    repository: str
    pr_number: int
    issue_number: int
    reference: str
    revision: str
    updated_at: str
    body_sha256: str


def changed_issue_number(
    snapshot: PullRequestSnapshot, reference: str, revision: str,
) -> int | None:
    """A different preview must not clear a known change to this PR's draft."""
    observed = st.session_state.get("issue_revision_change")
    staged = st.session_state.get("staged_issue_identity")
    if staged and staged.pending_issue and staged.reference == reference.strip().casefold():
        # Editing the revision field cannot acknowledge an inbox observation.
        return staged.pending_issue[0]
    if (
        observed is not None and observed.repository == snapshot.repository.casefold()
        and observed.pr_number == snapshot.pr_number
        and observed.reference == reference.strip().casefold()
        and (
            observed.revision == revision.strip()
            or (
                revision.strip() == observed.updated_at and staged
                and staged.reference == observed.reference
                and staged.body_sha256 != observed.body_sha256
            )
        )
    ):
        return observed.issue_number
    return None


def render_linked_requirements(snapshot: PullRequestSnapshot) -> DescriptionDraft | None:
    """Return a newer revision only for the issue linked to this draft."""
    reference = st.session_state.get("criteria_source_reference", "").strip().casefold()
    revision = st.session_state.get("criteria_source_revision", "").strip()
    staged = st.session_state.get("staged_issue_identity")
    if staged and staged.reference != reference:
        # A temporary source edit can be undone before the next confirmation.
        staged = None
    hints = {hint.number: hint for hint in issue_reference_hints(snapshot)}
    options = tuple(hints)
    index = 0
    if staged and public_pr_reference(snapshot):
        prefix = f"https://github.com/{snapshot.repository.casefold()}/issues/"
        suffix = reference.removeprefix(prefix)
        if (
            reference.startswith(prefix) and 1 <= len(suffix) <= 10
            and suffix.isascii() and suffix.isdecimal() and not suffix.startswith("0")
        ):
            if int(suffix) in hints:
                index = options.index(int(suffix))
            else:
                index = None
                st.warning(
                    f"Issue #{suffix} is outside this PR preview. It lists up to five closing "
                    "references. Check that the draft still applies before confirming."
                )
    if not hints:
        return
    identity = sha256(snapshot.model_dump_json().encode()).hexdigest()
    with st.expander("Preview requirements from a linked issue"):
        st.caption(
            "Up to five same-repository references from closing phrases in the PR description. "
            "Check that the issue applies to this review before using its requirements."
        )
        number = st.selectbox(
            "Referenced issue", options, index=index, key=f"linked_issue_{identity}",
        )
        if number is None:
            return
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
        if reference == uri.casefold():
            observed = st.session_state.get("issue_revision_change")
            known_change = observed and changed_issue_number(snapshot, reference, revision)
            digest = source_text_sha256(description.body)
            pending = staged.pending_issue if staged else None
            baseline = staged.revision if pending else revision
            latest = max(
                pending[1] if pending else "", observed.updated_at if known_change else "",
            )
            if issue.updated_at < latest:
                st.warning("This preview predates the observed issue update. Read the issue again.")
                return
            changed_text = (
                staged is not None and baseline == issue.updated_at and staged.body_sha256 != digest
            )
            if _newer_issue(issue, baseline) or changed_text:
                st.session_state["issue_revision_change"] = _IssueChange(
                    repository=snapshot.repository.casefold(), pr_number=snapshot.pr_number,
                    issue_number=number, reference=reference,
                    revision=observed.revision if known_change else baseline,
                    updated_at=issue.updated_at, body_sha256=digest,
                )
                return description
            if (
                (known_change or pending) and staged
                and revision == staged.revision == issue.updated_at
                and staged.body_sha256 == digest
            ):
                # A fresh read of the same timestamp now matches the original text again.
                st.session_state.pop("issue_revision_change", None)
                staged.pending_issue = None
        if not issue.body or not issue.body.strip():
            return
        _compare_issue_scope(snapshot, description, identity)
        if _has_draft():
            st.caption("Existing draft preserved. Copy relevant lines into your requirements.")
        elif st.button(
            "Use description as an unconfirmed draft",
            key=f"draft_issue_{identity}_{description.issue_preview_sha256}",
        ):
            stage_description(description)
            st.rerun()


def _compare_issue_scope(
    snapshot: PullRequestSnapshot, issue: DescriptionDraft, identity: str,
) -> None:
    uri = public_pr_reference(snapshot)
    if not uri or not snapshot.description.strip():
        return
    try:
        first = preview_checklist(snapshot.description)
        second = preview_checklist(issue.body)
        comparison = compare_sources(first, second)
    except ValueError:
        if has_acceptance_heading(snapshot.description) and has_acceptance_heading(issue.body):
            st.caption(
                "Check both descriptions manually. A complete list could not be read from "
                "each Acceptance Criteria section."
            )
        return

    def lines(numbers: tuple[int, ...]) -> str:
        return ", ".join(f"L{n}" for n in numbers) or "—"

    st.markdown("**Compare the PR and issue checklists**")
    st.caption(comparison.guidance)
    if comparison.surrounding_incomplete:
        st.warning("Some surrounding lines exceed preview limits. Inspect both original sources.")
    labels = {"First list only": "PR list only", "Second list only": "Issue list only"}
    st.dataframe([{
        "Comparison": labels.get(row.status, row.status),
        "Checklist wording": row.wording,
        "PR list": lines(row.first),
        "Issue list": lines(row.second),
        "Outside PR list": lines(row.outside_first),
        "Outside issue list": lines(row.outside_second),
        "Related PR lines": lines(row.related_first),
        "Related issue lines": lines(row.related_second),
    } for row in comparison.rows], hide_index=True)
    extra = {"PR description": set(), "issue description": set()}
    if comparison.outside_rules:
        st.caption(
            "Check possible limits and exceptions outside both lists. The same or related "
            "lines refer to the other source. Select only wording from the source you stage."
        )
        surrounding = {
            "first": {r.number: r for r in first.other_lines},
            "second": {r.number: r for r in second.other_lines},
        }
        rules = []
        for cue in comparison.outside_rules:
            label = "PR description" if cue.source == "first" else "issue description"
            line = surrounding[cue.source][cue.line]
            extra[label].add(cue.line)
            rules.append({
                "Source": label, "Line": f"L{cue.line}", "Section": line.section,
                "Outside both lists": line.text,
                "Local checklist lead": f"L{cue.listed_line}" if cue.listed_line else "—",
                "Same in other source": lines(cue.same),
                "Related in other source": lines(cue.related),
                "Question": cue.question,
            })
        st.dataframe(rules, hide_index=True)
    if _has_draft():
        return
    pr = DescriptionDraft(
        uri=uri, revision=pr_description_revision(snapshot.description), body=snapshot.description,
    )
    for label, source, preview, matches in (
        ("PR description", pr, first, [r.outside_first for r in comparison.rows]),
        ("issue description", issue, second, [r.outside_second for r in comparison.rows]),
    ):
        # Repeated occurrences may refer to different sections. Leave these to manual review.
        eligible = {group[0] for group in matches if len(group) == 1}
        limit = 100 - len(preview.listed)
        if not limit or not (eligible or extra[label]):
            continue
        options = {line.number: line.label() for line in preview.other_lines}
        key = f"{identity}_{comparison.first_sha256}_{issue.issue_preview_sha256}_{label}"
        picked = []
        if eligible:
            picked.extend(st.multiselect(
                f"Matching lines in the {label}", sorted(eligible), format_func=options.__getitem__,
                max_selections=limit, key=f"compare_lines_{key}",
                help="Select only lines that apply. Their wording appears on the other checklist.",
            ))
        if extra[label]:
            picked.extend(st.multiselect(
                f"Other rules in the {label}", sorted(extra[label]),
                format_func=options.__getitem__, max_selections=limit, key=f"outside_rules_{key}",
                help="Review these lines in context. A wording match cannot verify either rule.",
            ))
        if len(picked) > limit:
            st.warning(f"Choose at most {limit} additional lines from the {label}.")
            continue
        if picked and st.button(
            f"Stage {label} with selected lines", key=f"stage_matching_{key}_{sorted(picked)}",
            help="Keep this source and its actual line numbers. Review before preparation.",
        ):
            preview.prepare(source_text_sha256(source.body), picked)
            stage_description(source)
            st.session_state["checklist_mode"] = True
            st.session_state[f"ticket_lines_{preview.source_text_sha256}"] = sorted(picked)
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


def _saved_issue_baseline(update: DescriptionDraft) -> IssueBaseline | None:
    baseline = st.session_state.get("staged_issue_identity")
    if (
        update.issue_number is not None and baseline and baseline.saved_review_sha256
        and baseline.reference == update.uri.casefold()
        and baseline.revision == update.revision
        and baseline.revision == st.session_state["criteria_source_revision"].strip()
    ):
        return baseline
    return None


def keep_saved_issue_wording(update: DescriptionDraft, draft: str, key: str) -> bool:
    """Only a same-time difference from the exact saved wording offers this choice."""
    baseline = _saved_issue_baseline(update)
    if (
        baseline is None or not update.body.strip() or draft == update.body
        or baseline.body_sha256 != source_text_sha256(draft)
    ):
        return False
    return st.button(
        "Keep saved wording for reconfirmation",
        key=f"keep_saved_{baseline.saved_review_sha256}_{key}",
        help="Keep your criterion edits. Compare future reads against the issue just inspected.",
    )


def _show_surrounding_changes(
    plan: ChecklistReconciliation, draft: ChecklistPreview, updated: ChecklistPreview,
) -> None:
    if plan.surrounding_incomplete:
        st.warning(
            "Some surrounding lines exceed the preview limits. Compare both full sources "
            "before deciding which requirements to keep."
        )
        return
    if not plan.surrounding_changes:
        return
    previous = {r.number: r for r in draft.other_lines}
    current = {r.number: r for r in updated.other_lines}
    st.markdown("**Changes outside the checklist**")
    st.caption(
        "Compare exact wording within the same section. Rewrites appear separately. "
        "A question suggests a comparison only. Choose updated lines explicitly below."
    )
    rows = []
    for change in plan.surrounding_changes:
        old, new = change.earlier_lines, change.updated_lines
        line = current[new[0]] if new else previous[old[0]]
        rows.append({
            "Updated lines": ", ".join(f"L{n}" for n in new) or "—",
            "Earlier lines": ", ".join(f"L{n}" for n in old) or "—",
            "Section": line.section,
            "Surrounding wording": line.text,
            "Compare with": change.related_id or "—",
            "Question": change.question or "—",
        })
    st.dataframe(rows, hide_index=True)


def _review_reconciliation(
    draft: str, updated: str, criteria: list[Criterion], key: str,
) -> list[Criterion] | None:
    pending = ("new_criterion_text", "split_criterion_text")
    if not criteria:
        return None

    def keep_edits(rows: list[Criterion]) -> list[Criterion] | None:
        st.caption(
            "The checklist wording and order match. Review the surrounding changes. "
            "You can keep your edits, update the source lines and confirm again."
        )
        if st.button("Update description and keep criterion edits", key=f"keep_{key}"):
            return rows
        return None

    unchanged = None
    selected = []
    try:
        live = []
        for item in criteria:
            text, priority, level = criterion_editor_values(item)
            if not text.strip():
                st.caption("Finish the blank criterion before carrying over edits.")
                return None
            live.append(Criterion.model_validate({
                **item.model_dump(), "text": text, "priority": priority,
                "required_evidence_level": level,
            }))
        unchanged = restage_checklist(draft, updated, live)
        if any(st.session_state.get(k) for k in pending):
            st.caption("Finish the pending addition or split before adding surrounding lines.")
            return keep_edits(unchanged) if unchanged else None
        before, after = preview_checklist(draft), preview_checklist(updated)
        plan = reconcile_previews(before, after, live)
        _show_surrounding_changes(plan, before, after)
        retained = {r.criterion.source_span for r in plan.rows}
        options = {
            line.number: line for line in after.other_lines
            if f"L{line.number}" not in retained
        }
        if options and len(plan.rows) < 100:
            selected = st.multiselect(
                "Include surrounding lines from update", list(options),
                format_func=lambda n: options[n].label(), max_selections=100 - len(plan.rows),
                key=f"reconcile_extras_{key}_{plan.preview_sha256}",
            )
            if selected:
                plan = reconcile_previews(before, after, live, include_lines=selected)
    except ValueError as exc:
        if not unchanged or selected:
            st.caption(f"Cannot carry over checklist edits. {exc}")
            return None
        # Identical lists with duplicates still support the original positional update.
        st.caption(f"Cannot add surrounding lines here. {exc}")
        return keep_edits(unchanged)
    if unchanged and not selected:
        return keep_edits(unchanged)
    kept = len(criteria) - len(plan.unmatched)
    additions = len(plan.rows) - kept
    st.markdown("**Review the proposed checklist**")
    st.caption(
        f"Keep {kept} matching items with their IDs and add {additions} new. "
        "Compare the surrounding text and every edit. Evidence levels are targets. "
        "Staging clears confirmation and requires a new review."
    )
    st.dataframe([{
        "ID": r.criterion.criterion_id,
        "Earlier line": r.earlier_span or "New",
        "Updated line": r.criterion.source_span,
        "Source wording": r.source_wording,
        "Proposed wording": r.criterion.text,
        "Priority": r.criterion.priority.value.replace("_", " ").title(),
        "Required level": r.criterion.required_evidence_level.value,
    } for r in plan.rows], hide_index=True)
    retired = []
    if plan.unmatched:
        st.warning(
            "These items have no exact match. Check each original and your edits before "
            "leaving it out of the new draft. Rewritten items start with fresh IDs and "
            "default evidence levels. Review those levels before confirming."
        )
        st.dataframe([{
            "ID": r.criterion.criterion_id, "Earlier line": r.earlier_span,
            "Original wording": r.source_wording, "Earlier draft": r.criterion.text,
            "Priority": r.criterion.priority.value.replace("_", " ").title(),
            "Level": r.criterion.required_evidence_level.value,
        } for r in plan.unmatched], hide_index=True)
        retired = st.multiselect(
            "Earlier requirements to retire", [r.criterion.criterion_id for r in plan.unmatched],
            key=f"retire_{key}_{plan.preview_sha256}",
            help="Choose each unmatched ID to omit from this draft. Saved reviews stay intact.",
        )
        if len(retired) != len(plan.unmatched):
            return None
    if st.button("Stage reconciled checklist", key=f"reconcile_{key}_{plan.preview_sha256}"):
        return plan.prepare(retired)
    return None


def review_description_update(
    update: DescriptionDraft, draft: str, key: str,
) -> list[Criterion] | None:
    """Return criteria to keep, an empty list for replacement, or None without a click."""
    criteria = st.session_state["criteria"]
    kind = "PR" if update.issue_number is None else "issue"
    title = "PR description" if kind == "PR" else f"Issue #{update.issue_number}"
    if update.issue_number is not None:
        if _saved_issue_baseline(update):
            st.warning(
                f"{title} has the saved update time but differs from the saved requirements. "
                "Local edits may explain the difference. Compare the wording before confirming."
            )
        elif (
            (baseline := st.session_state.get("staged_issue_identity"))
            and baseline.pending_issue and baseline.revision < update.revision
        ):
            st.warning(f"{title} has a newer update time than the saved requirements.")
        elif update.revision == st.session_state["criteria_source_revision"].strip():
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
        if draft == st.session_state["source_text"] and (
            reconciled := _review_reconciliation(draft, update.body, criteria, key)
        ):
            return reconciled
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
    review: Review, suffix: str, run: WorkflowRun | None = None, attempt: int = 1, *,
    lookup: tuple[ReviewBundle, CIStatusManifest, RunPreview, str] | None = None,
    previous: AttemptPreview | None = None, artifacts: bool = False,
) -> None:
    # Streamlit callbacks run before the shared review store is locked for rendering.
    state = st.session_state.get("review_state")
    if state is not None and state.review != review:
        return
    if previous is not None and (
        st.session_state.get("github_attempt") != (suffix, previous)
        or run is None or run.id != previous.attempt.id or attempt != previous.attempt.run_attempt
    ):
        return
    _invalidate_attempt_context()
    st.session_state.pop("github_preview_error", None)
    if lookup is not None and st.session_state.get("github_runs") != (suffix, lookup[2]):
        return
    if run is None:
        st.session_state.pop("github_runs", None)
    try:
        if lookup is not None:
            st.session_state["github_runs"] = (suffix, lookup_cited_run(*lookup))
        elif run is None:
            st.session_state["github_runs"] = (suffix, discover_runs(review))
        else:
            bound, listing = st.session_state.get("github_runs", (None, None))
            if bound != suffix or not isinstance(listing, RunPreview) or run not in listing.runs:
                return
            if previous is None:
                details = inspect_attempt(review, run, attempt)
            else:
                lookup_page = inspect_more_artifacts if artifacts else inspect_jobs
                details = lookup_page(review, previous)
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


def _offer_cited_run(
    bundle: ReviewBundle, saved: CIStatusManifest, preview: RunPreview, suffix: str, stamp: str,
    *, later: bool, parallel_to: tuple[str, int] | None = None,
) -> None:
    citations = (
        saved_actions_runs(saved, bundle.review.head_sha) if later or parallel_to
        else missing_actions_attempts(saved, bundle.review.head_sha)
    )
    choices = list(dict.fromkeys(
        c.run_id for c in citations
        if (not parallel_to or c.run_id == parallel_to[0]) and preview.outside_page(c)
    ))
    if not choices:
        return
    st.caption(
        "A saved report cites a run outside this page. Read its public metadata by number, "
        "then inspect individual attempts. This replaces any earlier direct lookup."
    )
    key = f"{suffix}_{stamp}"
    run_id = choices[0] if len(choices) == 1 else st.selectbox(
        "Cited run outside this page", choices, key=f"lookup_run_{key}",
        on_change=_invalidate_attempt_context,
    )
    st.button(
        f"Look up cited run {run_id}", key=f"lookup_{key}_{run_id}",
        on_click=_refresh, args=(bundle.review, suffix),
        kwargs={"lookup": (bundle, saved, preview, run_id)},
    )


def _later_target(
    review: Review, saved: CIStatusManifest, runs: dict[int, WorkflowRun], key: str,
    cited_run_id: int | None,
) -> tuple[WorkflowRun, int] | None:
    """Offer a bounded range only. Public metadata supplies no result or tested commit."""
    by_id = {str(run.id): run for run in runs.values()}
    available = {}
    for citation in saved_actions_runs(saved, review.head_sha):
        run = by_id.get(citation.run_id)
        if not run or run.head_sha != review.head_sha or (
            run.repository.full_name.casefold() != review.repository.casefold()
        ):
            continue
        if run.run_attempt < citation.latest_saved:
            st.warning(
                f"Run {run.id} lists fewer attempts than saved attempt {citation.latest_saved}. "
                "Refresh the listing and verify the original source."
            )
        if run.run_attempt <= citation.latest_saved:
            continue
        available[run.id] = citation
        first, last = citation.latest_saved + 1, run.run_attempt
        span = f"attempt {first}" if first == last else f"attempts {first} through {last}"
        st.text(f"Run {run.id} · GitHub lists {span} beyond the saved reports")
        rows = ", ".join(map(str, citation.report_rows))
        criteria = ", ".join(citation.reported_criteria) or "No linked requirement"
        st.caption(
            f"Saved report rows {rows} · {criteria}. Later attempts may run different tests. "
            "Check the producing job, results and tested commit."
        )
    if not available or st.toggle(
        "Choose another workflow run or attempt", key=f"manual_run_{key}",
        on_change=_invalidate_attempt_context,
    ):
        return None
    options = sorted(available, key=lambda n: n != cited_run_id)
    selected = options[0] if len(options) == 1 else st.selectbox(
        "Run with later attempts", options, key=f"later_run_{key}",
        on_change=_invalidate_attempt_context,
    )
    run = runs[selected]
    number = available[selected].latest_saved + 1
    if number != run.run_attempt:
        number = st.number_input(
            f"Later number · Run {selected}", min_value=number, max_value=run.run_attempt,
            value=number, key=f"later_number_{key}_{selected}",
            on_change=_invalidate_attempt_context,
        )
    return run, number


def _recovery_target(
    review: Review, saved: CIStatusManifest, runs: dict[int, WorkflowRun], key: str,
    cited_run_id: int | None,
) -> tuple[WorkflowRun, int] | None:
    """Offer only gaps found in both this saved input and the public run range."""
    available: list[tuple[ActionsGap, WorkflowRun]] = []
    by_id = {str(run.id): run for run in runs.values()}
    for gap in missing_actions_attempts(saved, review.head_sha):
        run = by_id.get(gap.run_id)
        if not run or run.head_sha != review.head_sha or (
            run.repository.full_name.casefold() != review.repository.casefold()
        ):
            st.caption(f"{gap.describe()} · No matching workflow in this page of public runs.")
        elif run.run_attempt < gap.latest_saved:
            st.warning(
                f"Run {run.id} lists attempts through {run.run_attempt}, earlier than saved "
                f"attempt {gap.latest_saved}. Check the original workflow and refresh the list."
            )
        else:
            available.append((gap, run))
    if not available or st.toggle(
        "Choose another workflow run or attempt", key=f"manual_run_{key}",
        on_change=_invalidate_attempt_context,
    ):
        return None
    available.sort(key=lambda pair: pair[1].id != cited_run_id)
    index = 0
    if len(available) > 1:
        index = st.selectbox(
            "Gap to inspect", range(len(available)), key=f"gap_{key}",
            format_func=lambda i: available[i][0].describe(), on_change=_invalidate_attempt_context,
        )
    gap, run = available[index]
    st.text(f"{gap.describe()} · {run.name or 'Workflow'}")
    if gap.reported_criteria:
        st.caption(
            "Requirements reported elsewhere in this run · " + ", ".join(gap.reported_criteria)
            + ". Check which tests the missing job actually ran."
        )
    number = gap.first
    if number != gap.last:
        number = st.number_input(
            f"Missing number · Run {run.id}", min_value=gap.first, max_value=gap.last,
            value=gap.first, key=f"gap_number_{key}_{run.id}_{gap.first}",
            on_change=_invalidate_attempt_context,
        )
    return run, number


def render_ci_discovery(
    bundle: ReviewBundle, *, widget_suffix: str, recover: CIStatusManifest | None = None,
    later: bool = False, parallel_to: tuple[str, int] | None = None,
) -> AttemptPreview | None:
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
        if preview.cited_at is not None:
            when = preview.cited_at.isoformat()
            st.caption(f"Direct lookup · Run {preview.cited_run_id} · Checked {when}")
            stamp = f"{stamp}_{when}"
        if recover is not None:
            _offer_cited_run(
                bundle, recover, preview, widget_suffix, stamp,
                later=later, parallel_to=parallel_to,
            )
        if not preview.runs:
            st.info("No matching runs in this page. Other builds or runs may exist.")
            return
        by_id = {run.id: run for run in preview.runs}
        select_target = _later_target if later else _recovery_target
        target = (
            select_target(
                review, recover, by_id, f"{widget_suffix}_{stamp}", preview.cited_run_id,
            )
            if recover is not None and parallel_to is None else None
        )
        if parallel_to:
            selected, attempt = int(parallel_to[0]), parallel_to[1]
            run = by_id.get(selected)
            if (
                not run or run.run_attempt < attempt or run.head_sha != review.head_sha
                or run.repository.full_name.casefold() != review.repository.casefold()
            ):
                st.info("The selected saved attempt is unavailable in this public listing.")
                return
            label = f"Inspect attempt for parallel jobs · Run {selected} · Attempt {attempt}"
        elif target:
            run, attempt = target
            selected = run.id
            kind = "later" if later else "missing"
            label = f"Inspect {kind} attempt {attempt} · Run {selected}"
        else:
            label = "Inspect attempt"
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
            label, key=f"inspect_{widget_suffix}_{stamp}_{selected}_{attempt}",
            on_click=_refresh, args=(review, widget_suffix, run, attempt),
        )
        binding, details = st.session_state.get("github_attempt", (None, None))
        if (
            binding == widget_suffix and isinstance(details, AttemptPreview)
            and (details.attempt.id, details.attempt.run_attempt) == (selected, attempt)
        ):
            _render_attempt(details, widget_suffix)
            if details.files and details.files.next_page:
                st.button(
                    "Check next 20 artifacts",
                    key=f"files_{widget_suffix}_{stamp}_{selected}_{attempt}_{details.files.next_page}",
                    on_click=_refresh, args=(review, widget_suffix, run, attempt),
                    kwargs={"previous": details, "artifacts": True},
                    help="Check more run-wide metadata. No archive contents are downloaded.",
                )
            page = details.jobs.next_page if details.jobs else 1
            if page:
                st.button(
                    "Check jobs for this attempt" if page == 1 else "Check next 20 jobs",
                    key=f"jobs_{widget_suffix}_{stamp}_{selected}_{attempt}_{page}",
                    on_click=_refresh, args=(review, widget_suffix, run, attempt),
                    kwargs={"previous": details},
                    help="Read up to 20 public job names and statuses. No logs or reports.",
                )
            if details.jobs:
                _render_jobs(details, recover)
            return details
    return None


def _check_recovery(
    key: str, plan: RecoveryChecklist, run: str, attempt: int, live: Callable[[], str],
    previous: AttemptPreview | None = None, *, artifacts: bool = False,
) -> None:
    """Validate the live checklist before the network read, outside the render lock."""
    bound, prior = st.session_state.pop("recovery_attempt", (None, None))
    state = st.session_state.get("review_state")
    if state is None or not state.bundle or (
        previous is not None and (bound != key or previous != prior)
    ):
        return
    reviewer = st.session_state.get("decision_reviewer", "")
    try:
        if live() != plan.model_dump_json(indent=2):
            return
        plan.require_attempt(state.bundle, reviewer, run, attempt)
        if previous is None:
            details = inspect_recovery_attempt(state.bundle, reviewer, plan, run, attempt)
        else:
            if (previous.attempt.id, previous.attempt.run_attempt) != (int(run), attempt):
                return
            lookup_page = inspect_more_artifacts if artifacts else inspect_jobs
            details = lookup_page(state.review, previous)
        if live() != plan.model_dump_json(indent=2):
            return
    except (DeferredExportUnavailable, GitHubIngestionError, ValueError) as error:
        if isinstance(error, ChangedPullRequest):
            block_source_context(state, detail=str(error))
        elif isinstance(error, PrivateOrInaccessibleRepository):
            observe_repository_visibility(state, error)
        details = None
    st.session_state["recovery_attempt"] = (key, details)


@dataclass(frozen=True)
class RecoveryStart:
    """One selected job, no uploads or results. Revalidate the original inputs each render."""

    pin: str
    plan: RecoveryChecklist
    preview: AttemptPreview
    job_id: int
    nonce: str
    saved_fingerprint: str

    def require_current(self, bundle: ReviewBundle, reviewer: str) -> None:
        run = self.preview.attempt
        self.plan.require_attempt(bundle, reviewer, str(run.id), run.run_attempt)
        if (
            run.was_skipped or run.head_sha != bundle.review.head_sha
            or run.repository.full_name.casefold() != bundle.review.repository.casefold()
            or not self.preview.jobs or not self.preview.jobs.matches_attempt(run)
            or not any(
                job.id == self.job_id and not job.was_skipped for job in self.preview.jobs.jobs
            )
            or not any(
                gap.workflow_run == str(run.id) and gap.first <= run.run_attempt <= gap.last
                for gap in self.plan.missing_attempts
            )
        ):
            raise ValueError("Inspect the missing attempt and its jobs again.")


def continue_recovery_after_decision(previous: str, updated: ReviewState, reviewer: str) -> None:
    """Expect only this local decision. The next render must still match the actual save."""
    start = st.session_state.get("prepare_recovery")
    if not start or not updated.bundle or start.saved_fingerprint != previous:
        return
    try:
        start.require_current(updated.bundle, reviewer)
    except ValueError:
        st.session_state.pop("prepare_recovery", None)
        return
    st.session_state["prepare_recovery"] = replace(
        start, saved_fingerprint=JsonReviewStore.state_fingerprint(updated),
    )


def _begin_recovery(key: str, start: RecoveryStart, live: Callable[[], str]) -> None:
    state = st.session_state.get("review_state")
    if (
        not state or not state.bundle
        or st.session_state.get("recovery_attempt") != (key, start.preview)
    ):
        return
    try:
        start.require_current(state.bundle, st.session_state.get("decision_reviewer", ""))
        if live() != start.plan.model_dump_json(indent=2):
            return
    except (DeferredExportUnavailable, ValueError):
        st.session_state.pop("recovery_attempt", None)
        return
    invalidate_note_evidence()
    st.session_state["prepare_recovery"] = start


def render_recovery_lookup(
    review: Review, plan: RecoveryChecklist, context: str, live: Callable[[], str],
    *, preparation_pin: str = "", blocker: str = "",
) -> None:
    """Use only the generated recovery checklist. Never offer a free-form URL."""
    choices = plan.attempt_choices()
    if not can_discover(review) or not choices:
        st.session_state.pop("recovery_attempt", None)
        return
    st.caption(
        "Read public GitHub metadata for a cited attempt. Only the repository, PR, run "
        "and attempt numbers are requested. No report contents are downloaded."
    )
    labels = {}
    for (run, first, last), criteria in choices.items():
        span = str(first) if first == last else f"{first} through {last}"
        labels[run, first, last] = f"Run {run} · {span} · {', '.join(criteria)}"
    run, first, last = next(iter(labels)) if len(labels) == 1 else st.selectbox(
        "Recovery item", list(labels), key=f"recovery_item_{context}",
        format_func=labels.__getitem__,
    )
    number = first if first == last else st.number_input(
        f"Attempt to inspect · Run {run}", min_value=first, max_value=last, value=first,
        key=f"recovery_number_{context}_{run}_{first}",
    )
    key = f"{context}_{run}_{number}"
    st.button(
        f"Inspect recovery evidence · Run {run} · Attempt {number}",
        key=f"recover_attempt_{key}", on_click=_check_recovery, args=(key, plan, run, number, live),
    )
    binding, details = st.session_state.get("recovery_attempt", (None, None))
    if binding != key:
        st.session_state.pop("recovery_attempt", None)
        return
    if details is None:
        st.warning("Could not match this attempt. Refresh the review and inspect the original job.")
        return
    _render_attempt(details, key)
    if details.files and details.files.next_page:
        st.button(
            "Check next 20 artifacts", key=f"recover_files_{key}_{details.files.next_page}",
            on_click=_check_recovery, args=(key, plan, run, number, live, details),
            kwargs={"artifacts": True},
            help="Check more run-wide metadata. No archive contents are downloaded.",
        )
    page = details.jobs.next_page if details.jobs else 1
    if page:
        st.button(
            "Check cited jobs" if page == 1 else "Check next 20 jobs",
            key=f"recover_jobs_{key}_{page}", on_click=_check_recovery,
            args=(key, plan, run, number, live, details),
            help="Read up to 20 public jobs for this attempt. No logs or reports.",
        )
    if details.jobs:
        _render_jobs(details, None)
        jobs = {str(job.id): job for job in details.jobs.jobs}
        for item in plan.lost_observations:
            if item.workflow_run != run or item.attempt != number or not item.job:
                continue
            source = f"{item.criterion_id} · Previous report {item.previous_row} · Job {item.job}"
            job = jobs.get(item.job)
            if job is None and page:
                st.warning(f"{source} is not yet listed. Check the next page or original job.")
            elif job is None:
                st.warning(f"{source} is outside this listing. Check the original job link.")
            elif job.was_skipped:
                st.warning(f"{source} was skipped. Check the earlier report and tested commit.")
            else:
                st.text(f"{source} · {job.name} · {job.conclusion or job.status}")
        if not any(
            gap.workflow_run == run and gap.first <= number <= gap.last
            for gap in plan.missing_attempts
        ):
            return
        if blocker:
            st.caption(f"Cannot extend this history. {blocker}")
            return
        if not preparation_pin or details.attempt.was_skipped:
            return
        options = {job.id: f"{job.id} · {job.name}" for job in jobs.values() if not job.was_skipped}
        if not options:
            st.caption("No eligible job in the loaded pages. Skipped jobs cannot supply results.")
            return
        selection = st.selectbox(
            "Job that produced the missing report", list(options), index=None,
            format_func=options.__getitem__, key=f"recover_job_{key}_{details.jobs_checked_at}",
            help="Check which job produced the report. A run-wide artifact list cannot tell you.",
        )
        saved = st.session_state.get("saved_review_fingerprint")
        if selection is not None and saved:
            start = RecoveryStart(preparation_pin, plan, details, selection, uuid4().hex, saved)
            st.button(
                "Prepare the selected job report", key=f"prepare_job_{key}_{selection}",
                on_click=_begin_recovery, args=(key, start, live),
                help="Reuse these CI files. Verify the job checkout separately.",
            )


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


def _render_artifacts(preview: AttemptPreview, key: str) -> None:
    """Keep run-wide metadata separate from the local archive and source checks."""
    if not preview.files or not preview.files.artifacts:
        return
    limit = f"{MAX_CI_ARTIFACT_BYTES // 2**20} MiB"
    by_digest: dict[str, list[str]] = {}
    for item in preview.files.artifacts:
        if not item.expired and item.sha256:
            by_digest.setdefault(item.sha256, []).append(f"#{item.id}")
    rows = []
    token = f"{key}_{preview.attempt.id}_{preview.attempt.run_attempt}_{preview.retrieved_at}"
    query = ""
    if len(preview.files.artifacts) >= 20:
        query = st.text_input(
            "Find a loaded artifact", key=f"filter_{token}", max_chars=512,
            help="Search loaded names, #ID or live ZIP digest locally. All loaded artifacts "
                 "remain in the upload checks.",
        ).strip().casefold()
    shown = set()
    for item in preview.files.artifacts:
        label = f"#{item.id}"
        if query and not (
            query in (label, str(item.id)) or query in item.name.casefold()
            or (not item.expired and item.digest and query in item.digest)
        ):
            continue
        shown.add(label)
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
    st.caption(
        f"Showing {len(rows)} · {len(preview.files.artifacts)} of "
        f"{preview.files.total_count} run artifacts loaded."
    )
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.info("No loaded artifact matches this search.")
    st.caption(
        "Names can mention a commit or follow the example workflow. "
        "Verify the job summary and tested commit. "
        "Archive contents and expanded size are checked on upload."
    )
    visible = {d: labels for d, labels in by_digest.items() if shown.intersection(labels)}
    if len(visible) > 20:
        choice = st.selectbox(
            "Inspect a loaded ZIP digest", list(visible), index=None,
            format_func=lambda d: ", ".join(visible[d]), key=f"digest_{token}",
        )
        visible = {choice: visible[choice]} if choice in visible else {}
    for digest, labels in visible.items():
        ids = ", ".join(labels)
        if len(labels) > 1:
            st.warning(
                f"Artifacts {ids} share the same ZIP digest. Check their original jobs "
                "before treating them as separate executions."
            )
        st.caption(f"ZIP SHA-256 · {ids}")
        st.code("sha256:" + digest, language=None, wrap_lines=True)


def _show_junit_recovery() -> None:
    with st.expander("Prepare a report when the listed ZIPs are empty or too large"):
        st.caption(
            "Use a separate original JUnit XML file from the test job, up to "
            f"{MAX_CI_STATUS_BYTES // 2**20} MiB. Keep the ZIP out of this command. "
            "Use a new output file in a private folder with the development CLI installed."
        )
        st.code(
            "scopeproof prepare-junit-report raw-junit.xml --output results.xml "
            "--opaque-ids --show-fingerprints",
            language="bash",
        )
        st.caption(
            "Upload results.xml. Names are replaced with opaque IDs, so check each mapping "
            "against the original tests. Keep the original XML and printed JSON receipt locally "
            "for rechecks. The receipt compares files only. Confirm the job, attempt and tested "
            "commit separately."
        )
        st.caption(
            "If the XML itself exceeds the limit, use a new targeted run. Keep its source "
            "separate and account for tests that were left out."
        )


def _render_jobs(preview: AttemptPreview, saved: CIStatusManifest | None) -> None:
    run, page = preview.attempt, preview.jobs
    assert page and preview.jobs_checked_at
    count = len(page.jobs)
    st.caption(
        f"Jobs for attempt {run.run_attempt} · {count} of {page.total_count} listed · "
        f"Last page checked {preview.jobs_checked_at.isoformat(timespec='seconds')}. "
        "A job status cannot "
        "identify a test report or the checkout used. Some jobs produce no reports."
    )
    if count < page.total_count:
        st.warning(
            "Partial job listing. Check another page for missing jobs." if page.next_page else
            "Partial job listing. The preview limit or an incomplete page prevents further "
            "checks here. Inspect remaining jobs on GitHub."
        )
    positions = (
        saved_parallel_jobs(saved).get((str(run.id), run.run_attempt), {}) if saved else {}
    )
    rows = []
    for job in page.jobs:
        row = {
            "Job ID": str(job.id), "GitHub job": job.name,
            "Job status": job.conclusion or job.status,
        }
        if saved:
            position = positions.get(str(job.id))
            row["Saved report"] = f"Row {position}" if position else "No numbered job citation"
            if position and job.was_skipped and any(
                value != "skipped" for value in saved.runs[position - 1].outcomes.values()
            ):
                st.warning(
                    f"Row {position} reports execution for skipped job {job.id}. "
                    "Recheck the original report before relying on it."
                )
        rows.append(row)
    if rows:
        st.dataframe(rows, hide_index=True)
    if unseen := positions.keys() - {str(job.id) for job in page.jobs}:
        st.caption("Saved jobs outside the visible listing · " + ", ".join(sorted(unseen)))


def _render_attempt(preview: AttemptPreview, key: str) -> None:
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
        _render_artifacts(preview, key)
        available = [a for a in preview.files.artifacts if not a.expired]
        oversized = [f"#{a.id}" for a in available if a.size_in_bytes > MAX_CI_ARTIFACT_BYTES]
        if oversized:
            st.warning(
                f"GitHub reports sizes above the {MAX_CI_ARTIFACT_BYTES // 2**20} MiB ZIP limit "
                f"for {', '.join(oversized)}. If available, upload the individual JUnit XML or "
                f"single-run JSON report up to {MAX_CI_STATUS_BYTES // 2**20} MiB. "
                "The ZIP digest applies only to the original archive."
            )
        if available and not run.was_skipped and not any(
            0 < item.size_in_bytes <= MAX_CI_ARTIFACT_BYTES for item in available
        ):
            _show_junit_recovery()
        if preview.files.artifacts and not available:
            st.caption(
                "All visible artifacts have expired. Use a retained report from this attempt "
                "or supply a fresh run with its own source."
            )
        if preview.files.total_count != len(preview.files.artifacts):
            st.caption(
                "Only part of the run's artifact list is shown." if preview.files.next_page else
                "Partial artifact listing. The preview limit or an incomplete page prevents "
                "further checks here. Inspect remaining artifacts on GitHub."
            )
        elif not preview.files.artifacts:
            st.caption("GitHub returned no artifacts for this run.")
