# Owner operating preparation and offline recovery — 2026-12-04

Status: **operating plan prepared; constructed offline rehearsal passed**.
This is preparation for the selected current Mac, not an operational deployment
or an off-host recovery claim. No new product feature was implemented.

## Goal and owner decisions

> Prepare an owner-only operating packet for the verified ScopeProof pilot.
> Define storage, trusted HTTPS setup, backup retention, credential rotation and
> rollback. Rehearse recovery with the existing Build B packet, preserving review
> bytes, report inputs and acceptance status. Record what remains unverified.
> Do not deploy, publish, change system trust, transfer data off-host or add features.

The owner selected **current Mac only** and confirmed **no encrypted off-host
backup destination is selected**. The
[operating plan](../pilot/operating-plan.md) records the proposed private paths,
policy targets, existing CLI procedures and decisions still needed.

The previous [real installed-browser gate](2026-12-02-pilot-browser-passed.md)
remains passed on `5d5c6dfa90db9d9b97af822f2b8beaddbdcbef43`.
`ab26e04` is the documentation closure baseline for this stage. The retained
development wheel SHA-256 is
`805b4f7cad104bb05f31de5887970c88dcbbf51d01ec9a1a76aa6676e98d02c6`.
Before this rehearsal, all **118 packaged Python files** were checked against
current source and matched. Product imports resolved inside the previously
verified installed environment, outside the checkout.

## Execution and exact observations

Only the existing constructed ZIP was extracted. Its already-confirmed B
review was imported; no criteria normalization or new analysis was performed.
All CLI calls ran as fresh installed-Python subprocesses with `-I`, using
`-m scopeproof_core.cli` or `-m apps.pilot.cli` rather than source modules.
The paths below are relative names within the isolated rehearsal directory;
the actual commands used canonical absolute paths.

| Operation | Invocation / observed result |
| --- | --- |
| Constructed configuration | Installed `initialize_pilot` created an isolated store with a constructed-only credential. This used the same product initializer as `init`, without claiming an interactive owner password setup. |
| Import | `scopeproof import-review --input packet/inputs/B-review.json --storage-dir reviews`: exit 0; original record bytes preserved. |
| Baseline report | `scopeproof ci-snapshot c643e15d-4fce-45f6-975d-eff780a093d9 packet/inputs/B-targeted-scopeproof-manifest.json --previous-manifest packet/inputs/B-scopeproof-manifest.json --storage-dir reviews --output comparison-original.html`: exit 0; frozen report digest matched. |
| Concurrent maintenance | While holding the real exclusive store lease, `scopeproof-pilot backup --config owner.json --output must-not-exist-backup.json`: exit 2; no output file created. No server was started for this lease check. |
| Offline backup | `scopeproof-pilot backup --config owner.json --output review-backup.json`: exit 0; receipt and archive validated through existing Pydantic schemas; one exact saved record; credential/verifier/salt absent. |
| Existing archive | Repeating backup to the same output: exit 2; original archive bytes unchanged. |
| Corrupt archive | A constructed copy with a deliberately incorrect record digest was passed to `restore`: exit 2; no destination published. |
| Recovery | `scopeproof-pilot restore --backup review-backup.json --destination recovered-reviews`: exit 0; matching receipt/archive digest, original saved bytes and a new validated configuration. |
| Recovered report | Repeated the baseline `ci-snapshot` with `--storage-dir recovered-reviews --output comparison-recovered.html`: exit 0; complete report bytes identical to baseline. |
| Existing recovery directory | Repeating restore to `recovered-reviews`: exit 2; recovered and original saved bytes unchanged. |
| Credential configuration | A new private configuration for the original store kept its store identity, accepted a new constructed password and rejected the old one. No live-process rotation or browser credential-cache claim is made. |
| Input integrity | All **14 packet files** retained their exact original bytes. |

The final constructed drill exited **0**, with eight grouped checks passing.
The original and recovered record SHA-256 was
`5fa494a541cf9667be904f0d60fc0b793f48a1502f179c1e919b8d1b7b2f9185`.
Both comparison reports matched
`94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a`.
The review archive SHA-256 for this timed archive instance was
`d4b405ef2a5649c75d26752e010f03df1d512c1b752fd081c374873522d34a1f`.
The frozen report identity preserves the three effective results, cited runs,
reviewed commit, input digests and **Action required / No**.

One setup attempt correctly refused the macOS `/var` symlink in the temporary
path, before store creation. Resolving the operator-selected rehearsal directory
to its canonical `/private/var/...` path allowed the unchanged application to
proceed. The path safeguard was preserved; no product defect was reproduced.
The operator plan now calls for canonical private paths.

The original temporary artifacts are under
`scopeproof-owner-operations-yukikhhq`, including `drill-canonical.log`, the
validated receipts, archive and two reports. This dated record retains the
result independently of that temporary directory's lifetime.

## Limits and next stages

The review archive excludes original CI uploads and downloaded HTML. Retain
their exact bytes separately in the operating recovery set; the original packet
provided them for this rehearsal. Review-backup success alone is not sufficient
to recreate arbitrary CI comparisons.

The rehearsal used fresh processes and sibling stores on the same Mac. It did
not verify physical disk loss, actual owner-directory durability, encryption,
off-host copy/restore, browser certificate trust or live credential rotation.
No service, background job, trust root, real owner credential or off-host data
transfer was created. Proposed retention and recovery targets are policies, not
achieved service levels.

Next, prepare the owner-selected persistent directory and trusted localhost
certificate under an explicit setup scope, then verify browser access and live
credential rotation. Select an encrypted off-host destination before attempting
an off-host recovery drill. Keep remote ingress, deployment, releases, outreach,
multiuser access, private repositories and billing outside this stage.

Documentation verification passed **162 tests**, with **1 opt-in browser check
skipped**, in 4.91s (`tests/test_repository_contracts.py` and
`tests/test_ci_walkthrough.py`). Operating-plan, audit and runbook links/anchors
resolved, and `git diff --check` passed. Application code, core engine, tests,
scripts, dependency metadata and constructed packet files had no changes.
