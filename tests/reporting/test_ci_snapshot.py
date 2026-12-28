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


@pytest.mark.parametrize(("outcomes", "expected"), [
    ({}, "No test outcomes"), ({"access": "skipped"}, "Only skips"),
    ({"filter": "failed"}, ""), ({"filter": "passed", "access": "skipped"}, ""),
    ({"filter": "passed"}, ""),
])
def test_snapshot_flags_inputs_without_a_pass_or_failure_on_this_commit(
    state, manifest_data, outcomes, expected,
):
    from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
    from scopeproof_core.reviews.ci_comparison import compare_ci_status

    before = _build(state.bundle, manifest_data)
    manifest_data["runs"][-1]["outcomes"] = outcomes
    if outcomes == {"filter": "passed"}:
        manifest_data["runs"].append(_run("retry", HEAD, filter="failed"))
    current = _build(state.bundle, manifest_data)
    comparison = compare_ci_status(state.bundle, before.manifest_payload, current.manifest_payload)
    for report in (export_ci_status_snapshot_html(current), export_ci_comparison_html(comparison)):
        for label in ("No test outcomes", "Only skips"):
            message = f"{label} reported for the reviewed commit."
            assert (f"Current input · {message}" in report) == (expected == label)
            assert f"Previous input · {message}" not in report
    reverse = compare_ci_status(state.bundle, current.manifest_payload, before.manifest_payload)
    if expected:
        from scopeproof_core.reviews.ci_status import outcome_gaps

        assert outcome_gaps(HEAD, current.manifest, pending_rerun=True) == (
            f"Baseline input · {expected} reported for the reviewed commit.",
        )
        assert f"Previous input · {expected} reported for the reviewed commit." in (
            export_ci_comparison_html(reverse)
        )


def test_snapshot_includes_all_criteria_and_distinguishes_stale_skipped_missing(
    state, manifest_data,
):
    original = state.model_dump_json()
    acceptance_html = export_html(state)
    manifest_data["expected_tests"]["AC-01"].append("old_skip")
    manifest_data["runs"][0]["outcomes"]["old_skip"] = "skipped"
    snapshot = _build(state.bundle, manifest_data)
    rendered = export_ci_status_snapshot_html(snapshot)
    assert "skipped only on a different build" in rendered
    assert "Exact-build results conflict" not in rendered
    assert snapshot.criteria[0].tests[-1].status == "unknown"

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


@pytest.mark.parametrize("retry_number", [2, 3])
def test_uncited_jobs_show_their_actual_coordinates_and_separate_source_warnings(
    state, manifest_data, retry_number,
):
    manifest_data["expected_tests"] = {"AC-01": ["filter"]}
    base = f"https://github.com/{state.review.repository}/actions/runs/77/attempts"
    first = _run("linux", HEAD, filter="skipped")
    first["source_url"] = f"{base}/1/job/42"
    retry = _run("retry", HEAD, filter="skipped")
    retry["source_url"] = f"{base}/{retry_number}/job/42#step:2"
    manifest_data["runs"] = [retry, _run("independent", HEAD, filter="passed"), first]
    snapshot = _build(state.bundle, manifest_data)
    before = snapshot.model_dump_json()
    html = export_ci_status_snapshot_html(snapshot)
    intro = html.split("<dl>")[0]
    assert "Repeated source</strong> · Run 77 reuses GitHub Actions job 42" in intro
    assert ("Incomplete attempt history" in intro) == (retry_number == 3)
    assert ("missing attempt 2" in intro) == (retry_number == 3)
    details = html.split('aria-label="Attempts to inspect">')[1].split("</table>")[0]
    for run, number in ((first, 1), (retry, retry_number)):
        row = details.split(f'>{run["run_id"]}</a>')[1].split("</tr>")[0]
        assert f"GitHub Actions link · Run 77 · Attempt {number} · Job 42" in row
        assert "filter · Explicitly skipped · AC-01" in row
    assert snapshot.criteria[0].tests[0].status == "passed"
    assert [run.run_id for run in snapshot.cited_runs] == ["independent"]
    assert snapshot.model_dump_json() == before


def test_snapshot_separates_workflow_warnings_from_effective_citations(state, manifest_data):
    manifest_data["expected_tests"] = {"AC-01": ["filter"], "AC-02": ["filter", "format"]}
    independent = _run("independent", HEAD, filter="passed", format="passed")
    skip = _run("77/attempts/2", HEAD, filter="skipped")
    skip["source_url"] += "?a=1&b=2"
    manifest_data["runs"] = [
        independent, skip, _run("unrelated/attempts/2", OLD_HEAD, format="skipped"),
        _run("33/attempts/1", HEAD),
    ]
    snapshot = _build(state.bundle, manifest_data)
    before = snapshot.model_dump_json()
    rendered = export_ci_status_snapshot_html(snapshot)
    assert [run.run_id for run in snapshot.cited_runs] == ["independent"]
    assert "All mapped CI tests reported a pass" not in rendered
    assert "unrelated" not in rendered
    details = rendered.split('aria-label="Attempts to inspect">')[1].split("</table>")[0]
    assert "Run 77 is missing attempt 1 for this commit." in details
    assert "filter · Explicitly skipped · AC-01, AC-02" in details
    assert "format" not in details
    assert 'href="https://ci.example.invalid/runs/77/attempts/2?a=1&amp;b=2"' in details
    assert "33/attempts/1" in details and "No tests reported" in details
    assert snapshot.model_dump_json() == before

    manifest_data["runs"] = [independent, _run("77/attempts/1", HEAD, filter="skipped"), skip]
    resolved = export_ci_status_snapshot_html(_build(state.bundle, manifest_data))
    assert "Attempts to inspect" not in resolved and "All mapped CI tests" in resolved
    assert "77/attempts/2" not in resolved


@pytest.mark.parametrize("outcome", ["passed", "failed", "conflict"])
def test_other_same_commit_skips_stay_visible_without_extending_effective_citations(
    state, manifest_data, outcome,
):
    manifest_data["expected_tests"] = {"AC-01": ["filter", "access"]}
    reports = [
        _run("original", HEAD, filter="passed" if outcome == "conflict" else outcome),
        _run("skipped-job", HEAD, filter="skipped", access="skipped"),
        _run("stale-job", OLD_HEAD, filter="skipped"),
        _run("irrelevant", HEAD, filter="skipped"),
    ]
    if outcome == "conflict":
        reports.append(_run("retry", HEAD, filter="failed"))
    manifest_data["runs"] = reports
    snapshot = _build(state.bundle, manifest_data)
    original = snapshot.model_dump_json()
    test = snapshot.criteria[0].tests[0]
    assert test.status == ("unknown" if outcome == "conflict" else outcome)
    assert test.run_ids == (("original", "retry") if outcome == "conflict" else ("original",))
    report = export_ci_status_snapshot_html(snapshot)
    note = "2 other reports explicitly skipped this test on this commit."
    assert report.count(note) == (1 if outcome == "passed" else 2)
    assert "irrelevant" not in report and "stale-job" not in report
    assert report.count("other report") == report.count(note)
    assert snapshot.model_dump_json() == original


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


@pytest.mark.parametrize("level", ["E1", "E2", "E3", "E4"])
def test_passing_snapshot_distinguishes_required_verification_from_reported_results(level):
    from scopeproof_core.schemas.models import EvidenceLevel
    from tests.reviews.test_runtime_evidence_level import _review_requiring

    state = _review_requiring(EvidenceLevel(level))
    before = state.model_dump_json()
    manifest = {
        "schema_version": "criterion-ci-status-v1",
        "repository": state.review.repository,
        "pr_number": state.review.pr_number,
        "criteria_sha256": normalized_criteria_sha256(state.bundle.criteria),
        "expected_tests": {"AC-01": ["export"]},
        "runs": [_run("completed", state.review.head_sha, export="passed")],
    }
    snapshot = _build(state.bundle, manifest)
    html = export_ci_status_snapshot_html(snapshot)
    assert "All mapped CI tests reported a pass" in html
    assert f"Required evidence · {level}" in html
    assert ('href="#criterion-1"' in html) == (level in {"E3", "E4"})
    if level == "E3":
        assert "recorded runtime verification" in html
    if level == "E4":
        assert "explicit human acceptance" in html
    assert "Final acceptance ·" not in html
    assert state.model_dump_json() == before
    snapshot.confirmed_criteria[0].required_evidence_level = (
        EvidenceLevel.E1 if level != "E1" else EvidenceLevel.E4
    )
    with pytest.raises(ValueError, match="criteria"):
        export_ci_status_snapshot_html(snapshot)


def test_local_zip_reuse_requires_distinct_checked_rows_from_the_same_head(state, manifest_data):
    from scopeproof_core.reporting.ci_snapshot import ZipSourceWarnings
    from scopeproof_core.reviews.ci_status import ReportFingerprint, ReportFingerprints

    manifest_data["runs"].append(_run("third", HEAD, filter="passed"))
    snapshot = _build(state.bundle, manifest_data)
    reports = ReportFingerprints(
        manifest_sha256=snapshot.manifest_sha256,
        reports=tuple(ReportFingerprint(run_id=rid, sha256=char * 64)
                      for rid, char in zip(("old", "initial", "third"), "abc", strict=True)),
    )
    archive = "f" * 64
    linked = (("initial", archive), ("third", archive))
    warnings = ZipSourceWarnings(
        review_id=snapshot.review_id, repository=snapshot.repository,
        head_sha=snapshot.reviewed_head_sha, checked_at=None, notices=(), report_zips=linked,
        reports_sha256=sha256(reports.model_dump_json().encode()).hexdigest(),
    )

    def render(value):
        return export_ci_status_snapshot_html(snapshot, report_fingerprints=reports,
                                              zip_warnings=value)

    html = render(warnings)
    assert "Report rows 2, 3 share the same ZIP" in html and archive not in html
    assert "GitHub metadata inspected" not in html
    for invalid in (
        (), linked[:1], (linked[0], linked[0]), (linked[0], ("third", "d" * 64)),
        (linked[0], ("old", archive)), (linked[0], ("unknown", archive)),
    ):
        with pytest.raises(ValueError):
            render(warnings.model_copy(update={"report_zips": invalid}))
    with pytest.raises(ValueError):
        render(warnings.model_copy(update={"notices": ((archive, "Missing inspection time"),)}))
    with pytest.raises(ValueError, match="absent"):
        render(warnings.model_copy(update={
            "notices": (("a" * 64, "Unknown ZIP"),), "checked_at": state.review.created_at,
        }))


def test_zip_inspection_is_inert_and_bound_to_report_bytes_and_review(state, manifest_data):
    from scopeproof_core.reporting.ci_snapshot import ZipSourceWarnings
    from scopeproof_core.reviews.ci_status import ReportFingerprint, ReportFingerprints

    snapshot = _build(state.bundle, manifest_data)
    reports = ReportFingerprints(
        manifest_sha256=snapshot.manifest_sha256,
        reports=(ReportFingerprint(run_id="initial", sha256="d" * 64),),
    )
    warnings = ZipSourceWarnings(
        review_id=snapshot.review_id, repository=snapshot.repository,
        head_sha=snapshot.reviewed_head_sha, checked_at=state.review.created_at,
        reports_sha256=sha256(reports.model_dump_json().encode()).hexdigest(),
        notices=(("f" * 64, "Initial · <script>unsupported</script>"),),
    )
    text = export_ci_status_snapshot_html(
        snapshot, report_fingerprints=reports, zip_warnings=warnings,
    )
    assert "&lt;script&gt;" in text and "<script>" not in text
    for field, value in (
        ("head_sha", OLD_HEAD), ("review_id", "another"), ("repository", "other/project"),
        ("notices", (("short", "Invalid"),)),
    ):
        with pytest.raises(ValueError):
            export_ci_status_snapshot_html(
                snapshot, report_fingerprints=reports,
                zip_warnings=warnings.model_copy(update={field: value}),
            )
    changed = reports.model_copy(update={
        "reports": (ReportFingerprint(run_id="initial", sha256="e" * 64),),
    })
    for other in (None, changed):
        with pytest.raises(ValueError):
            export_ci_status_snapshot_html(
                snapshot, report_fingerprints=other, zip_warnings=warnings,
            )
