#!/bin/bash
# Run from a normal POSIX Terminal; this does not deploy or start a public listener.
set -euo pipefail

pilot_repository=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
pilot_python=${SCOPEPROOF_VERIFY_PYTHON:-python3}
pilot_run=$(mktemp -d "${TMPDIR:-/tmp}/scopeproof-pilot-browser.XXXXXX")
chmod 700 "$pilot_run"
(
trap 'pilot_status=$?; printf "\nVerification exit: %s\nLog: %s\n" "$pilot_status" "$pilot_run/run.log"; exit "$pilot_status"' EXIT

cd "$pilot_repository"
printf 'Checkout: %s\nRun directory: %s\n' "$pilot_repository" "$pilot_run"
git rev-parse HEAD
git status --short

# Fail before installing anything if this session cannot host the local TLS server.
"$pilot_python" - <<'PY'
import os
import shutil
import socket
import subprocess
import sys

if os.name != "posix" or sys.version_info < (3, 11):
    raise SystemExit("Requires a POSIX host and Python 3.11 or newer.")
openssl = shutil.which("openssl")
if openssl is None:
    raise SystemExit("Requires OpenSSL with req -addext support.")
help_result = subprocess.run([openssl, "req", "-help"], capture_output=True, text=True)
if "-addext" not in help_result.stdout + help_result.stderr:
    raise SystemExit("This OpenSSL lacks req -addext support for the fixture certificate.")
try:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
except OSError as exc:
    raise SystemExit(
        f"Loopback socket prerequisite failed: {exc}\n"
        "Run this command from a normal local Terminal or an authorized socket-capable host."
    ) from None
print("Prerequisites passed: POSIX, Python >=3.11, OpenSSL and loopback binding.")
PY

export UV_CACHE_DIR="$pilot_run/uv-cache"
export PIP_CACHE_DIR="$pilot_run/pip-cache"
export PLAYWRIGHT_BROWSERS_PATH="$pilot_run/browsers"
export SCOPEPROOF_BROWSER_DIAGNOSTIC_DIR="$pilot_run/diagnostics"
printf 'Preparing isolated environment; resolving dependencies from pyproject.toml.\n'
"$pilot_python" -m venv "$pilot_run/venv"
"$pilot_run/venv/bin/python" -m pip install "${pilot_repository}[pilot,dev]"
"$pilot_run/venv/bin/python" -m playwright install chromium
"$pilot_run/venv/bin/python" -m pytest -q -m browser tests/browser/test_pilot.py \
    --junitxml="$pilot_run/results.xml"

# pytest can return zero for an all-skipped run; that does not complete this gate.
"$pilot_run/venv/bin/python" - "$pilot_run/results.xml" <<'PY'
import sys
import xml.etree.ElementTree as ET

cases = list(ET.parse(sys.argv[1]).getroot().iter("testcase"))
expected = "test_installed_pilot_tls_auth_download_restart_and_recovery"
if len(cases) != 1 or cases[0].get("name") != expected or any(
    cases[0].find(tag) is not None for tag in ("skipped", "failure", "error")
):
    raise SystemExit("Pilot browser gate incomplete: expected one passing test with no skip.")
print("Pilot browser gate passed: 1 test, no failures, errors or skips.")
PY
) 2>&1 | tee "$pilot_run/run.log"
