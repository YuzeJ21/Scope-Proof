# ScopeProof v0.2.9 handoff comparison

ScopeProof is ready for public evaluation and remains in Stage 2 maintenance.
The strongest demonstrated use is handing a reviewer the effective CI changes
for one reviewed commit, their source runs, and the recorded acceptance decision.
Independent usefulness, time saved, and repeat use remain unmeasured.
[Published release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9) ·
[Merged evaluation checkpoint](https://github.com/YuzeJ21/Scope-Proof/pull/312)

## Goal executed

Use the existing constructed Build B example to compare a manual handoff against
the v0.2.9 CI comparison export. Recover the reviewed commit, changed and retained
checks, cited runs, saved acceptance status, and next action on both paths.
Check whether each path also supplies the expected and observed values for the
two failures. Record how many documents the recipient needs for triage.

## Result

Both paths recovered the same answer for Build B at
`aac2fb06cb315a392e91e432f3d862607c7e9856`.

| Criterion | Initial run B | Effective result after the targeted run | Supplying run |
| --- | --- | --- | --- |
| AC-01 category filter | Failed | Failed | B |
| AC-02 row access | Explicitly skipped | Failed | B-targeted |
| AC-03 CSV header | Passed | Passed | B |

The saved review is **Action required**, with recorded final acceptance **No**.
The next step is to inspect the AC-01 assertion from B and the AC-02 assertion
from B-targeted. The report shows the two failures to inspect and cites their runs.

| Recipient task | Manual fixture path | ScopeProof comparison report |
| --- | --- | --- |
| Triage the changed check, retained checks, and acceptance | Two documents. Read the combined targeted manifest for both B run records, reconcile the two skips, and cross-check the saved review. | One HTML report. Read the change table, cited runs, follow-up, and saved acceptance. |
| Inspect what the two failing checks actually observed | Read the two raw fixture run records. AC-01 expected `['A']` and observed `['A', 'B']`. AC-02 expected `[]` and observed `[3]`. | Follow the cited run identifiers to the same raw fixture records. The report carries statuses, mappings, and run citations. The expected and observed values live in the raw records. |

The document counts start after the handoff is prepared. They show the difference
in this fixture's recipient work. Sender setup, completion time, and use in a
real GitHub PR were outside this comparison. The combined manifest is an
existing local baseline and already includes stable test-to-criterion mappings.
Read `B-targeted-scopeproof-manifest.json` and `B-review.json` for the manual
path. The run URLs are illustrative. Use the local `B-ci.json` and
`B-targeted-ci.json` files for the actual fixture observations.
[Constructed inputs](../examples/ci-handoff/README.md)

## Verification

The public wheel matched SHA-256
`60efa0234b0e3f424b2b65749de4b011b866784529a42fb48f9bfa0a1653bfc9`.
The command ran the verified wheel's extracted Python code in isolation with
the workspace's installed dependencies. The two retained smoke environments
lacked the local `typing_extensions` module during reuse. This run checked the
release code and report path against the frozen fixture. Fresh-install evidence
is tracked separately in the public evaluation guide.

The CLI reported version `0.2.9`. Its `ci-snapshot --previous-manifest` command
used copies of the saved B review and both B manifests from the existing
walkthrough archive. The output bound both input digests. A check of the output
HTML confirmed all three rows, source-run attribution, follow-up, and recorded
acceptance. All five copied fixture inputs matched their original bytes after
export. The output SHA-256 for this run was
`94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a`.
[CLI reproduction instructions](../evaluation-guide.md#compare-two-ci-contexts-for-the-same-reviewed-commit) ·
[Release verification](../evaluation-guide.md#what-is-verified-and-what-is-missing)

## Roadmap decision

1. **Stage 2 maintenance.** The comparison completed for the constructed case.
   Reopen engineering work when a specific blocker is reproduced against the
   released review or handoff path.
2. **Stage 3 decision.** A separately authorized study would start with one
   independent review of a source-authorized public PR and confirmed criteria.
   Compare it with the reviewer's usual checklist and CI process on a matched
   task. Capture task completion, time, missed or misattributed checks, and
   corrections. Use a later, unprompted review to observe reuse. Keep incomplete
   and negative observations in the record.
3. **Stage 4 expansion.** Scope one recurring constraint observed in that work
   before considering changes to access, sharing, or integrations.

See the [project roadmap](../../ROADMAP.md#stage-3--limited-beta).
