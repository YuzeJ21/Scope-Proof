# Current-Mac owner setup helper — 2026-12-04

Status: **setup helper implemented and guard-tested; actual owner setup pending**.
The current Mac remains selected. The certificate/trust method is awaiting the
owner's decision, and no off-host backup destination is selected.

## Goal executed within the available environment

> Prepare the current Mac's persistent ScopeProof installation using the exact
> verified artifact and existing authenticated entrypoint. Protect existing data,
> keep passwords out of arguments/logs, require an explicit certificate method,
> and make the remaining trusted-browser, persistence and rotation checks concrete.
> Do not deploy, start a background service or transfer data off-host.

The inspection baseline was `d7f3d22`. Read-only inspection confirmed that
`$HOME/ScopeProofPilot` did not exist, mkcert was unavailable, Homebrew
and Python were available, and the retained verified wheel was present.
The helper does not create a replacement wheel or silently substitute a build.

## Implemented preparation

`scripts/prepare_owner_pilot.py` prepares a **new** owner directory outside any
repository checkout, defaulting to `$HOME/ScopeProofPilot`. It:

- Verifies the exact development wheel and constructed packet digests before
  owner-file creation or installation.
- Requires an interactive Terminal and checks loopback port 8443 before mutation.
- Refuses an existing root, including an empty directory or symlink; it does not
  repair, chmod, erase or overwrite existing owner data.
- Creates private directories and a virtual environment at its final path;
  copies artifacts and supplied TLS files exclusively with private permissions.
- Supports either an existing certificate/key pair or explicitly approved
  mkcert installation/local trust. The latter requires `--approve-local-trust`.
- Uses the existing pilot CLI's hidden `init` prompts. It accepts no password
  argument or password environment shortcut; unsupported arguments are redacted.
- Invokes the existing TLS/configuration check, imports only the unchanged
  constructed B record and generates the frozen comparison through the installed CLI.
- Preserves original inputs separately from records and verifies saved/report
  identity. It prints a foreground launch command and starts no application server.

Dependency installation, Homebrew/mkcert and trust changes occur only when the
owner executes the selected setup mode; none ran during this preparation.
A stopped/failed installation preserves its partial directory for inspection.
It is intentionally not a generic resume, cleanup or overwrite tool.

## Verification and observed blockers

The new `tests/test_owner_setup.py` guard suite passed **18 tests in 0.29s**.
It covers existing-data preservation, checkout/symlink paths, artifact tampering,
certificate/key completeness and permissions, trust approval, preflight before
installation, private exclusive copying and secret-argument redaction. TLS
fixtures are constructed self-signed pairs; no system trust is installed.
The wheel fixture uses pinned constructed bytes, not a claim of installation.

The full focused command passed **409 tests**, with **1 opt-in browser check
skipped and 1 existing deprecation warning**, in 21.12s:

```sh
python -m pytest -q tests/pilot tests/test_owner_setup.py tests/test_repository_contracts.py tests/test_ci_walkthrough.py
```

The repository helper tests are outside `tests/pilot` because the helper is not
part of the distributed apps/core wheel. Repository Ruff and whitespace checks
also passed. Application code, core engine and dependency metadata are unchanged.

Final helper/documentation checks passed **180 tests**, with **1 opt-in browser
check skipped**, in 6.24s. Setup documentation links/anchors resolved, and the
proposed owner directory was confirmed still absent after all checks.

An actual noninteractive invocation of the helper returned **exit 2** before
any installation or owner-file creation:

```text
Owner setup refused: Use an interactive POSIX Terminal with Python 3.11 or newer
```

A direct call to its socket prerequisite returned **exit 1**:

```text
Owner setup socket prerequisite: PermissionError: [Errno 1] Operation not permitted
```

The proposed home directory is outside this session's writable roots. No
permission bypass or alternate listener was attempted. The earlier passing
[constructed browser gate](2026-12-02-pilot-browser-passed.md) remains valid for
its candidate; it is not evidence that this permanent owner setup ran.

## Remaining actions

Select the certificate method, then run the helper in a normal Terminal as
described in the [operating plan](../pilot/operating-plan.md#guided-owner-setup).
Enter the real password only in its hidden prompts. Inspect any partial owner
directory before retrying; do not delete it simply to clear a refusal.

After setup, start the printed foreground command and complete a normal-browser
check with HTTPS errors **not ignored**, saved-review reopening after restart,
and live credential rotation using a fresh browser context. Only those observed
results can close P1. Choose an encrypted off-host destination before P2 recovery.
Deployment, remote ingress, releases, outreach, multiuser access, private
repositories and billing remain outside this stage.
