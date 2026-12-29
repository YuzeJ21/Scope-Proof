"""No hand-written manifests in the two-attempt review workflow."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError

from scopeproof_core.importers.ci_attempt import parse_ci_attempt
from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
from scopeproof_core.reporting.ci_snapshot import (
    build_ci_status_snapshot,
    export_ci_status_snapshot_html,
)
from scopeproof_core.reviews.ci_comparison import compare_ci_status
from scopeproof_core.reviews.ci_continuation import export_ci_continuation, load_ci_continuation
from scopeproof_core.reviews.ci_preparation import (
    SuppliedAttempt,
    append_blocker,
    append_ci_attempt,
    prepare_ci_inputs,
    review_mapping_reuse,
)
from scopeproof_core.reviews.ci_status import CIStatusRunReference, load_ci_status_manifest
from tests.ci_comparison_fixture import ci_comparison_inputs

INPUTS = Path("docs/examples/ci-handoff/reader/inputs")
INITIAL = SuppliedAttempt(payload=(INPUTS / "B-ci.json").read_bytes())
TARGETED = SuppliedAttempt(payload=(INPUTS / "B-targeted-ci.json").read_bytes())


@pytest.fixture
def review():
    return ci_comparison_inputs()[0].bundle


def test_job_summary_accepts_only_the_bound_example_fields(review):
    from scopeproof_core.reviews.ci_preparation import (
        parse_junit_job_summary,
        read_junit_job_summary,
    )

    repo = review.review.repository
    head = review.review.head_sha
    url = f"https://github.com/{repo}/actions/runs/77/attempts/2"
    digest = "a1" * 32

    def parse(text):
        return parse_junit_job_summary(
            text, repository=repo, head_sha=head, archive_sha256=digest,
        )

    fields = [f"PR head tested · {head}", f"Attempt · {url}", f"ZIP SHA-256 · {digest}"]
    # Use the actual output lines of the inactive example without running the workflow.
    example = Path("examples/github-actions/junit-report.yml").read_text(encoding="utf-8")
    block = example.split('echo "### ScopeProof inputs"', 1)[1].split("} >>", 1)[0]
    emitted = [line.strip().removeprefix('echo "- ').removesuffix('"')
               for line in block.splitlines() if line.strip()]
    assert emitted == [
        "PR head tested · $TESTED",
        "Attempt · $GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/"
        "$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT",
        "ZIP SHA-256 · $DIGEST",
        "Artifact ID · $ARTIFACT_ID",
        "JUnit XML SHA-256 · $XML_DIGEST",
    ]
    body = "\n".join(fields)
    artifact = "\nArtifact ID · 17810382930"
    assert parse(body + artifact) == parse(body)
    xml = "cd" * 32
    line = "\nJUnit XML SHA-256 · " + xml.upper()
    full = body + artifact + line
    kwargs = dict(repository=repo, head_sha=head, archive_sha256=digest)
    with pytest.raises(ValueError, match="selected XML"):
        parse(full)
    checked = read_junit_job_summary(full, xml_sha256=xml, **kwargs)
    assert checked.xml_sha256 == xml and checked.artifact_id == 17810382930
    assert parse_junit_job_summary(full, xml_sha256=xml, **kwargs) == parse(body)
    for invalid in (full + line, body + line, full[:-1], full + "?private-value"):
        with pytest.raises(ValueError) as exc:
            read_junit_job_summary(invalid, xml_sha256=xml, **kwargs)
        assert "private-value" not in str(exc.value)
    with pytest.raises(ValueError, match="selected XML"):
        read_junit_job_summary(full, xml_sha256=digest, **kwargs)
    for extra, expected in (("", None), (artifact, 17810382930)):
        summary = read_junit_job_summary(
            "### ScopeProof inputs\n- " + (body + extra).replace("\n", "\n- "),
            repository=repo, head_sha=head, archive_sha256=digest, job_url=url + "/job/42",
        )
        assert summary.artifact_id == expected
        assert summary.reference.source_url == url + "/job/42" and summary.attempt_number == 2
    for text in (
        body, "### ScopeProof inputs\n- " + "\n- ".join(fields),
        "ScopeProof inputs\r\n\r\n• " + "\r\n• ".join(fields),
        body.replace(digest, "sha256:" + digest.upper()),
    ):
        reference, number = parse(text)
        assert number == 2
        assert reference == CIStatusRunReference(run_id="77", source_url=url, head_sha=head)

    for malformed in (
        body.replace(head, "f" * 40), body.replace(digest, "b" * 64),
        body.replace(repo, "other/project"), body.replace("github.com", "github.com.example"),
        body.replace("/attempts/2", "/job/42"), body.replace("/attempts/2", "/attempts/0"),
        body.replace("/attempts/2", "/attempts/1000000"), body.replace("PR head tested", "Merge"),
        body.replace(url, url + "?private-value"), body + "\n" + fields[0],
        body + "\nprivate-value", " " * 3000 + body, "\n".join(fields[:2]),
        body + artifact + artifact, body + artifact + "?private-value",
        *(body + "\nArtifact ID · " + value for value in (
            "0", "001", "\uff11\uff12", "12/3", "-4", str(2**63), "1" * 20,
        )),
    ):
        with pytest.raises(ValueError) as exc:
            parse(malformed)
        assert "private-value" not in str(exc.value)


def test_job_summary_checks_optional_job_against_the_reported_attempt(review):
    from scopeproof_core.reviews.ci_preparation import parse_junit_job_summary

    repo = review.review.repository
    head = review.review.head_sha
    attempt = f"https://github.com/{repo}/actions/runs/77/attempts/2"
    digest = "ab" * 32
    summary = f"PR head tested · {head}\nAttempt · {attempt}\nZIP SHA-256 · {digest}"
    job = attempt + "/job/42"

    def parse(url, text=summary):
        return parse_junit_job_summary(
            text, repository=repo, head_sha=head, archive_sha256=digest, job_url=url,
        )

    reference, number = parse(job)
    assert reference == CIStatusRunReference(run_id="77", source_url=job, head_sha=head)
    assert number == 2
    for wrong in (
        attempt, job.replace(repo, "other/project"), job.replace("77/", "78/"),
        job.replace("attempts/2/", ""), job.replace("attempts/2", "attempts/1"),
        job + "?private-value", job.replace("github.com", "github.com.example"),
    ):
        with pytest.raises(ValueError, match="numbered job link") as error:
            parse(wrong)
        assert "private-value" not in str(error.value)
    for value in (head, digest):
        with pytest.raises(ValueError):
            parse(job, summary.replace(value, "c" * len(value)))


def test_combine_separate_raw_records_without_editing_json(review):
    original = review.model_dump_json()
    mappings = parse_ci_attempt(INITIAL.payload).suggested_mappings
    selection = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mappings)
    assert selection == prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mappings)
    comparison = compare_ci_status(review, selection.initial, selection.combined)
    changes = comparison.test_changes()
    assert {r.test_id: (r.current.status, r.current.run_ids) for r in changes} == {
        "category_filter": ("failed", ("B",)),
        "csv_header": ("passed", ("B",)),
        "row_entitlement": ("failed", ("B-targeted",)),
    }
    assert [r.test_id for r in comparison.test_changes() if r.change == "changed"] == [
        "row_entitlement"
    ]
    assert not review.review.final_acceptance
    assert review.model_dump_json() == original
    assert load_ci_continuation(review, export_ci_continuation(comparison).encode()) == comparison


def test_mismatched_head_duplicate_attempt_override_and_mapping_omissions_rejected(review):
    mappings = parse_ci_attempt(INITIAL.payload).suggested_mappings
    older = SuppliedAttempt(payload=(INPUTS / "A-ci.json").read_bytes())
    with pytest.raises(ValueError, match="tested commit"):
        prepare_ci_inputs(review, INITIAL, older, expected_tests=mappings)
    with pytest.raises(ValueError, match="distinct"):
        prepare_ci_inputs(review, INITIAL, INITIAL, expected_tests=mappings)
    with pytest.raises(ValueError, match="Map every"):
        prepare_ci_inputs(review, INITIAL, None, expected_tests={"AC-01": ["csv_header"]})
    with pytest.raises(ValueError, match="already recorded"):
        prepare_ci_inputs(review, INITIAL.model_copy(update={"attempt_number": 1}), None,
                          expected_tests=mappings)
    with pytest.raises(ValueError, match="confirmed review"):
        prepare_ci_inputs(review, INITIAL, None, expected_tests={
            "AC-99": ["category_filter", "row_entitlement", "csv_header"],
        })


@pytest.mark.parametrize("field,value", [
    ("pr_number", 2), ("repository", "unrelated/project"), ("criteria_sha256", "0" * 64),
])
def test_wrong_identity_never_becomes_preview(review, field, value):
    doc = json.loads(ci_comparison_inputs()[3])
    doc["runs"] = doc["runs"][-1:]
    doc[field] = value
    with pytest.raises(ValueError, match="pull request and confirmed criteria"):
        prepare_ci_inputs(review, SuppliedAttempt(payload=json.dumps(doc).encode()), None,
                          expected_tests=doc["expected_tests"])


def test_related_parameters_need_matching_report_suite_class_and_file():
    from scopeproof_core.reviews.ci_preparation import parameter_case_groups

    def attempt(value, *, root="ci", suite="orders", package="pkg", cls="export", path="file"):
        return parse_ci_attempt((
            f'<testsuites name="{root}"><testsuite name="{suite}" package="{package}">'
            f'<testcase classname="{cls}" file="{path}" name="test_csv[{value}]"/>'
            '</testsuite></testsuites>'
        ).encode())

    guest, staff = attempt("guest"), attempt("staff")
    others = [
        attempt("other", **{key: "another"}) for key in ("root", "suite", "package", "cls", "path")
    ]
    assert not parameter_case_groups([guest, guest, *others])
    expected = (tuple(sorted(guest.outcomes.keys() | staff.outcomes.keys())),)
    for uploads in ([guest, *others, staff], [staff, guest, *reversed(others), staff]):
        assert parameter_case_groups(uploads) == expected
    # Once exported, lossy manifest labels alone cannot recover parameter families.
    assert not parameter_case_groups([guest, staff.model_copy(update={"junit_variants": {}})])


def test_junit_conflicting_and_missing_results_have_distinct_attempt_sources(review):
    def upload(number, tests):
        return SuppliedAttempt(
            payload=f'<testsuite name="access">{tests}</testsuite>'.encode(),
            reference=CIStatusRunReference(
                run_id="785", head_sha=review.review.head_sha,
                source_url=f"https://example.org/run/785/attempts/{number}",
            ),
            attempt_number=number,
        )

    initial = upload(1, '<testcase name="x"/><testcase name="y"><skipped/></testcase>')
    retry = upload(3, '<testcase name="x"><failure/></testcase>')
    tests = sorted(parse_ci_attempt(initial.payload).outcomes)
    mapping = {"AC-01": tests}
    preview = prepare_ci_inputs(review, initial, retry, expected_tests=mapping)
    assert any("missing earlier" in warning for warning in preview.warnings)
    assert any("omits" in warning for warning in preview.warnings)
    rows = compare_ci_status(review, preview.initial, preview.combined).test_changes()
    assert rows[0].current.status == "unknown"
    assert rows[0].current.run_ids == ("785/attempts/1", "785/attempts/3")
    assert rows[1].current.status == "skipped"
    assert len(load_ci_status_manifest(preview.combined).runs) == 2
    with pytest.raises(ValueError, match="earlier attempt first"):
        prepare_ci_inputs(review, retry, initial, expected_tests=mapping)
    with pytest.raises(ValueError, match="Supply the run ID"):
        prepare_ci_inputs(review, SuppliedAttempt(payload=initial.payload), None,
                          expected_tests=mapping)
    with pytest.raises(ValidationError):
        SuppliedAttempt(payload=retry.payload, reference=retry.reference, attempt_number=0)


def test_remapping_does_not_disguise_invalid_source_criteria(review):
    doc = json.loads(ci_comparison_inputs()[3])
    doc["runs"] = doc["runs"][-1:]
    doc["expected_tests"]["AC-99"] = doc["expected_tests"].pop("AC-01")
    attempt = SuppliedAttempt(payload=json.dumps(doc).encode())
    with pytest.raises(ValueError, match="confirmed criteria"):
        prepare_ci_inputs(
            review, attempt, None, expected_tests=ci_comparison_inputs()[1].expected_tests,
        )


def test_changed_links_keep_each_original_assignment_and_outcome_separate(review):
    _, _, _, baseline, _ = ci_comparison_inputs()
    original = review.model_dump_json()
    chosen = {
        "AC-01": ["csv_header"], "AC-02": ["row_entitlement", "csv_header"],
        "AC-03": ["category_filter"],
    }
    prepared = prepare_ci_inputs(
        review, INITIAL, TARGETED, expected_tests=chosen, mapping_source=baseline,
    )
    changes = [item for item in prepared.mapping_changes if item.test_id == "category_filter"]
    assert [(c.run_id, c.outcome) for c in changes] == [
        ("B", "failed"), ("B-targeted", "skipped"), (None, None),
    ]
    assert all(c.declared == ("AC-01",) and c.selected == ("AC-03",) for c in changes)
    assert len(prepared.mapping_changes) == 6
    assert all(
        c.selected == ("AC-01", "AC-02") for c in prepared.mapping_changes
        if c.test_id == "csv_header"
    )
    manifest = load_ci_status_manifest(prepared.combined)
    assert manifest.expected_tests == chosen
    assert manifest.runs[0].outcomes["category_filter"] == "failed"
    assert review.model_dump_json() == original


def test_mapping_audit_preserves_supplied_links_in_offline_reports(review):
    before = review.model_dump_json()
    links = {"AC-01": ["csv_header"], "AC-02": ["row_entitlement"], "AC-03": ["category_filter"]}
    single = prepare_ci_inputs(review, INITIAL, None, expected_tests=links)
    snapshot = build_ci_status_snapshot(
        review, load_ci_status_manifest(single.combined),
        manifest_payload=single.combined, source="manual-upload",
    )
    plain = export_ci_status_snapshot_html(snapshot)
    assert "Changed test links" not in plain
    html = export_ci_status_snapshot_html(snapshot, mapping_audit=single.mapping_audit)
    failed = "<td>category_filter</td><td>Failed</td><td>AC-01</td><td>AC-03</td>"
    assert failed in html and sha256(INITIAL.payload).hexdigest() in html
    assert "synthetic SQLite" not in html and "Expected [" not in html
    assert 'href="#changed-links"' in html and 'id="changed-links"' in html
    template = ci_comparison_inputs()[3]
    pair = prepare_ci_inputs(
        review, INITIAL, TARGETED, expected_tests=links, mapping_source=template,
    )
    comparison = compare_ci_status(review, pair.initial, pair.combined)
    for grouped in (False, True):
        html = export_ci_comparison_html(
            comparison, group_by_requirement=grouped, mapping_audit=pair.mapping_audit,
        )
        assert html.count("Changed test links") == 1 and html.count(failed) == 1
        assert failed.replace("Failed", "Explicitly skipped") in html
        assert failed.replace("Failed", "Mappings only") in html
        assert all(sha256(data).hexdigest() in html for data in (
            INITIAL.payload, TARGETED.payload, template,
        ))
        assert ("Unlinked failed test · category_filter" in html) == grouped
    with pytest.raises(ValueError, match="manifest"):
        export_ci_comparison_html(comparison, mapping_audit=single.mapping_audit)
    assert review.model_dump_json() == before


def test_mapping_audit_rechecks_links_outcomes_and_origins_at_export(review):
    links = {"AC-01": ["csv_header"], "AC-02": ["row_entitlement"], "AC-03": ["category_filter"]}
    pair = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=links)
    comparison = compare_ci_status(review, pair.initial, pair.combined)
    audit = pair.mapping_audit
    first, *rest = audit.changes
    reports = pair.report_fingerprints
    swapped = tuple(row.model_copy(update={"sha256": "a" * 64}) for row in reports.reports)
    with pytest.raises(ValueError, match="fingerprints"):
        export_ci_comparison_html(
            comparison, mapping_audit=audit,
            report_fingerprints=reports.model_copy(update={"reports": swapped}),
        )
    for edit in (
        {"run_id": "unknown"}, {"outcome": "passed"}, {"selected": ("AC-02",)},
        {"declared": ("AC-99",)}, {"declared": first.selected}, {"source_sha256": "invalid"},
    ):
        changes = (first.model_copy(update=edit), *rest)
        with pytest.raises(ValueError):
            export_ci_comparison_html(
                comparison, mapping_audit=audit.model_copy(update={"changes": changes}),
            )


def test_changed_links_ignore_declaration_order_and_missing_targeted_assignments(review):
    baseline = ci_comparison_inputs()[1]
    baseline.runs = baseline.runs[-1:]
    baseline.expected_tests["AC-03"].append("category_filter")
    selected = dict(reversed(baseline.expected_tests.items()))
    first = SuppliedAttempt(payload=baseline.model_dump_json().encode())
    partial = baseline.model_copy(deep=True)
    partial.expected_tests = {"AC-02": ["row_entitlement"]}
    partial.runs[0].run_id = "second"
    partial.runs[0].source_url = "https://ci.example.org/second"
    partial.runs[0].outcomes = {"row_entitlement": "failed"}
    second = SuppliedAttempt(payload=partial.model_dump_json().encode())
    result = prepare_ci_inputs(review, first, second, expected_tests=selected)
    assert not result.mapping_changes
    selected = {**selected, "AC-03": ["csv_header"]}
    result = prepare_ci_inputs(review, first, second, expected_tests=selected)
    change, = result.mapping_changes
    assert change.declared == ("AC-01", "AC-03") and change.selected == ("AC-01",)


def test_reused_mappings_reconfirm_and_never_import_earlier_outcomes(review):
    _, manifest, _, original, _ = ci_comparison_inputs()
    args = {"expected_tests": manifest.expected_tests}
    direct = prepare_ci_inputs(review, TARGETED, None, **args)
    reused = prepare_ci_inputs(review, TARGETED, None, mapping_source=original, **args)
    assert reused.combined == direct.combined
    assert reused.fingerprint != direct.fingerprint
    assert load_ci_status_manifest(reused.combined).runs[0].outcomes["category_filter"] == "skipped"
    assert len(load_ci_status_manifest(reused.combined).runs) == 1
    template = json.loads(original)
    template["expected_tests"]["AC-03"].append("additional_expected_test")
    pending = json.dumps(template).encode()
    with pytest.raises(ValueError, match="Map every"):
        prepare_ci_inputs(review, TARGETED, None, mapping_source=pending, **args)
    preview = prepare_ci_inputs(
        review, TARGETED, None, expected_tests=template["expected_tests"], mapping_source=pending,
    )
    assert any("omits" in warning for warning in preview.warnings)
    combined = load_ci_status_manifest(preview.combined)
    assert "additional_expected_test" not in combined.runs[0].outcomes


@pytest.mark.parametrize("path", [
    "elsewhere/repo/actions/runs/785/attempts/2",
    "constructed/export/actions/runs/786/attempts/2",
    "constructed/export/actions/runs/785/attempts/1",
    "constructed/export/actions/runs/785",
    "constructed/export/actions/runs/785/attempts/2",
])
def test_github_source_link_identifies_same_repository_run_and_attempt(review, path):
    attempt = SuppliedAttempt(
        payload=b'<testsuite name="s"><testcase name="one"/></testsuite>',
        reference=CIStatusRunReference(
            run_id="785", head_sha=review.review.head_sha, source_url="https://github.com/" + path,
        ), attempt_number=2,
    )
    if path == "constructed/export/actions/runs/785/attempts/2":
        assert attempt.bind(review)[1].run_id == "785/attempts/2"
    else:
        with pytest.raises(ValueError, match="exact GitHub Actions attempt URL"):
            attempt.bind(review)


def test_skipped_browser_does_not_inherit_a_pass_from_another_junit_report(review):
    def upload(browser, result, number):
        return SuppliedAttempt(
            payload=(
                f'<testsuites name="{browser}"><testsuite name="checkout">'
                f'<testcase classname="Auth" name="view">{result}</testcase>'
                '</testsuite></testsuites>'
            ).encode(),
            reference=CIStatusRunReference(
                run_id="77", head_sha=review.review.head_sha,
                source_url=f"https://ci.example.com/77/attempts/{number}",
            ),
            attempt_number=number,
        )

    initial = upload("Chrome", "", 1)
    rerun = upload("Firefox", "<skipped/>", 2)
    tests = sorted({t for a in (initial, rerun) for t in parse_ci_attempt(a.payload).outcomes})
    prepared = prepare_ci_inputs(review, initial, rerun, expected_tests={"AC-01": tests})
    snapshot = compare_ci_status(review, prepared.initial, prepared.combined).current_snapshot
    item = snapshot.criteria[0]
    assert item.status == "skipped"
    assert {(test.status, test.run_ids) for test in item.tests} == {
        ("passed", ("77/attempts/1",)), ("skipped", ("77/attempts/2",)),
    }


@pytest.mark.parametrize(("host", "suffix", "accepted"), [
    ("github.com.", "job/42", False),
    ("www.github.com.", "attempts/3", False),
    ("github.com:8443", "attempts/2", False),
    ("github.com.:8443", "attempts/2", False),
    ("github.com:443", "attempts/2", True),
    ("www.github.com.", "attempts/2", True),
    ("ci.example.org:8443", "job/42", True),
])
def test_manual_junit_requires_a_direct_public_actions_origin(review, host, suffix, accepted):
    source = f"https://{host}/{review.review.repository}/actions/runs/785/{suffix}"
    attempt = SuppliedAttempt(
        payload=b'<testsuite name="s"><testcase name="one"/></testsuite>',
        reference=CIStatusRunReference(
            run_id="785", head_sha=review.review.head_sha, source_url=source,
        ), attempt_number=2,
    )
    if accepted:
        assert attempt.bind(review)[1].source_url == source
    else:
        with pytest.raises(ValueError, match="exact GitHub Actions attempt URL"):
            attempt.bind(review)


def _junit_attempt(review, number, cases, *, run="77"):
    return SuppliedAttempt(
        payload=f'<testsuite name="auth">{cases}</testsuite>'.encode(),
        reference=CIStatusRunReference(
            run_id=run, head_sha=review.review.head_sha,
            source_url=f"https://ci.example.com/run/{run}/attempts/{number}",
        ),
        attempt_number=number,
    )


def _all_mappings(*attempts):
    tests = {test for item in attempts for test in parse_ci_attempt(item.payload).outcomes}
    return {"AC-01": sorted(tests)}


def test_five_attempts_keep_all_sources_and_conflicts_across_interleaved_runs(review):
    original = review.model_dump_json()
    attempts = (
        _junit_attempt(review, 1, '<testcase name="a"/><testcase name="b"><failure/></testcase>'),
        _junit_attempt(review, 1, '<testcase name="c"><skipped/></testcase>', run="88"),
        _junit_attempt(review, 2, '<testcase name="a"><failure/></testcase>'),
        _junit_attempt(review, 2, '<testcase name="c"/>', run="88"),
        _junit_attempt(review, 3, '<testcase name="b"><skipped/></testcase>'),
    )
    preview = prepare_ci_inputs(
        review, *attempts[:2], additional_reruns=attempts[2:],
        expected_tests=_all_mappings(*attempts),
    )
    assert len(load_ci_status_manifest(preview.initial).runs) == 1
    assert [run.run_id for run in load_ci_status_manifest(preview.combined).runs] == [
        "77/attempts/1", "88/attempts/1", "77/attempts/2", "88/attempts/2", "77/attempts/3",
    ]
    assert len(preview.artifact_hashes) == 5
    assert not any("missing earlier" in warning for warning in preview.warnings)
    assert sum("omits" in warning for warning in preview.warnings) == 5
    comparison = compare_ci_status(review, preview.initial, preview.combined)
    assert {(row.current.status, row.current.run_ids) for row in comparison.test_changes()} == {
        ("unknown", ("77/attempts/1", "77/attempts/2")),
        ("failed", ("77/attempts/1",)),
        ("passed", ("88/attempts/2",)),
    }
    assert load_ci_continuation(review, export_ci_continuation(comparison).encode()) == comparison
    assert review.model_dump_json() == original


@pytest.mark.parametrize("number,message", [(2, "distinct"), (1, "earlier attempt first")])
def test_nonadjacent_duplicate_or_reversed_attempt_is_rejected(review, number, message):
    first = _junit_attempt(review, 2, '<testcase name="x"/>')
    other = _junit_attempt(review, 1, '<testcase name="x"/>', run="88")
    later = _junit_attempt(review, number, '<testcase name="x"><failure/></testcase>')
    with pytest.raises(ValueError, match=message):
        prepare_ci_inputs(
            review, first, other, additional_reruns=(later,), expected_tests=_all_mappings(first),
        )


@pytest.mark.parametrize("append", [True, False])
def test_zero_assertions_follow_only_checked_passes_and_confirmed_links(review, append):
    from scopeproof_core.reporting.ci_comparison import requirement_reviews
    from scopeproof_core.reviews.ci_report_check import check_ci_report
    from tests.reporting.test_ci_comparison import _accept_header

    _accept_header(review)
    before = review.model_dump_json()
    cases = '<testcase name="a" assertions="00"/><testcase name="b" assertions="3"/>'
    first = _junit_attempt(review, 1, cases)
    retry = _junit_attempt(review, 2, cases.replace("00", "1"))
    flagged, clean = parse_ci_attempt(first.payload).outcomes
    links = {"AC-01": [clean, flagged], "AC-02": [clean], "AC-03": [flagged]}
    if append:
        base = prepare_ci_inputs(review, first, None, expected_tests=links)
        pair = append_ci_attempt(
            review, base.combined, retry, expected_tests=links,
            baseline_reports=base.report_fingerprints,
        )
    else:
        pair = prepare_ci_inputs(review, first, retry, expected_tests=links)
    assert b"assertion" not in pair.combined
    comparison = compare_ci_status(review, pair.initial, pair.combined)
    snapshot = comparison.current_snapshot
    reports = pair.report_fingerprints
    assert flagged not in reports.model_dump_json()
    checked = check_ci_report(review, snapshot.manifest, "77/attempts/1", first.payload)
    assert checked.fingerprint() == reports.reports[0]
    assert "zero assertions" not in export_ci_comparison_html(comparison)
    assert "zero assertions" not in export_ci_status_snapshot_html(snapshot)
    kwargs = {"report_fingerprints": reports}
    rows = {r.criterion_id: r for r in requirement_reviews(comparison, **kwargs)}
    assert rows["AC-03"].recheck and rows["AC-03"].reported_ci == "Passed"
    assert rows["AC-01"].outstanding_verification is None
    assert "77/attempts/1 · AC-01 #2" in rows["AC-01"].next_action
    assert "77/attempts/2" not in rows["AC-01"].next_action
    assert "zero assertions" not in rows["AC-02"].next_action
    for page in (
        export_ci_comparison_html(comparison, **kwargs),
        export_ci_comparison_html(comparison, group_by_requirement=True, **kwargs),
        export_ci_status_snapshot_html(snapshot, **kwargs),
    ):
        assert "zero assertions" in page and "All mapped" not in page
        assert "77/attempts/1 · AC-03 #1" in page
        assert "77/attempts/1 · AC-01 #2" in page
        assert "77/attempts/1 · AC-02" not in page
        assert "77/attempts/2 · AC-" not in page
    assert review.model_dump_json() == before


def test_worksheet_attempts_require_matching_inputs_and_one_reviewed_commit(review):
    from scopeproof_core.reporting.ci_comparison import WorksheetReports, worksheet_ci_rechecks

    first = _junit_attempt(review, 1, '<testcase name="a"/>')
    retry = _junit_attempt(review, 2, '<testcase name="a"><skipped/></testcase>')
    pair = prepare_ci_inputs(review, first, retry, expected_tests=_all_mappings(first))
    comparison = compare_ci_status(review, pair.initial, pair.combined)
    before, after = comparison.previous_snapshot, comparison.current_snapshot
    inputs = ((after.manifest_sha256, after.criteria),)
    attempts = WorksheetReports.from_snapshots(before)
    with pytest.raises(ValueError, match="exact worksheet inputs"):
        worksheet_ci_rechecks("AC-01", inputs, attempts=attempts)
    changed = "1" * 40 if after.reviewed_head_sha != "1" * 40 else "2" * 40
    with pytest.raises(ValueError, match="same reviewed commit"):
        WorksheetReports.from_snapshots(
            before, after.model_copy(update={"reviewed_head_sha": changed}),
        )
    with pytest.raises(ValueError) as error:
        WorksheetReports(
            reviewed_head_sha=after.reviewed_head_sha,
            reports={after.manifest_sha256: ((changed, {"a": "untrusted text"}),)},
        )
    assert "untrusted text" not in str(error.value)


def test_worksheet_scopes_local_warnings_to_the_current_test_and_requirement(review):
    from scopeproof_core.reporting.ci_comparison import (
        WorksheetCautions,
        worksheet_ci_rechecks,
    )

    cases = '<testcase name="private_a"/><testcase name="private_b"/>'
    first = _junit_attempt(review, 1, cases)
    retry = _junit_attempt(review, 2, cases)
    marked, other = parse_ci_attempt(first.payload).outcomes
    links = {"AC-01": [marked, other], "AC-02": [marked]}
    pair = prepare_ci_inputs(review, first, retry, expected_tests=links)
    comparison = compare_ci_status(review, pair.initial, pair.combined)
    inputs = tuple(
        (snap.manifest_sha256, snap.criteria)
        for snap in (comparison.previous_snapshot, comparison.current_snapshot)
    )
    cautions = WorksheetCautions(
        manifest_sha256=comparison.current_sha256,
        wording=frozenset({("AC-01", other)}), markers=frozenset({("AC-01", marked)}),
    )
    text = worksheet_ci_rechecks("AC-01", inputs, cautions=cautions)
    assert "Current · AC-01 #1 · Passed · Check test markers" in text
    assert "Current · AC-01 #2 · Passed · Check JUnit wording" in text
    assert text.count("Check test markers") == text.count("Check JUnit wording") == 1
    assert "private_" not in text
    assert worksheet_ci_rechecks("AC-02", inputs, cautions=cautions) == worksheet_ci_rechecks(
        "AC-02", inputs,
    )
    with pytest.raises(ValueError, match="current input"):
        worksheet_ci_rechecks("AC-01", inputs[:1], cautions=cautions)


def test_worksheet_flags_only_checked_passes_on_the_current_side(review):
    from scopeproof_core.reporting.ci_comparison import worksheet_ci_rechecks

    cases = '<testcase name="a" assertions="0"/><testcase name="b" assertions="2"/>'
    first = _junit_attempt(review, 1, cases)
    retry = _junit_attempt(review, 2, '<testcase name="a"><failure/></testcase>')
    flagged, clean = parse_ci_attempt(first.payload).outcomes
    links = {"AC-01": [flagged, clean], "AC-02": [clean]}
    pair = prepare_ci_inputs(review, first, retry, expected_tests=links)
    comparison = compare_ci_status(review, pair.initial, pair.combined)
    inputs = tuple(
        (snap.manifest_sha256, snap.criteria)
        for snap in (comparison.previous_snapshot, comparison.current_snapshot)
    )
    reports = pair.report_fingerprints
    assert "zero assertions" not in worksheet_ci_rechecks("AC-01", inputs)
    checked = worksheet_ci_rechecks("AC-01", inputs, report_fingerprints=reports)
    warning, = [line for line in checked.splitlines() if "zero assertions" in line]
    assert warning.startswith("Current · AC-01 #1 · Unknown")
    assert "Conflicting results" in warning
    assert "zero assertions" not in worksheet_ci_rechecks(
        "AC-02", inputs, report_fingerprints=reports,
    )
    with pytest.raises(ValueError, match="current input"):
        worksheet_ci_rechecks("AC-01", inputs[:1], report_fingerprints=reports)
    replacement = _junit_attempt(review, 1, cases.replace('assertions="0"', 'assertions="2"'))
    clean_pair = prepare_ci_inputs(review, replacement, retry, expected_tests=links)
    assert clean_pair.combined == pair.combined
    assert "zero assertions" not in worksheet_ci_rechecks(
        "AC-01", inputs, report_fingerprints=clean_pair.report_fingerprints,
    )


def test_zero_assertion_fingerprints_reject_unrelated_or_invalid_results(review):
    first = _junit_attempt(
        review, 1, '<testcase name="a" assertions="0"/><testcase name="b"><skipped/></testcase>',
    )
    pair = prepare_ci_inputs(review, first, None, expected_tests=_all_mappings(first))
    manifest = load_ci_status_manifest(pair.combined)
    reports = pair.report_fingerprints
    row, = reports.reports
    _, skipped = manifest.runs[0].outcomes
    for invalid in (
        {"junit": False}, {"zero_assertion_digests": ("0" * 64,)},
        {"zero_assertion_digests": row.zero_assertion_digests * 2},
        {"zero_assertion_digests": (sha256(skipped.encode()).hexdigest(),)},
    ):
        bad = reports.model_copy(update={"reports": (row.model_copy(update=invalid),)})
        with pytest.raises(ValueError, match="fingerprints"):
            bad.checked_digests(manifest, reports.manifest_sha256)


def test_checked_handoffs_locate_current_mapping_positions_without_exporting_advice(review):
    first = _junit_attempt(review, 1, '<testcase name="without_category_filter"/>')
    other = _junit_attempt(
        review, 2, '<testcase name="without_category_filter"/><testcase name="other"/>',
    )
    shared, second = parse_ci_attempt(other.payload).outcomes
    prepared = prepare_ci_inputs(
        review, first, other, expected_tests={"AC-01": [second, shared], "AC-02": [shared]},
    )
    pair = compare_ci_status(review, prepared.initial, prepared.combined)
    kwargs = {"report_fingerprints": prepared.report_fingerprints}
    single = export_ci_status_snapshot_html(pair.current_snapshot, **kwargs)
    assert f"AC-01 #2</small><br><code>{shared}</code>" in single
    assert f"AC-01 #1</small><br><code>{second}</code>" in single
    assert f"AC-02 #1</small><br><code>{shared}</code>" in single
    assert "--check-junit-wording" in single
    for grouped in (False, True):
        html = export_ci_comparison_html(pair, group_by_requirement=grouped, **kwargs)
        row = html.split(f'data-test-id="{shared}"', 1)[1].split("</tr>", 1)[0]
        assert "<td>AC-01 #2, AC-02 #1</td>" in row
        assert "--check-junit-wording" in html
        assert "Check negation" not in html and "Check negation" not in single
        assert "current manifest" in html
    assert "--check-junit-wording" not in export_ci_comparison_html(pair)
    json_pair = prepare_ci_inputs(
        review, INITIAL, TARGETED,
        expected_tests={"AC-01": ["csv_header", "category_filter", "row_entitlement"]},
    )
    json_comparison = compare_ci_status(review, json_pair.initial, json_pair.combined)
    json_html = export_ci_comparison_html(
        json_comparison, report_fingerprints=json_pair.report_fingerprints,
    )
    assert "--check-junit-wording" not in json_html
    assert "AC-01 #2" in json_html


def test_report_hashes_follow_uploaded_runs_without_disclosing_xml(review):
    body = '<testcase name="x"><system-out>private-log</system-out></testcase>'
    first, second = (_junit_attempt(review, number, body) for number in (1, 2))
    prepared = prepare_ci_inputs(review, first, second, expected_tests=_all_mappings(first))
    comparison = compare_ci_status(review, prepared.initial, prepared.combined)
    fingerprint = sha256(first.payload).hexdigest()
    assert fingerprint not in export_ci_comparison_html(comparison)
    evidence = prepared.report_fingerprints
    for grouped in (True, False):
        report = export_ci_comparison_html(
            comparison, group_by_requirement=grouped, report_fingerprints=evidence,
        )
        assert "Report fingerprints" in report and report.count(fingerprint) == 2
        assert "77/attempts/1, 77/attempts/2 have identical bytes" in report
        assert "private-log" not in report
    with pytest.raises(ValueError, match="manifest"):
        export_ci_status_snapshot_html(comparison.previous_snapshot, report_fingerprints=evidence)
    row = evidence.reports[0]
    for reports in ((row, row), (row.model_copy(update={"run_id": "absent"}),),
                    (row.model_copy(update={"sha256": "bad"}),)):
        with pytest.raises(ValueError):
            export_ci_comparison_html(
                comparison, report_fingerprints=evidence.model_copy(update={"reports": reports}),
            )


def test_missing_attempts_are_reported_for_the_correct_run_only(review):
    first = _junit_attempt(review, 1, '<testcase name="x"/>')
    other = _junit_attempt(review, 1, '<testcase name="x"><skipped/></testcase>', run="88")
    last = _junit_attempt(review, 3, '<testcase name="x"/>')
    preview = prepare_ci_inputs(
        review, first, other, additional_reruns=(last,), expected_tests=_all_mappings(first),
    )
    assert any("77/attempts/3 has missing earlier" in warning for warning in preview.warnings)
    duplicate, = [warning for warning in preview.warnings if "identical bytes" in warning]
    assert "77/attempts/1" in duplicate and "77/attempts/3" in duplicate
    assert "88/attempts/1" not in duplicate
    assert not any("88/attempts/1 has missing" in warning for warning in preview.warnings)


def test_incomplete_oversized_or_mismatched_late_inputs_abort_the_whole_selection(review):
    first = _junit_attempt(review, 1, '<testcase name="x"/>')
    second = _junit_attempt(review, 2, '<testcase name="x"/>')
    last = _junit_attempt(review, 3, '<testcase name="y"/>')
    stale = last.model_copy(update={
        "reference": last.reference.model_copy(update={"head_sha": "a" * 40}),
    })
    for rerun, extra, error in [
        (None, (last,), "first rerun"),
        (second, (None,), "supplied attempt"),
        (second, (last.model_copy(update={"attempt_number": 1_000_000}),), "attempt_number"),
        (second, (last,) * 4, "up to 5"),
        (second, (last,), "Map every"),
        (second, (stale,), "tested commit"),
        (second, (TARGETED,), "same result format"),
    ]:
        with pytest.raises(ValueError, match=error):
            prepare_ci_inputs(
                review, first, rerun, additional_reruns=extra, expected_tests=_all_mappings(first),
            )


def _saved_junit(review):
    first = _junit_attempt(review, 1, '<testcase name="row"/><testcase name="header"/>')
    second = _junit_attempt(review, 2, '<testcase name="row"><skipped/></testcase>')
    mapping = _all_mappings(first)
    return prepare_ci_inputs(review, first, second, expected_tests=mapping).combined, mapping


def test_append_uses_exact_saved_bytes_and_preserves_unresolved_history(review):
    baseline, mapping = _saved_junit(review)
    baseline = b"  " + baseline.rstrip() + b"\r\n"
    prior = load_ci_status_manifest(baseline)
    original = review.model_dump_json()
    retry = _junit_attempt(
        review, 4, '<testcase name="row"><failure/></testcase><testcase name="new"/>',
    )
    new_test, = parse_ci_attempt(retry.payload).outcomes.keys() - set(mapping["AC-01"])
    prepared = append_ci_attempt(
        review, baseline, retry, expected_tests={**mapping, "AC-02": [new_test]},
    )
    assert prepared.initial == baseline
    assert load_ci_status_manifest(prepared.combined).runs[:-1] == prior.runs
    assert any("missing attempt 3" in note for note in prepared.warnings)
    assert any("omits" in note for note in prepared.warnings)
    comparison = compare_ci_status(review, prepared.initial, prepared.combined)
    assert {(t.current.status, t.current.run_ids) for t in comparison.test_changes()} == {
        ("unknown", ("77/attempts/1", "77/attempts/4")),
        ("passed", ("77/attempts/1",)),
        ("passed", ("77/attempts/4",)),
    }
    assert load_ci_continuation(review, export_ci_continuation(comparison).encode()) == comparison
    assert original == review.model_dump_json()


def test_append_rejects_mixed_heads_missing_runs_wrong_context_and_oversized_history(review):
    baseline, mapping = _saved_junit(review)
    doc = json.loads(baseline)
    retry = _junit_attempt(review, 3, '<testcase name="row"/>')
    for change in (
        {"pr_number": 12}, {"repository": "elsewhere/repo"}, {"criteria_sha256": "0"*64},
        {"runs": []}, {"runs": [dict(doc["runs"][0], outcomes={})]},
        {"runs": [dict(doc["runs"][0], head_sha="c"*40), doc["runs"][1]]},
    ):
        with pytest.raises(ValueError):
            append_ci_attempt(
                review, json.dumps({**doc, **change}).encode(), retry, expected_tests=mapping,
            )
    for number in (3, 4, 5):
        attempt = _junit_attempt(review, number, '<testcase name="row"/>')
        baseline = append_ci_attempt(review, baseline, attempt, expected_tests=mapping).combined
    with pytest.raises(ValueError, match="5"):
        append_ci_attempt(review, baseline, retry, expected_tests=mapping)


def test_append_rejects_retroactive_mappings_and_missing_or_invented_tests(review):
    baseline, mapping = _saved_junit(review)
    retry = _junit_attempt(review, 3, '<testcase name="row"/>')
    for selection in (
        {"AC-02": mapping["AC-01"]}, {**mapping, "AC-02": mapping["AC-01"]},
        {**mapping, "AC-03": ["not-supplied"]}, {"AC-01": mapping["AC-01"][:1]},
    ):
        with pytest.raises(ValueError):
            append_ci_attempt(review, baseline, retry, expected_tests=selection)
    fresh = _junit_attempt(review, 3, '<testcase name="new"/>')
    with pytest.raises(ValueError, match="Map every"):
        append_ci_attempt(review, baseline, fresh, expected_tests=mapping)


def test_append_cannot_repeat_or_reverse_an_explicit_attempt(review):
    baseline, mapping = _saved_junit(review)
    doc = json.loads(baseline)
    for number in (1, 2):
        with pytest.raises(ValueError, match="distinct"):
            append_ci_attempt(
                review, baseline, _junit_attempt(review, number, '<testcase name="row"/>'),
                expected_tests=mapping,
            )
    doc["runs"] = doc["runs"][1:]
    with pytest.raises(ValueError, match="earlier attempt first"):
        append_ci_attempt(
            review, json.dumps(doc).encode(), _junit_attempt(review, 1, '<testcase name="row"/>'),
            expected_tests=mapping,
        )


def test_append_manifest_rejects_moved_test_and_conflicting_actions_link(review):
    mappings = parse_ci_attempt(INITIAL.payload).suggested_mappings
    one = prepare_ci_inputs(review, INITIAL, None, expected_tests=mappings)
    doc = json.loads(one.combined)
    doc["runs"][0]["source_url"] = "https://github.com/constructed/export/actions/runs/7/attempts/3"
    before = json.dumps(doc).encode()
    doc["runs"][0]["run_id"] = "opaque"
    for number in (2, 3):
        doc["runs"][0]["source_url"] = (
            f"https://github.com/constructed/export/actions/runs/7/attempts/{number}"
        )
        with pytest.raises(ValueError):
            append_ci_attempt(
                review, before, SuppliedAttempt(payload=json.dumps(doc).encode()),
                expected_tests=mappings,
            )
    doc["runs"][0]["source_url"] = "https://github.com/constructed/export/actions/runs/7/attempts/4"
    doc["expected_tests"]["AC-02"].extend(doc["expected_tests"].pop("AC-01"))
    with pytest.raises(ValueError, match="saved mapping"):
        append_ci_attempt(
            review, before, SuppliedAttempt(payload=json.dumps(doc).encode()),
            expected_tests=mappings,
        )


def test_append_new_manifest_suggestions_require_mapping_and_preserve_reviewer_choice(review):
    saved = parse_ci_attempt(INITIAL.payload).suggested_mappings
    baseline = prepare_ci_inputs(review, INITIAL, None, expected_tests=saved).combined
    doc = json.loads(baseline)
    doc["runs"][0].update(run_id="retry", outcomes={"download": "failed"})
    doc["expected_tests"] = {"AC-01": ["download"]}
    chosen = {**saved, "AC-03": [*saved["AC-03"], "download"]}

    def append():
        retry = SuppliedAttempt(payload=json.dumps(doc).encode())
        return append_ci_attempt(review, baseline, retry, expected_tests=chosen)

    with pytest.raises(ValueError, match="distinct source"):
        append()
    doc["runs"][0]["source_url"] = "https://ci.example.org/second"
    prepared = append()
    assert load_ci_status_manifest(prepared.combined).expected_tests == chosen
    assert any("differ from the supplied suggestions" in note for note in prepared.warnings)
    change, = prepared.mapping_changes
    assert (change.run_id, change.test_id, change.outcome) == ("retry", "download", "failed")
    assert change.declared == ("AC-01",) and change.selected == ("AC-03",)


def test_append_binds_link_history_to_exact_baseline_and_keeps_new_declarations(review):
    from scopeproof_core.reviews.ci_preparation import compare_supplied_links

    chosen = {"AC-01": ["csv_header"], "AC-02": ["row_entitlement"], "AC-03": ["category_filter"]}
    saved = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=chosen)
    doc = json.loads(saved.initial)
    doc["runs"][0].update(
        run_id="retry", source_url="https://ci.example.org/retry", outcomes={"download": "failed"},
    )
    doc["expected_tests"] = {"AC-01": ["download"]}
    run = SuppliedAttempt(payload=json.dumps(doc).encode())
    assigned = {**chosen, "AC-03": ["category_filter", "download"]}
    extended = append_ci_attempt(
        review, saved.combined, run, expected_tests=assigned, baseline_links=saved.mapping_audit,
    )
    assert extended.mapping_changes[:-1] == saved.mapping_changes
    assert extended.mapping_changes[-1].declared == ("AC-01",)
    assert extended.mapping_changes[-1].selected == ("AC-03",)
    assert extended.mapping_audit == compare_supplied_links(
        review, extended.combined, (run.payload, TARGETED.payload, INITIAL.payload),
    )
    with pytest.raises(ValueError, match="manifest"):
        append_ci_attempt(
            review, saved.combined + b" ", run, expected_tests=assigned,
            baseline_links=saved.mapping_audit,
        )


def test_append_requires_cumulative_unchanged_current_commit_results(review):
    mapping = parse_ci_attempt(INITIAL.payload).suggested_mappings
    prepared = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mapping)
    assert append_blocker(compare_ci_status(review, prepared.initial, prepared.combined)) is None
    for change in ("missing", "rewritten"):
        doc = json.loads(prepared.combined)
        if change == "missing":
            doc["runs"].pop(0)
        else:
            doc["runs"][0]["outcomes"]["category_filter"] = "passed"
        pair = compare_ci_status(review, prepared.initial, json.dumps(doc).encode())
        assert "retain all previous" in append_blocker(pair)


def test_append_preserves_all_prior_assignments_but_allows_new_tests(review):
    mapping = parse_ci_attempt(INITIAL.payload).suggested_mappings
    pair = prepare_ci_inputs(review, INITIAL, TARGETED, expected_tests=mapping)
    first = json.loads(pair.initial)
    last = json.loads(pair.combined)

    def blocker():
        comparison = compare_ci_status(
            review, json.dumps(first).encode(), json.dumps(last).encode(),
        )
        saved = export_ci_continuation(comparison).encode()
        return append_blocker(load_ci_continuation(review, saved))

    last["expected_tests"]["AC-03"].append("new_test")
    assert blocker() is None
    first["expected_tests"]["AC-03"].append("category_filter")
    assert "assignments changed" in blocker()
    last["expected_tests"]["AC-03"].insert(0, "category_filter")
    assert blocker() is None
    last["expected_tests"]["AC-02"].append("category_filter")
    assert "assignments changed" in blocker()


def test_mapping_differences_use_all_attempts_without_carrying_outcomes_forward():
    original = ci_comparison_inputs()[1]
    first = parse_ci_attempt(INITIAL.payload)
    second = parse_ci_attempt(TARGETED.payload)
    assert not review_mapping_reuse(original, [first, second])
    partial = second.model_copy(update={
        "suggested_mappings": {"AC-02": ["new_id"]},
        "outcomes": {"new_id": "failed"},
    })
    changes = {item.test_id: item for item in review_mapping_reuse(original, [first, partial])}
    assert set(changes) == {"new_id", "row_entitlement"}
    assert changes["new_id"].previous == ()
    assert changes["row_entitlement"].observation == "skipped"
    assert not changes["row_entitlement"].changed
    assert changes["row_entitlement"].assignments == (("AC-02",), ())


def _actions_job(attempt, job, outcome, *, suffix=None):
    source = ci_comparison_inputs()[1]
    path = f"/attempts/{attempt}/job/{job}" if suffix is None else suffix
    source.runs = [source.runs[-1].model_copy(update={
        "run_id": f"job-{job}",
        "source_url": f"https://github.com/{source.repository}/actions/runs/91{path}",
        "outcomes": {"csv_header": outcome},
    })]
    return SuppliedAttempt(payload=source.model_dump_json().encode())


def test_recover_parallel_jobs_and_missing_attempts_together_without_replacing_the_baseline(review):
    one, four = _actions_job(1, 41, "passed"), _actions_job(4, 45, "passed")
    mapping = ci_comparison_inputs()[1].expected_tests
    original = prepare_ci_inputs(review, one, four, expected_tests=mapping)
    two_a, two_b = _actions_job(2, 42, "failed"), _actions_job(2, 43, "passed")
    three = _actions_job(3, 44, "skipped")
    before = review.model_dump_json()

    def fill(*rest):
        return append_ci_attempt(
            review, original.combined, two_a, expected_tests=mapping,
            fill_gap=True, additional_reruns=rest, baseline_reports=original.report_fingerprints,
        )

    prepared = fill(two_b, three)
    assert prepared.initial == original.combined
    expected = [one, two_a, two_b, three, four]
    assert list(prepared.artifact_hashes) == [sha256(a.payload).hexdigest() for a in expected]
    pair = compare_ci_status(review, prepared.initial, prepared.combined)
    assert [r.run_id for r in pair.current_manifest.runs] == [f"job-{n}" for n in range(41, 46)]
    header = next(t.current for t in pair.test_changes() if t.test_id == "csv_header")
    assert header.status == "unknown"
    assert not any("missing attempt" in w for w in prepared.warnings)
    assert any("jobs 42, 43" in w for w in prepared.warnings)
    for invalid in ((two_a,), (four,), (three, two_b), (three, two_b, one)):
        with pytest.raises(ValueError):
            fill(*invalid)
    assert review.model_dump_json() == before


def test_append_a_batch_refuses_invalid_members_and_preserves_all_mapping_sources(review):
    saved = _actions_job(1, 41, "passed")
    old = json.loads(saved.payload)["expected_tests"]

    def incoming(number, test_id):
        doc = json.loads(_actions_job(number, number + 40, "passed").payload)
        doc["expected_tests"] = {"AC-01": [test_id]}
        doc["runs"][0]["outcomes"] = {test_id: "passed"}
        return SuppliedAttempt(payload=json.dumps(doc).encode())

    second, third = incoming(2, "new_a"), incoming(3, "new_b")
    chosen = {**old, "AC-03": [*old.get("AC-03", []), "new_a", "new_b"]}

    def extend(last, mapping=chosen):
        return append_ci_attempt(
            review, saved.payload, second, additional_reruns=(last,), expected_tests=mapping,
        )

    batch = extend(third)
    assert batch.initial == saved.payload
    assert [c.source_sha256 for c in batch.mapping_changes] == [
        sha256(a.payload).hexdigest() for a in (second, third)
    ]
    assert all(c.selected == ("AC-03",) for c in batch.mapping_changes)
    with pytest.raises(ValueError, match="Map every"):
        extend(third, old)
    changed = json.loads(third.payload)
    changed["runs"][0]["head_sha"] = "f" * 40
    with pytest.raises(ValueError, match="tested commit"):
        extend(SuppliedAttempt(payload=json.dumps(changed).encode()))
    changed = json.loads(third.payload)
    changed["expected_tests"] = {"AC-02": ["new_b", "csv_header"]}
    with pytest.raises(ValueError, match="conflicts"):
        extend(SuppliedAttempt(payload=json.dumps(changed).encode()))


def test_guided_history_needs_a_direct_actions_link(review):
    one = _actions_job(1, 41, "passed")
    artifact = _actions_job(2, 42, "passed", suffix="/attempts/2/artifacts/123")
    before = review.model_dump_json()
    with pytest.raises(ValueError, match="direct GitHub Actions run, attempt or job link"):
        prepare_ci_inputs(
            review, one, artifact, expected_tests=ci_comparison_inputs()[1].expected_tests,
        )
    assert review.model_dump_json() == before


def test_restore_late_parallel_jobs_only_to_the_selected_attempt(review):
    first, later = _actions_job(1, 41, "passed"), _actions_job(2, 44, "passed")
    mapping = ci_comparison_inputs()[1].expected_tests
    existing = prepare_ci_inputs(review, first, later, expected_tests=mapping)
    before = review.model_dump_json()
    failure, sibling = _actions_job(1, 42, "failed"), _actions_job(1, 43, "passed")

    def collect(*items, target=("91", 1), expected=mapping, gap=False):
        return append_ci_attempt(
            review, existing.combined, failure, parallel_to=target, expected_tests=expected,
            additional_reruns=items, baseline_reports=existing.report_fingerprints, fill_gap=gap,
        )

    prepared = collect(sibling)
    assert prepared.initial == existing.combined
    assert list(prepared.artifact_hashes) == [
        sha256(item.payload).hexdigest() for item in (first, failure, sibling, later)
    ]
    comparison = compare_ci_status(review, prepared.initial, prepared.combined)
    assert comparison.current_manifest.expected_tests == mapping
    header = next(t.current for t in comparison.test_changes() if t.test_id == "csv_header")
    assert header.status == "unknown" and header.run_ids == ("job-41", "job-42", "job-43", "job-44")
    assert not append_blocker(comparison)
    for target in (("91", 2), ("91", 3), ("92", 1), ("91", True)):
        with pytest.raises(ValueError):
            collect(target=target)
    for bad in (
        first, failure, _actions_job(2, 45, "passed"),
        _actions_job(1, 46, "passed", suffix="/job/46"),
        _actions_job(1, 47, "passed", suffix="/attempts/1"),
        sibling.model_copy(update={"payload": sibling.payload.replace(
            review.review.head_sha.encode(), b"e" * 40,
        )}),
        sibling.model_copy(update={"payload": sibling.payload.replace(b"/runs/91/", b"/runs/92/")}),
    ):
        with pytest.raises(ValueError):
            collect(bad)
    with pytest.raises(ValueError):
        collect(gap=True)
    with pytest.raises(ValueError, match="saved mapping"):
        collect(expected={"AC-01": ["csv_header"]})
    assert review.model_dump_json() == before


def test_parallel_actions_jobs_share_one_attempt_without_erasing_a_failure(review):
    before = review.model_dump_json()
    first, other = _actions_job(1, 41, "failed"), _actions_job(1, 42, "passed")
    mapping = ci_comparison_inputs()[1].expected_tests
    direct = prepare_ci_inputs(review, first, other, expected_tests=mapping)
    saved = prepare_ci_inputs(review, first, None, expected_tests=mapping)
    combined = append_ci_attempt(review, saved.combined, other, expected_tests=mapping)
    assert direct.combined == combined.combined
    for preview in (direct, combined):
        assert "Run 91 attempt 1 includes separate GitHub Actions jobs 41, 42." in preview.warnings
        pair = compare_ci_status(review, preview.initial, preview.combined)
        assert not append_blocker(pair)
        header = next(t.current for t in pair.test_changes() if t.test_id == "csv_header")
        assert header.status == "unknown" and header.run_ids == ("job-41", "job-42")
    extended = append_ci_attempt(
        review, direct.combined, _actions_job(3, 44, "passed"), expected_tests=mapping,
    )
    assert "Run 91 is missing attempt 2 for this commit." in extended.warnings
    with pytest.raises(ValueError, match="earlier attempt first"):
        append_ci_attempt(review, extended.combined, _actions_job(1, 43, "passed"),
                          expected_tests=mapping)
    opaque = json.loads(_actions_job(1, 45, "passed", suffix="/job/45").payload)
    opaque["runs"][0]["run_id"] = "91/attempts/1"
    job_from_label = SuppliedAttempt(payload=json.dumps(opaque).encode())
    assert prepare_ci_inputs(review, first, job_from_label, expected_tests=mapping).combined
    whole = _actions_job(1, 45, "passed", suffix="/attempts/1")
    for left, right in ((first, whole), (whole, first)):
        with pytest.raises(ValueError, match="distinct GitHub Actions jobs"):
            prepare_ci_inputs(review, left, right, expected_tests=mapping)
    assert review.model_dump_json() == before


def test_parallel_junit_reports_keep_numbered_actions_jobs_separate(review):
    original = review.model_dump_json()
    root = f"https://github.com/{review.review.repository}/actions/runs/77/attempts/1"

    def report(url, outcome=""):
        raw = _junit_attempt(review, 1, f'<testcase name="csv">{outcome}</testcase>')
        return raw.model_copy(update={
            "reference": raw.reference.model_copy(update={"source_url": url}),
        })

    first = report(root + "/job/41", "<failure/>")
    second = report(root + "/job/42")
    mapping = _all_mappings(first, second)
    prepared = prepare_ci_inputs(review, first, second, expected_tests=mapping)
    assert "Run 77 attempt 1 includes separate GitHub Actions jobs 41, 42." in prepared.warnings
    pair = compare_ci_status(review, prepared.initial, prepared.combined)
    resumed = load_ci_continuation(review, export_ci_continuation(pair).encode())
    assert not append_blocker(resumed)
    test, = resumed.current_snapshot.criteria[0].tests
    assert test.status == "unknown"
    assert test.run_ids == ("77/attempts/1/job/41", "77/attempts/1/job/42")
    appended = append_ci_attempt(review, prepared.initial, second, expected_tests=mapping)
    assert appended.combined == prepared.combined
    for bad in (
        root + "/job/0", root + "/job/42/x", root + "/job/42?x=1",
        root.replace("/77/", "/78/") + "/job/42",
        root.replace("/attempts/1", "") + "/job/42",
        root.replace("/attempts/1", "/attempts/2") + "/job/42",
        root.replace(review.review.repository, "another/project") + "/job/42",
        root.replace("github.com", "github.com:8443") + "/job/42",
    ):
        with pytest.raises(ValueError, match="exact GitHub Actions attempt URL"):
            report(bad).bind(review)
    with pytest.raises(ValueError, match="distinct run attempts"):
        prepare_ci_inputs(review, first, report(root + "/job/41"), expected_tests=mapping)
    with pytest.raises(ValueError, match="distinct GitHub Actions jobs"):
        prepare_ci_inputs(review, first, report(root), expected_tests=mapping)
    assert review.model_dump_json() == original


@pytest.mark.parametrize("replacement", [
    "https://github.com/constructed/export/issues/42",
    "https://www.github.com/constructed/export/pull/77",
])
def test_numbered_attempt_cannot_use_an_unrelated_github_page(review, replacement):
    from scopeproof_core.reviews.ci_history import numbered_attempt, source_link_warning

    raw = _junit_attempt(review, 1, '<testcase name="csv"/>')
    raw.reference.source_url = "https://github.com/constructed/export/actions/runs/77/attempts/1"
    original = prepare_ci_inputs(review, raw, None, expected_tests=_all_mappings(raw)).combined
    manifest = load_ci_status_manifest(original)
    run, = manifest.runs
    assert run.run_id == "77/attempts/1"
    run.source_url = replacement
    edited = manifest.model_dump_json().encode()
    saved = export_ci_continuation(compare_ci_status(review, original, edited)).encode()
    resumed = load_ci_continuation(review, saved)
    warning = "Use a direct GitHub Actions run, attempt or job link for 77/attempts/1"
    assert numbered_attempt(run) is None
    assert warning in append_blocker(resumed)
    for html in (export_ci_status_snapshot_html(resumed.current_snapshot),
                 export_ci_comparison_html(resumed, group_by_requirement=True)):
        assert warning in html and "All mapped" not in html
    with pytest.raises(ValueError, match=warning):
        prepare_ci_inputs(
            review, SuppliedAttempt(payload=edited), None, expected_tests=manifest.expected_tests,
        )
    assert export_ci_continuation(resumed).encode() == saved
    run.source_url = "https://ci.example.org/reports/1"
    assert numbered_attempt(run) == (("ci.example.org:443", "77"), 1)
    run.run_id, run.source_url = "notes", replacement
    assert not source_link_warning(run) and not numbered_attempt(run)


def prepared_job_report(review):
    raw = _junit_attempt(review, 1, '<testcase name="csv"/>')
    url = f"https://github.com/{review.review.repository}/actions/runs/77/attempts/1/job/42"
    raw.reference.source_url = url
    return prepare_ci_inputs(review, raw, None, expected_tests=_all_mappings(raw)).combined


@pytest.mark.parametrize("url", [
    "https://github.com/constructed/export/issues/42",
    "https://ci.example.org/actions/runs/77/attempts/1/job/42",
])
def test_prepared_job_requires_its_actions_url_after_reimport(review, url):
    from scopeproof_core.reporting.ci_comparison import export_ci_comparison_html
    from scopeproof_core.reporting.ci_snapshot import export_ci_status_snapshot_html

    before = review.model_dump_json()
    original = prepared_job_report(review)
    manifest = load_ci_status_manifest(original)
    job, = manifest.runs
    assert job.run_id == "77/attempts/1/job/42"
    job.source_url = url
    edited = manifest.model_dump_json().encode()
    pair = compare_ci_status(review, original, edited)
    saved = export_ci_continuation(pair).encode()
    resumed = load_ci_continuation(review, saved)
    notice = "Use the numbered GitHub Actions job link for 77/attempts/1/job/42"
    assert "All mapped CI tests reported a pass" in export_ci_status_snapshot_html(
        resumed.previous_snapshot,
    )
    for html in (export_ci_status_snapshot_html(resumed.current_snapshot),
                 export_ci_comparison_html(resumed, group_by_requirement=True)):
        assert notice in html
        assert "All mapped" not in html
    assert notice in append_blocker(resumed)
    assert export_ci_continuation(resumed).encode() == saved
    with pytest.raises(ValueError, match=notice):
        prepare_ci_inputs(
            review, SuppliedAttempt(payload=edited), None, expected_tests=manifest.expected_tests,
        )

    job.run_id = "build-77/attempts/1/job/42"
    assert prepare_ci_inputs(
        review, SuppliedAttempt(payload=manifest.model_dump_json().encode()), None,
        expected_tests=manifest.expected_tests,
    ).combined
    assert review.model_dump_json() == before


def test_same_actions_job_cannot_supply_a_second_guided_attempt(review):
    manifest = ci_comparison_inputs()[1]
    manifest.runs = manifest.runs[-1:]
    base = f"https://github.com/{manifest.repository}/actions/runs/91"

    def attempt(number):
        run = manifest.runs[0]
        run.run_id = f"opaque-{number}"
        run.source_url = f"{base}/attempts/{number}/job/42"
        return SuppliedAttempt(payload=manifest.model_dump_json().encode())

    with pytest.raises(ValueError, match="GitHub Actions job 42"):
        prepare_ci_inputs(review, attempt(1), attempt(2), expected_tests=manifest.expected_tests)


@pytest.mark.parametrize("suffix", ["", "/job/{workflow}{number}"])
def test_guided_manifest_attempts_follow_explicit_actions_numbers(review, suffix):
    manifest = ci_comparison_inputs()[1]
    manifest.runs = manifest.runs[-1:]

    def attempt(number, workflow="91"):
        run = manifest.runs[0]
        run.run_id = f"opaque-{workflow}-{number}"
        run.source_url = (
            f"https://github.com/{manifest.repository}/actions/runs/{workflow}/attempts/{number}"
            + suffix.format(workflow=workflow, number=number)
        )
        return SuppliedAttempt(payload=manifest.model_dump_json().encode())

    args = {"expected_tests": manifest.expected_tests}
    preview = prepare_ci_inputs(review, attempt(1), attempt(3), **args)
    assert "Run 91 is missing attempt 2 for this commit." in preview.warnings
    with pytest.raises(ValueError, match="earlier attempt first"):
        prepare_ci_inputs(review, attempt(3), attempt(1), **args)
    independent = prepare_ci_inputs(review, attempt(3), attempt(1, "92"), **args)
    assert "Run 91 is missing attempts 1 through 2 for this commit." in independent.warnings
    assert not any("Run 92 is missing" in note for note in independent.warnings)


def test_append_requires_every_saved_link_for_a_redeclared_shared_test(review):
    source = ci_comparison_inputs()[1]
    source.runs = source.runs[-1:]
    source.expected_tests["AC-03"].append("category_filter")
    baseline = source.model_dump_json().encode()
    retry = source.runs[0].model_copy(update={
        "run_id": "retry", "source_url": "https://ci.example.org/retry",
        "outcomes": {"category_filter": "passed"},
    })

    def extend(mapping):
        doc = source.model_copy(update={"runs": [retry], "expected_tests": mapping})
        return append_ci_attempt(
            review, baseline, SuppliedAttempt(payload=doc.model_dump_json().encode()),
            expected_tests=source.expected_tests,
        )

    with pytest.raises(ValueError, match="saved mapping"):
        extend({"AC-01": ["category_filter"]})
    partial = extend({"AC-03": ["category_filter"], "AC-01": ["category_filter"]})
    assert load_ci_status_manifest(partial.combined).expected_tests == source.expected_tests
    retry.outcomes = {"csv_header": "passed"}
    independent = extend({"AC-03": ["csv_header"]})
    assert independent.initial == baseline


@pytest.mark.parametrize("first_url, retry_url", [
    ("https://ci.example.com/job", "https://ci.example.com/job"),
    ("https://ci.example.com/job", "https://CI.EXAMPLE.COM:443/job"),
    ("https://ci.example.com/", "https://ci.example.com"),
])
def test_guided_junit_rejects_reused_link_even_for_nonadjacent_attempts(
    review, first_url, retry_url,
):
    first = _junit_attempt(review, 1, '<testcase name="x"><failure/></testcase>')
    other = _junit_attempt(review, 1, '<testcase name="x"/>', run="88")
    retry = _junit_attempt(review, 2, '<testcase name="x"/>')
    first.reference.source_url = first_url
    retry.reference.source_url = retry_url
    with pytest.raises(ValueError, match="distinct source"):
        prepare_ci_inputs(
            review, first, other, additional_reruns=(retry,), expected_tests=_all_mappings(first),
        )


@pytest.mark.parametrize("suffix", [":8443/job", "/Job", "/job?attempt=2", "/job#attempt-2"])
def test_guided_junit_preserves_distinct_source_details(review, suffix):
    first = _junit_attempt(review, 1, '<testcase name="x"/>')
    retry = _junit_attempt(review, 2, '<testcase name="x"/>')
    first.reference.source_url = "https://CI.example.com:443/job"
    retry.reference.source_url = "https://ci.example.com" + suffix
    result = prepare_ci_inputs(review, first, retry, expected_tests=_all_mappings(first))
    assert [r.source_url for r in load_ci_status_manifest(result.combined).runs] == [
        first.reference.source_url, retry.reference.source_url,
    ]


def test_preparation_requires_direct_citations_to_fill_a_missing_attempt(review):
    one, two, three = (_junit_attempt(review, n, '<testcase name="x"/>') for n in (1, 2, 3))
    mapping = _all_mappings(one)
    baseline = prepare_ci_inputs(review, one, three, expected_tests=mapping).combined
    for suffix in ("/../1", "/%2E%2e/1", "/./job"):
        bad = two.model_copy(deep=True)
        bad.reference.source_url += suffix
        with pytest.raises(ValueError, match="direct source link"):
            append_ci_attempt(review, baseline, bad, expected_tests=mapping, fill_gap=True)
    two.reference.source_url += "?file=../log#step:3"
    assert append_ci_attempt(review, baseline, two, expected_tests=mapping, fill_gap=True)


def test_fill_only_a_missing_number_preserves_interleaved_runs_and_conflicts(review):
    one = _junit_attempt(review, 1, '<testcase name="x"/>')
    other = _junit_attempt(review, 1, '<testcase name="x"/>', run="88")
    three = _junit_attempt(review, 3, '<testcase name="x"/>')
    mapping = _all_mappings(one)
    baseline = prepare_ci_inputs(
        review, one, other, additional_reruns=(three,), expected_tests=mapping,
    ).combined
    original = review.model_dump_json()
    two = _junit_attempt(review, 2, '<testcase name="x"><failure/></testcase>')

    def fill(attempt):
        return append_ci_attempt(
            review, baseline, attempt, expected_tests=mapping, fill_gap=True,
        )

    with pytest.raises(ValueError, match="earlier attempt first"):
        append_ci_attempt(review, baseline, two, expected_tests=mapping)
    for invalid in (one, three, _junit_attempt(review, 4, '<testcase name="x"/>'),
                    _junit_attempt(review, 2, '<testcase name="x"/>', run="88"), INITIAL):
        with pytest.raises(ValueError):
            fill(invalid)
    for host in ("another.example.org", "ci.example.com:8443"):
        foreign = two.model_copy(deep=True)
        foreign.reference.source_url = f"https://{host}/run/77/attempts/2"
        with pytest.raises(ValueError, match="missing"):
            fill(foreign)
    two.reference.source_url = "https://CI.EXAMPLE.COM:443/run/77/attempts/2"
    stale = two.model_copy(deep=True)
    stale.reference.head_sha = "b" * 40
    with pytest.raises(ValueError, match="tested commit"):
        fill(stale)
    prepared = fill(two)
    assert prepared.initial == baseline
    assert not any("missing" in msg for msg in prepared.warnings)
    current = load_ci_status_manifest(prepared.combined)
    assert [r.run_id for r in current.runs] == [
        "77/attempts/1", "88/attempts/1", "77/attempts/2", "77/attempts/3",
    ]
    assert current.runs[:2] + current.runs[3:] == load_ci_status_manifest(baseline).runs
    pair = compare_ci_status(review, baseline, prepared.combined)
    assert pair.test_changes()[0].current.status == "unknown"
    assert append_blocker(pair) is None
    assert review.model_dump_json() == original


def test_fingerprint_formats_follow_checked_files_instead_of_test_id_spelling(review):
    from scopeproof_core.importers.ci_attempt import prepare_junit_report
    from scopeproof_core.reviews.ci_status import ReportFingerprint

    raw = _junit_attempt(review, 1, '<testcase name="private/path"/>')
    xml = prepare_junit_report(raw.payload, opaque_ids=True).encode()
    original = raw.model_copy(update={"payload": xml})
    mappings = _all_mappings(original)
    first = prepare_ci_inputs(review, original, None, expected_tests=mappings)
    retry = load_ci_status_manifest(first.combined)
    retry.runs[0].run_id = "77/attempts/2"
    retry.runs[0].source_url = "https://ci.example.com/run/77/attempts/2"
    data = retry.model_dump_json().encode()
    pair = append_ci_attempt(
        review, first.combined, SuppliedAttempt(payload=data), expected_tests=mappings,
        baseline_reports=first.report_fingerprints,
    )
    compared = compare_ci_status(review, pair.initial, pair.combined)
    evidence = pair.report_fingerprints
    for page in (
        export_ci_comparison_html(compared, report_fingerprints=evidence),
        export_ci_comparison_html(
            compared, group_by_requirement=True, report_fingerprints=evidence,
        ),
        export_ci_status_snapshot_html(compared.current_snapshot, report_fingerprints=evidence),
    ):
        section = page.split("Report fingerprints", 1)[1].split("</section>", 1)[0]
        assert f"JUnit XML with opaque IDs</td><td><code>{sha256(xml).hexdigest()}" in section
        assert f"JSON</td><td><code>{sha256(data).hexdigest()}" in section
        assert "--opaque-ids" in section and "private" not in section
    assert b"opaque-ids" not in pair.combined
    legacy = ReportFingerprint(run_id="77/attempts/1", sha256=sha256(xml).hexdigest())
    unknown = evidence.model_copy(update={"reports": (legacy,)})
    page = export_ci_comparison_html(compared, report_fingerprints=unknown)
    assert "Format unknown" in page and "Saved manifest only" in page
    assert "--opaque-ids" not in page
    with pytest.raises(ValidationError):
        ReportFingerprint.model_validate({**legacy.model_dump(), "junit": "true"})


def test_labels_cannot_join_unnumbered_jobs_from_distinct_actions_runs(review):
    from scopeproof_core.reviews.ci_history import comparison_history, numbered_attempt

    before = review.model_dump_json()
    baseline = ci_comparison_inputs()[1]
    template = baseline.runs[-1]
    root = f"https://github.com/{baseline.repository}/actions/runs"

    def job(workflow, attempt):
        return template.model_copy(update={
            "run_id": f"build/attempts/{attempt}",
            "source_url": f"{root}/{workflow}/job/{40 + attempt}",
            "outcomes": {"csv_header": "passed"},
        })

    first, second, third = job(77, 1), job(88, 2), job(77, 3)
    baseline.runs = [first, third]
    initial = baseline.model_dump_json().encode()
    current = baseline.model_copy(update={"runs": [first, second, third]})
    incoming = baseline.model_copy(update={"runs": [second]})
    notice = "Use a numbered attempt link for GitHub Actions run 77"
    with pytest.raises(ValueError, match=notice):
        append_ci_attempt(
            review, initial, SuppliedAttempt(payload=incoming.model_dump_json().encode()),
            expected_tests=baseline.expected_tests, fill_gap=True,
        )
    assert numbered_attempt(first) is None
    history = comparison_history(baseline, current, review.review.head_sha)
    assert history.recovery is None
    pair = compare_ci_status(review, initial, current.model_dump_json().encode())
    saved = export_ci_continuation(pair).encode()
    resumed = load_ci_continuation(review, saved)
    assert notice in append_blocker(resumed)
    assert notice in export_ci_comparison_html(resumed, group_by_requirement=True)
    assert export_ci_continuation(resumed).encode() == saved
    assert review.model_dump_json() == before


def test_attempt_identity_preserves_direct_sources_and_generic_providers():
    from scopeproof_core.reviews.ci_history import numbered_attempt, source_link_warning

    run = ci_comparison_inputs()[1].runs[-1]
    root = "https://github.com/constructed/export/actions/runs/77"
    run.source_url = root + "/job/42"
    run.run_id = "opaque"
    assert not source_link_warning(run) and numbered_attempt(run) is None
    run.run_id = "77/attempts/2"
    assert numbered_attempt(run) == (("github.com:443/actions", "77"), 2)
    run.run_id = "build/attempts/2"
    run.source_url = root
    assert source_link_warning(run) and numbered_attempt(run) is None
    run.source_url = root + "/attempts/2/job/42"
    assert numbered_attempt(run) == (("github.com:443/actions", "77"), 2)
    run.source_url = "https://ci.example.org/report/42"
    assert numbered_attempt(run) == (("ci.example.org:443", "build"), 2)
