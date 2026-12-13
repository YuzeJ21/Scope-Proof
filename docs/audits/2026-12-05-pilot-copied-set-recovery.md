# Build B copied recovery set rehearsal — 2026-12-05

**Passed on a local copy.** This extends the earlier [offline recovery drill](2026-12-04-pilot-operating-rehearsal.md), which restored a review archive and reused the original extracted manifests. This time both the review and the report were recovered using only the copied set as the data source. No encrypted off-host destination has been selected or tested.

The rehearsal ran at `2908466` using the retained installed runtime from the [passing browser gate](2026-12-02-pilot-browser-passed.md). All 118 packaged Python files matched the installed files and current source. The verified development wheel digest was `805b4f7cad104bb05f31de5887970c88dcbbf51d01ec9a1a76aa6676e98d02c6`. It did not reinstall dependencies or test restoring the runtime onto another machine.

## What ran

1. In a new private temporary tree, used the installed pilot initializer with a constructed-only credential. Imported the unchanged Build B review and generated the baseline comparison through the installed CLI. The live store and owner configuration were outside the set.
2. Created `archive/reviews.json` with `scopeproof-pilot backup` and retained its validated receipt at `archive/receipt.json`. Stored the 14 original extracted packet files under `inputs/` and the baseline HTML under `exports/comparison.html`. Recorded the 17 payload file hashes in `SHA256SUMS.txt` and retained the inventory digest before copying.
3. Copied the set to a separate local directory and moved the producer tree aside so the original store, configuration and input paths no longer existed. Checked the sender inventory digest, exact copied file list and `shasum -a 256 -c SHA256SUMS.txt`: all 17 payload files matched. No configuration, TLS keys, passwords or runtime files were included.
4. Appended one byte to the targeted manifest in another copy. Checksum verification returned nonzero. The rehearsal did not attempt recovery from this damaged copy.
5. Ran the installed `scopeproof-pilot restore --backup <received>/archive/reviews.json --destination <new-store>` from the received copy. The restore receipt matched the archive digest and record count, and the sole restored record matched the original bytes. Used the restored store and both manifests from the received copy with `scopeproof ci-snapshot`, writing to a new file. The resulting HTML matched the copied export byte for byte.

Result: **four grouped checks passed, exit 0**. The regenerated report retained the reviewed commit `aac2fb06cb315a392e91e432f3d862607c7e9856`, both manifest hashes, the changed entitlement row, and **Action required / No**. All 14 copied packet files matched the frozen inputs. The restore loaded the saved review from the copied archive, not by importing the example review distributed inside the packet.

| Evidence | SHA-256 |
| --- | --- |
| Review archive (this rehearsal instance) | `ae730a19aa9d3fd6eb5ca248c80d5a6cfbd8b2a84cddd19a4c41388afe258521` |
| Sender inventory | `e34e8cd8c0c46aa32d48cbed17ee89c2092fe5ef1c49b176ca5c35dfe11c0cd1` |
| Previous Build B manifest | `4a8a7b76dd025858e32652a998acf71cc4985108d9d3049e0adda96acc567ac9` |
| Targeted Build B manifest | `95fdca9e60ad7f9148c2153e638515dbe7f533fb62f9004608cae945a7044d59` |
| Saved and restored record, `c643e15d-4fce-45f6-975d-eff780a093d9` | `5fa494a541cf9667be904f0d60fc0b793f48a1502f179c1e919b8d1b7b2f9185` |
| Baseline export and regenerated comparison | `94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a` |

The checksum comparison proves byte integrity against the separately retained sender digest. It does not sign or encrypt the set. Both copies were on the same Mac, so disk-loss resilience, removable-media recovery and full machine rebuild remain unverified.

Repository contracts and CI walkthrough checks: **162 passed, 1 skipped in
6.39s**. The skip was an opt-in browser check. Documentation links and
`git diff --check` passed. Product code, setup helper and constructed inputs
were unchanged.

## Owner setup remains pending

The permanent owner directory was still absent on inspection, mkcert was unavailable, the proposed home parent was outside the writable sandbox, and binding a loopback socket returned `PermissionError: [Errno 1] Operation not permitted`. No certificate/trust method approval was received in this stage. Nothing was installed in the owner directory, and no system trust settings were changed.

Use the [guided owner setup](../pilot/operating-plan.md#guided-owner-setup) on the current Mac after choosing the TLS method. Verify browser trust, restart and live credential rotation there. For off-host verification, choose an owner-controlled encrypted destination and authorize copying the constructed set. Read back the destination copy, verify its bytes and repeat this isolated restore before claiming off-host recovery. No deployment, release, remote ingress or outreach was performed.
