# Installed pilot browser verification attempt — 2026-12-02

Status: **blocked by infrastructure; browser verification remains pending**.

Subsequent result: after the recorded configuration fix, the
[normal-Terminal browser gate passed](2026-12-02-pilot-browser-passed.md).
The failures and follow-up below are historical results from the earlier attempts.

The authorized goal was to run the installed pilot's real HTTPS browser journey
using the unchanged constructed Build B packet. The execution environment was
not socket-capable. No product defect was reproduced and no implementation,
engine, evidence rule, fixture or test was changed.

## Candidate and environment

| Item | Observed value |
| --- | --- |
| Candidate | `afaf9a64951ab75bc11b8dcc36636577fd26465f` |
| Branch | `codex/single-owner-pilot` |
| Working tree before attempt | Clean |
| Platform | macOS / Darwin arm64 |
| Python | 3.12.0 |
| pytest | 9.1.1 |
| Playwright | 1.62.0 |
| Streamlit | 1.66.1 |

## Exact test attempt

From the candidate checkout, using the existing workspace Python environment
(local paths abbreviated in the command and diagnostic below):

```sh
"$WORKSPACE_VENV/bin/python" -m pytest -q -m browser tests/browser/test_pilot.py
```

Result: **exit 1; 1 error in 0.48s**, at fixture setup for
`test_installed_pilot_tls_auth_download_restart_and_recovery`.
The fixture selected `uv build --wheel --out-dir <temporary distribution directory>`.
That child command exited 2 before building the wheel:

```text
error: Failed to initialize cache at `<home>/.cache/uv`
  Caused by: failed to open file `<home>/.cache/uv/sdists-v9/.git`: Operation not permitted (os error 1)
```

This was a setup error, not a passing test, an intentional skip, or a reproduced
TLS/browser product failure. The fixture did not reach dependency installation,
pilot startup, browser launch, upload/download, restart or backup recovery.

## Independent socket prerequisite check

The same Python environment attempted a temporary loopback listener:

```python
import socket

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
```

Result: **exit 1**, with:

```text
Loopback bind blocked: PermissionError: [Errno 1] Operation not permitted
```

A writable build cache alone would not unblock this environment's real TLS
server. No permission escalation, alternative public listener or deployment was
attempted. A separate socket-capable machine was not used.

## Evidence boundary and next action

The earlier 511 focused source/regression passes and 229 installed-wheel pilot
passes remain historical local evidence, described in the
[pilot runbook](../pilot/single-owner.md#local-implementation-verification--2026-11-30).
They are not a substitute for this pending browser result. No new claims about
protected browser uploads/downloads, saved-byte preservation, acceptance status,
TLS transport, restart or recovery follow from the failed setup attempt.

Rerun the same pytest command on a machine that permits loopback listeners, has
writable build/cache directories, can install the pinned pilot/browser
dependencies, and has Playwright Chromium available. Record the candidate,
command, counts and any reproduced failure. Fix only a reproduced product or
test blocker, then rerun the affected gate.

As currently written, a successful gate checks protected native uploads and
downloads, the exact frozen comparison and saved bytes on initial startup and
after backup restoration, plus saved-review reopening/export after a process
restart. It does not regenerate the comparison during the restart-only stage.
Its isolated browser context bypasses trust validation for a constructed
self-signed certificate, while HTTPX explicitly trusts that certificate. Even
a future pass would not establish operator browser certificate trust or public
hosting readiness.

Deployment, releases, outreach, multiuser access, private repositories and
billing remain outside this verification work.

## Documentation checks

After recording the blocked attempt,
`python -m pytest -q tests/test_repository_contracts.py tests/test_ci_walkthrough.py`
passed **162 tests**, with **1 opt-in browser check skipped**, in 4.48s. The
record and runbook links/anchors resolved, and `git diff --check` passed.
Production code, tests, dependency metadata and constructed packet files have
no changes. These documentation checks do not close the pending pilot browser gate.

## Follow-up: cache resolution and local Terminal runner

The build-cache failure was isolated from the socket restriction. With
`UV_CACHE_DIR` directed to a new writable temporary directory and `PYTHONPATH`
pointing to the already cached Hatchling/build dependencies, this command
completed with **exit 0** and produced the development wheel:

```sh
uv build --offline --no-build-isolation --wheel --out-dir <temporary distribution directory>
```

This confirms the cache permission failure can be resolved without changing
product code or the protected global cache. It reused local build dependencies;
it does not establish fresh dependency installation or browser execution.
All 118 packaged Python files matched source, and the wheel SHA-256 matched
the earlier verified build:
`334aaaab399516363c870668e16f3e9d861f15b436a3fa1a05b1dcc26af369f8`.

The prepared [local runner](../../scripts/verify_pilot_browser.sh) is invoked
from a normal, socket-capable POSIX Terminal at the checkout root:

```sh
bash scripts/verify_pilot_browser.sh
```

It checks Python/OpenSSL/socket prerequisites first, uses a private temporary
venv and writable pip/uv caches, installs the pilot/development dependencies and
Chromium, then runs the browser gate with a JUnit report. Its fresh venv has pip,
so the nested wheel fixture avoids the original default `uv` cache. Dependency
resolution follows `pyproject.toml` constraints rather than `uv.lock`.

The runner preserves failure exit status and retains its log, XML report (when
pytest runs) and browser diagnostics in the printed run directory. It requires
the named pilot test to pass without skipping; pytest's exit zero alone is not
treated as sufficient evidence.

Local runner verification: `bash -n scripts/verify_pilot_browser.sh` passed.
Executing it here returned **exit 1** at the socket prerequisite with
`[Errno 1] Operation not permitted`, before creating the venv or installing
dependencies. The log retained that exact result. The ordinary-pipe logging
path avoids a shell process-substitution dependency on `/dev/fd` access.

The documentation regression command passed **162 tests**, with **1 opt-in
browser check skipped**, in 4.91s. The remaining action still requires a normal
Terminal or separately authorized socket-capable machine. No sandbox permission
bypass, deployment, release or outreach was attempted; the pilot browser gate
remains pending.
