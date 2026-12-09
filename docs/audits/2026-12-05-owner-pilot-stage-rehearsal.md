# Owner pilot stage rehearsal — 2026-12-05

The installed owner CLI and encrypted local recovery checks passed with constructed data. Permanent owner setup and off-host recovery remain open.

Both rehearsals used the pilot snapshot at `248974822d5fd8d8217b9fa60c4d4caec9678420`. The retained `0.2.10.dev0` wheel matched SHA-256 `805b4f7cad104bb05f31de5887970c88dcbbf51d01ec9a1a76aa6676e98d02c6`. All 118 packaged Python files matched the committed source bytes and inventory. The constructed ZIP matched `827679498935d839be05ac14dd3382b186daefa9b4936853122cc33a31ba8582` and passed integrity checks for its 14 files.

## P1 — Current-Mac owner setup

An offline installation of the exact wheel in a fresh temporary virtual environment used existing dependencies. Imports resolved inside the new environment. The installed pilot suite passed **229 tests**, including the in-process native transport and restart tests. The owner setup helper passed **18 guard tests**.

The installed `scopeproof-pilot init` ran twice through a pseudo-terminal using generated fixture passwords. Both password prompts disabled terminal echo. Neither password appeared in output or its configuration file. The configuration used mode `0600` and the review store used `0700`. The rotated configuration kept the same store identity, rejected the former credential and accepted the replacement. The installed `scopeproof-pilot check` passed with a temporary localhost certificate and key. These checks used fixture certificate pairing and an offline credential verifier.

The actual owner directory was absent and its parent was unwritable in this session. The `127.0.0.1:8443` bind returned `PermissionError: [Errno 1] Operation not permitted`. The certificate method still needs an owner decision. Normal-browser certificate trust, reopening in the persistent owner store after a real server restart, and live credential rotation remain unverified. Run the [guided owner setup](../pilot/operating-plan.md#guided-owner-setup) in a socket-capable Terminal after that decision.

## P2 — Encrypted recovery read-back

The Mac's native encrypted-image creation returned `Device not configured`. To test read-back within this session, an isolated local rehearsal used AES-256-GCM with an ephemeral in-process key. Tampering and an unrelated key both failed before plaintext publication. The rehearsal used the already verified [constructed recovery set](2026-12-05-pilot-copied-set-recovery.md).

After reopening the copied ciphertext, **all 17 payload hashes matched** the separately retained inventory. The installed Pydantic schemas accepted the restored archive and receipts. The installed CLI reopened the review into a fresh store and regenerated the comparison using the two decrypted original manifests. Saved bytes, the reviewed commit, both manifest digests, the cited entitlement result and **Action required / No** were preserved.

| Evidence | SHA-256 |
| --- | --- |
| Ciphertext read back in this rehearsal | `56b1a2d1004e5353cd5f592938ed29c352e7fc783cb5294a9338da7132a76536` |
| Independently retained payload inventory | `e34e8cd8c0c46aa32d48cbed17ee89c2092fe5ef1c49b176ca5c35dfe11c0cd1` |
| Restored saved record | `5fa494a541cf9667be904f0d60fc0b793f48a1502f179c1e919b8d1b7b2f9185` |
| Regenerated comparison | `94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a` |

The exercise verified local read-back and restore. An owner-approved off-host destination, operating encryption method, key recovery and recovery from that destination remain pending. Rehearsal working data was removed after verification.

## Supporting checks

The repository contracts and CI walkthrough checks passed **162 tests** with **one opt-in browser test skipped**. The prior [installed browser evidence](2026-12-02-pilot-browser-passed.md) records the constructed loopback browser journey on its original candidate.

## Product gap fixes

| Gap | Change and verification |
| --- | --- |
| Owner setup | Read-only preflight reports terminal, path, artifact, TLS and port checks together. The helper accepts a relocated copy of the exact pinned installer and rechecks staged bytes before installation. The 23 setup tests passed. The Mac preflight verified both artifacts and reported the noninteractive session, unwritable owner parent, pending certificate choice and denied loopback bind. |
| Complete recovery | The read-back verifier checked the copied Build B archive and receipt, all 17 payloads, the exact installer and the regenerated comparison. A modified manifest was refused. A fresh local restore with the retained installed CLI reproduced the exact saved record and report. The focused recovery suite passed 63 tests with one opt-in check skipped. |
| CI comparison after restart | The workbench saves both original manifests in a single validated comparison file. Explicit attachment binds the pair to the review ID, repository, PR, commit, confirmed criteria revision and both manifest digests. A fresh workbench session and the new installed wheel reproduced the frozen Build B HTML without changing saved review bytes or acceptance. Invalid files and stale exports were refused. |
| Missing candidates | The Evidence panel now puts exact-commit source search beside the gap. A new confirmed synthetic missing-candidate case exposed the navigation gap and passed after the change. Recording the chosen static line preserved automatic findings, candidates, runtime observations, acceptance and the gate. The 143 focused reference tests passed. |

The new local development wheel matched all 119 packaged Python files in the working tree. An independent offline rebuild reproduced SHA-256 `f0e0a8d799bc0a52aabfe033ba4693252e3a1984ee2df233bfbe02d2377e072b`. Both installed benchmarks passed. The Build B continuation produced the report digest recorded above. At this point the earlier wheel still held the installer pin.

The non-browser, non-live suite passed 5,501 cases across the full run and metadata rerun, with eight skips and 42 deselections. Five installed-metadata checks initially read the shared environment's older package declarations. All 36 dependency metadata checks passed against the newly built wheel. Another 297 focused cases passed using that installed wheel. Ruff, whitespace and changed documentation links passed.

The sandbox runner exited at loopback preflight. The exact-wheel pass below records execution in a normal Terminal.

## Exact-wheel and recovery follow-up

The browser runner now stages an explicitly selected local wheel only when its bytes match the supplied SHA-256. The exact candidate and checksum were retained under the local `dist/owner-pilot-browser-candidate/` directory. A runner attempt staged `f0e0a8d799bc…` and exited at the `127.0.0.1` bind check with `Operation not permitted`. The installed-browser fixture now checks that the retired credential is denied in a fresh context and that the replacement can reopen the same review and reattach its comparison.

Two fresh processes using the exact installed wheel exercised the native ASGI application in memory. The original credential returned HTTP 200 before rotation and HTTP 401 afterward. The replacement returned HTTP 401 before rotation and HTTP 200 afterward. Both processes reopened the same store and retained the original saved-record hash.

The recovery verifier accepted all 17 original payloads and the previously pinned installer. It refused the altered copy before restoration. The exact new installed wheel then restored the original saved bytes into a fresh temporary store and reproduced the comparison digest `94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a`, preserving **Action required / No**. This session found zero writable separate-device mounts. Recovery from an owner-selected encrypted destination remains pending.

The follow-up covered 224 focused tests across the main and staging-regression runs. Browser test collection, shell syntax, Ruff and whitespace checks passed.

## Exact-wheel browser pass

The owner's normal-Terminal run started December 5, 2026 at 19:23:22 Toronto time. The saved terminal log recorded exit 0, and the JUnit report recorded one passing case in 64.871 seconds with zero failures, errors or skips. The retained staged wheel and the local candidate both matched SHA-256 `f0e0a8d799bc0a52aabfe033ba4693252e3a1984ee2df233bfbe02d2377e072b`.

| Evidence | Verified value |
| --- | --- |
| Test | `test_installed_pilot_tls_auth_download_restart_and_recovery` |
| Runner log SHA-256 | `356d6d949f65989698f0222d4154e244082e61981057b5c64718df0dfae485f0` |
| JUnit report SHA-256 | `6a887cac0b036fef51b8651670ad97a0cb5837f3e7f65ddb2b3aa0cf58b74a65` |

The gate verified protected browser access, retired-credential rejection, saved-review reopening and CI reattachment after restart, and local backup recovery with the frozen Build B report. The test used the fixture certificate and constructed credentials. The installer now pins the exact passing digest. The actual owner store, operator certificate trust, and recovery from an approved encrypted off-host destination still require operating evidence.

After the pin update, all 119 packaged Python files matched the current source and 190 setup, recovery, staging and repository checks passed. The recovery verifier accepted the retained local copy, including all 17 payloads, against the new installer pin. The read-only owner preflight verified the wheel and packet and continued to report the Terminal, directory, certificate and loopback prerequisites for actual setup.
