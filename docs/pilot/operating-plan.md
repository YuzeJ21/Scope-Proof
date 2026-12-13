# Single-owner pilot operating plan — 2026-12-04

Status: **current Mac selected; operating preparation only**. This document does
not start a service, install a certificate trust root, transfer backups or deploy
ScopeProof. Keep the existing engine and evidence safeguards. The owner selected
the current Mac only; no encrypted off-host backup destination is selected.

The setup and recovery helpers recognize four installers with the same
`scopeproof-0.2.10.dev0-py3-none-any.whl` filename. Match the full SHA-256
printed by preflight to the selected installer before running setup.

| Installer | Wheel SHA-256 | Expected Build B report SHA-256 |
| --- | --- | --- |
| Current | `603855e638b90c3a95e79274fa8f68ba8c58e376d583b8258d9b37d15f37d9eb` | `45ba362b13067a5680780a27d75bfccccd93c3544df0890bb1461fdfdc649f75` |
| Previous | `dda786c4128e2d7edd254f7662115b99773e69964e9163c4ed4028fdb7d3c2b1` | `45ba362b13067a5680780a27d75bfccccd93c3544df0890bb1461fdfdc649f75` |
| First revision-aware report | `8d7452ba739c165bea770b16f413382e93ef1ff416c40b8e8f26476f35fe94c5` | `45ba362b13067a5680780a27d75bfccccd93c3544df0890bb1461fdfdc649f75` |
| December 5 | `f0e0a8d799bc0a52aabfe033ba4693252e3a1984ee2df233bfbe02d2377e072b` | `94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a` |

Keep each installer with its original recovery materials. The December 5
report omits the criteria revision. A different report format fails recovery
even if the copied inventory has been recalculated.
See the [exact-wheel browser record](../audits/2026-12-05-owner-pilot-stage-rehearsal.md#exact-wheel-browser-pass)
and the [setup and recovery runbook](single-owner.md). The owner's trusted
certificate and persistent installation still require the operating checks below.

## Selected host and proposed directory profile

Use the current owner-controlled Mac and `https://localhost:8443`. Keep the
listener bound to `127.0.0.1`, one owner credential, one process and one review
store. There is no proposed public address, reverse proxy, forwarded identity,
remote ingress, background service or automatic startup in this stage.

Use a persistent owner-controlled local filesystem outside the checkout.
`$HOME/ScopeProofPilot` is the proposed location, not an already prepared or
durability-verified directory. Do not use the browser test's temporary run
directory as operational storage.
Use canonical absolute paths that do not traverse symbolic links. The rehearsal
correctly refused macOS's `/var` alias; its resolved `/private/var` path worked
without changing the storage safeguard.

| Proposed path | Purpose and boundary |
| --- | --- |
| `$HOME/ScopeProofPilot/reviews` | Active saved reviews and pilot store marker/lock. Owner-owned mode `0700`. |
| `$HOME/ScopeProofPilot/config` | Private owner configurations, outside review storage; configuration files owner-only. |
| `$HOME/ScopeProofPilot/tls` | Browser-trusted localhost certificate and owner-only private key, outside review storage. |
| `$HOME/ScopeProofPilot/inputs` | Retained original manifest bytes and constructed packet inputs. These are not session persistence or review-backup contents. |
| `$HOME/ScopeProofPilot/exports` | Downloaded reports and their recorded hashes; separately retained from saved reviews. |
| `$HOME/ScopeProofPilot/backups` | Unique offline review archives and operator-managed recovery bundles. Protect as saved review content. |
| `$HOME/ScopeProofPilot/artifacts` | Exact development wheel, checksum and candidate reference for reproducible installation/rollback. |
| `$HOME/ScopeProofPilot/runtime` | Dedicated Python environment, replaceable independently of saved records. |

For manual setup only, create the directories below. If using
[guided setup](#guided-owner-setup), leave the owner directory absent.

```sh
umask 077
PILOT_ROOT="$HOME/ScopeProofPilot"
mkdir -p "$PILOT_ROOT/reviews" "$PILOT_ROOT/config" "$PILOT_ROOT/tls" "$PILOT_ROOT/inputs" "$PILOT_ROOT/exports" "$PILOT_ROOT/backups" "$PILOT_ROOT/artifacts"
chmod 700 "$PILOT_ROOT" "$PILOT_ROOT/reviews" "$PILOT_ROOT/config" "$PILOT_ROOT/tls" "$PILOT_ROOT/inputs" "$PILOT_ROOT/exports" "$PILOT_ROOT/backups" "$PILOT_ROOT/artifacts"
```

Retain the exact verified wheel and confirm its digest before installation. If
that artifact is unavailable, treat a rebuilt wheel as a new candidate: record
its digest and repeat the relevant installed/browser checks. Do not silently
substitute an unverified package or publish a release.

After the directory and exact artifact are selected for owner setup, the
installation shape is:

```sh
shasum -a 256 "$PILOT_ROOT/artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl"
python3 -m venv "$PILOT_ROOT/runtime"
. "$PILOT_ROOT/runtime/bin/activate"
python -m pip install "$PILOT_ROOT/artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl[pilot]"
scopeproof-pilot --version
```

Compare the printed digest with the selected wheel above before installation.
The version must be `0.2.10.dev0`. These commands have not run against an owner
directory. The wheel is exact; third-party dependencies still resolve under
its declared constraints, rather than an asserted fully locked environment.

## Rebuild the portable kit

From this candidate's checkout or unpacked source distribution, use a Python
environment with ScopeProof and its pilot dependencies. Select the matching
wheel from the same candidate. Choose an existing output directory and a
new ZIP filename.

```sh
python -m scripts.build_owner_kit \
  --wheel /absolute/path/to/scopeproof-0.2.10.dev0-py3-none-any.whl \
  --output "$PWD/ScopeProof_Owner_Pilot_Kit.zip"
```

Retain the printed kit SHA-256 separately. The kit includes the current
installer, frozen Build B packet, three setup and recovery helpers, two
guides and a checksum inventory. It requires no access to the owner store or
a previous kit. Follow the [portable instructions](kit/README.md) after
extracting the ZIP. Keep older kits with their matching recovery sets.

## Guided owner setup

The [setup helper](../../scripts/prepare_owner_pilot.py) makes the selected
installation concrete. It verifies the retained wheel and packet, creates a
new private directory outside the checkout, installs at its final path, uses
the existing hidden password prompts, retains the original CI inputs and
generates the known Build B comparison. It starts no service or startup job.
The [preparation record](../audits/2026-12-04-owner-setup-preparation.md)
distinguishes tested guards from actual owner installation.

Use Python 3.11 or newer for both preflight and setup. If the Mac's `python3`
is older, use an installed interpreter such as `python3.12` in its place.
Run the read-only prerequisite check before installing. It reports path, artifact,
terminal, certificate-method and loopback checks together.

```sh
python3 scripts/prepare_owner_pilot.py --preflight
```

From the extracted kit, use the included wheel and packet. Carry both artifact
arguments into the selected setup command below. Repeat preflight with the
chosen TLS arguments before installation.

```sh
cd -P .
python3 scripts/prepare_owner_pilot.py --preflight \
  --wheel "$PWD/artifacts/scopeproof-0.2.10.dev0-py3-none-any.whl" \
  --packet "$PWD/artifacts/constructed-ci-walkthrough.zip"
```

The real owner directory is still absent and mkcert is not installed. The
certificate method is awaiting the owner's decision. If the owner approves
mkcert installation and changes to local trust, run in a normal Terminal:

```sh
python3 scripts/prepare_owner_pilot.py --tls-method mkcert --approve-local-trust
```

Alternatively, use an existing owner-approved trusted localhost certificate:

```sh
python3 scripts/prepare_owner_pilot.py --tls-method provided --certificate /absolute/path/cert.pem --private-key /absolute/path/key.pem
```

Replace those example source paths with the actual pair. Both modes default to
`$HOME/ScopeProofPilot`; `--root` selects another explicit new directory. The
helper refuses any existing root rather than overwriting data. On failure,
inspect preserved files and use the existing runbook commands to determine the
next step; it provides no automatic destructive cleanup or generic resume.

Do not put a password in command arguments, environment or chat. The helper
inherits the Terminal for the pilot CLI's hidden prompts. Review the printed
launch command after preparation; actual normal-browser trust, persistence and
live credential rotation remain separate checks. The existing fixture browser
test's certificate bypass must not be used to count operator trust as verified.

## Access and trusted TLS

The owner must choose and approve the localhost certificate/trust setup. The
certificate must cover `localhost`, its private key must remain owner-only, and
the browser must trust the certificate without bypassing warnings. The fixture
certificate used by the passing browser test is not an operator certificate.
Certificate issuance, trust-store changes and installation have not been done.

An optional future local-certificate method is
[mkcert's documented local CA setup](https://github.com/FiloSottile/mkcert).
Its `mkcert -install` command changes local trust; that needs a separate owner
decision before execution. After approval and tool installation, the documented
shape of the certificate commands is:

```sh
mkcert -install
mkcert -cert-file "$PILOT_ROOT/tls/cert.pem" -key-file "$PILOT_ROOT/tls/key.pem" localhost
chmod 600 "$PILOT_ROOT/tls/key.pem"
```

These commands have not run. Keep mkcert's CA private key private; never share
it or place it in review archives, inputs, exports or the repository. Providing
an existing owner-approved trusted certificate is also an option.

Once separately prepared, place the certificate/key at
`$PILOT_ROOT/tls/cert.pem` and `$PILOT_ROOT/tls/key.pem`. Initialize interactively;
never put a real password in an argument, script, log or review record:

```sh
scopeproof-pilot init --config "$PILOT_ROOT/config/owner.json" --storage-dir "$PILOT_ROOT/reviews" --owner owner --origin https://localhost:8443
scopeproof-pilot check --config "$PILOT_ROOT/config/owner.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
```

`check` verifies configuration, store identity and certificate/key pairing. It
does not prove browser trust or persistent-volume durability. Starting a later
owner session uses the existing command, only after setup is approved:

```sh
scopeproof-pilot serve --config "$PILOT_ROOT/config/owner.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
```

Do not run ordinary `scopeproof-web` against the operational store. It is a
separate local entrypoint without the pilot authentication wrapper. Do not
change the bind address or add an alternate listener to work around access.

## Backup policy and complete recovery inputs

Proposed policy: stop the pilot and take a backup at the end of each completed
owner review session and before package/configuration changes. The proposed
maximum loss is one owner session; the proposed recovery target is one owner
work session. These are policy targets, not measured recovery guarantees or
service-level commitments.

Proposed retention: keep the latest seven completed-session recovery sets and
three month-end sets. Confirm the policy and capacity before applying it; no
scheduled backup or deletion is configured. Keep the last known-good set until
a newer approved off-host set has passed recovery, regardless of age.

The built-in review archive is plaintext and unsigned. It includes saved notes
and excerpts. It excludes original CI uploads, downloaded reports, pilot
credentials, environment and TLS material. A hash checks bytes, not authenticity.
Retain manifests and exports separately so the same comparison can be rebuilt.
Unsaved UI work is not recoverable from a saved-review backup.

For the existing constructed Build B rehearsal, retain the unchanged packet's
original 14 files under `inputs`, including both manifest JSON files. Record
their SHA-256 values alongside the saved-record ID/hash and exported HTML hash.
For later owner sessions, retain the actual supplied current/previous manifest
bytes with the same association. Avoid overwriting earlier input/export files.

For the guided Build B installation, stop the pilot after the browser check.
From the extracted kit or checkout, choose an unused set name and supply the
filenames under `config` and `exports`.

```sh
"$PILOT_ROOT/runtime/bin/python" -m scripts.prepare_owner_recovery \
  --root "$PILOT_ROOT" --config owner-rotated.json \
  --report browser-rotated-comparison.html --name build-b-001
```

Keep the printed inventory SHA-256 separately. The helper verifies the
original inputs, saved review, archive, receipt and comparison before publishing
`backups/build-b-001`. It refuses additional reviews or an existing destination.
This plaintext set stays local. It excludes credentials, TLS files and the
installer. Keep the installer separately. New inventories record its SHA-256
in a checksum comment. Older inventories can verify report compatibility but
cannot distinguish installers that produced the same report.

For a standalone review archive instead, stop the server and choose a new
archive name.

```sh
scopeproof-pilot backup --config "$PILOT_ROOT/config/owner.json" --output "$PILOT_ROOT/backups/reviews-session-001.json"
```

Retain the validated receipt and archive hash. The existing bounds are 100
records, 64 MiB original record bytes and 96 MiB backup JSON. A refused backup
must be investigated; do not omit invalid records to make the backup succeed.

An operator-managed recovery set comprises the review archive, retained
original inputs, exports and their hashes. Authentication/TLS recovery material
uses a separate owner-controlled secret-management process; do not add it to a
review archive or repository.

The [copied-set rehearsal](../audits/2026-12-05-pilot-copied-set-recovery.md)
verified this layout on the same Mac: archive and receipt, original inputs,
baseline export and a SHA-256 inventory. Keep the inventory digest separately
from the copy. Before restoring, check that digest and the exact file list,
then run `shasum -a 256 -c SHA256SUMS.txt` from the received set's root. Stop
on any mismatch, missing file or unexpected file. Restore the checked archive
into a new store and regenerate from the received copies of both manifests.
A matching exported report alone does not prove the records were restored.

For the constructed Build B rehearsal, verify a received set and the retained
installer together before restoring. Run from this checkout with the pilot
dependencies available, for example with the operating installation's Python:

```sh
"$PILOT_ROOT/runtime/bin/python" -m scripts.verify_owner_recovery /absolute/path/to/received-set \
  --inventory-sha256 INDEPENDENTLY_RETAINED_SHA256 \
  --wheel /absolute/path/to/scopeproof-0.2.10.dev0-py3-none-any.whl
```

The verifier uses the independently recorded inventory digest and the frozen
Build B packet. It checks the exact received files, archive and receipt, and
regenerates the comparison in memory. Retain the exact installer and its digest
alongside the recovery materials. The restored store and actual destination
read-back remain part of the operating check.

The owner must select an encrypted off-host medium/location before any copy.
No destination, encryption method, transfer, retention period or off-host
recovery has been verified. A second folder on this Mac is a local copy, not
off-host recovery. After an approved transfer, verify copied bytes against the
recorded digests and rehearse recovery from that destination before relying on
it. Do not remove the last known-good recovery set based only on copy success.

One optional owner-managed encryption method is
[Disk Utility's encrypted blank disk image](https://support.apple.com/en-ca/guide/disk-utility/dskutl11888/mac)
on a selected off-host medium. This is a preparation reference, not an already
created backup location. Do not erase or format an existing disk as part of this
plan. Encryption on this Mac alone does not make a copy off-host.

## Recovery, rotation and rollback

Stop the pilot before every maintenance operation. Keep the original store
intact. Restore to a new path that does not already exist, then initialize a new
configuration for that recovered store:

```sh
scopeproof-pilot restore --backup "$PILOT_ROOT/backups/reviews-session-001.json" --destination "$PILOT_ROOT/recovered-session-001"
scopeproof-pilot init --config "$PILOT_ROOT/config/owner-recovered-session-001.json" --storage-dir "$PILOT_ROOT/recovered-session-001" --owner owner --origin https://localhost:8443
scopeproof-pilot check --config "$PILOT_ROOT/config/owner-recovered-session-001.json" --certificate "$PILOT_ROOT/tls/cert.pem" --private-key "$PILOT_ROOT/tls/key.pem"
```

Compare saved IDs/bytes/history and recorded acceptance before switching to the
recovered configuration. For Build B, use the retained manifests to regenerate
the offline report while the server is stopped, with a new output path:

```sh
scopeproof ci-snapshot c643e15d-4fce-45f6-975d-eff780a093d9 "$PILOT_ROOT/inputs/constructed-build-b/inputs/B-targeted-scopeproof-manifest.json" --previous-manifest "$PILOT_ROOT/inputs/constructed-build-b/inputs/B-scopeproof-manifest.json" --storage-dir "$PILOT_ROOT/recovered-session-001" --output "$PILOT_ROOT/exports/recovered-session-001-comparison.html"
```

Check the reviewed head, both input digests, changed entitlement row/citation and
**Action required / No**. Compare the known report hash for the unchanged Build
B inputs. A successful restore command alone does not complete the operating
recovery check; later trusted-browser reopening remains necessary.

For credential rotation, stop the server and run `init` with a new configuration
filename, the same owner and the same active store. Choose a new secret
interactively, check the configuration, then start using that new filename.
Confirm a fresh browser context rejects the old password and accepts the new
one. Existing browser-cached Basic credentials may require closing the old
context. There is no app-managed logout. Do not replace a live process's config
file and assume its verifier changed; stop/restart is required.

For package rollback, stop the process, preserve the current store and retain
the verified package/configuration references. Reinstall only an explicitly
recorded compatible artifact. Data rollback always uses a separate restored
directory and new configuration, preserving the current directory. Never
overwrite the live store or silently reactivate an old password as part of
rollback. Reopen and verify before selecting the rollback candidate for use.

A missing/replaced volume or changed marker is a stop condition. Investigate
the expected volume and private paths; do not create an empty replacement to
clear the error. Do not run CLI mutations concurrently with a pilot process.

## Next stages and acceptance

| Stage | Deliverable and acceptance | Current status |
| --- | --- | --- |
| P0: Operating preparation | Document host/path/TLS/backup/rotation/rollback decisions. Rehearse constructed offline recovery, preserve saved/input bytes and recorded acceptance, and retain exact evidence. | Complete: the [offline drill](../audits/2026-12-04-pilot-operating-rehearsal.md) passed eight grouped checks with the installed product; record/report/packet bytes and **Action required / No** were preserved. |
| P1: Owner environment preparation | Prepare the current Mac's selected persistent directory and owner-approved trusted browser certificate. Verify normal-browser trust, store persistence/reopening and live credential rotation, preserving the loopback-only boundary. | The [exact pinned wheel passed](../audits/2026-12-05-owner-pilot-stage-rehearsal.md#exact-wheel-browser-pass) the fixture browser journey, including reopening after restart and credential rotation. Certificate choice and the actual owner installation remain pending. |
| P2: Off-host recovery | Select the encrypted off-host destination and retention policy. With the copy authorized, verify hashes, restore into a new directory, regenerate the comparison and preserve recorded acceptance using separately retained inputs. | The read-back verifier passed on a complete copied set with the retained installer. [Encrypted local recovery also passed](../audits/2026-12-05-owner-pilot-stage-rehearsal.md#p2--encrypted-recovery-read-back). Destination selection and recovery from that destination remain pending. |

**P0 goal prompt:** Prepare ScopeProof's single-owner operating plan using the
verified current-Mac profile. Rehearse only the existing constructed Build B
offline recovery with the installed CLI. Preserve saved bytes, original
manifests, report identity and acceptance status. Record exact commands/results
and distinguish local copies from off-host recovery. Keep trusted certificate
installation, actual persistent-store setup, off-host transfer, deployment,
releases, outreach and new features outside this preparation stage.

**P1 goal prompt:** Prepare ScopeProof for owner-only use on the current Mac.
Use the selected private persistent directory and owner-approved certificate/trust
method; apply setup only after those changes are explicitly authorized. Use the
verified artifact and existing loopback-only authenticated entrypoint. Verify
normal-browser trust, saved-review reopening and live credential rotation.
Record exact evidence and unresolved limitations. Keep off-host transfer,
remote ingress, deployment, releases, multiuser access, private repositories,
billing, outreach and new features out of scope.

**P2 goal prompt:** After the owner selects an encrypted off-host destination
and authorizes the copy, rehearse recovery from a complete operating recovery
set. Preserve the validated review archive, original CI inputs/exports and their
hashes separately from authentication/TLS material. Verify the copied bytes,
restore into a new store, regenerate the Build B comparison and preserve saved
bytes and acceptance. Record actual off-host evidence and remaining limits.
Keep deployment, remote ingress, releases, multiuser access, private repositories,
billing, outreach and new features out of scope.
