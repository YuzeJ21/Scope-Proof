# Protected single-owner pilot

This development pilot prepares one owner-controlled workbench around the
existing review engine. It is not deployed, an external beta, or part of the
published v0.2.9 package. Install the development source or a newly built
development wheel with the `pilot` extra.

The pilot has one credential, one explicit review directory, and one HTTPS
origin. HTTP Basic authentication wraps every HTTP and WebSocket route,
including uploads, media, downloads and health checks. Credentials are checked
before a request reaches Streamlit. The listener binds only to `127.0.0.1`;
there is no second unprotected workbench listener.

Authentication permits access to this instance. It does not authenticate the
reviewer names or runtime assertions inside saved reviews, change an acceptance
decision, or establish correctness. The existing evidence and gate rules remain
the authority for those records.

The [current-Mac operating plan](operating-plan.md) covers the next operating
decisions and the [completed offline recovery rehearsal](../audits/2026-12-04-pilot-operating-rehearsal.md).
No off-host backup destination is selected; trusted operator setup and physical
off-host recovery remain separate from the passing constructed browser test.

## Boundaries and prerequisites

- Use one owner on a POSIX host. The pilot checks owner-only filesystem modes.
- Use public-repository or constructed data. Private ingestion, multiple users,
  billing, outreach and deployment remain separately scoped decisions.
- Keep the review directory on an owner-controlled persistent filesystem with
  the storage operations required by the existing JSON store. An ephemeral
  container directory is not durable storage merely because it has a path.
- Supply a certificate and private key for the configured HTTPS hostname. The
  browser must trust that certificate. Certificate issuance, browser trust and
  network exposure are operator setup, not automatic pilot actions.
- The pilot pins Streamlit 1.66.1 because its ASGI application API is
  experimental. A dependency upgrade requires repeating the protected transport
  and review journey checks.

The default `scopeproof-web` command remains the local workbench. Use
`scopeproof-pilot serve` for this protected boundary. Starting `scopeproof-web`
against the same data would not add the pilot's authentication gate.

## Prepare a private store

From the development repository with an isolated Python environment active,
install the optional pilot dependencies.

```sh
python -m pip install '.[pilot]'
```

Choose a persistent location outside the checkout and keep it under the owner's
control. The example below uses the owner's home directory. The configuration,
TLS material and backups are outside the review directory.

```sh
umask 077
PILOT_ROOT="$HOME/ScopeProofPilot"
mkdir -p "$PILOT_ROOT/reviews" "$PILOT_ROOT/tls" "$PILOT_ROOT/backups"
chmod 700 "$PILOT_ROOT" "$PILOT_ROOT/reviews" "$PILOT_ROOT/tls" "$PILOT_ROOT/backups"
scopeproof-pilot init --config "$PILOT_ROOT/owner.json" --storage-dir "$PILOT_ROOT/reviews" --owner owner --origin https://localhost:8443
```

`init` prompts twice without echoing the password. Choose a unique password of
20–256 characters, without control characters. The command accepts no password
argument or password environment variable. It writes a private configuration
containing an scrypt verifier and salt, never the plaintext password. Existing
configuration files are refused rather than overwritten.

The configuration is mode `0600`; the review directory is mode `0700`. A
validated store marker binds the directory to its storage identity and owner.
Loading a missing or mismatched store fails instead of silently creating an
empty replacement. This detects a wrong or missing directory; restart and
restore tests are still needed to establish the chosen filesystem's durability.

## Prepare TLS and check the configuration

Place the certificate at `$PILOT_ROOT/tls/cert.pem` and its matching private key
at `$PILOT_ROOT/tls/key.pem`. Keep the private key owner-only. Its hostname must
match `localhost` for the example origin. Use the appropriate trusted certificate
and hostname if the separately approved operating setup changes the origin.
Do not bypass browser certificate warnings to count a verification as passed.

```sh
chmod 600 "$PILOT_ROOT/tls/key.pem"
scopeproof-pilot check --config "$PILOT_ROOT/owner.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
```

`check` validates private configuration, store identity and TLS file/key pairing
without opening a listener. It does not prove browser trust, connectivity or a
successful hosted journey. The TLS files must be outside review storage.

## Rehearse the complete review-to-report journey

Use the unchanged constructed Build B packet. It supplies already confirmed
criteria and a complete saved review, so the rehearsal needs no GitHub request
or target-repository execution. All actors, results and run URLs are constructed.
The packet is described in the [evaluation guide](../evaluation-guide.md#continue-the-walkthrough-with-v029).

With the pilot stopped, extract a fresh copy and import its original B record.
Run the extraction command from the repository root.

```sh
python -m zipfile -e docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip "$PILOT_ROOT/walkthrough"
scopeproof import-review --input "$PILOT_ROOT/walkthrough/inputs/B-review.json" --storage-dir "$PILOT_ROOT/reviews"
scopeproof-pilot serve --config "$PILOT_ROOT/owner.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
```

The import refuses an existing record with the same ID. Stop the pilot before
using ordinary CLI commands to import or otherwise maintain its store. The
pilot's own maintenance commands enforce its process lock; the existing local
CLI remains a separate operator interface.

Open `https://localhost:8443` in a browser and supply username `owner` and the
password through the browser's authentication prompt.

1. Open **Resume a saved review** and reopen
   `c643e15d-4fce-45f6-975d-eff780a093d9`.
2. Inspect the confirmed criteria, evidence gaps and saved decisions. The
   reviewed commit must be `aac2fb06cb315a392e91e432f3d862607c7e9856`.
3. Expand **CI status by criterion** and upload
   `inputs/B-targeted-scopeproof-manifest.json` from the extracted packet as
   **CI status manifest**.
4. Select **Compare with a previous CI manifest**, then upload
   `inputs/B-scopeproof-manifest.json` as **Previous CI status manifest**.
5. Download **CI comparison** and open the resulting HTML offline.
6. Check the three effective results and their supplying run references below.
   The saved acceptance record must remain **Action required**, with final
   acceptance **No**. Inspect the filter and row-access failures next.

| Expected test | Previous result | Current result | Current supplying run |
| --- | --- | --- | --- |
| `category_filter` | Failed | Failed | B |
| `csv_header` | Passed | Passed | B |
| `row_entitlement` | Explicitly skipped | Failed | B-targeted |

The report must identify one changed test row, the reviewed commit and both
supplied manifest digests. The run URLs are illustrative. Use `inputs/B-ci.json`
and `inputs/B-targeted-ci.json` to inspect the actual fixture assertions.

The imported B record's SHA-256 is
`5fa494a541cf9667be904f0d60fc0b793f48a1502f179c1e919b8d1b7b2f9185`.
The upload and export steps must preserve those saved bytes. CI uploads are
session inputs; they do not rewrite the saved acceptance record.

## Restart and reopen

Stop the foreground server with `Ctrl+C`, then repeat the same `serve` command
with the same configuration and review directory. Reopen the B review and
confirm its ID, reviewed commit, saved decisions and record hash. Before stopping,
use **Download CI comparison file** to retain the original manifest pair in a
local JSON file. After reopening the review, select **Resume from a saved CI
comparison file** and upload that file. ScopeProof checks the review identity,
commit, confirmed criteria and both input digests before showing the comparison.
The pinned owner installer supports the saved-pair flow. Uploading the two
original manifests also recreates the comparison. The pair contains externally
supplied CI context. The reopened review retains its recorded decisions and
acceptance.

Only one pilot process or pilot maintenance command may own the store at a
time. Another launch and offline backup are refused while the server holds its
process lock. A missing volume or changed store marker is a startup error.
The running pilot also binds the directory's filesystem identity. A lost or
replaced volume blocks new reads/writes, returns a generic HTTP 503, and closes
active WebSockets with code 1008 rather than creating a replacement directory.

## Back up and restore

Stop the pilot before backup. Choose a new output file outside review storage.

```sh
scopeproof-pilot backup --config "$PILOT_ROOT/owner.json" --output "$PILOT_ROOT/backups/reviews-001.json"
```

The bounded, validated backup copies saved review records with their exact
original bytes and content hashes. It includes saved excerpts and reviewer
notes without redacting user-entered content. It excludes the pilot configuration,
password verifier, environment,
TLS files and other non-record files. Unsaved session work and separately
downloaded reports are not in the backup.

The current limits are 100 records, 64 MiB of original record data and 96 MiB of
backup JSON. Backups are plaintext and unsigned. Protect both the local archive
and any owner-controlled off-host copy; a content hash is not an authenticity
certificate. Keep credential and TLS recovery material in the owner's separate
secret-management process.

Restore only into a new directory. Do not create the destination first.

```sh
scopeproof-pilot restore --backup "$PILOT_ROOT/backups/reviews-001.json" --destination "$PILOT_ROOT/recovered-reviews"
scopeproof-pilot init --config "$PILOT_ROOT/owner-recovered.json" --storage-dir "$PILOT_ROOT/recovered-reviews" --owner owner --origin https://localhost:8443
scopeproof-pilot check --config "$PILOT_ROOT/owner-recovered.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
scopeproof-pilot serve --config "$PILOT_ROOT/owner-recovered.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
```

The restore validates the full archive before publishing a staged store and
refuses an existing destination, including an empty one. It preserves the
original saved-record bytes, history and acceptance assertions. A hard process
interruption before publication can leave a sibling staging directory, but the
destination is not a partially published store. Do not launch against staging
content.

Reopen B from the recovered store and repeat the report checks. Compare the
saved record hash with the original. A successful restore command alone is not
the complete recovery rehearsal.

## Credential revocation and operating limits

The browser caches HTTP Basic credentials. There is no app-managed logout,
signup or account recovery flow. Each WebSocket connection is limited to at
most one hour; the browser can reconnect using cached credentials. This is not
a promise that browser authentication expires after one hour.

For credential rotation, stop the pilot, run `init` with a new configuration
filename and the same owner/store, then start the pilot with that new
configuration. Keep old configuration files private. Stop/restart terminates
existing sockets; a reconnect must authenticate against the new verifier.
Close the browser context when leaving a shared workstation.

`serve` accepts no public bind address, trusts no forwarded identity or scheme
headers, and disables access logging. Do not expose the underlying app through
an alternate listener. Any later remote ingress, TLS termination or public
deployment needs its own explicit setup and verification.

## Verification record and remaining usability gaps

Run the focused pilot checks and the existing CI comparison regressions from
the repository with development dependencies installed.

```sh
python -m pytest -q tests/pilot tests/apps/test_ci_status.py tests/apps/test_ci_comparison.py
```

Record separately what passed in memory, in AppTest, and in a real installed
browser. In-process ASGI checks can exercise authentication, protected routes
and upload/download handlers without TCP. AppTest can exercise the review and
deferred-export behavior. Neither establishes a completed TLS browser round
trip on an operating host.

### Local implementation verification — 2026-11-30

The focused source/regression command passed **511 tests**, with **2 opt-in
browser checks skipped**. Ruff and whitespace checks passed. The unchanged
dependency graph plus the pilot extra passed an offline `uv lock --check`.

```sh
python -m pytest -q tests/pilot tests/apps/test_web_launcher.py tests/apps/test_ci_status.py tests/apps/test_ci_comparison.py tests/apps/test_review_transfer.py tests/storage/test_review_transfer.py tests/test_repository_contracts.py tests/test_ci_walkthrough.py tests/test_build_identity.py tests/browser/test_pilot.py
```

| Layer | Observation |
| --- | --- |
| Owner boundary | TLS/origin/Host enforcement, malformed and wrong credentials, protected HTTP/WebSocket routes, credential-header removal, no-store responses, and bounded WebSocket lifetime passed. |
| Actual Streamlit transport in memory | A native authenticated WebSocket requested an upload URL. The native multipart handler accepted the exact B manifest and rejected an invalid XSRF token. The native media handler returned the resulting comparison only with owner credentials. Anonymous access to the known download URL was denied. This used ASGI HTTPS scopes and loaded a certificate/key pair, without a TLS network handshake. |
| Workbench journey | Explicit review inspection/import, reopening B, current/previous CI uploads, report generation, stale callback rejection, fresh-session reopening, backup/restore and recovered report replay passed in AppTest. The saved B bytes, all 14 packet files, effective results and **Action required / No** were preserved. |
| Active volume loss | Removed/tampered markers and missing/replaced directories blocked writes without recreating the lost store. HTTP and active WebSocket failure paths passed. |
| Installed package | All **229 pilot tests** passed with the development wheel installed outside the checkout. Product imports resolved beneath the new environment. Existing third-party dependencies were reused through a verification-only path; this was not fresh dependency resolution. |

The built development wheel is `scopeproof-0.2.10.dev0-py3-none-any.whl`, SHA-256
`334aaaab399516363c870668e16f3e9d861f15b436a3fa1a05b1dcc26af369f8`.
All 118 packaged Python files matched source, and the new console script and
pilot dependency metadata were present. These observations used local Python
3.12 on macOS; other pilot platforms/interpreters remain unverified here.

### Installed-browser verification — passed 2026-12-02

The normal-Terminal run against clean candidate
`5d5c6dfa90db9d9b97af822f2b8beaddbdcbef43` passed:
**1 passed in 58.85s; exit 0; no failures, errors or skips**. The retained log
and JUnit case agree. See the
[completed verification record](../audits/2026-12-02-pilot-browser-passed.md)
for the candidate, exact evidence and limits. The bounded pilot implementation
and verification stage is complete; pause feature work.

```sh
python -m pytest -q -m browser tests/browser/test_pilot.py
```

This opt-in test builds and installs the pilot extra, starts the actual TLS
entrypoint, and checks browser credential handling, protected upload/download,
offline comparison reading, restart and backup recovery. It uses an isolated
constructed credential and one-day localhost certificate. The HTTP client
explicitly trusts that fixture certificate; browser CA verification is bypassed
only inside that isolated test context, not in operator setup or production.

The sandbox's earlier attempt against `afaf9a6` returned
**1 setup error in 0.48s**: wheel building could not initialize the default
`uv` cache. An independent loopback-bind probe also returned `PermissionError:
[Errno 1] Operation not permitted`. That attempt did not run the browser journey
or reproduce a product defect. The
[dated attempt record](../audits/2026-12-02-pilot-browser-verification.md)
preserves the command, errors, evidence limits and rerun prerequisites.

To repeat the completed check, run this helper from a **normal local Terminal**
at the development checkout root:

```sh
bash scripts/verify_pilot_browser.sh
```

For a specific previously built wheel, supply its recorded SHA-256. The runner
checks and stages those bytes before loopback preflight, then installs the staged
wheel into the isolated test environments.

```sh
SCOPEPROOF_VERIFY_WHEEL=/absolute/path/to/scopeproof-0.2.10.dev0-py3-none-any.whl \
  SCOPEPROOF_VERIFY_WHEEL_SHA256=RECORDED_SHA256 \
  bash scripts/verify_pilot_browser.sh
```

It checks loopback binding before downloading dependencies, creates a private
temporary environment with writable caches, installs the pilot/development
dependencies and Chromium, and runs the same browser gate with a JUnit report.
The nested wheel fixture uses the new environment's pip, avoiding the blocked
default `uv` cache. Dependencies resolve under `pyproject.toml` constraints;
this is not a lockfile-bound install. Python 3.11+, OpenSSL with `req -addext`,
package/browser download access and a socket-capable POSIX session are required.
Set `SCOPEPROOF_VERIFY_PYTHON` to an explicit Python executable if needed.

The browser fixture rotates its constructed credential on restart, tests
rejection of the retired credential and reopens the saved review with the
replacement. Operator certificate trust and live rotation in the installed
owner environment are checked separately under the operating plan.

The [December 5 exact-wheel run](../audits/2026-12-05-owner-pilot-stage-rehearsal.md#exact-wheel-browser-pass)
passed the expanded journey and supplied the digest for the current installer pin.

The helper prints its private run directory and retains the log, JUnit report
(when pytest runs), browser diagnostics and temporary environment there. Its
exit status preserves setup/test failures, and an all-skipped test cannot count
as success. It does not deploy the pilot. The successful normal-Terminal run
performed fresh dependency installation and actual TLS/browser execution
outside the sandbox.

### First real browser result and native configuration fix — 2026-12-02

The owner's normal-Terminal run against `6c18f45` completed the protected
upload/download, Build B report, restart reopening, backup recovery and saved-byte
assertions. It then failed the final no-external-request check: three attempts
to fetch Streamlit's metrics configuration were blocked by the test's route guard.
The overall result was **1 failed in 65.11s**, not a completed browser gate.

The pilot now applies its intended typed Streamlit settings using the native
configuration loader before runtime startup. Ordinary `STREAMLIT_*` variables
were not applied by the native ASGI entrypoint. The regression observes the
actual WebSocket session's disabled usage-statistics flag and effective pilot
settings. The no-external-request browser assertion is unchanged.

After the fix, 511 focused source/regression tests passed (2 opt-in browser
checks skipped), and all 229 pilot tests passed against the rebuilt installed
wheel with existing dependencies. The subsequent corrected browser run passed
the unchanged no-external-request assertion. The
[dated fix record](../audits/2026-12-02-pilot-native-configuration.md) contains
the reproduction, exact observations and corrected wheel digest.

The passing browser run verified protected uploads/downloads, the exact frozen
comparison and **Action required / No**, restart reopening/export, backup
recovery with comparison regeneration, unchanged saved B bytes and all 14
packet files, and zero attempted external requests. The restart-only stage does
not regenerate the comparison. The fixture certificate establishes local TLS
transport under the stated test trust setup; it does not establish operator
browser trust, remote ingress or durability of a future host volume. No public
deployment or independent-use evidence was created.

The remaining usability gaps are operator-led installation, certificate setup,
credential rotation, backup management, browser-cached Basic credentials and
retaining the local CI comparison file for explicit use after restart. The pilot does not add
multiuser isolation, authenticated acceptance actors, private repositories,
email, billing or external-use measurements. Those are separate decisions.
