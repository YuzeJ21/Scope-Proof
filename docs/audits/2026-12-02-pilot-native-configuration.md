# Pilot native configuration fix — 2026-12-02

Status: **confirmed configuration defect fixed; corrected browser rerun pending**.

Subsequent result: the corrected candidate's
[normal-Terminal browser rerun passed](2026-12-02-pilot-browser-passed.md).
The observations below retain the state and results at the time of the fix.

## Actual installed-browser result

The owner ran `bash scripts/verify_pilot_browser.sh` from a normal macOS
Terminal against `6c18f452b254c7b436c6e478bba7c1d8ddbd2038`. The supplied
output and retained `scopeproof-pilot-browser.KCOhva/run.log` agree:
**exit 1; 1 failed in 65.11s**. Dependency installation, Chromium installation
and socket/TLS startup succeeded. This is a real browser failure, distinct from
the earlier sandbox setup errors.

The test reached its final external-request assertion after all preceding
journey assertions completed:

| Check | Observed result on the pre-fix candidate |
| --- | --- |
| Protected HTTP boundary | Anonymous/wrong-credential requests and foreign Origin requests were refused. The known comparison download URL required authentication. |
| Initial comparison | Actual browser uploads/download produced the exact frozen Build B HTML; offline inspection found the expected commit, manifest digests, changed entitlement row and recorded **Action required / No**. |
| Restart | A fresh server process reopened and exported the same saved review state. This stage does not regenerate the comparison. |
| Backup recovery | Installed CLI backup/restore, fresh startup, reopening and regenerated comparison checks completed. |
| Saved bytes | Each stage preserved the original B record; all 14 packet files retained their exact bytes. |
| No external requests | Failed: three attempted requests to `https://data.streamlit.io/metrics.json`, one per browser stage. The loopback-only route guard blocked them. |

The whole browser gate did **not** pass. Passing journey assertions do not
override its failing external-request boundary.

## Reproduced cause and scoped correction

In the pinned Streamlit 1.66.1, ordinary `STREAMLIT_*` environment options are
consumed by the Click CLI. Native `st.App` construction bypasses that layer;
direct configuration loading only reads sensitive environment options. Thus
setting `STREAMLIT_BROWSER_GATHER_USAGE_STATS=false` in the pilot process did
not disable the actual browser-session option. The bundled frontend fetches the
metrics configuration when its native `NewSession` permits usage statistics.

The native transport regression now requests a real WebSocket `NewSession`
and checks `config.gather_usage_stats is False`. Before the production change,
it reproduced the defect: **1 failed in 1.14s**, with
`Pilot must disable usage statistics in the native browser session`.

`apps/pilot/server.py` now constructs the packaged `st.App` to establish its
script path, then applies typed settings through Streamlit's
`bootstrap.load_config_options`, the same loader used by `App.run`. This runs
before lazy native route/runtime construction. The already intended telemetry,
CORS/XSRF, static-serving, 68 MiB upload/message limits, TLS cookie configuration,
file-watcher and client-error settings are explicitly loaded. Ineffective
environment-only Streamlit settings were removed.

The regression also checks those effective settings in the initial and restart
processes. Existing authentication, TLS listener, storage guards, evidence
engine, acceptance rules and constructed inputs are unchanged. The browser
test's zero-external-request assertion remains unchanged; no request allowlist
or telemetry exemption was added.

## Verification after the fix

| Verification | Exact result |
| --- | --- |
| Native WebSocket/HTTP transport regression | `python -m pytest -q tests/pilot/test_transport.py`: **1 passed in 3.20s**. Includes false usage-statistics configuration in the real native session, authentication/XSRF denials, exact upload/download bytes and fresh-process reopening. |
| Focused source/regression suite | **511 passed, 2 skipped, 1 warning in 68.29s**, using the full focused command in the [pilot runbook](../pilot/single-owner.md#local-implementation-verification--2026-11-30). The opt-in browser tests were skipped in this sandbox suite. |
| Installed development wheel | **229 passed, 1 warning in 12.53s** against installed product modules outside the checkout, using existing third-party dependencies. All 118 packaged Python files matched source. |
| Static checks | Repository Ruff and `git diff --check` passed. |
| Final documentation checks | **162 passed, 1 skipped in 4.38s** for repository contracts and the CI walkthrough; new audit/runbook links and anchors resolved. |

The first installed-wheel recheck stopped during collection because the
verification-only copied harness lacked a top-level test helper. Refreshing the
copied helpers from the checkout resolved collection; no product change was
made for that harness issue. The final 229-test result above used the rebuilt
wheel, updated transport regression and complete helper set.

The corrected wheel is `scopeproof-0.2.10.dev0-py3-none-any.whl`, SHA-256
`805b4f7cad104bb05f31de5887970c88dcbbf51d01ec9a1a76aa6676e98d02c6`.
It was built offline using cached build dependencies. It is a development
artifact, not a release or a fresh dependency-resolution result.

## Remaining gate

Run the same helper from a normal, socket-capable Terminal at the checkout root:

```sh
bash scripts/verify_pilot_browser.sh
```

It rebuilds the installed candidate and retains the actual log/JUnit/diagnostic
results. The corrected candidate has not yet completed this real browser gate;
the native regression is evidence for the configuration fix, not a substitute
for the full TLS/browser rerun. The fixture certificate also does not establish
operator browser trust or public hosting readiness.

No deployment, release, outreach, new engine feature or acceptance-policy change
was performed.
