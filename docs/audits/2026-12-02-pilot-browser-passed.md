# Protected pilot installed-browser verification — 2026-12-02

Status: **passed; bounded pilot implementation and verification complete**.
Pause feature work. Deployment, releases and outreach remain out of scope.

## Exact candidate and retained result

The owner ran the prepared helper from a normal, socket-capable macOS Terminal.
The retained log identifies the clean candidate checkout:
`5d5c6dfa90db9d9b97af822f2b8beaddbdcbef43` on
`codex/single-owner-pilot`. The application version is `0.2.10.dev0`.

```sh
bash scripts/verify_pilot_browser.sh
```

The helper created a private environment and writable caches, installed
dependencies under `pyproject.toml` constraints and Playwright Chromium, built
and installed the development wheel, and ran:

```sh
python -m pytest -q -m browser tests/browser/test_pilot.py --junitxml=<private run directory>/results.xml
```

Result: **1 passed in 58.85s; verification exit 0**. The helper's independent
JUnit check also passed: one named test, no failures, errors or skips.
This was fresh dependency installation, not a lockfile-bound install.

The original artifacts were read and their consistency checked after the owner
supplied the Terminal result. They are temporary local files, so their relevant
result is retained here rather than relying on their continued existence.

| Evidence | Value |
| --- | --- |
| Run directory name | `scopeproof-pilot-browser.20kuVy` |
| Test | `tests.browser.test_pilot.test_installed_pilot_tls_auth_download_restart_and_recovery` |
| JUnit start timestamp | `2026-12-02T15:25:07.788454-05:00` (Toronto) |
| JUnit counts | tests 1; failures 0; errors 0; skipped 0 |
| JUnit suite duration | 58.610s; pytest's console summary reports 58.85s |
| Original `run.log` SHA-256 | `0c97d441f4c325b63efd5f058aac5a72a282311413ae0abda48a065bc8f03f23` |
| Original `results.xml` SHA-256 | `6c02e61aca6460fd49f5dfaaeb09bccd39d9d6f9992eee2c855ec55649deb7a0` |
| Runner-installed development wheel SHA-256 | `805b4f7cad104bb05f31de5887970c88dcbbf51d01ec9a1a76aa6676e98d02c6` |
| Relevant pinned transport/browser packages | Streamlit 1.66.1; Starlette 1.3.1; Uvicorn 0.51.0; Playwright 1.62.0 |

The tested function's retained JUnit case has no `skipped`, `failure` or `error`
child. The log contains both `Pilot browser gate passed: 1 test, no failures,
errors or skips.` and `Verification exit: 0`.

## What passed

| Boundary or journey | Passing assertions |
| --- | --- |
| Actual TLS/native server | Installed CLI started the real loopback HTTPS server in initial, restarted and recovered processes. HTTPX trusted the fixture certificate. Chromium rendered the actual workbench. |
| Protected access | Anonymous/wrong-credential requests were denied; a foreign Origin was rejected. Anonymous access to the actual comparison URL was denied. |
| Review-to-report journey | Reopened the original Build B record, uploaded its targeted and previous CI manifests, downloaded the comparison and inspected it offline. |
| Exact report and acceptance | The report matched SHA-256 `94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a`. Its reviewed commit, both input digests, changed entitlement result/citation and **Action required / No** remained correct. |
| Restart | A fresh server process reopened and exported the same saved review state. The restart-only stage does not regenerate the comparison. |
| Backup recovery | Installed CLI backup/restore into a new store, fresh configuration/startup, reopening and regenerated comparison all passed. |
| Byte preservation | Saved B record bytes remained identical in each stage; all 14 original packet files retained their exact bytes. |
| External-request boundary | Both browser request collections were empty. The unchanged zero-external-request assertion passed, closing the earlier metrics-configuration failure. |

The [native configuration fix](2026-12-02-pilot-native-configuration.md) explains
the reproduced metrics defect and its regression. The
[earlier setup record](2026-12-02-pilot-browser-verification.md) preserves the
sandbox failures. Those failures are historical results; this corrected
normal-Terminal run closes the bounded installed-browser gate.

## Limits and remaining operating work

This is a constructed, single-owner, local loopback HTTPS rehearsal. Chromium
bypasses certificate trust checks only for the isolated fixture certificate;
HTTPX explicitly trusts it. It does not prove operator browser trust, remote
ingress, durability of a future host volume, off-host backup recovery,
independent usefulness or a public deployment.

Installation, trusted certificate setup, browser-cached Basic credentials,
credential rotation, backup management and re-uploading session CI context
after restart remain operator-led usability gaps. The
[pilot runbook](../pilot/single-owner.md) records them and the operating steps.

No production code or constructed inputs changed when recording this pass.
The existing evidence engine and acceptance safeguards remain unchanged. Keep
multiuser access, private repositories, billing, outreach, releases and
deployment separately gated; do not turn this pass into a new feature queue.

Documentation-only closure checks passed: **162 tests passed, 1 opt-in browser
check skipped in 4.53s** for repository contracts and the CI walkthrough.
Record/runbook links and anchors resolved, and `git diff --check` passed.
Production code, tests, runner, dependencies and packet files had no changes.
