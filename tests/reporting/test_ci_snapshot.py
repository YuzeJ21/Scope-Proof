"""Verify the standalone CI handoff without changing the review or its evidence."""

import json
from hashlib import sha256

import pytest

from scopeproof_core.reporting.ci_snapshot import (
    build_ci_status_snapshot,
    export_ci_status_snapshot_html,
)
from scopeproof_core.reporting.exporters import export_html
from scopeproof_core.reviews.ci_status import MAX_CI_STATUS_BYTES, load_ci_status_manifest
from scopeproof_core.schemas.models import normalized_criteria_sha256
from tests.junit_audit_fixture import junit_audit_state

HEAD = "a" * 40
OLD_HEAD = "c" * 40


def _run(run_id, head, **outcomes):
    return {
        "run_id": run_id,
        "head_sha": head,
        "source_url": f"https://ci.example.invalid/runs/{run_id}",
        "outcomes": outcomes,
    }


@pytest.fixture
def state():
    return junit_audit_state()


@pytest.fixture
def manifest_data(state):
    return {
        "schema_version": "criterion-ci-status-v1",
        "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": normalized_criteria_sha256(state.bundle.criteria),
        "expected_tests": {"AC-01": ["filter", "format", "access", "missing"]},
        "runs": [
            _run("old", OLD_HEAD, format="passed"),
            _run("initial", HEAD, filter="failed", access="skipped"),
        ],
    }


def _build(bundle, data, *, source="manual-upload"):
    payload = json.dumps(data).encode()
    return build_ci_status_snapshot(
        bundle, load_ci_status_manifest(payload), manifest_payload=payload, source=source,
    )


def test_snapshot_includes_all_criteria_and_distinguishes_stale_skipped_missing(
    state, manifest_data,
):
    original = state.model_dump_json()
    acceptance_html = export_html(state)
    snapshot = _build(state.bundle, manifest_data)
    rendered = export_ci_status_snapshot_html(snapshot)

    assert "<title>ScopeProof CI Status Snapshot</title>" in rendered
    assert "Externally supplied CI results." in rendered
    assert "This snapshot does not record an acceptance decision." in rendered
    for value in (
        state.review.review_id,
        state.review.repository,
        HEAD,
        manifest_data["criteria_sha256"],
        sha256(json.dumps(manifest_data).encode()).hexdigest(),
        "Manual upload",
        "CONSTRUCTED export behavior",
        "CONSTRUCTED failure behavior",
        "CI reports failure for the reviewed build.",
        "CI reports a result for a different build.",
        "CI explicitly skipped this test on this build.",
        "The manifest supplies no result or explicit skip.",
        "The manifest does not identify expected tests for this criterion.",
    ):
        assert value in rendered
    assert rendered.count('href="https://ci.example.invalid/runs/initial"') == 1
    assert rendered.count('href="https://ci.example.invalid/runs/old"') == 1
    assert OLD_HEAD in rendered
    assert state.model_dump_json() == original
    assert export_html(state) == acceptance_html


@pytest.mark.parametrize(("first", "second"), [("failed", "passed"), ("passed", "failed")])
def test_snapshot_cites_both_conflicting_exact_head_runs(state, manifest_data, first, second):
    manifest_data["runs"][1]["outcomes"]["filter"] = first
    manifest_data["runs"].extend([
        _run("rerun", HEAD, filter=second),
        _run("irrelevant", HEAD, filter="skipped"),
        _run("unrelated", OLD_HEAD, filter="failed"),
    ])
    snapshot = _build(state.bundle, manifest_data, source="configured-local")
    rendered = export_ci_status_snapshot_html(snapshot)

    assert "Exact-build results conflict." in rendered
    assert "Configured local folder" in rendered
    assert 'href="https://ci.example.invalid/runs/initial"' in rendered
    assert 'href="https://ci.example.invalid/runs/rerun"' in rendered
    assert "irrelevant" not in rendered and "unrelated" not in rendered
    assert snapshot.criteria[0].tests[0].status == "unknown"
    # Both the follow-up and the criterion must identify each side of the dispute.
    assert rendered.count(f'href="#ci-run-1">[1] ({first.title()})</a>') == 2
    assert rendered.count(f'href="#ci-run-3">[3] ({second.title()})</a>') == 2
    assert '<a href="#ci-run-1">[1]</a>' in rendered  # independent skipped access test


def test_offline_snapshot_has_a_deduplicated_ci_follow_up_with_cited_runs(state, manifest_data):
    manifest_data["expected_tests"]["AC-02"] = ["filter", "passed"]
    manifest_data["runs"][1]["outcomes"]["passed"] = "passed"
    snapshot = _build(state.bundle, manifest_data, source="local-file")
    rendered = export_ci_status_snapshot_html(snapshot)

    follow_up = rendered.split('<section aria-labelledby="ci-follow-up">', 1)[1]
    summary, details = follow_up.split("</section>", 1)
    assert "Local file" in rendered
    assert summary.count("<code>filter</code>") == 1
    assert "AC-01, AC-02" in summary
    assert "CI reports failure for the reviewed build." in summary
    assert '<a href="#ci-run-1">[1]</a>' in summary
    assert "<code>passed</code>" not in summary
    assert "<code>passed</code>" in details


def test_offline_snapshot_has_unmapped_criteria_in_its_follow_up(state, manifest_data):
    snapshot = _build(state.bundle, manifest_data)
    rendered = export_ci_status_snapshot_html(snapshot)

    follow_up = rendered.split('<section aria-labelledby="ci-follow-up">', 1)[1]
    assert "No CI tests are mapped to AC-02." in follow_up.split("</section>", 1)[0]


def test_snapshot_tables_are_keyboard_focusable_and_labelled(state, manifest_data):
    rendered = export_ci_status_snapshot_html(_build(state.bundle, manifest_data))

    assert ('role="region" tabindex="0" aria-label="CI follow-up table"' in rendered)
    assert ('role="region" tabindex="0" aria-label="CI tests for AC-01"' in rendered)
    assert 'aria-label="CI tests for AC-02"' not in rendered
    assert rendered.count('<td class="ci-status">Failed</td>') == 2


def test_snapshot_escapes_criterion_text_and_run_url(state, manifest_data):
    criterion, other = state.bundle.criteria
    changed = criterion.model_copy(update={"text": '<img src="outside" onerror="oops"> &'})
    digest = normalized_criteria_sha256([changed, other])
    provenance = state.review.criteria_source_provenance.model_copy(
        update={"normalized_criteria_sha256": digest},
    )
    bundle = state.bundle.model_copy(update={
        "criteria": [changed, other],
        "review": state.review.model_copy(update={"criteria_source_provenance": provenance}),
        # The fixture's JUnit import belongs to the original criteria.
        "junit_evidence_imports": [],
    })
    manifest_data["criteria_sha256"] = digest
    manifest_data["runs"][1]["source_url"] = (
        'https://ci.example.invalid/runs/match?branch="release"&result=ok'
    )

    rendered = export_ci_status_snapshot_html(_build(bundle, manifest_data))

    assert "&lt;img src=&quot;outside&quot; onerror=&quot;oops&quot;&gt; &amp;" in rendered
    assert "<img" not in rendered
    assert "<script" not in rendered
    assert (
        'href="https://ci.example.invalid/runs/match?branch=&quot;release&quot;&amp;result=ok"'
        in rendered
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repository", "other/repository"),
        ("pr_number", 18),
        ("criteria_sha256", "d" * 64),
    ],
)
def test_snapshot_rejects_another_review_context(state, manifest_data, field, value):
    manifest_data[field] = value
    with pytest.raises(ValueError, match="review context"):
        _build(state.bundle, manifest_data)


def test_snapshot_rejects_changed_criteria_even_when_the_manifest_matches(state, manifest_data):
    original, other = state.bundle.criteria
    changed = original.model_copy(update={"text": "Different requirement."})
    bundle = state.bundle.model_copy(update={
        "criteria": [changed, other], "junit_evidence_imports": [],
    })
    manifest_data["criteria_sha256"] = normalized_criteria_sha256(bundle.criteria)

    with pytest.raises(ValueError, match="criteria source provenance does not match criteria"):
        _build(bundle, manifest_data)


@pytest.mark.parametrize(("field", "value"), [
    ("review_id", "different-review"),
    ("criteria_revision_number", 99),
    ("reviewed_head_sha", OLD_HEAD),
    ("source", "configured-local"),
])
def test_snapshot_export_rejects_changed_context_with_identical_results(
    state, manifest_data, field, value,
):
    # The manifest includes both builds but neither supplies a result or citation.
    manifest_data["runs"] = [_run("old", OLD_HEAD), _run("current", HEAD)]
    snapshot = _build(state.bundle, manifest_data)

    with pytest.raises(ValueError, match="snapshot context"):
        export_ci_status_snapshot_html(snapshot.model_copy(update={field: value}))


def test_snapshot_rejects_stale_only_manifest(state, manifest_data):
    manifest_data["runs"] = [_run("old", OLD_HEAD, filter="passed")]
    with pytest.raises(ValueError, match="exact-head run"):
        _build(state.bundle, manifest_data)


@pytest.mark.parametrize("updates", [
    {"criteria_confirmed": False}, {"head_sha": "short", "changed_file_inventory": None},
])
def test_snapshot_rejects_unconfirmed_or_inexact_review(state, manifest_data, updates):
    bundle = state.bundle.model_copy(update={
        "review": state.review.model_copy(update=updates), "junit_evidence_imports": [],
    })
    with pytest.raises(ValueError, match="confirmed criteria and an exact reviewed head"):
        _build(bundle, manifest_data)


def test_snapshot_rejects_invalid_manifest_fingerprint(state, manifest_data):
    snapshot = _build(state.bundle, manifest_data)
    with pytest.raises(ValueError, match="manifest_sha256"):
        export_ci_status_snapshot_html(snapshot.model_copy(update={"manifest_sha256": "unknown"}))


def test_snapshot_binds_parsed_manifest_to_exact_bounded_payload(state, manifest_data):
    payload = json.dumps(manifest_data, indent=2).replace("\n", "\r\n").encode() + b"\r\n"
    manifest = load_ci_status_manifest(payload)
    snapshot = build_ci_status_snapshot(
        state.bundle, manifest, manifest_payload=payload, source="local-file",
    )
    assert sha256(payload).hexdigest() in export_ci_status_snapshot_html(snapshot)
    with pytest.raises(ValueError, match="manifest_payload"):
        build_ci_status_snapshot(
            state.bundle, manifest, manifest_payload=payload.ljust(MAX_CI_STATUS_BYTES + 1),
            source="local-file",
        )
    manifest.runs[1].outcomes["filter"] = "passed"
    with pytest.raises(ValueError, match="supplied manifest bytes"):
        build_ci_status_snapshot(
            state.bundle, manifest, manifest_payload=payload, source="local-file",
        )


@pytest.mark.parametrize("change", ["digest", "whitespace", "uncited-run"])
def test_snapshot_export_binds_digest_and_assertions_to_supplied_bytes(
    state, manifest_data, change,
):
    snapshot = _build(state.bundle, manifest_data)
    payload = json.dumps(manifest_data).encode() + b"\r\n"
    if change == "digest":
        update = {"manifest_sha256": sha256(payload).hexdigest()}
    elif change == "whitespace":
        update = {"manifest_payload": payload}
    else:
        # This run changes no effective result or citation. It still changes the input.
        manifest_data["runs"].append(_run("empty", HEAD))
        payload = json.dumps(manifest_data).encode()
        update = {"manifest_payload": payload, "manifest_sha256": sha256(payload).hexdigest()}

    with pytest.raises(ValueError, match="snapshot"):
        export_ci_status_snapshot_html(snapshot.model_copy(update=update))


def test_exact_head_without_reported_outcomes_does_not_cite_an_unrelated_run(state, manifest_data):
    manifest_data["runs"] = [_run("empty", HEAD)]

    rendered = export_ci_status_snapshot_html(_build(state.bundle, manifest_data))

    assert "The manifest supplies no result or explicit skip." in rendered
    assert "No CI runs are cited by the displayed results." in rendered
    assert "/runs/empty" not in rendered


@pytest.mark.parametrize("invalid_reference", ["missing", "duplicate", "unsafe"])
def test_html_export_revalidates_citations(state, manifest_data, invalid_reference):
    snapshot = _build(state.bundle, manifest_data)
    first, second = snapshot.cited_runs
    if invalid_reference == "missing":
        snapshot = snapshot.model_copy(update={"cited_runs": (first,)})
    elif invalid_reference == "duplicate":
        snapshot = snapshot.model_copy(update={"cited_runs": (first, first, second)})
    else:
        first.source_url = "javascript:alert(1)"

    with pytest.raises(ValueError, match=r"(CI run|source_url)"):
        export_ci_status_snapshot_html(snapshot)


@pytest.mark.parametrize("change", [
    "aggregate", "unmapped-pass", "missing-citation", "old-run", "wrong-source",
    "invented-pass", "missing-test", "criterion-text", "lost-criterion",
])
def test_snapshot_export_refuses_results_that_drift_from_the_input(state, manifest_data, change):
    snapshot = _build(state.bundle, manifest_data)
    mapped, unmapped = snapshot.criteria
    first, *others = mapped.tests
    current, old = snapshot.cited_runs
    changes = {}
    if change == "aggregate":
        mapped = mapped.model_copy(update={"status": "passed"})
    elif change == "unmapped-pass":
        unmapped = unmapped.model_copy(update={"status": "passed"})
    elif change == "missing-citation":
        # The same run remains cited by the skipped test.
        missing = first.model_copy(update={"run_ids": ()})
        mapped = mapped.model_copy(update={"tests": (missing, *others)})
    elif change == "old-run":
        changes["cited_runs"] = (current.model_copy(update={"head_sha": OLD_HEAD}), old)
    elif change == "wrong-source":
        changes["cited_runs"] = (current.model_copy(update={"source_url": old.source_url}), old)
    elif change == "invented-pass":
        # A plausible, internally consistent pass still contradicts the supplied run.
        passed = first.model_copy(update={
            "status": "passed", "reason": "CI reports a pass for the reviewed build.",
        })
        mapped = mapped.model_copy(update={"status": "passed", "tests": (passed,)})
        changes["cited_runs"] = (current,)
    elif change == "missing-test":
        mapped = mapped.model_copy(update={"tests": tuple(others), "status": "unknown"})
    elif change == "criterion-text":
        mapped = mapped.model_copy(update={"criterion_text": "A different requirement"})
    changes["criteria"] = (mapped,) if change == "lost-criterion" else (mapped, unmapped)

    with pytest.raises(ValueError, match="snapshot"):
        export_ci_status_snapshot_html(snapshot.model_copy(update=changes))


def test_snapshot_keeps_its_inputs_independent_of_later_caller_edits(state, manifest_data):
    payload = json.dumps(manifest_data).encode()
    manifest = load_ci_status_manifest(payload)
    snapshot = build_ci_status_snapshot(
        state.bundle, manifest, manifest_payload=payload, source="local-file",
    )
    original = export_ci_status_snapshot_html(snapshot)
    manifest.runs[1].outcomes["filter"] = "passed"
    state.bundle.criteria[0].text = "Changed after the snapshot was prepared"

    assert export_ci_status_snapshot_html(snapshot) == original
