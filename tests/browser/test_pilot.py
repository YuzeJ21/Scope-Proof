"""Opt-in installed TLS browser gate; constructed credentials and packet only."""

import json
import os
import shutil
import signal
import ssl
import subprocess
import time
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

import httpx
import pytest
from playwright.sync_api import expect, sync_playwright

from scripts.prepare_owner_pilot import (
    CURRENT_WHEEL_SHA256,
    LEGACY_WHEEL_SHA256,
    PREVIOUS_WHEEL_SHA256,
    REVISION_WHEEL_SHA256,
    report_digest_for_wheel,
)
from scripts.stage_browser_candidate import WHEEL_SHA_ENV
from tests.browser.test_ci_status import _open_build
from tests.browser.test_packaged_workbench import (
    REPOSITORY_ROOT,
    _available_port,
    _capture_browser_failure,
    _download_review_state,
    _download_with_retry,
    _route_loopback_only,
    _run,
    _run_and_wait_for_streamlit_rerun,
)
from tests.browser.test_packaged_workbench import installed_wheel as installed_wheel

pytestmark = pytest.mark.browser
_SUMMARY_REPORT_SHA256 = "a9139caead0a5dcd52a0556d1b3e9fe3d9149e72c2a32b553e34246cab195f86"
_OWNER = "owner"
_PASSWORD = "CONSTRUCTED-pilot-browser-password-2026"
_ROTATED_PASSWORD = "CONSTRUCTED-rotated-browser-password-2026"


@pytest.fixture(scope="module")
def pilot_install(installed_wheel: Path) -> Path:
    wheel, = (installed_wheel.parent / "dist").glob("scopeproof-*.whl")
    _run(str(installed_wheel / "bin/python"), "-m", "pip", "install", f"{wheel}[pilot]")
    return installed_wheel


def _initialize(
    installed: Path, config: Path, storage: Path, origin: str, runtime: Path, *, password: str,
):
    _run(
        str(installed / "bin/python"), "-I", "-c",
        "from pathlib import Path; import sys, apps.pilot.config as pilot; "
        "assert Path(pilot.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()); "
        "pilot.initialize_pilot(Path(sys.argv[1]), Path(sys.argv[2]), "
        "password=sys.argv[3], owner_username=sys.argv[4], origin=sys.argv[5])",
        str(config), str(storage), password, _OWNER, origin, cwd=runtime,
    )


@contextmanager
def _pilot_server(installed, runtime, config, cert, key, origin, stage, *, password):
    log_path = runtime / f"pilot-{stage}.log"
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [str(installed / "bin/python"), "-I", "-m", "apps.pilot.cli", "serve",
             "--config", str(config), "--certificate", str(cert), "--private-key", str(key)],
            cwd=runtime, env=environment, stdout=log, stderr=subprocess.STDOUT,
            text=True, start_new_session=True,
        )
    try:
        with httpx.Client(
            base_url=origin, verify=ssl.create_default_context(cafile=str(cert)),
            auth=(_OWNER, password), trust_env=False, timeout=2,
        ) as client:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                assert process.poll() is None, log_path.read_text()
                try:
                    response = client.get("/_stcore/health")
                    if response.status_code == 200 and response.text == "ok":
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.2)
            else:
                pytest.fail("protected pilot did not become healthy:\n" + log_path.read_text())
            yield client, log_path
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
        assert process.poll() is not None


def _assert_http_boundary(client, origin):
    for path in ("/", "/media/unknown.html", "/_stcore/download/unknown"):
        response = client.get(path, auth=None, headers={"X-Forwarded-User": _OWNER})
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"
    assert client.post(
        "/_stcore/upload_file/unknown/unknown", auth=None, headers={"Origin": origin},
    ).status_code == 401
    assert client.get("/", auth=(_OWNER, "CONSTRUCTED-wrong-password")).status_code == 401
    assert client.get("/", headers={"Origin": "https://other.invalid"}).status_code == 403


def _assert_retired_credential(browser, origin):
    # The fixture certificate is isolated from the host trust store.
    context = browser.new_context(ignore_https_errors=True, http_credentials={
        "username": _OWNER, "password": _PASSWORD, "origin": origin, "send": "always",
    })
    try:
        response = context.request.get(f"{origin}/_stcore/health", max_redirects=0)
        assert response.status == 401
        assert response.headers["cache-control"] == "no-store"
    finally:
        context.close()


def _comparison(page, panel, inputs, destination):
    def uploader(label):
        return panel.get_by_test_id("stFileUploader").filter(
            has=page.get_by_text(label, exact=True),
        ).locator("input[type=file]")

    _run_and_wait_for_streamlit_rerun(page, lambda: uploader(
        "CI status manifest",
    ).set_input_files(inputs / "B-targeted-scopeproof-manifest.json"))
    _run_and_wait_for_streamlit_rerun(page, lambda: panel.get_by_text(
        "Compare with a previous CI manifest", exact=True,
    ).click())
    _run_and_wait_for_streamlit_rerun(page, lambda: uploader(
        "Previous CI status manifest",
    ).set_input_files(inputs / "B-scopeproof-manifest.json"))
    media_requests = []

    def capture(request):
        if urlsplit(request.url).path.startswith(("/media/", "/_stcore/download/")):
            media_requests.append(request.url)

    page.on("request", capture)
    try:
        result = _download_with_retry(page, button_name="Download CI comparison")
        result.save_as(destination)
    finally:
        page.remove_listener("request", capture)
    return result.url if result.url.startswith("https:") else media_requests[-1]


def _resume_comparison(page, panel, saved_comparison, destination):
    expect(panel.get_by_role(
        "button", name="Download CI comparison", exact=True,
    )).to_have_count(0)
    _run_and_wait_for_streamlit_rerun(page, lambda: panel.get_by_text(
        "Resume from a saved CI comparison file", exact=True,
    ).click())
    uploader = panel.get_by_test_id("stFileUploader").filter(
        has=page.get_by_text("Saved CI comparison file", exact=True),
    ).locator("input[type=file]")
    _run_and_wait_for_streamlit_rerun(page, lambda: uploader.set_input_files(saved_comparison))
    result = _download_with_retry(page, button_name="Download CI comparison")
    result.save_as(destination)


def _read_offline(browser, destination, review, inputs, requests, *, legacy_report):
    recipient = browser.new_context(offline=True)
    try:
        report = recipient.new_page()
        report.on("request", lambda request: requests.append(request.url)
                  if request.url.startswith(("http:", "https:")) else None)
        report.goto(destination.as_uri(), wait_until="load")
        if sha256(destination.read_bytes()).hexdigest() == _SUMMARY_REPORT_SHA256:
            expect(report.get_by_text("Outcome changes 1", exact=False)).to_be_visible()
            report.get_by_text("Review identity and input fingerprints", exact=True).click()
        for value in [review["head_sha"], *[
            sha256((inputs / name).read_bytes()).hexdigest() for name in (
                "B-scopeproof-manifest.json", "B-targeted-scopeproof-manifest.json",
            )
        ]]:
            expect(report.get_by_text(value, exact=True).first).to_be_visible()
        for text in (
            "Recorded review status (unchanged): Action required.",
            "Recorded final acceptance (unchanged): No.",
            "Test rows with changed status, mapping or cited context: 1.",
        ):
            expect(report.get_by_text(text, exact=True)).to_be_visible()
        revision = report.get_by_text("Confirmed criteria revision", exact=True)
        if legacy_report:
            expect(revision).to_have_count(0)
        else:
            expect(revision.locator("xpath=following-sibling::dd[1]")).to_have_text("1")
        access = report.locator('tr[data-test-id="row_entitlement"]')
        expect(access.get_by_role("cell", name="Explicitly skipped", exact=False)).to_have_count(1)
        expect(access.get_by_role("cell", name="Failed", exact=False)).to_have_count(1)
        expect(access.get_by_role("link", name="B-targeted", exact=True)).to_have_count(1)
    finally:
        recipient.close()


@pytest.mark.skipif(
    shutil.which("openssl") is None, reason="requires local OpenSSL test certificate",
)
def test_installed_pilot_tls_auth_download_restart_and_recovery(tmp_path, pilot_install):
    # The installed-wheel fixture verifies the requested hash when staging a wheel.
    wheel_digest = os.getenv(WHEEL_SHA_ENV)
    legacy_report = wheel_digest == LEGACY_WHEEL_SHA256
    if wheel_digest in (
        LEGACY_WHEEL_SHA256, REVISION_WHEEL_SHA256, PREVIOUS_WHEEL_SHA256, CURRENT_WHEEL_SHA256,
    ):
        expected_report_sha = report_digest_for_wheel(wheel_digest)
    else:
        expected_report_sha = _SUMMARY_REPORT_SHA256
    runtime = tmp_path / "pilot-runtime"
    runtime.mkdir(mode=0o700)
    packet = runtime / "walkthrough"
    with ZipFile(REPOSITORY_ROOT / (
        "docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip"
    )) as archive:
        originals = {name: archive.read(name) for name in archive.namelist()}
        assert len(originals) == 14
        archive.extractall(packet)
    inputs = packet / "inputs"
    state = json.loads(originals["inputs/B-review.json"])["state"]
    review = state["review"]
    storage, restored = runtime / "reviews", runtime / "recovered-reviews"
    config, recovered_config = runtime / "owner.json", runtime / "owner-recovered.json"
    rotated_config = runtime / "owner-rotated.json"
    cert, key = runtime / "cert.pem", runtime / "key.pem"
    origin = f"https://localhost:{_available_port()}"
    _run(
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
        "-out", str(cert), "-keyout", str(key), cwd=runtime,
    )
    key.chmod(0o600)
    _initialize(pilot_install, config, storage, origin, runtime, password=_PASSWORD)
    _run(
        str(pilot_install / "bin/scopeproof"), "import-review", "--input",
        str(inputs / "B-review.json"), "--storage-dir", str(storage), cwd=runtime,
    )
    external_requests, report_requests = [], []
    diagnostics = Path(os.environ.get(
        "SCOPEPROOF_BROWSER_DIAGNOSTIC_DIR", str(tmp_path / "diagnostics"),
    )) / "pilot"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            saved_comparison = runtime / "saved-ci-comparison.json"
            for stage, active_config, active_storage, password in (
                ("initial", config, storage, _PASSWORD),
                ("restart", rotated_config, storage, _ROTATED_PASSWORD),
                ("recovered", recovered_config, restored, _ROTATED_PASSWORD),
            ):
                if stage == "restart":
                    _initialize(
                        pilot_install, active_config, active_storage, origin, runtime,
                        password=password,
                    )
                if stage == "recovered":
                    backup = runtime / "reviews-backup.json"
                    command = [str(pilot_install / "bin/python"), "-I", "-m", "apps.pilot.cli"]
                    _run(*command, "backup", "--config", str(rotated_config),
                         "--output", str(backup), cwd=runtime)
                    _run(*command, "restore", "--backup", str(backup),
                         "--destination", str(restored), cwd=runtime)
                    _initialize(
                        pilot_install, active_config, active_storage, origin, runtime,
                        password=password,
                    )
                record = active_storage / f'{review["review_id"]}.json'
                with _pilot_server(
                    pilot_install, runtime, active_config, cert, key, origin, stage,
                    password=password,
                ) as (client, log_path):
                    _assert_http_boundary(client, origin)
                    if stage == "restart":
                        _assert_retired_credential(browser, origin)
                    # Only this local fixture certificate bypasses browser CA trust checks.
                    context = browser.new_context(
                        ignore_https_errors=True, http_credentials={
                            "username": _OWNER, "password": password, "origin": origin,
                        },
                    )
                    context.route("**/*", lambda route: _route_loopback_only(
                        route, external_requests,
                    ))
                    try:
                        page = context.new_page()
                        with _capture_browser_failure(page, diagnostics / stage, log_path):
                            page.goto(origin, wait_until="domcontentloaded")
                            panel = _open_build(page, record, review["head_sha"])
                            destination = runtime / f"comparison-{stage}.html"
                            if stage == "restart":
                                _resume_comparison(page, panel, saved_comparison, destination)
                            else:
                                download_url = _comparison(page, panel, inputs, destination)
                                assert download_url.startswith(origin + "/")
                                assert client.get(download_url, auth=None).status_code == 401
                            if stage == "initial":
                                exported = _download_with_retry(
                                    page, button_name="Download CI comparison file",
                                )
                                exported.save_as(saved_comparison)
                            assert (
                                sha256(destination.read_bytes()).hexdigest() == expected_report_sha
                            )
                            _read_offline(
                                browser, destination, review, inputs, report_requests,
                                legacy_report=legacy_report,
                            )
                            assert _download_review_state(page) == state
                    finally:
                        context.close()
                assert record.read_bytes() == originals["inputs/B-review.json"]
        finally:
            browser.close()
    assert {name: (packet / name).read_bytes() for name in originals} == originals
    assert external_requests == report_requests == []
