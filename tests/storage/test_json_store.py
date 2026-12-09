from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import Event, Lock
from uuid import NAMESPACE_URL, uuid5

import pytest
from pydantic import ValidationError

import scopeproof_core.storage.json_store as json_store_module
from scopeproof_core.criteria.confirmation import build_criteria_source_provenance
from scopeproof_core.demo import build_demo_review
from scopeproof_core.gates.evaluator import evaluate_gate
from scopeproof_core.importers.junit import (
    JUnitMappingSelection,
    build_junit_evidence_import,
)
from scopeproof_core.reporting.exporters import export_html, export_markdown
from scopeproof_core.reviews.comparison import compare_reviews
from scopeproof_core.reviews.lifecycle import (
    append_external_verification,
    append_junit_evidence_import,
    append_resolution,
    append_runtime_evidence,
    attach_analysis,
    can_record_final_acceptance,
    confirm_criteria,
    new_review_state,
    revise_criteria,
)
from scopeproof_core.schemas.models import (
    EvidenceLevel,
    GateVerdict,
    HumanDecision,
    HumanResolution,
    PullRequestSnapshot,
    RepositoryVisibility,
    ResolutionEvent,
    ReviewInputOrigin,
    RuntimeEvidence,
)
from scopeproof_core.storage.json_store import (
    JsonReviewStore,
    StaleReviewState,
    UnsafeReviewStore,
    UnsupportedRecordVersion,
    default_local_review_directory,
)

_MISSING_RECORD_VERSION = object()


def review_state(review_id: str = "review-1"):
    bundle = build_demo_review()
    bundle.review.review_id = review_id
    return new_review_state(bundle)


def test_locked_comparison_failure_preserves_saved_record_bytes(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    previous = review_state("previous-review")
    current = review_state("current-review")
    assert current.bundle is not None
    provenance = current.review.criteria_source_provenance
    assert provenance is not None
    changed_provenance = provenance.model_copy(
        update={"source_uri": "https://example.test/changed-requirements"}
    )
    changed_review = current.review.model_copy(
        update={"criteria_source_provenance": changed_provenance}
    )
    changed_bundle = current.bundle.model_copy(
        update={"review": changed_review.model_copy(deep=True)}
    )
    changed_revision = current.criteria_revision.model_copy(
        update={"source_provenance": changed_provenance}
    )
    current = current.model_copy(
        update={
            "review": changed_review,
            "criteria_revision": changed_revision,
            "bundle": changed_bundle,
        }
    )
    store.save(previous)
    store.save(current)
    before = {
        review_id: (tmp_path / f"{review_id}.json").read_bytes()
        for review_id in (previous.review.review_id, current.review.review_id)
    }

    with store.locked_load_many(
        (previous.review.review_id, current.review.review_id)
    ) as (loaded_previous, loaded_current):
        assert loaded_previous.bundle is not None
        assert loaded_current.bundle is not None
        with pytest.raises(ValueError, match="compatible criteria-source provenance"):
            compare_reviews(loaded_previous.bundle, loaded_current.bundle)

    assert {
        review_id: (tmp_path / f"{review_id}.json").read_bytes()
        for review_id in (previous.review.review_id, current.review.review_id)
    } == before


def confirm_pending_revision(state):
    provenance = build_criteria_source_provenance(
        source_uri="https://example.test/requirements",
        source_revision=f"requirements-v{state.criteria_revision.number}",
        source_text=state.criteria_revision.source_text,
        criteria=state.criteria_revision.criteria,
        confirmed_by="Fixture owner",
        confirmed_at=state.criteria_revision.created_at + timedelta(seconds=1),
    )
    return confirm_criteria(state, provenance)


def attached_review_state():
    state = new_review_state(build_demo_review())
    updated_criteria = [
        item.model_copy(deep=True) for item in state.criteria_revision.criteria
    ]
    updated_criteria[0] = updated_criteria[0].model_copy(
        update={"text": "Updated AC-01 requirement"}
    )
    revised = confirm_pending_revision(
        revise_criteria(
            state,
            updated_criteria,
            "Updated requirements",
        )
    )
    incoming = build_demo_review()
    incoming.review = incoming.review.model_copy(
        update={
            "repository": revised.review.repository,
            "pr_number": revised.review.pr_number,
            "base_sha": revised.review.base_sha,
            "head_sha": revised.review.head_sha,
            "check_state": revised.review.check_state,
            "criteria_confirmed": True,
            "ingestion_state": revised.review.ingestion_state,
            "ingestion_warnings": revised.review.ingestion_warnings,
            "skipped_files": revised.review.skipped_files,
            "tool_version": revised.review.tool_version,
            "ruleset_version": revised.review.ruleset_version,
            "criteria_source_provenance": revised.review.criteria_source_provenance,
        }
    )
    incoming.source_text = revised.criteria_revision.source_text
    incoming.criteria = [
        item.model_copy(deep=True) for item in revised.criteria_revision.criteria
    ]
    return attach_analysis(revised, incoming)


def downgrade_to_version_one(payload: dict) -> dict:
    payload["record_version"] = 1
    if payload["state"]["bundle"] is not None:
        payload["state"]["bundle"].pop("criteria_revision_number")
    for historical_bundle in payload["state"]["analysis_history"]:
        historical_bundle.pop("criteria_revision_number")
    return payload


def state_with_runtime_history():
    state = review_state()
    assert state.bundle is not None
    historical_evidence = RuntimeEvidence(
        runtime_evidence_id="native-historical-runtime",
        repository=state.review.repository,
        pr_number=state.review.pr_number,
        head_sha=state.review.head_sha,
        criterion_id="AC-01",
        artifact_reference="https://example.test/runs/historical",
        scenario="Export the filtered research list",
        environment="staging",
        result="passed",
        reviewer="QA reviewer",
        evidence_level=EvidenceLevel.E3,
        limitations=["Observed in a controlled staging environment"],
    )
    state = append_external_verification(
        state,
        historical_evidence,
        ResolutionEvent(
            event_id="historical-manual",
            criterion_id="AC-01",
            decision=HumanDecision.MANUALLY_VERIFIED,
            comment="Historical runtime observation",
            claimed_evidence_level=EvidenceLevel.E3,
            runtime_evidence_id=historical_evidence.runtime_evidence_id,
            reviewer=historical_evidence.reviewer,
        ),
    )
    for criterion in state.bundle.criteria:
        if criterion.criterion_id == "AC-01":
            continue
        state = append_resolution(
            state,
            ResolutionEvent(
                event_id=f"historical-accepted-{criterion.criterion_id}",
                criterion_id=criterion.criterion_id,
                decision=HumanDecision.ACCEPTED,
                comment=f"Accepted {criterion.criterion_id}",
            ),
        )
    state = append_resolution(
        state,
        ResolutionEvent(
            event_id="historical-final-acceptance",
            final_acceptance=True,
            comment="Historical final acceptance note",
        ),
    )

    updated_criteria = [
        item.model_copy(deep=True) for item in state.criteria_revision.criteria
    ]
    updated_criteria[0] = updated_criteria[0].model_copy(
        update={"text": "Updated AC-01 requirement"}
    )
    revised = confirm_pending_revision(
        revise_criteria(state, updated_criteria, "Updated requirements")
    )
    incoming = build_demo_review()
    incoming.review = revised.review.model_copy(deep=True)
    incoming.source_text = revised.criteria_revision.source_text
    incoming.criteria = [
        item.model_copy(deep=True) for item in revised.criteria_revision.criteria
    ]
    incoming.gate = evaluate_gate(
        incoming.review,
        incoming.criteria,
        incoming.findings,
        incoming.resolutions,
    )
    attached = attach_analysis(revised, incoming)
    active_evidence = RuntimeEvidence(
        runtime_evidence_id="native-active-runtime",
        repository=attached.review.repository,
        pr_number=attached.review.pr_number,
        head_sha=attached.review.head_sha,
        criterion_id="AC-01",
        artifact_reference="https://example.test/runs/active",
        scenario="Export the revised research list",
        environment="staging",
        result="passed",
        reviewer="Second QA reviewer",
        evidence_level=EvidenceLevel.E4,
        limitations=["Owner acceptance was recorded outside ScopeProof"],
    )
    return append_runtime_evidence(attached, active_evidence)


def downgrade_runtime_provenance(
    payload: dict,
    record_version: int = 2,
    *,
    remove_manual_links: bool = True,
) -> dict:
    payload["record_version"] = record_version
    bundles = [payload["state"]["bundle"], *payload["state"]["analysis_history"]]
    for bundle in bundles:
        if bundle is None:
            continue
        for runtime_item in bundle["runtime_evidence"]:
            for field_name in (
                "runtime_evidence_id",
                "repository",
                "pr_number",
                "head_sha",
            ):
                runtime_item.pop(field_name, None)
        if remove_manual_links:
            for resolution in bundle["resolutions"]:
                resolution.pop("runtime_evidence_id", None)
    if remove_manual_links:
        for event in payload["state"]["resolution_events"]:
            event.pop("runtime_evidence_id", None)
    if record_version == 1:
        downgrade_to_version_one(payload)
    return payload


def remove_criteria_source_provenance(
    payload: dict,
    record_version: int,
) -> dict:
    payload["record_version"] = record_version
    state_payload = payload["state"]
    state_payload["review"].pop("criteria_source_provenance", None)
    state_payload["criteria_revision"].pop("source_provenance", None)
    bundles = [
        state_payload["bundle"],
        *state_payload["analysis_history"],
    ]
    for bundle in bundles:
        if bundle is not None:
            bundle["review"].pop("criteria_source_provenance", None)
    return payload


def write_legacy_runtime_record(
    store: JsonReviewStore,
    *,
    record_version: int = 2,
) -> tuple[Path, dict]:
    state = state_with_runtime_history()
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    historical = payload["state"]["analysis_history"][0]
    historical["review"]["head_sha"] = "historical-head"
    historical["runtime_evidence"][0]["head_sha"] = "historical-head"
    for candidate in historical["evidence"]:
        old_head = candidate["commit_sha"]
        candidate["commit_sha"] = "historical-head"
        candidate["permalink"] = candidate["permalink"].replace(
            f"/blob/{old_head}/", "/blob/historical-head/"
        )
    downgrade_runtime_provenance(payload, record_version)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, payload


def write_version_two_runtime_record_retaining_links(
    store: JsonReviewStore,
) -> tuple[Path, dict]:
    state = state_with_runtime_history()
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    historical = payload["state"]["analysis_history"][0]
    historical["review"]["head_sha"] = "historical-head"
    historical["runtime_evidence"][0]["head_sha"] = "historical-head"
    for candidate in historical["evidence"]:
        old_head = candidate["commit_sha"]
        candidate["commit_sha"] = "historical-head"
        candidate["permalink"] = candidate["permalink"].replace(
            f"/blob/{old_head}/", "/blob/historical-head/"
        )
    downgrade_runtime_provenance(payload, remove_manual_links=False)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, payload


def test_saved_review_round_trips_without_token(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()

    path = store.save(state)
    loaded = store.load("review-1")

    assert path.name == "review-1.json"
    assert loaded.model_dump(mode="json") == state.model_dump(mode="json")
    assert "ghp_" not in path.read_text(encoding="utf-8")
    assert "authorization" not in path.read_text(encoding="utf-8").lower()


@pytest.fixture
def mismatched_saved_review(tmp_path: Path):
    """Keep a valid owner record and a differently named copy in disposable storage."""
    store = JsonReviewStore(tmp_path)
    state = review_state("owning-review")
    owner = store.save(state)
    original = owner.read_bytes()
    selected = tmp_path / "selected-review.json"
    selected.write_bytes(original)
    return store, state, owner, selected, original


@pytest.mark.parametrize("entrypoint", ["load", "locked_load", "many-first", "many-last"])
def test_read_rejects_saved_filename_with_another_review_identity(
    mismatched_saved_review, entrypoint: str,
) -> None:
    store, _state, owner, selected, original = mismatched_saved_review

    with pytest.raises(ValueError, match=r"saved filename.*review"):
        if entrypoint == "load":
            store.load("selected-review")
        elif entrypoint == "locked_load":
            with store.locked_load("selected-review"):
                pytest.fail("a mismatched record must not be yielded")
        else:
            review_ids = (
                ("selected-review", "owning-review")
                if entrypoint == "many-first"
                else ("owning-review", "selected-review")
            )
            with store.locked_load_many(review_ids):
                pytest.fail("a snapshot must not yield a mismatched record")

    assert owner.read_bytes() == selected.read_bytes() == original


def test_mutation_rejects_mismatched_owner_before_transition_and_preserves_both_records(
    mismatched_saved_review,
) -> None:
    store, state, owner, selected, original = mismatched_saved_review
    transition_called = False

    def transition(current):
        nonlocal transition_called
        transition_called = True
        return append_resolution(
            current,
            ResolutionEvent(
                criterion_id="AC-01",
                decision=HumanDecision.CHANGE_REQUIRED,
                comment="Constructed identity-binding regression",
                reviewer="Constructed reviewer",
            ),
        )

    with pytest.raises(ValueError, match=r"saved filename.*review"):
        store.mutate("selected-review", transition)

    assert not transition_called
    assert owner.read_bytes() == selected.read_bytes() == original
    assert store.load("owning-review") == state


def test_detached_record_decode_preserves_owner_without_a_filename_binding(
    mismatched_saved_review,
) -> None:
    store, state, owner, selected, original = mismatched_saved_review

    decoded = store.decode_record(selected.read_text(encoding="utf-8"), require_recorded_facts=True)

    assert decoded == state
    assert decoded.review.review_id == "owning-review"
    assert owner.read_bytes() == selected.read_bytes() == original


def test_legacy_saved_review_without_visibility_reopens_as_unverified(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["state"]["review"]["input_origin"] = "live_public_github"
    payload["state"]["review"].pop("repository_visibility", None)
    payload["state"]["bundle"]["review"]["input_origin"] = "live_public_github"
    payload["state"]["bundle"]["review"].pop("repository_visibility", None)
    for historical in payload["state"]["analysis_history"]:
        historical["review"]["input_origin"] = "live_public_github"
        historical["review"].pop("repository_visibility", None)
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(state.review.review_id)

    assert loaded.review.repository_visibility is RepositoryVisibility.UNVERIFIED
    assert loaded.review.input_origin is ReviewInputOrigin.LEGACY_UNKNOWN
    assert loaded.bundle is not None
    assert loaded.bundle.review.repository_visibility is RepositoryVisibility.UNVERIFIED
    assert loaded.bundle.review.input_origin is ReviewInputOrigin.LEGACY_UNKNOWN
    assert all(
        bundle.review.repository_visibility is RepositoryVisibility.UNVERIFIED
        for bundle in loaded.analysis_history
    )
    assert all(
        bundle.review.input_origin is ReviewInputOrigin.LEGACY_UNKNOWN
        for bundle in loaded.analysis_history
    )


def test_mutation_lock_filename_does_not_embed_the_review_id(tmp_path: Path) -> None:
    review_id = "user-controlled-review-id"

    JsonReviewStore(tmp_path).save(review_state(review_id))

    lock_paths = [path for path in tmp_path.iterdir() if path.suffix == ".lock"]
    assert [path.name for path in lock_paths] == [
        f".{sha256(review_id.encode('utf-8')).hexdigest()}.lock"
    ]
    assert review_id not in lock_paths[0].name


def test_mutate_serializes_concurrent_append_only_lifecycle_updates(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    store.save(review_state())
    first_entered = Event()
    second_started = Event()
    second_entered = Event()
    release_first = Event()
    call_lock = Lock()
    call_count = 0

    def append_distinct_resolution(state):
        nonlocal call_count
        with call_lock:
            call_index = call_count
            call_count += 1
        if call_index == 0:
            first_entered.set()
            assert release_first.wait(timeout=2)
        else:
            second_entered.set()
        return append_resolution(
            state,
            ResolutionEvent(
                event_id=f"concurrent-event-{call_index}",
                criterion_id=f"AC-0{call_index + 1}",
                decision=HumanDecision.ACCEPTED,
                comment="Concurrent lifecycle regression fixture",
                reviewer="Concurrency fixture",
            ),
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(store.mutate, "review-1", append_distinct_resolution)
        try:
            assert first_entered.wait(timeout=2)
            def run_second_mutation():
                second_started.set()
                return store.mutate("review-1", append_distinct_resolution)

            second = executor.submit(run_second_mutation)
            assert second_started.wait(timeout=2)
            assert not second_entered.wait(timeout=0.2)
        finally:
            release_first.set()
        first.result(timeout=2)
        second.result(timeout=2)

    saved = store.load("review-1")
    assert {event.event_id for event in saved.resolution_events} == {
        "concurrent-event-0",
        "concurrent-event-1",
    }


def test_delete_serializes_with_an_in_flight_lifecycle_mutation(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    target = store.save(review_state())
    mutation_entered = Event()
    release_mutation = Event()
    delete_started = Event()
    delete_finished = Event()

    def append_resolution_after_release(state):
        mutation_entered.set()
        assert release_mutation.wait(timeout=2)
        return append_resolution(
            state,
            ResolutionEvent(
                event_id="mutation-before-delete",
                criterion_id="AC-01",
                decision=HumanDecision.ACCEPTED,
                comment="Lifecycle mutation serialized before deletion",
                reviewer="Concurrency fixture",
            ),
        )

    def delete_record() -> None:
        delete_started.set()
        store.delete("review-1")
        delete_finished.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        mutation = executor.submit(
            store.mutate,
            "review-1",
            append_resolution_after_release,
        )
        try:
            assert mutation_entered.wait(timeout=2)
            deletion = executor.submit(delete_record)
            assert delete_started.wait(timeout=2)
            assert not delete_finished.wait(timeout=0.2)
        finally:
            release_mutation.set()
        mutation.result(timeout=2)
        deletion.result(timeout=2)

    assert not target.exists()
    with pytest.raises(FileNotFoundError):
        store.load("review-1")


@pytest.mark.parametrize("existing_lock_bytes", [None, b"\0"], ids=["new", "existing"])
def test_save_locks_the_windows_file_without_writing_a_sentinel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing_lock_bytes: bytes | None,
) -> None:
    state = review_state()
    lock_hash = sha256(state.review.review_id.encode("utf-8")).hexdigest()
    lock_path = tmp_path / f".{lock_hash}.lock"
    if existing_lock_bytes is not None:
        lock_path.write_bytes(existing_lock_bytes)
    expected_lock_bytes = existing_lock_bytes or b""

    class FakeMsvcrt:
        LK_LOCK = 1
        LK_UNLCK = 2

        def __init__(self) -> None:
            self.calls: list[tuple[int, int, int]] = []

        def locking(self, descriptor: int, mode: int, byte_count: int) -> None:
            assert os.lseek(descriptor, 0, os.SEEK_CUR) == 0
            assert os.fstat(descriptor).st_size == len(expected_lock_bytes)
            self.calls.append((descriptor, mode, byte_count))

    windows_lock = FakeMsvcrt()
    monkeypatch.setattr(json_store_module, "fcntl", None)
    monkeypatch.setattr(json_store_module, "msvcrt", windows_lock, raising=False)

    target = JsonReviewStore(tmp_path).save(state)

    assert target.exists()
    assert lock_path.read_bytes() == expected_lock_bytes
    assert [mode for _, mode, _ in windows_lock.calls] == [
        windows_lock.LK_LOCK,
        windows_lock.LK_UNLCK,
    ]
    assert all(byte_count == 1 for _, _, byte_count in windows_lock.calls)


def test_save_rejects_stale_state_without_overwriting_newer_lifecycle_event(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    baseline = review_state()
    record = store.save(baseline)
    baseline_fingerprint = sha256(
        baseline.model_dump_json().encode("utf-8")
    ).hexdigest()
    external_event = ResolutionEvent(
        event_id="external-revocation",
        final_acceptance=False,
        comment="External lifecycle update",
        reviewer="CLI reviewer",
    )
    external, _ = store.mutate(
        "review-1",
        lambda state: append_resolution(state, external_event),
    )
    before = record.read_bytes()
    stale_ui_state = append_resolution(
        baseline,
        ResolutionEvent(
            event_id="stale-ui-resolution",
            criterion_id="AC-01",
            decision=HumanDecision.ACCEPTED,
            comment="Stale workbench update",
            reviewer="Workbench reviewer",
        ),
    )

    with pytest.raises(ValueError, match="changed since it was loaded"):
        store.save(
            stale_ui_state,
            expected_fingerprint=baseline_fingerprint,
        )

    assert record.read_bytes() == before
    assert store.load("review-1") == external


def test_attached_analysis_round_trip_preserves_reanalysis_lineage(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    attached = attached_review_state()
    original = build_demo_review()
    stable_review_id = attached.review.review_id

    store.save(attached)
    loaded = store.load(stable_review_id)

    assert loaded == attached
    assert loaded.criteria_revision.number == 2
    assert len(loaded.analysis_history) == 1
    assert loaded.review.review_id == stable_review_id
    assert loaded.bundle is not None
    assert loaded.bundle.review.review_id == stable_review_id
    assert loaded.bundle.source_text == "Updated requirements"
    assert loaded.bundle.criteria == loaded.criteria_revision.criteria
    historical = loaded.analysis_history[0]
    assert historical.source_text == original.source_text
    assert historical.criteria == original.criteria
    assert historical.source_text != loaded.bundle.source_text
    assert historical.criteria != loaded.bundle.criteria


def test_new_save_writes_version_four_with_exact_analysis_lineage_and_provenance(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = attached_review_state()

    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["record_version"] == 9
    assert payload["state"]["bundle"]["criteria_revision_number"] == 2
    assert [
        bundle["criteria_revision_number"]
        for bundle in payload["state"]["analysis_history"]
    ] == [1]
    expected = state.review.criteria_source_provenance
    assert expected is not None
    assert payload["state"]["review"]["criteria_source_provenance"] == (
        expected.model_dump(mode="json")
    )
    assert payload["state"]["criteria_revision"]["source_provenance"] == (
        expected.model_dump(mode="json")
    )
    assert payload["state"]["bundle"]["review"][
        "criteria_source_provenance"
    ] == expected.model_dump(mode="json")


@pytest.mark.parametrize("record_version", [1, 2, 3])
def test_legacy_criteria_provenance_migration_preserves_facts_and_fails_closed(
    record_version: int,
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = append_resolution(
        state_with_runtime_history(),
        ResolutionEvent(
            event_id="active-final-not-accepted",
            final_acceptance=False,
            comment="Active revision still needs owner acceptance",
            reviewer="Active reviewer",
        ),
    )
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if record_version in {1, 2}:
        downgrade_runtime_provenance(payload, record_version)
    remove_criteria_source_provenance(payload, record_version)
    for bundle in [
        payload["state"]["bundle"],
        *payload["state"]["analysis_history"],
    ]:
        bundle["gate"]["verdict"] = GateVerdict.READY.value
    original = deepcopy(payload)
    path.write_text(json.dumps(payload), encoding="utf-8")

    first = store.load(state.review.review_id)
    second = store.load(state.review.review_id)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first.review.criteria_source_provenance is None
    assert first.criteria_revision.source_provenance is None
    assert first.bundle is not None
    loaded_bundles = [first.bundle, *first.analysis_history]
    original_bundles = [
        original["state"]["bundle"],
        *original["state"]["analysis_history"],
    ]
    for loaded_bundle, original_bundle in zip(
        loaded_bundles,
        original_bundles,
        strict=True,
    ):
        assert loaded_bundle.review.criteria_source_provenance is None
        assert loaded_bundle.source_text == original_bundle["source_text"]
        assert loaded_bundle.model_dump(mode="json")["criteria"] == original_bundle[
            "criteria"
        ]
        assert loaded_bundle.model_dump(mode="json")["evidence"] == original_bundle[
            "evidence"
        ]
        assert [
            (item.artifact_reference, item.scenario, item.result, item.reviewer)
            for item in loaded_bundle.runtime_evidence
        ] == [
            (
                item["artifact_reference"],
                item["scenario"],
                item["result"],
                item["reviewer"],
            )
            for item in original_bundle["runtime_evidence"]
        ]
        assert loaded_bundle.gate == evaluate_gate(
            loaded_bundle.review,
            loaded_bundle.criteria,
            loaded_bundle.findings,
            loaded_bundle.resolutions,
        )
        if loaded_bundle.gate.verdict is not GateVerdict.BLOCKED:
            assert loaded_bundle.gate.verdict is GateVerdict.NEEDS_REVIEW
            assert (
                "criteria_source_provenance_missing"
                in loaded_bundle.gate.reason_codes
            )


    loaded_event_facts = [
        (
            event.event_id,
            event.decision.value if event.decision is not None else None,
            event.final_acceptance,
            event.comment,
            event.reviewer,
        )
        for event in first.resolution_events
    ]
    original_event_facts = [
        (
            event["event_id"],
            event["decision"],
            event["final_acceptance"],
            event["comment"],
            event["reviewer"],
        )
        for event in original["state"]["resolution_events"]
    ]
    assert loaded_event_facts == original_event_facts
    assert first.review.final_acceptance is False
    assert first.analysis_history[0].review.final_acceptance is True
    assert any(event.final_acceptance is True for event in first.resolution_events)
    assert any(event.final_acceptance is False for event in first.resolution_events)

    resaved_path = store.save(first)
    resaved = json.loads(resaved_path.read_text(encoding="utf-8"))
    assert resaved["record_version"] == 9
    assert resaved["state"]["review"]["criteria_source_provenance"] is None
    assert resaved["state"]["criteria_revision"]["source_provenance"] is None
    assert resaved["state"]["bundle"]["review"][
        "criteria_source_provenance"
    ] is None
    assert store.load(state.review.review_id) == first


@pytest.mark.parametrize("record_version", [1, 2, 3])
def test_legacy_empty_criteria_records_remain_readable_and_fail_closed(
    record_version: int,
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    remove_criteria_source_provenance(payload, record_version)
    if record_version == 1:
        downgrade_to_version_one(payload)
    state_payload = payload["state"]
    state_payload["criteria_revision"]["criteria"] = []
    state_payload["resolution_events"] = []
    active_bundle = state_payload["bundle"]
    active_bundle["criteria"] = []
    active_bundle["evidence"] = []
    active_bundle["retrieval_diagnostics"] = []
    active_bundle["findings"] = []
    active_bundle["runtime_evidence"] = []
    active_bundle["resolutions"] = []
    active_bundle["gate"] = {
        "verdict": "ready",
        "blocking_criteria": [],
        "conditional_criteria": [],
        "unresolved_criteria": [],
        "resolved_exceptions": [],
        "reason_codes": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(state.review.review_id)

    assert loaded.criteria_revision.criteria == []
    assert loaded.bundle is not None
    assert loaded.bundle.criteria == []
    assert loaded.bundle.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert "criteria_missing" in loaded.bundle.gate.reason_codes
    assert can_record_final_acceptance(loaded) is False

    store.save(loaded)
    reloaded = store.load(state.review.review_id)
    assert reloaded.bundle is not None
    assert reloaded.bundle.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert reloaded.criteria_revision.criteria == []


def test_version_one_record_migrates_active_revision_and_unknown_history(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = attached_review_state()
    path = store.save(state)
    payload = downgrade_to_version_one(
        json.loads(path.read_text(encoding="utf-8"))
    )
    payload["state"]["analysis_history"].append(
        json.loads(json.dumps(payload["state"]["analysis_history"][0]))
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(state.review.review_id)

    assert loaded.bundle is not None
    assert loaded.bundle.criteria_revision_number == 2
    assert [
        bundle.criteria_revision_number for bundle in loaded.analysis_history
    ] == ["unknown", "unknown"]


def test_saving_migrated_version_one_state_preserves_unknown_history(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = attached_review_state()
    path = store.save(state)
    payload = downgrade_to_version_one(
        json.loads(path.read_text(encoding="utf-8"))
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    migrated = store.load(state.review.review_id)
    migrated_path = store.save(migrated)
    migrated_payload = json.loads(migrated_path.read_text(encoding="utf-8"))

    assert migrated_payload["record_version"] == 9
    assert migrated_payload["state"]["bundle"]["criteria_revision_number"] == 2
    assert [
        bundle["criteria_revision_number"]
        for bundle in migrated_payload["state"]["analysis_history"]
    ] == ["unknown"]


def test_legacy_runtime_migration_is_deterministic_and_uses_owning_bundle_identity(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    _, payload = write_legacy_runtime_record(store)
    active_original = deepcopy(payload["state"]["bundle"]["runtime_evidence"][0])
    historical_original = deepcopy(
        payload["state"]["analysis_history"][0]["runtime_evidence"][0]
    )
    review_id = payload["state"]["review"]["review_id"]
    active_canonical = json.dumps(
        active_original,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    historical_canonical = json.dumps(
        historical_original,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    expected_active_id = str(
        uuid5(
            NAMESPACE_URL,
            f"scopeproof-runtime-evidence:{review_id}:active:2:"
            f"0:{active_canonical}",
        )
    )
    expected_historical_id = str(
        uuid5(
            NAMESPACE_URL,
            f"scopeproof-runtime-evidence:{review_id}:history:0:"
            f"0:{historical_canonical}",
        )
    )

    first = store.load(review_id)
    second = store.load(review_id)

    assert first.model_dump_json() == second.model_dump_json()
    assert first.bundle is not None
    active_runtime = first.bundle.runtime_evidence[0]
    historical_bundle = first.analysis_history[0]
    historical_runtime = historical_bundle.runtime_evidence[0]
    assert active_runtime.runtime_evidence_id == expected_active_id
    assert historical_runtime.runtime_evidence_id == expected_historical_id
    assert expected_active_id != expected_historical_id
    assert (
        active_runtime.repository,
        active_runtime.pr_number,
        active_runtime.head_sha,
    ) == (
        first.bundle.review.repository,
        first.bundle.review.pr_number,
        first.bundle.review.head_sha,
    )
    assert (
        historical_runtime.repository,
        historical_runtime.pr_number,
        historical_runtime.head_sha,
    ) == (
        historical_bundle.review.repository,
        historical_bundle.review.pr_number,
        "historical-head",
    )


def test_version_one_runtime_migration_runs_after_lineage_migration(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = attached_review_state()
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    runtime_item = RuntimeEvidence(
        criterion_id="AC-01",
        artifact_reference="https://example.test/runs/version-one",
        scenario="Reopen a version one review",
        environment="staging",
        result="passed",
        reviewer="QA reviewer",
        evidence_level=EvidenceLevel.E3,
    ).model_dump(mode="json")
    payload["state"]["bundle"]["runtime_evidence"] = [deepcopy(runtime_item)]
    payload["state"]["analysis_history"][0]["runtime_evidence"] = [
        deepcopy(runtime_item)
    ]
    downgrade_to_version_one(payload)
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(state.review.review_id)

    assert loaded.bundle is not None
    assert loaded.bundle.criteria_revision_number == 2
    assert loaded.bundle.runtime_evidence[0].runtime_evidence_id is not None
    assert loaded.analysis_history[0].criteria_revision_number == "unknown"
    assert loaded.analysis_history[0].runtime_evidence[0].runtime_evidence_id is not None


def test_version_one_unknown_history_preserves_legacy_verification_audit(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    _, payload = write_legacy_runtime_record(store, record_version=1)
    review_id = payload["state"]["review"]["review_id"]
    original_history = deepcopy(payload["state"]["analysis_history"][0])
    original_events = deepcopy(payload["state"]["resolution_events"])

    first = store.load(review_id)
    second = store.load(review_id)

    assert first.model_dump_json() == second.model_dump_json()
    assert len(first.analysis_history) == 1
    historical = first.analysis_history[0]
    assert historical.criteria_revision_number == "unknown"
    assert len(historical.runtime_evidence) == len(
        original_history["runtime_evidence"]
    )
    assert historical.runtime_evidence[0].artifact_reference == (
        original_history["runtime_evidence"][0]["artifact_reference"]
    )
    assert historical.runtime_evidence[0].reviewer == (
        original_history["runtime_evidence"][0]["reviewer"]
    )
    manual_resolution = next(
        resolution
        for resolution in historical.resolutions
        if resolution.decision is HumanDecision.MANUALLY_VERIFIED
    )
    manual_event = next(
        event
        for event in first.resolution_events
        if event.decision is HumanDecision.MANUALLY_VERIFIED
    )
    assert manual_resolution.runtime_evidence_id is None
    assert manual_event.runtime_evidence_id is None
    assert historical.review.final_acceptance is True
    assert first.resolution_events[-1].final_acceptance is True
    assert first.resolution_events[-1].comment == "Historical final acceptance note"
    assert [event.comment for event in first.resolution_events] == [
        event["comment"] for event in original_events
    ]
    assert historical.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert (
        "runtime_verification_reconfirmation_required"
        in historical.gate.reason_codes
    )

    resaved_path = store.save(first)
    resaved = json.loads(resaved_path.read_text(encoding="utf-8"))
    assert resaved["record_version"] == 9
    assert resaved["state"]["analysis_history"][0][
        "criteria_revision_number"
    ] == "unknown"
    assert [
        event["comment"] for event in resaved["state"]["resolution_events"]
    ] == [event["comment"] for event in original_events]


def test_version_two_runtime_migration_preserves_legacy_links_as_unlinked_and_fails_closed(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    _, payload = write_legacy_runtime_record(store)
    old_events = deepcopy(payload["state"]["resolution_events"])

    loaded = store.load(payload["state"]["review"]["review_id"])

    assert loaded.analysis_history[0].resolutions[0].runtime_evidence_id is None
    assert all(event.runtime_evidence_id is None for event in loaded.resolution_events)
    loaded_events = [event.model_dump(mode="json") for event in loaded.resolution_events]
    for event in loaded_events:
        event.pop("runtime_evidence_id")
    assert loaded_events == old_events
    assert loaded.analysis_history[0].review.final_acceptance is True
    assert loaded.resolution_events[-1].final_acceptance is True
    assert loaded.analysis_history[0].gate.verdict is GateVerdict.NEEDS_REVIEW
    assert (
        "runtime_verification_reconfirmation_required"
        in loaded.analysis_history[0].gate.reason_codes
    )


def test_legacy_manual_history_without_runtime_items_recomputes_gate(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path, payload = write_legacy_runtime_record(store)
    payload["state"]["analysis_history"][0]["runtime_evidence"] = []
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(payload["state"]["review"]["review_id"])

    historical = loaded.analysis_history[0]
    assert historical.runtime_evidence == []
    assert historical.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert (
        "runtime_verification_reconfirmation_required"
        in historical.gate.reason_codes
    )


def test_version_two_migration_unlinks_preexisting_task_one_manual_ids(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    _, payload = write_version_two_runtime_record_retaining_links(store)
    old_events = deepcopy(payload["state"]["resolution_events"])

    loaded = store.load(payload["state"]["review"]["review_id"])

    historical = loaded.analysis_history[0]
    manual_resolution = next(
        resolution
        for resolution in historical.resolutions
        if resolution.decision is HumanDecision.MANUALLY_VERIFIED
    )
    manual_event = next(
        event
        for event in loaded.resolution_events
        if event.decision is HumanDecision.MANUALLY_VERIFIED
    )
    assert manual_resolution.runtime_evidence_id is None
    assert manual_event.runtime_evidence_id is None
    loaded_events = [event.model_dump(mode="json") for event in loaded.resolution_events]
    for event in [*old_events, *loaded_events]:
        event.pop("runtime_evidence_id", None)
    assert loaded_events == old_events
    assert historical.review.final_acceptance is True
    assert loaded.resolution_events[-1].comment == "Historical final acceptance note"
    assert loaded.resolution_events[-1].final_acceptance is True
    assert historical.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert (
        "runtime_verification_reconfirmation_required"
        in historical.gate.reason_codes
    )


def test_version_two_migration_unlinks_predictable_migrated_manual_ids(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path, payload = write_version_two_runtime_record_retaining_links(store)
    historical_payload = payload["state"]["analysis_history"][0]
    canonical_original_payload = json.dumps(
        historical_payload["runtime_evidence"][0],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    review_id = historical_payload["review"]["review_id"]
    predictable_migrated_id = str(
        uuid5(
            NAMESPACE_URL,
            f"scopeproof-runtime-evidence:{review_id}:history:0:"
            f"0:{canonical_original_payload}",
        )
    )
    historical_payload["resolutions"][0]["runtime_evidence_id"] = (
        predictable_migrated_id
    )
    for event in payload["state"]["resolution_events"]:
        if event["decision"] == HumanDecision.MANUALLY_VERIFIED.value:
            event["runtime_evidence_id"] = predictable_migrated_id
    old_events = deepcopy(payload["state"]["resolution_events"])
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(review_id)

    historical = loaded.analysis_history[0]
    manual_resolution = next(
        resolution
        for resolution in historical.resolutions
        if resolution.decision is HumanDecision.MANUALLY_VERIFIED
    )
    manual_event = next(
        event
        for event in loaded.resolution_events
        if event.decision is HumanDecision.MANUALLY_VERIFIED
    )
    assert manual_resolution.runtime_evidence_id is None
    assert manual_event.runtime_evidence_id is None
    loaded_events = [event.model_dump(mode="json") for event in loaded.resolution_events]
    for event in [*old_events, *loaded_events]:
        event.pop("runtime_evidence_id", None)
    assert loaded_events == old_events
    assert historical.review.final_acceptance is True
    assert loaded.resolution_events[-1].comment == "Historical final acceptance note"
    assert loaded.resolution_events[-1].final_acceptance is True
    assert historical.gate.verdict is GateVerdict.NEEDS_REVIEW
    assert (
        "runtime_verification_reconfirmation_required"
        in historical.gate.reason_codes
    )


def test_version_two_runtime_migration_does_not_mutate_parsed_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    _, legacy_payload = write_legacy_runtime_record(store)
    original_payload = deepcopy(legacy_payload)
    monkeypatch.setattr(
        "scopeproof_core.storage.json_store.json.loads",
        lambda _, **kwargs: legacy_payload,
    )

    store.load(legacy_payload["state"]["review"]["review_id"])

    assert legacy_payload == original_payload


def test_resaving_migrated_runtime_record_writes_version_four_without_history_loss(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    _, payload = write_legacy_runtime_record(store)
    old_notes = [event["comment"] for event in payload["state"]["resolution_events"]]
    old_event_ids = [event["event_id"] for event in payload["state"]["resolution_events"]]

    migrated = store.load(payload["state"]["review"]["review_id"])
    migrated_path = store.save(migrated)
    resaved = json.loads(migrated_path.read_text(encoding="utf-8"))

    assert resaved["record_version"] == 9
    assert [
        event["comment"] for event in resaved["state"]["resolution_events"]
    ] == old_notes
    assert [
        event["event_id"] for event in resaved["state"]["resolution_events"]
    ] == old_event_ids
    assert resaved["state"]["analysis_history"][0]["review"]["final_acceptance"] is True


def test_version_three_runtime_ids_are_not_rewritten(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    state = state_with_runtime_history()

    store.save(state)
    loaded = store.load(state.review.review_id)

    assert loaded.bundle is not None
    assert loaded.bundle.runtime_evidence[0].runtime_evidence_id == "native-active-runtime"
    assert (
        loaded.analysis_history[0].runtime_evidence[0].runtime_evidence_id
        == "native-historical-runtime"
    )


def test_bundleless_version_one_record_preserves_unknown_history(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    pending = revise_criteria(
        review_state(),
        review_state().criteria_revision.criteria,
        "Updated requirements",
    )
    path = store.save(pending)
    payload = downgrade_to_version_one(
        json.loads(path.read_text(encoding="utf-8"))
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(pending.review.review_id)

    assert loaded.bundle is None
    assert [
        bundle.criteria_revision_number for bundle in loaded.analysis_history
    ] == ["unknown"]


def test_version_one_migration_does_not_mutate_parsed_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = attached_review_state()
    path = store.save(state)
    legacy_payload = downgrade_to_version_one(
        json.loads(path.read_text(encoding="utf-8"))
    )
    original_payload = json.loads(json.dumps(legacy_payload))
    monkeypatch.setattr(
        "scopeproof_core.storage.json_store.json.loads",
        lambda _, **kwargs: legacy_payload,
    )

    store.load(state.review.review_id)

    assert legacy_payload == original_payload


def test_malformed_version_one_nested_content_is_rejected_by_pydantic(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = downgrade_to_version_one(
        json.loads(path.read_text(encoding="utf-8"))
    )
    payload["state"]["bundle"] = []
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValidationError):
        store.load("review-1")


def test_version_one_migration_recomputes_non_deterministic_gate(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = downgrade_to_version_one(
        json.loads(path.read_text(encoding="utf-8"))
    )
    payload["state"]["bundle"]["gate"]["verdict"] = GateVerdict.READY.value
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load("review-1")

    assert loaded.bundle is not None
    assert loaded.bundle.gate == evaluate_gate(
        loaded.bundle.review,
        loaded.bundle.criteria,
        loaded.bundle.findings,
        loaded.bundle.resolutions,
    )


def test_historical_review_state_loads_without_ingestion_limitation_fields(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = json.loads(path.read_text(encoding="utf-8"))
    for review in (
        payload["state"]["review"],
        payload["state"]["bundle"]["review"],
    ):
        review.pop("ingestion_warnings", None)
        review.pop("skipped_files", None)
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load("review-1")

    assert loaded.review.ingestion_warnings == []
    assert loaded.review.skipped_files == []
    assert loaded.bundle is not None
    assert loaded.bundle.review.ingestion_warnings == []
    assert loaded.bundle.review.skipped_files == []


def test_version_two_missing_ci_observation_recomputes_stale_ready_gate_fail_closed(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["state"]["review"].pop("ci_observation")
    payload["state"]["bundle"]["review"].pop("ci_observation")
    payload["state"]["bundle"]["gate"]["verdict"] = GateVerdict.READY.value
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load("review-1")

    assert loaded.review.check_state.value == "unavailable"
    assert loaded.bundle is not None
    assert loaded.bundle.review.check_state.value == "unavailable"
    assert loaded.bundle.gate == evaluate_gate(
        loaded.bundle.review,
        loaded.bundle.criteria,
        loaded.bundle.findings,
        loaded.bundle.resolutions,
    )
    assert loaded.bundle.gate.verdict is GateVerdict.BLOCKED
    assert loaded.resolution_events == []
    assert loaded.review.final_acceptance is False


def test_version_two_missing_history_ci_observation_recomputes_stale_conditional_gate(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = attached_review_state()
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    historical = payload["state"]["analysis_history"][0]
    historical["review"].pop("ci_observation")
    historical["gate"]["verdict"] = GateVerdict.CONDITIONAL.value
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load(state.review.review_id)

    assert loaded.analysis_history[0].review.check_state.value == "unavailable"
    assert loaded.analysis_history[0].gate == evaluate_gate(
        loaded.analysis_history[0].review,
        loaded.analysis_history[0].criteria,
        loaded.analysis_history[0].findings,
        loaded.analysis_history[0].resolutions,
    )
    assert loaded.analysis_history[0].gate.verdict is GateVerdict.BLOCKED
    assert loaded.resolution_events == state.resolution_events
    assert loaded.review.final_acceptance is state.review.final_acceptance


def test_load_rejects_mismatched_active_bundle_review(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["state"]["review"]["head_sha"] = "different-head"
    payload["state"]["review"]["changed_file_inventory"]["head_sha"] = "different-head"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        ValueError, match="active bundle review must match lifecycle review"
    ):
        store.load("review-1")


def test_save_revalidates_mismatched_active_bundle_review(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    divergent = state.model_copy(deep=True)
    divergent.review.head_sha = "different-head"
    divergent.review.changed_file_inventory.head_sha = "different-head"

    with pytest.raises(
        ValueError, match="active bundle review must match lifecycle review"
    ):
        store.save(divergent)

    assert list(tmp_path.iterdir()) == []


def test_save_rejects_a_non_deterministic_active_gate(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    assert state.bundle is not None
    state.bundle.gate = state.bundle.gate.model_copy(update={"verdict": GateVerdict.READY})

    with pytest.raises(
        ValueError, match="analysis bundle gate must match deterministic evaluation"
    ):
        store.save(state)

    assert list(tmp_path.iterdir()) == []


def test_load_rejects_a_non_deterministic_active_gate(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["state"]["bundle"]["gate"]["verdict"] = GateVerdict.READY.value
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        ValueError, match="analysis bundle gate must match deterministic evaluation"
    ):
        store.load("review-1")


def test_save_rejects_forged_ready_state_without_resolution_events(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    assert state.bundle is not None
    state.review.final_acceptance = True
    state.bundle.review.final_acceptance = True
    state.bundle.resolutions = [
        HumanResolution(
            criterion_id=criterion.criterion_id,
            decision=HumanDecision.ACCEPTED,
            comment="Forged acceptance",
        )
        for criterion in state.bundle.criteria
    ]
    cited_paths = {item.file_path for item in state.bundle.evidence}
    state.review.changed_file_inventory.files = [
        item for item in state.review.changed_file_inventory.files if item.path in cited_paths
    ]
    state.bundle.review.changed_file_inventory.files = [
        item
        for item in state.bundle.review.changed_file_inventory.files
        if item.path in cited_paths
    ]
    state.bundle.gate = evaluate_gate(
        state.bundle.review,
        state.bundle.criteria,
        state.bundle.findings,
        state.bundle.resolutions,
        state.bundle.evidence,
    )
    assert state.bundle.gate.verdict is GateVerdict.READY
    assert state.resolution_events == []

    with pytest.raises(
        ValueError, match="active bundle resolutions must match active resolution events"
    ):
        store.save(state)

    assert list(tmp_path.iterdir()) == []


def test_save_preserves_recoverable_legacy_manual_verification_without_link(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    assert state.bundle is not None
    event = ResolutionEvent(
        event_id="manual-without-runtime",
        criterion_id="AC-01",
        decision=HumanDecision.MANUALLY_VERIFIED,
        claimed_evidence_level=EvidenceLevel.E3,
        reviewer="QA",
        comment="Observed the scenario",
        criteria_revision_number=1,
    )
    state.resolution_events = [event]
    state.bundle.resolutions = [
        HumanResolution(
            criterion_id="AC-01",
            decision=HumanDecision.MANUALLY_VERIFIED,
            claimed_evidence_level=EvidenceLevel.E3,
            reviewer="QA",
            comment="Observed the scenario",
            timestamp=event.timestamp,
        )
    ]
    state.bundle.gate = evaluate_gate(
        state.bundle.review,
        state.bundle.criteria,
        state.bundle.findings,
        state.bundle.resolutions,
    )

    path = store.save(state)
    loaded = store.load("review-1")

    assert path.exists()
    assert loaded.bundle is not None
    assert loaded.bundle.resolutions[0].runtime_evidence_id is None
    assert loaded.bundle.gate.verdict is not GateVerdict.READY
    assert (
        "runtime_verification_reconfirmation_required"
        in loaded.bundle.gate.reason_codes
    )


def test_save_rejects_foreign_historical_review_lineage(tmp_path: Path) -> None:
    state = review_state()
    revised = revise_criteria(
        state,
        state.criteria_revision.criteria,
        "Updated requirements",
    )
    revised.analysis_history[0].review.repository = "other/repository"

    with pytest.raises(
        ValueError,
        match="historical bundle review lineage must match lifecycle review",
    ):
        JsonReviewStore(tmp_path).save(revised)

    assert list(tmp_path.iterdir()) == []


def test_version_one_record_with_legacy_permalink_loads_and_exports_inertly(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = json.loads(path.read_text(encoding="utf-8"))
    legacy_permalink = "javascript:alert(1)"
    payload["state"]["bundle"]["evidence"][0]["permalink"] = legacy_permalink
    downgrade_to_version_one(payload)
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load("review-1")

    assert loaded.bundle is not None
    assert loaded.bundle.evidence[0].permalink == legacy_permalink
    assert f"]({legacy_permalink})" not in export_markdown(loaded)
    assert f'href="{legacy_permalink}"' not in export_html(loaded)


def test_list_review_ids_returns_empty_when_store_does_not_exist(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path / "reviews")

    assert store.list_review_ids() == []


def test_list_review_ids_is_sorted_bounded_and_does_not_parse_records(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    (tmp_path / "z-review.json").write_text("not parsed during discovery", encoding="utf-8")
    (tmp_path / "a-review.json").write_text("{}", encoding="utf-8")
    (tmp_path / "bad id.json").write_text("{}", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("{}", encoding="utf-8")
    (tmp_path / "directory.json").mkdir()
    (tmp_path / "linked-review.json").symlink_to(tmp_path / "a-review.json")

    assert store.list_review_ids() == ["a-review", "z-review"]


def test_delete_removes_only_the_exact_review_and_preserves_its_neighbor(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    first_state = review_state("review-1")
    second_state = review_state("review-2")
    store.save(first_state)
    store.save(second_state)

    store.delete("review-1")

    assert not (tmp_path / "review-1.json").exists()
    assert store.load("review-2") == second_state


def test_delete_removes_a_corrupt_regular_record_without_parsing_it(
    tmp_path: Path,
) -> None:
    corrupt_record = tmp_path / "corrupt.json"
    corrupt_record.write_text("not valid JSON", encoding="utf-8")

    JsonReviewStore(tmp_path).delete("corrupt")

    assert not corrupt_record.exists()


def test_delete_and_capture_require_exact_record_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = JsonReviewStore(tmp_path)
    record = tmp_path / "Review-A.json"
    record.write_bytes(b"keep this file")
    real_stat = os.stat

    def case_insensitive_stat(path, *args, **kwargs):
        if path == "review-a.json" and kwargs.get("dir_fd") is not None:
            path = record.name
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", case_insensitive_stat)

    with pytest.raises(FileNotFoundError):
        store.capture_deletion_target("review-a")
    with pytest.raises(FileNotFoundError):
        store.delete("review-a")
    assert record.read_bytes() == b"keep this file"


def test_guarded_delete_detects_in_place_edit_with_restored_mtime(tmp_path: Path) -> None:
    record = tmp_path / "corrupt.json"
    record.write_bytes(b"original corrupt bytes")
    store = JsonReviewStore(tmp_path)
    target = store.capture_deletion_target("corrupt")
    before = record.stat()
    changed = b"modified corrupt bytes"
    assert len(changed) == before.st_size
    record.write_bytes(changed)
    os.utime(record, ns=(before.st_atime_ns, before.st_mtime_ns))

    with pytest.raises(StaleReviewState, match="changed after deletion confirmation"):
        store.delete("corrupt", expected_target=target)
    assert record.read_bytes() == changed

    store.delete("corrupt", expected_target=store.capture_deletion_target("corrupt"))
    assert not record.exists()


def test_guarded_delete_checks_preview_against_the_pinned_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "reviews"
    displaced = tmp_path / "displaced"
    replacement_root = tmp_path / "replacement"
    store = JsonReviewStore(root)
    preview = review_state("review-1")
    newer = revise_criteria(preview, preview.criteria_revision.criteria, "New criteria")
    record = store.save(newer)
    newer_bytes = record.read_bytes()
    replacement = JsonReviewStore(replacement_root).save(preview)
    preview_bytes = replacement.read_bytes()
    target = store.capture_deletion_target("review-1")
    real_open = os.open
    root_replaced = False

    def replace_root_after_open(path, flags, *args, **kwargs):
        nonlocal root_replaced
        descriptor = real_open(path, flags, *args, **kwargs)
        if path == root and flags & os.O_DIRECTORY and not root_replaced:
            root.rename(displaced)
            replacement_root.rename(root)
            root_replaced = True
        return descriptor

    monkeypatch.setattr(os, "open", replace_root_after_open)

    with pytest.raises(StaleReviewState, match="changed since preview"):
        store.delete(
            "review-1",
            expected_target=target,
            expected_fingerprint=store.state_fingerprint(preview),
        )

    assert root_replaced
    assert (displaced / record.name).read_bytes() == newer_bytes
    assert record.read_bytes() == preview_bytes


def test_delete_pins_store_directory_when_root_is_replaced_at_unlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_root = tmp_path / "reviews"
    store = JsonReviewStore(store_root)
    target = store.save(review_state("review-1"))
    neighbor = store.save(review_state("review-2"))
    neighbor_contents = neighbor.read_bytes()
    opened_store_root = tmp_path / "opened-reviews"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_target = outside / target.name
    outside_target.write_text("keep external", encoding="utf-8")
    real_unlink = os.unlink
    root_replaced = False

    def replace_root_then_unlink(path, *args, **kwargs):
        nonlocal root_replaced
        if not root_replaced:
            store_root.rename(opened_store_root)
            store_root.symlink_to(outside, target_is_directory=True)
            root_replaced = True
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", replace_root_then_unlink)

    store.delete("review-1")

    assert root_replaced is True
    assert outside_target.read_text(encoding="utf-8") == "keep external"
    assert not (opened_store_root / target.name).exists()
    assert (opened_store_root / neighbor.name).read_bytes() == neighbor_contents


def test_delete_fails_closed_when_safe_directory_descriptor_operations_are_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonReviewStore(tmp_path)
    target = store.save(review_state("review-1"))
    monkeypatch.setattr(
        json_store_module, "_SAFE_DIRECTORY_DESCRIPTOR_DELETE_SUPPORTED", False
    )

    with pytest.raises(OSError, match="safe local review deletion is unsupported"):
        store.delete("review-1")

    assert target.exists()


@pytest.mark.parametrize("review_id", ["../review-1", "review-1.json", "/tmp/review-1"])
def test_delete_rejects_invalid_review_ids_without_changing_any_files(
    review_id: str,
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    first_path = store.save(review_state("review-1"))
    second_path = store.save(review_state("review-2"))
    before = {path.name: path.read_bytes() for path in (first_path, second_path)}

    with pytest.raises(ValueError):
        store.delete(review_id)

    assert {path.name: path.read_bytes() for path in (first_path, second_path)} == before


def test_delete_missing_record_raises_without_changing_its_neighbor(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    neighbor = store.save(review_state("review-2"))
    neighbor_contents = neighbor.read_bytes()

    with pytest.raises(FileNotFoundError):
        store.delete("missing")

    assert neighbor.read_bytes() == neighbor_contents


def test_delete_rejects_a_symlinked_store_root_without_changing_external_files(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_store = JsonReviewStore(outside)
    target = outside_store.save(review_state("review-1"))
    neighbor = outside_store.save(review_state("review-2"))
    external = outside / "external.txt"
    external.write_text("keep external", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in (target, neighbor, external)}
    store_root = tmp_path / "reviews"
    store_root.symlink_to(outside, target_is_directory=True)

    with pytest.raises(UnsafeReviewStore, match="store directory must not be a symbolic link"):
        JsonReviewStore(store_root).delete("review-1")

    assert store_root.is_symlink()
    assert {path.name: path.read_bytes() for path in (target, neighbor, external)} == before


def test_delete_rejects_a_record_symlink_without_changing_any_files(
    tmp_path: Path,
) -> None:
    store_root = tmp_path / "reviews"
    store_root.mkdir()
    store = JsonReviewStore(store_root)
    external = tmp_path / "external-review.json"
    external.write_text("keep external", encoding="utf-8")
    target = store_root / "review-1.json"
    target.symlink_to(external)
    neighbor = store.save(review_state("review-2"))
    neighbor_contents = neighbor.read_bytes()

    with pytest.raises(FileNotFoundError):
        store.delete("review-1")

    assert target.is_symlink()
    assert neighbor.read_bytes() == neighbor_contents
    assert external.read_text(encoding="utf-8") == "keep external"


def test_delete_rejects_a_directory_named_like_a_record_without_changing_files(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    target = tmp_path / "review-1.json"
    target.mkdir()
    external = target / "external.txt"
    external.write_text("keep external", encoding="utf-8")
    neighbor = store.save(review_state("review-2"))
    neighbor_contents = neighbor.read_bytes()

    with pytest.raises(FileNotFoundError):
        store.delete("review-1")

    assert target.is_dir()
    assert neighbor.read_bytes() == neighbor_contents
    assert external.read_text(encoding="utf-8") == "keep external"


def test_list_review_ids_rejects_a_symlinked_store_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside-review.json").write_text("{}", encoding="utf-8")
    store_root = tmp_path / "reviews"
    store_root.symlink_to(outside, target_is_directory=True)

    with pytest.raises(UnsafeReviewStore, match="store directory must not be a symbolic link"):
        JsonReviewStore(store_root).list_review_ids()


def test_load_rejects_a_symlinked_store_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_store = JsonReviewStore(outside)
    outside_store.save(review_state())
    store_root = tmp_path / "reviews"
    store_root.symlink_to(outside, target_is_directory=True)

    with pytest.raises(UnsafeReviewStore, match="store directory must not be a symbolic link"):
        JsonReviewStore(store_root).load("review-1")


def test_save_rejects_a_symlinked_store_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    store_root = tmp_path / "reviews"
    store_root.symlink_to(outside, target_is_directory=True)

    with pytest.raises(UnsafeReviewStore, match="store directory must not be a symbolic link"):
        JsonReviewStore(store_root).save(review_state())

    assert list(outside.iterdir()) == []


def test_store_rejects_symlinked_ancestor_before_save_or_discovery(tmp_path: Path) -> None:
    real_workspace = tmp_path / "real-workspace"
    real_workspace.mkdir()
    linked_workspace = tmp_path / "linked-workspace"
    try:
        linked_workspace.symlink_to(real_workspace, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    direct_store = JsonReviewStore(real_workspace / ".scopeproof" / "reviews")
    saved_path = direct_store.save(review_state())
    original_bytes = saved_path.read_bytes()
    store = JsonReviewStore(linked_workspace / ".scopeproof" / "reviews")

    with pytest.raises(UnsafeReviewStore, match="symbolic link"):
        store.save(review_state())
    with pytest.raises(UnsafeReviewStore, match="symbolic link"):
        store.list_review_ids()
    with pytest.raises(UnsafeReviewStore, match="symbolic link"):
        store.load("review-1")
    assert saved_path.read_bytes() == original_bytes


def test_store_rejects_non_directory_ancestor_before_save(tmp_path: Path) -> None:
    blocking_file = tmp_path / "workspace"
    blocking_file.write_text("keep", encoding="utf-8")
    store = JsonReviewStore(blocking_file / ".scopeproof" / "reviews")

    with pytest.raises(UnsafeReviewStore, match="directory"):
        store.save(review_state())
    assert blocking_file.read_text(encoding="utf-8") == "keep"


def test_store_rejects_parent_traversal_before_save(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path / "workspace" / ".." / "reviews")

    with pytest.raises(UnsafeReviewStore, match="parent traversal"):
        store.save(review_state())
    assert not (tmp_path / "reviews").exists()


def test_list_review_ids_rejects_a_regular_file_store_root(tmp_path: Path) -> None:
    store_root = tmp_path / "reviews"
    store_root.write_text("not a directory", encoding="utf-8")

    with pytest.raises(UnsafeReviewStore, match="review store path must be a directory"):
        JsonReviewStore(store_root).list_review_ids()


def test_load_rejects_a_regular_file_store_root(tmp_path: Path) -> None:
    store_root = tmp_path / "reviews"
    store_root.write_text("not a directory", encoding="utf-8")

    with pytest.raises(UnsafeReviewStore, match="review store path must be a directory"):
        JsonReviewStore(store_root).load("review-1")


def test_save_rejects_a_regular_file_store_root(tmp_path: Path) -> None:
    store_root = tmp_path / "reviews"
    store_root.write_text("not a directory", encoding="utf-8")

    with pytest.raises(UnsafeReviewStore, match="review store path must be a directory"):
        JsonReviewStore(store_root).save(review_state())

    assert store_root.read_text(encoding="utf-8") == "not a directory"


def test_head_change_is_reported_without_mutating_old_evidence(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    snapshot = PullRequestSnapshot.model_validate(
        {
            **build_demo_review().review.model_dump(mode="json"),
            "title": "Updated demo",
            "html_url": "https://github.com/scopeproof/demo-stock-research/pull/17",
            "head_sha": "new-head",
            "files": [],
        }
    )

    change = store.detect_head_change(state, snapshot)

    assert change.changed is True
    assert change.saved_head_sha == "head-demo-002"
    assert change.current_head_sha == "new-head"
    assert state.bundle is not None
    assert state.bundle.review.head_sha == "head-demo-002"


@pytest.mark.parametrize(
    "record_version",
    [
        pytest.param(999, id="unknown-integer"),
        pytest.param(True, id="true"),
        pytest.param(False, id="false"),
        pytest.param(1.0, id="float-one"),
        pytest.param(2.0, id="float-two"),
        pytest.param(3.0, id="float-three"),
        pytest.param(4.0, id="float-four"),
        pytest.param("1", id="string-one"),
        pytest.param("2", id="string-two"),
        pytest.param("3", id="string-three"),
        pytest.param("4", id="string-four"),
        pytest.param(None, id="null"),
        pytest.param(_MISSING_RECORD_VERSION, id="missing"),
    ],
)
def test_unsupported_or_coercive_record_version_is_rejected(
    record_version: object,
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    payload = json.loads(path.read_text(encoding="utf-8"))
    if record_version is _MISSING_RECORD_VERSION:
        payload.pop("record_version")
    else:
        payload["record_version"] = record_version
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(UnsupportedRecordVersion):
        store.load("review-1")


def test_load_rejects_record_missing_state_without_key_error(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    path.write_text(json.dumps({"record_version": 4}), encoding="utf-8")

    with pytest.raises(ValueError, match="record envelope") as error:
        store.load("review-1")

    assert not isinstance(error.value, KeyError)


def test_review_load_rejects_one_byte_over_cap_before_json_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    original = path.read_bytes()
    monkeypatch.setattr(json_store_module, "MAX_SAVED_RECORD_BYTES", len(original), raising=False)

    assert store.load("review-1").review.review_id == "review-1"
    path.write_bytes(original + b" ")

    with pytest.raises(ValueError, match="byte limit"):
        store.load("review-1")


def test_review_save_rejects_oversized_record_without_replacing_existing_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonReviewStore(tmp_path)
    path = store.save(review_state())
    original = path.read_bytes()
    monkeypatch.setattr(
        json_store_module, "MAX_SAVED_RECORD_BYTES", len(original) - 1, raising=False
    )

    with pytest.raises(ValueError, match="byte limit"):
        store.save(review_state())

    assert path.read_bytes() == original


def test_review_save_size_limit_matches_written_bytes_with_windows_newlines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    path = store.save(state)
    expected_size = len(path.read_bytes())
    original_temporary_file = json_store_module.tempfile.NamedTemporaryFile

    def emulate_windows_default_newlines(*args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "w+b")
        if "b" not in mode and "newline" not in kwargs:
            kwargs["newline"] = "\r\n"
        return original_temporary_file(*args, **kwargs)

    monkeypatch.setattr(
        json_store_module.tempfile, "NamedTemporaryFile", emulate_windows_default_newlines
    )
    monkeypatch.setattr(
        json_store_module, "MAX_SAVED_RECORD_BYTES", expected_size, raising=False
    )

    store.save(state)

    assert len(path.read_bytes()) == expected_size
    assert store.load(state.review.review_id) == state


@pytest.mark.parametrize("failure_point", ["write", "replace"])
def test_review_save_cleans_failed_stage_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    updated = revise_criteria(state, state.criteria_revision.criteria, "Revised requirements")
    path = store.save(state)
    original_bytes = path.read_bytes()
    original_entries = set(tmp_path.iterdir())
    fingerprint = store.state_fingerprint(state)
    original_tempfile = json_store_module.tempfile.NamedTemporaryFile
    save_error = OSError(f"simulated save {failure_point} failure")

    @contextmanager
    def fail_after_partial_write(*args, **kwargs):
        with original_tempfile(*args, **kwargs) as handle:
            original_write = handle.write

            def write_partial(payload: bytes) -> int:
                original_write(payload[: len(payload) // 2])
                raise save_error

            handle.write = write_partial
            yield handle

    def fail_before_replace(staged: Path, target: Path) -> Path:
        assert target == path and staged.read_bytes() != original_bytes
        raise save_error

    with monkeypatch.context() as fault:
        if failure_point == "write":
            fault.setattr(
                json_store_module.tempfile, "NamedTemporaryFile", fail_after_partial_write,
            )
        else:
            fault.setattr(Path, "replace", fail_before_replace)
        with pytest.raises(OSError) as raised:
            store.save(updated, expected_fingerprint=fingerprint)

    assert raised.value is save_error
    assert path.read_bytes() == original_bytes
    assert store.load(state.review.review_id) == state
    assert set(tmp_path.iterdir()) == original_entries

    assert store.save(updated, expected_fingerprint=fingerprint) == path
    assert store.load(state.review.review_id) == updated
    assert set(tmp_path.iterdir()) == original_entries


def test_review_save_preserves_publication_when_replace_then_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = review_state()
    updated = revise_criteria(state, state.criteria_revision.criteria, "Revised requirements")
    path = store.save(state)
    original_entries = set(tmp_path.iterdir())
    original_replace = Path.replace
    save_error = OSError("simulated exception after atomic replacement")

    def fail_after_replace(staged: Path, target: Path) -> Path:
        assert target == path
        original_replace(staged, target)
        raise save_error

    with monkeypatch.context() as fault:
        fault.setattr(Path, "replace", fail_after_replace)
        with pytest.raises(OSError) as raised:
            store.save(updated, expected_fingerprint=store.state_fingerprint(state))

    assert raised.value is save_error
    assert store.load(state.review.review_id) == updated
    assert set(tmp_path.iterdir()) == original_entries


def test_review_id_cannot_escape_store_directory(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)

    with pytest.raises(ValueError):
        store.load("../outside")


def test_default_local_review_directory_is_confined_to_the_user_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    assert default_local_review_directory() == tmp_path / ".scopeproof" / "reviews"


def test_load_rejects_a_review_record_symlink_that_escapes_the_store(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    saved_path = store.save(review_state())
    outside_record = tmp_path.parent / "outside-review.json"
    outside_record.write_text(saved_path.read_text(encoding="utf-8"), encoding="utf-8")
    saved_path.unlink()
    saved_path.symlink_to(outside_record)

    with pytest.raises(FileNotFoundError):
        store.load("review-1")


def exact_head_review_state(review_id: str = "junit-review"):
    state = review_state(review_id).model_copy(deep=True)
    old_head = state.review.head_sha
    state.review.head_sha = "a" * 40
    assert state.bundle is not None
    state.bundle.review.head_sha = "a" * 40
    state.review.changed_file_inventory.head_sha = state.review.head_sha
    state.bundle.review.changed_file_inventory.head_sha = state.review.head_sha
    for candidate in state.bundle.evidence:
        candidate.commit_sha = state.review.head_sha
        candidate.permalink = candidate.permalink.replace(old_head, state.review.head_sha)
    return type(state).model_validate(state.model_dump(mode="python"))


def imported_junit_state(review_id: str = "junit-review"):
    state = exact_head_review_state(review_id)
    record = build_junit_evidence_import(
        state,
        (
            b'<testsuite name="unit"><testcase name="test_export">'
            b'<failure>RAW-FAILURE-SENTINEL</failure></testcase></testsuite>'
        ),
        [
            JUnitMappingSelection(
                scope_id="suite-0001",
                criterion_id=state.criteria_revision.criteria[0].criterion_id,
            )
        ],
        importer="QA owner",
        imported_at=datetime(2026, 8, 20, tzinfo=UTC),
        import_id="import-001",
    )
    return append_junit_evidence_import(state, record)


def test_junit_import_round_trips_in_record_version_four_without_raw_xml(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = imported_junit_state()

    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    reopened = store.load(state.review.review_id)

    assert payload["record_version"] == 9
    assert payload["state"]["bundle"]["junit_evidence_imports"][0][
        "schema_version"
    ] == "junit-import-v1"
    assert b"RAW-FAILURE-SENTINEL" not in path.read_bytes()
    assert reopened == state


def test_legacy_record_without_junit_import_field_reopens_as_empty(
    tmp_path: Path,
) -> None:
    store = JsonReviewStore(tmp_path)
    state = exact_head_review_state()
    path = store.save(state)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["state"]["bundle"].pop("junit_evidence_imports", None)
    path.write_text(json.dumps(payload), encoding="utf-8")

    reopened = store.load(state.review.review_id)

    assert reopened.bundle is not None
    assert reopened.bundle.junit_evidence_imports == []


def test_failed_junit_mutation_preserves_saved_record_bytes(tmp_path: Path) -> None:
    store = JsonReviewStore(tmp_path)
    state = exact_head_review_state()
    path = store.save(state)
    before = path.read_bytes()

    def stale_transition(current):
        record = build_junit_evidence_import(
            current,
            b'<testsuite name="unit"><testcase name="test_export"/></testsuite>',
            [
                JUnitMappingSelection(
                    scope_id="suite-0001",
                    criterion_id=current.criteria_revision.criteria[0].criterion_id,
                )
            ],
            importer="QA",
            import_id="import-stale",
        ).model_copy(update={"head_sha": "b" * 40})
        return append_junit_evidence_import(current, record)

    with pytest.raises(ValueError, match="active review identity"):
        store.mutate(state.review.review_id, stale_transition)

    assert path.read_bytes() == before
    assert store.load(state.review.review_id) == state
