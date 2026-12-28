"""Constructed source-loading races and contradictions cannot regain authority."""

from unittest.mock import patch

import pytest

from apps.web.deferred_exports import DeferredExportUnavailable, deferred_review_export
from scopeproof_core.demo import build_review, load_demo_labels, load_demo_snapshot
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.github.client import GitHubIngestionError, PrivateOrInaccessibleRepository
from scopeproof_core.reporting.exporters import export_json
from scopeproof_core.retrieval.engine import retrieve_evidence_with_diagnostics
from scopeproof_core.reviews.lifecycle import append_resolution, new_review_state
from scopeproof_core.reviews.selected_references import selectable_reference_lines
from scopeproof_core.schemas.models import (
    ChangedFile,
    CheckState,
    CIObservation,
    HumanDecision,
    RepositoryVisibility,
    ResolutionEvent,
    RetrievedFile,
    ReviewInputOrigin,
)
from scopeproof_core.storage.json_store import JsonReviewStore, default_local_review_directory
from scopeproof_core.verification.service import build_findings
from tests.apps.test_source_attachment import load_matching, reopen, saved_reference
from tests.apps.test_streamlit_app import (
    analyzed_exact_head_standard_demo,
    new_app,
    resolve_all_criteria,
    scope_key,
    select_saved_review,
)
from tests.reviews.test_selected_references import append


def simulated_live_saved_source(*, with_uncited_file: bool = False):
    """A wholly constructed network response, never a genuine public review or alpha case."""
    snapshot = load_demo_snapshot().model_copy(
        update={
            "repository_visibility": RepositoryVisibility.VERIFIED_PUBLIC,
            "base_sha": "a" * 40,
            "head_sha": "b" * 40,
        },
        deep=True,
    )
    if with_uncited_file:
        snapshot.files.append(ChangedFile(path="notes.md", status="added"))
    bundle = build_review(snapshot, load_demo_labels())
    bundle.review.input_origin = ReviewInputOrigin.LIVE_PUBLIC_GITHUB
    bundle.review.repository_visibility = RepositoryVisibility.VERIFIED_PUBLIC
    automatic = RetrievedFile(
        path="src/constructed_automatic.py",
        content=bundle.criteria[0].text,
        commit_sha=snapshot.head_sha,
        retrieval_reason="Constructed automatic source fixture",
    )
    selected_only = RetrievedFile(
        path="src/constructed_selected_only.py",
        content="constructed_explicit_context()",
        commit_sha=snapshot.head_sha,
        retrieval_reason="Constructed selected-only source fixture",
    )
    result = retrieve_evidence_with_diagnostics(
        snapshot, bundle.criteria, unchanged_files=[automatic]
    )
    bundle.evidence = result.evidence
    bundle.retrieval_diagnostics = result.diagnostics
    bundle.findings = build_findings(bundle.criteria, result.evidence, snapshot.ingestion_state)
    bundle.gate = evaluate_gate(
        bundle.review, bundle.criteria, bundle.findings, [], bundle.evidence
    )
    state = new_review_state(bundle)
    candidates = [automatic, selected_only]
    selected = next(
        line
        for line in selectable_reference_lines(state, snapshot, candidates)
        if line.file_path == selected_only.path
    )
    state = append(
        state,
        snapshot,
        selected,
        unchanged_files=candidates,
        reviewer="Constructed simulated-network reference reviewer",
    )
    store = JsonReviewStore(default_local_review_directory())
    store.save(state)
    return reopen(state.review.review_id), state, snapshot, candidates, store


def test_current_head_check_keeps_pending_file_scope_draft_until_cleared():
    app, state, snapshot, candidates, store = simulated_live_saved_source(
        with_uncited_file=True,
    )
    record = store.directory / f"{state.review.review_id}.json"
    original_bytes = record.read_bytes()
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            return_value=snapshot,
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            return_value=candidates,
        ),
    ):
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert app.button(key="fetch_pr").label == "Check current head"
    assert not app.button(key="fetch_pr").disabled
    app = app.selectbox(key=scope_key(app, "scope_file_path")).set_value("notes.md").run()
    assert not app.button(key="fetch_pr").disabled
    draft = "Constructed unsubmitted scope explanation"
    app.text_area(key=scope_key(app, "scope_note")).set_value(draft)
    with patch("scopeproof_core.github.client.GitHubClient.fetch_pull_request") as fetch:
        app = app.button(key="load_reviewed_source").click().run()
        fetch.assert_not_called()
    assert not app.exception
    assert app.button(key="fetch_pr").disabled
    assert app.button(key="load_reviewed_source").disabled
    assert app.text_area(key=scope_key(app, "scope_note")).value == draft
    assert record.read_bytes() == original_bytes

    app = app.button(key=scope_key(app, "clear_saved_comparison_scope_draft")).click().run()
    assert not app.button(key="fetch_pr").disabled
    assert not app.button(key="load_reviewed_source").disabled
    assert app.text_area(key=scope_key(app, "scope_note")).value == ""
    assert record.read_bytes() == original_bytes


def queued_export(app, state, store):
    guard = app.session_state["source_authority_guard"]
    return deferred_review_export(
        state,
        export_json,
        store=store,
        expected_fingerprint=JsonReviewStore.state_fingerprint(state),
        authority_check=lambda: guard.allows(state),
    )


@pytest.mark.parametrize("outcome", ["changed", "private", "unavailable", "success"])
def test_same_session_refresh_checks_the_active_review_before_optional_files(outcome):
    app = resolve_all_criteria(analyzed_exact_head_standard_demo(new_app()))
    state = app.session_state["review_state"]
    review = state.review
    store = JsonReviewStore(default_local_review_directory())
    path = store.directory / f"{review.review_id}.json"
    original = path.read_bytes()
    app = app.text_input(key="pr_url").set_value(
        f"https://github.com/{review.repository.upper()}/pull/{review.pr_number}"
    ).run()
    assert app.session_state["reopened_review_id"] is None
    assert not app.button(key="record_final_acceptance").disabled
    export = queued_export(app, state, store)
    assert export()
    changed = app.session_state["snapshot"].model_copy(update={"head_sha": "b" * 40})
    unavailable = PrivateOrInaccessibleRepository(
        "Constructed source unavailable.", observed_non_public=outcome == "private",
        observed_non_public_repository=review.repository if outcome == "private" else None,
    )

    export_available = []

    def fetch_files(*args, **kwargs):
        try:
            export_available.append(bool(export()))
        except DeferredExportUnavailable:
            export_available.append(False)
        if outcome == "changed":
            raise GitHubIngestionError("Constructed optional file failure.")
        return []

    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            return_value=changed,
            side_effect=unavailable if outcome in {"private", "unavailable"} else None,
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            side_effect=fetch_files,
        ) as files,
    ):
        app = app.button(key="fetch_pr").click().run()
    assert not app.exception
    assert path.read_bytes() == original
    assert export_available == ([False] if outcome in {"changed", "success"} else [])
    if outcome == "unavailable":
        assert export()
        assert not app.button(key="record_final_acceptance").disabled
        assert app.session_state["review_state"] == state
        files.assert_not_called()
        return
    if outcome == "success":
        files.assert_called_once()
        assert app.session_state["review_state"] is None
        assert app.session_state["criteria"] == state.criteria_revision.criteria
        assert not app.session_state["criteria_confirmed"]
        assert app.session_state["staged_requirements_pr"] is None
        app = select_saved_review(app, review.review_id)
        consent = next(
            c for c in app.checkbox if c.label.startswith("Discard my draft when opening")
        )
        app = consent.check().run().button(key="reopen_review").click().run()
    else:
        detail = "optional file failure" if outcome == "changed" else "source unavailable"
        assert any(detail in error.value for error in app.error)
    assert not app.exception
    assert "**Decision status: Refresh required**" in [item.value for item in app.markdown]
    assert app.session_state["review_state"] == state
    assert app.button(key="record_final_acceptance").disabled
    assert all(b.disabled for b in app.download_button if b.key.startswith("download_"))
    with pytest.raises(DeferredExportUnavailable):
        export()
    assert path.read_bytes() == original
    if outcome == "changed":
        # Losing the source snapshot must not detach the criteria from their PR.
        app = app.text_input(key="pr_url").set_value(
            f"https://github.com/{review.repository}/pull/999"
        ).run()
        with (
            patch(
                "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
                return_value=changed.model_copy(update={"pr_number": 999}),
            ),
            patch(
                "scopeproof_core.github.client.GitHubClient.fetch_candidate_files", return_value=[],
            ),
        ):
            app = app.button(key="fetch_pr").click().run()
        assert not app.exception
        assert app.session_state["snapshot"].pr_number == 999
        assert not app.session_state["criteria"]
        assert not app.text_area(key="requirements_input").value
        assert path.read_bytes() == original


def test_constructed_live_reload_restores_automatic_and_selected_only_unchanged_sources():
    app, state, snapshot, candidates, store = simulated_live_saved_source()
    path = store.directory / f"{state.review.review_id}.json"
    before = path.read_bytes()
    automatic_paths = {e.file_path for e in state.bundle.evidence}
    assert "src/constructed_automatic.py" in automatic_paths
    assert "src/constructed_selected_only.py" not in automatic_paths
    requested = []

    def fetch_candidates(repository, head_sha, paths):
        requested.append((repository, head_sha, list(paths)))
        return candidates

    with (
        patch(
            "apps.web.source_attachment.load_demo_snapshot",
            side_effect=AssertionError("Simulated live origin must use constructed network stubs"),
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request", return_value=snapshot
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            side_effect=fetch_candidates,
        ),
    ):
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert requested == [
        (
            state.review.repository,
            state.review.head_sha,
            ["src/constructed_automatic.py", "src/constructed_selected_only.py"],
        )
    ]
    assert {f.path for f in app.session_state["candidate_files"]} == {
        "src/constructed_automatic.py",
        "src/constructed_selected_only.py",
    }
    assert app.session_state["review_source_attachment"] is not None
    assert app.session_state["review_state"] == state
    assert app.session_state["source_authority_guard"].allows(state)
    assert path.read_bytes() == before


def test_matching_source_recovery_keeps_superseded_downloads_expired(monkeypatch):
    from apps.web import deferred_exports

    captures = {}
    original_download = deferred_exports.deferred_review_export

    def capture(source, renderer, **kwargs):
        callback = original_download(source, renderer, **kwargs)
        captures[renderer] = callback
        return callback

    monkeypatch.setattr(deferred_exports, "deferred_review_export", capture)
    app, state, snapshot, candidates, store = simulated_live_saved_source()
    path = store.directory / f"{state.review.review_id}.json"
    before = path.read_bytes()
    earlier = captures.copy()
    assert len(earlier) == 4
    initial_json = earlier[export_json]()
    changed = snapshot.model_copy(update={"head_sha": "f" * 40})
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            side_effect=[changed, snapshot],
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            return_value=candidates,
        ),
    ):
        app = app.button(key="load_reviewed_source").click().run()
        assert not app.exception
        blocked = captures.copy()
        with pytest.raises(DeferredExportUnavailable):
            earlier[export_json]()
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert app.session_state["source_authority_guard"].allows(state)
    assert captures[export_json]() == initial_json
    for stale in (*earlier.values(), *blocked.values()):
        with pytest.raises(DeferredExportUnavailable):
            stale()
    assert path.read_bytes() == before


def test_base_change_explains_why_the_same_head_needs_review():
    app, state, snapshot, candidates, store = simulated_live_saved_source()
    path = store.directory / f"{state.review.review_id}.json"
    before = path.read_bytes()
    changed = snapshot.model_copy(update={"base_sha": "c" * 40})
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            side_effect=[changed, snapshot],
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            return_value=candidates,
        ) as files,
    ):
        app = app.button(key="load_reviewed_source").click().run()
        assert not app.exception
        files.assert_not_called()
        assert "**Decision status: Refresh required**" in [m.value for m in app.markdown]
        detail = next(t.value for t in app.text if "PR base changed" in t.value)
        assert snapshot.base_sha in detail and changed.base_sha in detail
        assert "Observed different head" not in detail
        assert app.button(key="fetch_pr").label == "Check current head"
        assert any(
            app.button(key="load_reviewed_source").label in w.value
            and app.button(key="fetch_pr").label in w.value
            for w in app.warning
        )
        assert not app.session_state["source_authority_guard"].allows(state)
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert app.session_state["source_authority_guard"].allows(state)
    assert not any("PR base changed" in t.value for t in app.text)
    assert path.read_bytes() == before


def test_fresh_failed_ci_blocks_authority_before_candidate_loading_can_hide_observation():
    app, state, matching_snapshot, candidates, store = simulated_live_saved_source()
    path = store.directory / f"{state.review.review_id}.json"
    before = path.read_bytes()
    export = queued_export(app, state, store)
    assert export()
    snapshot = matching_snapshot.model_copy(deep=True)
    snapshot.ci_observation = CIObservation(
        state=CheckState.FAILING,
        total_check_runs=1,
        failing_check_runs=1,
        reason="Constructed fresh CI contradiction",
    )
    snapshot.check_state = CheckState.FAILING
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request", return_value=snapshot
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            side_effect=AssertionError("Fresh CI contradiction must be checked first"),
        ),
    ):
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert app.session_state["review_state"] == state
    assert app.session_state["review_source_attachment"] is None
    assert not app.session_state["source_authority_guard"].allows(state)
    explanation = (
        "GitHub check details differ at the reviewed head. "
        "Saved status Passing, observed status Failing."
    )
    assert explanation in [item.value for item in app.text]
    assert all(b.disabled for b in app.download_button if b.key.startswith("download_"))
    assert path.read_bytes() == before
    with pytest.raises(DeferredExportUnavailable):
        export()

    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            return_value=matching_snapshot,
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            return_value=candidates,
        ),
    ):
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert explanation not in [item.value for item in app.text]
    assert app.session_state["source_authority_guard"].allows(state)
    assert path.read_bytes() == before


def test_saved_update_during_network_load_prevents_attachment_without_overwriting_newer_decision():
    app, state, snapshot, candidates, store = simulated_live_saved_source()
    updated = append_resolution(
        state,
        ResolutionEvent(
            criterion_id="AC-01",
            decision=HumanDecision.CHANGE_REQUIRED,
            reviewer="Constructed concurrent saved-state reviewer",
            comment="Keep this decision written while source was loading.",
        ),
    )
    path = store.directory / f"{state.review.review_id}.json"
    concurrent_bytes = []

    def fetch_snapshot(_url):
        store.save(updated)
        concurrent_bytes.append(path.read_bytes())
        return snapshot

    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            side_effect=fetch_snapshot,
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            return_value=candidates,
        ),
    ):
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert concurrent_bytes
    assert path.read_bytes() == concurrent_bytes[0]
    assert store.load(state.review.review_id) == updated
    assert app.session_state["review_source_attachment"] is None
    assert app.session_state["snapshot"] is None
    assert app.session_state["source_authority_guard"].allows(updated)


def test_transport_failure_without_observed_source_facts_preserves_authority_and_saved_bytes():
    app, state, _, _, store = simulated_live_saved_source()
    path = store.directory / f"{state.review.review_id}.json"
    before = path.read_bytes()
    export = queued_export(app, state, store)
    with (
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
            side_effect=GitHubIngestionError("Constructed unavailable transport"),
        ),
        patch(
            "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
            side_effect=AssertionError("No snapshot was obtained"),
        ),
    ):
        app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert app.session_state["review_state"] == state
    assert app.session_state["review_source_attachment"] is None
    assert app.session_state["source_authority_guard"].allows(state)
    assert path.read_bytes() == before
    assert all(not b.disabled for b in app.download_button if b.key.startswith("download_"))
    assert export()


@pytest.mark.parametrize("source", ["snapshot", "candidate"])
def test_attached_source_tampering_revokes_current_authority_and_queued_exports(source):
    if source == "snapshot":
        app, state, snapshot = saved_reference()
        store = JsonReviewStore(default_local_review_directory())
        app = load_matching(app, snapshot)
    else:
        app, state, snapshot, candidates, store = simulated_live_saved_source()
        with (
            patch(
                "scopeproof_core.github.client.GitHubClient.fetch_pull_request",
                return_value=snapshot,
            ),
            patch(
                "scopeproof_core.github.client.GitHubClient.fetch_candidate_files",
                return_value=candidates,
            ),
        ):
            app = app.button(key="load_reviewed_source").click().run()
    assert not app.exception
    assert app.session_state["review_source_attachment"] is not None
    path = store.directory / f"{state.review.review_id}.json"
    before = path.read_bytes()
    export = queued_export(app, state, store)
    assert export()
    if source == "snapshot":
        app.session_state["snapshot"].files[-1].lines[0].content = "constructed_tampering()"
    else:
        app.session_state["candidate_files"][0].content = "constructed_tampering()"
    app = app.run()
    assert not app.exception
    assert not app.session_state["source_authority_guard"].allows(state)
    assert app.session_state["review_source_attachment"] is None
    assert app.session_state["snapshot"] is None
    assert all(b.disabled for b in app.download_button if b.key.startswith("download_"))
    assert any("Refresh required" in item.value for item in app.markdown)
    assert path.read_bytes() == before
    with pytest.raises(DeferredExportUnavailable):
        export()


@pytest.mark.parametrize(("persisted", "restore"), [(True, False), (False, False), (True, True)])
def test_export_rechecks_authority_if_observation_changes_during_render(
    tmp_path, persisted, restore,
):
    from apps.web.source_attachment import SourceAuthorityGuard
    from scopeproof_core.reviews.source_attachment import review_source_context_fingerprint
    from tests.apps.test_deferred_exports import accepted_review_state

    state = accepted_review_state()
    store = JsonReviewStore(tmp_path / "guarded-export")
    store.save(state)
    original = (store.directory / f"{state.review.review_id}.json").read_bytes()
    guard = SourceAuthorityGuard()

    def renderer(source):
        guard.block(source)
        if restore:
            guard.restore(source)
        return export_json(source)

    callback = deferred_review_export(
        state,
        renderer,
        store=store,
        expected_fingerprint=store.state_fingerprint(state) if persisted else None,
        authority_check=guard.bind(review_source_context_fingerprint(state)),
    )
    with pytest.raises(DeferredExportUnavailable):
        callback()
    assert guard.allows(state) == restore
    assert (store.directory / f"{state.review.review_id}.json").read_bytes() == original
