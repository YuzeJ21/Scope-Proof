"""Compare explicit CI inputs and read the installed workbench's exported report."""

import json
import os
import re
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect, sync_playwright

from tests.browser.test_ci_status import _criterion_status_table, _open_build, _open_ci_panel
from tests.browser.test_junit_withdrawal import _reopen, _seed_installed_review
from tests.browser.test_packaged_workbench import (
    REPOSITORY_ROOT,
    _capture_browser_failure,
    _choose_combobox_option,
    _download_review_state,
    _download_with_retry,
    _installed_workbench_server,
    _route_loopback_only,
    _run,
    _run_and_wait_for_streamlit_rerun,
)
from tests.browser.test_packaged_workbench import installed_wheel as installed_wheel

pytestmark = pytest.mark.browser


def test_installed_workbench_exports_explicit_ci_comparison_without_saving_review(
    tmp_path: Path, installed_wheel: Path,
) -> None:
    runtime = tmp_path / "runtime"
    home = runtime / "home"
    record, original = _seed_installed_review(installed_wheel, runtime, home)
    saved_bytes = record.read_bytes()
    review = original["review"]
    previous = {
        "schema_version": "criterion-ci-status-v1",
        "repository": review["repository"], "pr_number": review["pr_number"],
        "criteria_sha256": review["criteria_source_provenance"]["normalized_criteria_sha256"],
        "expected_tests": {"AC-01": ["suite/_smoke_", "suite/smoke"], "AC-02": ["row_access"]},
        "runs": [{
            "run_id": "run/_initial_", "head_sha": review["head_sha"],
            "source_url": "https://ci.example.invalid/runs/initial",
            "outcomes": {
                "suite/_smoke_": "failed", "suite/smoke": "passed", "row_access": "skipped",
            },
        }],
    }
    current = {**previous, "runs": [*previous["runs"], {
        "run_id": "targeted", "head_sha": review["head_sha"],
        "source_url": "https://ci.example.invalid/runs/targeted",
        "outcomes": {"suite/_smoke_": "skipped", "row_access": "failed"},
    }]}
    prior = runtime / "previous.json"
    latest = runtime / "current.json"
    wrong = runtime / "wrong.json"
    prior.write_text(json.dumps(previous), encoding="utf-8")
    latest.write_text(json.dumps(current), encoding="utf-8")
    wrong.write_text(json.dumps({**previous, "criteria_sha256": "f" * 64}), encoding="utf-8")
    diagnostics = Path(os.environ.get(
        "SCOPEPROOF_BROWSER_DIAGNOSTIC_DIR", str(tmp_path / "diagnostics"),
    )) / "workbench-ci-comparison"
    external_requests = []
    report_requests = []

    with _installed_workbench_server(
        installed_wheel, runtime, home, log_name="ci-comparison.log",
    ) as (url, log_path), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            context.route("**/*", lambda route: _route_loopback_only(route, external_requests))
            page = context.new_page()
            with _capture_browser_failure(page, diagnostics, log_path):
                _reopen(page, url)
                panel = _open_ci_panel(page)
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: panel.locator("input[type=file]").set_input_files(latest),
                )
                download = panel.get_by_role("button", name="Download CI comparison", exact=True)
                expect(download).to_have_count(0)
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: panel.get_by_text(
                        "Compare with a previous CI manifest", exact=True,
                    ).click(),
                )
                expect(panel.get_by_role(
                    "checkbox", name="Compare with a previous CI manifest", exact=True,
                )).to_be_checked()
                prior_upload = panel.get_by_test_id("stFileUploader").filter(
                    has=page.get_by_text("Previous CI status manifest", exact=True),
                ).locator("input[type=file]")
                expect(download).to_have_count(0)
                _run_and_wait_for_streamlit_rerun(page, lambda: prior_upload.set_input_files(prior))
                expect(download).to_be_enabled()
                table = panel.get_by_role("table").filter(
                    has=page.get_by_role("columnheader", name="Previous result", exact=True),
                )
                expect(table.get_by_role("cell", name="suite/_smoke_", exact=True)).to_have_count(1)
                expect(table.get_by_role("cell", name="suite/smoke", exact=True)).to_have_count(1)
                expect(table.get_by_role("cell", name="run/_initial_", exact=True)).to_have_count(5)
                expect(panel.locator(".st-key-ci_comparison_runs")).to_be_visible()
                expect(panel.get_by_text(
                    "Run outcomes are reported assertions. A changed run record can leave the "
                    "effective test result unchanged; an empty outcome map is shown as {}.",
                    exact=True,
                )).to_be_visible()
                access = table.get_by_role("row").filter(
                    has=page.get_by_role("cell", name="row_access", exact=True),
                )
                expect(access.get_by_role("cell", name="Explicitly skipped", exact=True))\
                    .to_be_visible()
                expect(access.get_by_role("cell", name="Failed", exact=True)).to_be_visible()
                for width in (1280, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.set_viewport_size({"width": 1280, "height": 900})
                result = _download_with_retry(page, button_name="Download CI comparison")
                previous_digest = sha256(prior.read_bytes()).hexdigest()
                current_digest = sha256(latest.read_bytes()).hexdigest()
                assert result.suggested_filename == (
                    f'scopeproof-ci-comparison-pr-{review["pr_number"]}-'
                    f'{review["head_sha"][:12]}-{previous_digest[:12]}-{current_digest[:12]}.html'
                )
                destination = runtime / "comparison.html"
                result.save_as(destination)
                recipient = browser.new_context(offline=True)
                report = recipient.new_page()
                report.on("request", lambda request: report_requests.append(request.url)
                          if request.url.startswith(("http:", "https:")) else None)
                report.goto(destination.as_uri(), wait_until="load")
                expect(report.get_by_role("heading", name="ScopeProof CI Context Comparison"))\
                    .to_be_visible()
                report.get_by_text("Review identity and input fingerprints", exact=True).click()
                for digest in (previous_digest, current_digest):
                    expect(report.get_by_text(digest, exact=True)).to_be_visible()
                row = report.locator('tr[data-test-id="row_access"]')
                expect(row.get_by_role("cell", name="Explicitly skipped", exact=False))\
                    .to_have_count(1)
                expect(row.get_by_role("cell", name="Failed", exact=False)).to_have_count(1)
                for width in (1280, 390):
                    report.set_viewport_size({"width": width, "height": 844})
                    assert report.evaluate("document.documentElement.scrollWidth === innerWidth")
                recipient.close()
                assert _download_review_state(page) == original
                _run_and_wait_for_streamlit_rerun(page, lambda: prior_upload.set_input_files(wrong))
                expect(download).to_have_count(0)
                expect(panel.get_by_text(
                    "The comparison inputs must be valid CI manifests for this review, "
                    "its confirmed criteria and exact reviewed commit.", exact=True,
                )).to_be_visible()
                assert _download_review_state(page) == original
        finally:
            browser.close()
    assert record.read_bytes() == saved_bytes
    assert prior.read_text() == json.dumps(previous)
    assert latest.read_text() == json.dumps(current)
    assert external_requests == report_requests == []


def test_installed_build_b_comparison_recovers_from_stale_current_upload(
    tmp_path: Path, installed_wheel: Path,
) -> None:
    runtime = tmp_path / "build-b-runtime"
    home = runtime / "home"
    home.mkdir(parents=True)
    packet = runtime / "walkthrough"
    with ZipFile(REPOSITORY_ROOT / (
        "docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip"
    )) as archive:
        originals = {name: archive.read(name) for name in archive.namelist()}
        assert len(originals) == 14
        archive.extractall(packet)
    inputs = packet / "inputs"
    storage = runtime / "reviews"
    _run(
        str(installed_wheel / "bin" / "scopeproof"), "import-review",
        "--input", str(inputs / "B-review.json"), "--storage-dir", str(storage), cwd=packet,
    )
    original = json.loads(originals["inputs/B-review.json"])["state"]
    review = original["review"]
    record = storage / f'{review["review_id"]}.json'
    assert record.read_bytes() == originals["inputs/B-review.json"]
    previous = inputs / "B-scopeproof-manifest.json"
    current = inputs / "B-targeted-scopeproof-manifest.json"
    stale = json.loads(current.read_bytes())
    stale["runs"] = [run for run in stale["runs"] if run["head_sha"] != review["head_sha"]]
    older_run, = stale["runs"]
    stale_path = runtime / "stale-only.json"
    stale_path.write_text(json.dumps(stale), encoding="utf-8")
    diagnostics = Path(os.environ.get(
        "SCOPEPROOF_BROWSER_DIAGNOSTIC_DIR", str(tmp_path / "diagnostics"),
    )) / "build-b-comparison-recovery"
    external_requests = []
    report_requests = []
    mode_label = "Compare with a previous CI manifest"

    with _installed_workbench_server(
        installed_wheel, runtime, home, log_name="build-b-comparison.log",
        storage_directory=storage,
    ) as (url, log_path), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            context.route("**/*", lambda route: _route_loopback_only(route, external_requests))
            page = context.new_page()
            with _capture_browser_failure(page, diagnostics, log_path):
                page.goto(url, wait_until="domcontentloaded")
                panel = _open_build(page, record, review["head_sha"])
                current_upload = panel.get_by_test_id("stFileUploader").filter(
                    has=page.get_by_text("CI status manifest", exact=True),
                ).locator("input[type=file]")
                previous_upload = panel.get_by_test_id("stFileUploader").filter(
                    has=page.get_by_text("Previous CI status manifest", exact=True),
                ).locator("input[type=file]")
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: current_upload.set_input_files(current),
                )
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: panel.get_by_text(mode_label, exact=True).click(),
                )
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: previous_upload.set_input_files(previous),
                )
                first = _download_with_retry(page, button_name="Download CI comparison")
                before = first.path().read_bytes()
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: current_upload.set_input_files(stale_path),
                )
                summary = _criterion_status_table(page, panel)
                expect(summary.get_by_role("cell", name="Stale", exact=True)).to_have_count(3)
                expect(panel.get_by_role("checkbox", name=mode_label, exact=True)).to_have_count(0)
                expect(previous_upload).to_have_count(0)
                for name in ("Download CI snapshot", "Download CI comparison"):
                    expect(panel.get_by_role("button", name=name, exact=True)).to_have_count(0)
                expect(panel.get_by_text(
                    "The current manifest has no run for the exact reviewed commit. "
                    "Upload a manifest for the commit shown above to compare or download "
                    "a CI snapshot.",
                    exact=True,
                )).to_be_visible()
                for criterion in ("AC-01", "AC-02", "AC-03"):
                    _choose_combobox_option(
                        page, panel.get_by_role(
                            "combobox", name="Inspect CI criterion", exact=True,
                        ),
                        option_name=criterion,
                    )
                    expect(panel.get_by_text(
                        f'CI run A · {older_run["head_sha"]}', exact=True,
                    )).to_be_visible()
                    expect(panel.get_by_role("link", name=older_run["source_url"], exact=True))\
                        .to_have_attribute("href", older_run["source_url"])

                _run_and_wait_for_streamlit_rerun(
                    page, lambda: current_upload.set_input_files(current),
                )
                mode = panel.get_by_role("checkbox", name=mode_label, exact=True)
                expect(mode).not_to_be_checked()
                expect(previous_upload).to_have_count(0)
                expect(panel.get_by_role("button", name="Download CI comparison", exact=True))\
                    .to_have_count(0)
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: panel.get_by_text(mode_label, exact=True).click(),
                )
                _run_and_wait_for_streamlit_rerun(
                    page, lambda: previous_upload.set_input_files(previous),
                )
                result = _download_with_retry(page, button_name="Download CI comparison")
                destination = runtime / "restored-comparison.html"
                result.save_as(destination)
                assert destination.read_bytes() == before
                digests = [sha256(path.read_bytes()).hexdigest() for path in (previous, current)]
                assert result.suggested_filename == (
                    f'scopeproof-ci-comparison-pr-{review["pr_number"]}-'
                    f'{review["head_sha"][:12]}-{digests[0][:12]}-{digests[1][:12]}.html'
                )
                recipient = browser.new_context(offline=True)
                report = recipient.new_page()
                report.on("request", lambda request: report_requests.append(request.url)
                          if request.url.startswith(("http:", "https:")) else None)
                report.goto(destination.as_uri(), wait_until="load")
                expect(report.get_by_text("Outcome changes 1", exact=False)).to_be_visible()
                report.get_by_text("Review identity and input fingerprints", exact=True).click()
                for value in (review["head_sha"], *digests):
                    expect(report.get_by_text(value, exact=True).first).to_be_visible()
                expect(report.get_by_text(
                    "Test rows with changed status, mapping or cited context: 1.", exact=True,
                )).to_be_visible()
                for test_id, prior_status, status, run in (
                    ("category_filter", "Failed", "Failed", "B"),
                    ("csv_header", "Passed", "Passed", "B"),
                    ("row_entitlement", "Explicitly skipped", "Failed", "B-targeted"),
                ):
                    row = report.locator(f'tr[data-test-id="{test_id}"]')
                    cells = row.get_by_role("cell")
                    expect(cells.nth(1)).to_have_text(
                        re.compile(f"^{prior_status}\\b"), use_inner_text=True,
                    )
                    expect(cells.nth(2).get_by_role("link", name="B", exact=True)).to_have_count(1)
                    expect(cells.nth(4)).to_have_text(
                        re.compile(f"^{status}\\b"), use_inner_text=True,
                    )
                    source = cells.nth(5).get_by_role("link", name=run, exact=True)
                    fragment = source.get_attribute("href")
                    assert fragment is not None and fragment.startswith("#current-run-")
                    cited = report.locator(fragment)
                    expect(cited.get_by_text(review["head_sha"], exact=True)).to_be_visible()
                    run_url = f"https://ci.example.invalid/builds/{run}"
                    expect(cited.get_by_role("link", name=run_url, exact=True))\
                        .to_have_attribute("href", run_url)
                expect(report.get_by_text(
                    "Recorded review status (unchanged): Action required.", exact=True,
                )).to_be_visible()
                expect(report.get_by_text(
                    "Recorded final acceptance (unchanged): No.", exact=True,
                )).to_be_visible()
                expect(report.get_by_text(
                    "Inspect the current supplied results and cited runs for "
                    "category_filter, row_entitlement.",
                    exact=True,
                )).to_be_visible()
                _exercise_guided_handoff(page, panel, report, inputs, runtime)
                recipient.close()
                assert _download_review_state(page) == original
        finally:
            browser.close()
    assert record.read_bytes() == originals["inputs/B-review.json"]
    assert {name: (packet / name).read_bytes() for name in originals} == originals
    assert external_requests == report_requests == []


def _exercise_guided_handoff(page, panel, report, inputs: Path, runtime: Path) -> None:
    """Repeat the same handoff from raw attempts, including narrow-screen review."""
    def toggle(label):
        _run_and_wait_for_streamlit_rerun(page, lambda: panel.get_by_text(
            label, exact=True,
        ).click())

    def upload(label, filename):
        field = panel.get_by_test_id("stFileUploader").filter(
            has=page.get_by_text(label, exact=True),
        ).locator("input[type=file]")
        _run_and_wait_for_streamlit_rerun(page, lambda: field.set_input_files(inputs / filename))

    toggle("Prepare CI results from individual attempts")
    upload("Initial results", "B-ci.json")
    toggle("Include a targeted rerun")
    upload("Rerun results", "B-targeted-ci.json")
    download = panel.get_by_role("button", name="Download CI comparison", exact=True)
    expect(download).to_have_count(0)
    confirm = "I confirm the tested commit, selected attempts and test mappings for this review"
    toggle(confirm)
    expect(download).to_be_enabled()
    toggle("Group test results by requirement in the HTML comparison")
    dest = runtime / "grouped.html"
    _download_with_retry(page, button_name="Download CI comparison").save_as(dest)
    report.goto(dest.as_uri(), wait_until="load")
    for width in (1280, 390):
        report.set_viewport_size({"width": width, "height": 844})
        assert report.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(report.get_by_role(
            "heading", name="Confirmed requirements and supplied results", exact=True,
        )).to_be_visible()
        expect(report.get_by_text("New failures 1", exact=False)).to_be_visible()
        expect(report.get_by_text(
            "Recorded final acceptance (unchanged): No.", exact=True,
        )).to_be_visible()
    toggle(confirm)
    expect(download).to_have_count(0)
