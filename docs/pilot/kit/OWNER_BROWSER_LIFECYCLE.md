# Owner pilot browser lifecycle

Use this guide from the extracted kit alongside the [portable recovery instructions](README.md).
It covers the constructed Build B review on the approved owner Mac. Live trust,
credential rotation, and off-host recovery require separate observed results.

## Guided setup from this kit

In a normal Mac Terminal, verify this archive's contents and select a new
private installation directory. The guided helper creates the directory,
unpacks Build B, imports its saved review, and retains the fixture manifests
under `inputs/constructed-build-b/inputs/`. It prints the protected server
command for the browser checks. Use Python 3.11 or newer. If the default
Python is older, replace python3 in the PILOT_PYTHON assignment with a supported
interpreter such as python3.12.

```sh
cd -P .
shasum -a 256 -c SHA256SUMS.txt
PILOT_PYTHON=python3
"$PILOT_PYTHON" --version
PILOT_ROOT="$HOME/ScopeProofPilot"
"$PILOT_PYTHON" scripts/prepare_owner_pilot.py --preflight \
  --root "$PILOT_ROOT" \
  --wheel "$PWD/artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl" \
  --packet "$PWD/artifacts/constructed-ci-walkthrough.zip"
```

Use the owner-selected canonical absolute path if it differs from the default.
The first preflight reports a pending TLS method when none is supplied. Carry
the chosen TLS flags into a second preflight before running the matching setup
command below.

If the owner approves mkcert installation and the local certificate trust
change, run this setup command in the same Terminal.

```sh
"$PILOT_PYTHON" scripts/prepare_owner_pilot.py --root "$PILOT_ROOT" \
  --tls-method mkcert --approve-local-trust \
  --wheel "$PWD/artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl" \
  --packet "$PWD/artifacts/constructed-ci-walkthrough.zip"
```

For an existing owner-approved trusted localhost certificate, substitute the
real absolute certificate and private-key paths in this alternative command.

```sh
"$PILOT_PYTHON" scripts/prepare_owner_pilot.py --root "$PILOT_ROOT" \
  --tls-method provided \
  --certificate /absolute/path/to/localhost-cert.pem \
  --private-key /absolute/path/to/localhost-key.pem \
  --wheel "$PWD/artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl" \
  --packet "$PWD/artifacts/constructed-ci-walkthrough.zip"
```

Use the hidden Terminal prompt for the new password. The normal browser
lifecycle checks below supply the evidence for trust and live rotation.

## Verify the owner browser lifecycle

After the approved setup, use the constructed Build B review to check the
actual owner installation. Set `PILOT_ROOT` to the selected installation path.

1. Start the printed launch command in a normal Terminal. Open
   `https://localhost:8443` in a fresh browser context. Confirm that the browser
   trusts the certificate and requests authentication before showing any saved
   review content. Enter the original credential through the browser prompt.
2. Follow the [Build B browser journey](#build-b-browser-journey).
   Save **Download CI comparison** as `exports/browser-initial-comparison.html`
   under the pilot root. Also save **Download CI comparison file**, the JSON
   needed to reattach both manifests. Stop the foreground server with `Ctrl+C`.
3. Confirm that `config/owner-rotated.json` is a new path. Run the following
   commands in the Terminal with the server stopped. Enter the replacement
   credential at the hidden `init` prompt. Continue to each command after the
   preceding command succeeds.

   ```sh
   "$PILOT_ROOT/runtime/bin/scopeproof-pilot" init --config "$PILOT_ROOT/config/owner-rotated.json" --storage-dir "$PILOT_ROOT/reviews" --owner owner --origin https://localhost:8443
   "$PILOT_ROOT/runtime/bin/scopeproof-pilot" check --config "$PILOT_ROOT/config/owner-rotated.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
   "$PILOT_ROOT/runtime/bin/scopeproof-pilot" serve --config "$PILOT_ROOT/config/owner-rotated.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
   ```

4. Close the original browser context. Use a fresh context to try the retired
   credential and confirm access is denied. Close that context and open a
   different fresh context to enter the replacement credential. Use separate
   browser profiles or close all private windows between private browsing
   sessions to clear cached credentials. Confirm browser trust and reopen the
   same Build B review. Use **Resume from a saved CI comparison file**, then
   save the comparison HTML as `exports/browser-rotated-comparison.html`.
   Confirm **Action required / No**. Stop the server before checking the files.

   ```sh
   (
     cd "$PILOT_ROOT" && printf '%s\n' \
       '5fa494a541cf9667be904f0d60fc0b793f48a1502f179c1e919b8d1b7b2f9185  reviews/c643e15d-4fce-45f6-975d-eff780a093d9.json' \
       '45ba362b13067a5680780a27d75bfccccd93c3544df0890bb1461fdfdc649f75  exports/browser-initial-comparison.html' \
       '45ba362b13067a5680780a27d75bfccccd93c3544df0890bb1461fdfdc649f75  exports/browser-rotated-comparison.html' \
       | shasum -a 256 --check
   )
   ```

Return to the [recovery instructions](README.md#prepare-a-local-recovery-set)
with the pilot stopped.

Record the date, browser version, trusted access observation, retired credential
denial, replacement credential success, reopened verdict, and digest check
outcome. Keep passwords, certificate private keys, configuration contents, and
browser authentication headers out of the record. Mark the lifecycle passed only
after all observations and all three digest checks pass.

## Build B browser journey

Guided setup already imported the constructed B review. Use the two manifest
files below relative to `$PILOT_ROOT/inputs/constructed-build-b/`.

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

The report must show confirmed criteria revision 1, one changed test row, the reviewed commit and both
supplied manifest digests. The run URLs are illustrative. Use `inputs/B-ci.json`
and `inputs/B-targeted-ci.json` to inspect the actual fixture assertions.

The imported B record's SHA-256 is
`5fa494a541cf9667be904f0d60fc0b793f48a1502f179c1e919b8d1b7b2f9185`.
The upload and export steps must preserve those saved bytes. CI uploads are
session inputs. The saved acceptance record must stay unchanged.
