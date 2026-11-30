# Installed development Build B rehearsal

The initial local rehearsal is recorded below. The
[subsequent CI result](#subsequent-ci-result) completed browser transport verification.

The installed development workflow passed the constructed Build B rehearsal.
No product blocker was reproduced. Feature work is paused pending a specific
reported blocker. The live workbench's browser transport remains unverified in
this environment because the sandbox refused loopback socket binding and the
Playwright Chromium subprocess. This result covers the installed CLI, actual
workbench AppTest execution and its real deferred download callbacks. Native
Chrome also opened the resulting local HTML and exposed its rows, citations,
next action and saved acceptance record.

## Source and installation

- Merged source is [PR #313](https://github.com/YuzeJ21/Scope-Proof/pull/313),
  commit `40c6791ae89c2ca4c352f8b6238d23542d36a787`.
- GitHub's commit tree and the clean local build tree both equal
  `ab80ffa0865a8ca9208e385653b26504c68d9497`. The local checkout has different
  commit ancestry but identical tracked content.
- Built `scopeproof-0.2.10.dev0-py3-none-any.whl` with Hatchling 1.33.0.
  SHA-256 is `dff614068ec7d7e429b453f2e9a9a3a0a553ce42987faeb7df4a8575ea4cc331`.
  All 111 packaged Python files matched the merged source bytes.
- Installed that wheel with offline `uv pip install --no-deps` in a new Python
  3.12 virtual environment outside the checkout. A verification-only `.pth`
  reused the workspace's installed third-party dependencies. This was an
  isolated product installation, not a fresh dependency-resolution check.
  Both `apps` and `scopeproof_core` resolved beneath the new environment's
  `site-packages`, and the CLI and package metadata reported `0.2.10.dev0`.
- Used the existing 14-file walkthrough ZIP, SHA-256
  `827679498935d839be05ac14dd3382b186daefa9b4936853122cc33a31ba8582`.
  The stale-only input was derived by retaining only its existing Build A run
  in the targeted B manifest. No new example or target execution was introduced.

## Observed behavior

Started from the evaluation guide's
[installed continuation](../evaluation-guide.md#continue-the-walkthrough-with-v029)
and [stale-input recovery](../evaluation-guide.md#compare-two-ci-contexts-for-the-same-reviewed-commit).
The commands used the newly installed development wheel for this rehearsal.
Imported the original B record, reopened it in the installed app, and supplied
the original targeted current and initial previous manifests explicitly.

| Check | Result |
| --- | --- |
| Replace a working current input with the stale-only manifest | All three summary results showed **Stale**. Inspecting AC-01, AC-02 and AC-03 retained their Stale test detail and Build A run citation. |
| Unavailable controls | Comparison checkbox, previous-manifest uploader, snapshot download and comparison download were absent. The caption required a run for the exact reviewed commit and identified upload replacement as recovery. |
| Earlier download callbacks | Previously working comparison and snapshot callbacks raised `DeferredExportUnavailable` after the stale upload. They remained expired after the matching current upload and again after both valid comparison inputs were restored. |
| Restore exact-commit input | The comparison choice returned. Comparison output required explicitly selecting that mode and supplying the previous manifest again. New comparison and snapshot callbacks worked. |
| Saved truth | The app's review state was unchanged. The imported record remained byte-identical to `inputs/B-review.json`, SHA-256 `5fa494a541cf9667be904f0d60fc0b793f48a1502f179c1e919b8d1b7b2f9185`. All 14 extracted packet files retained their original hashes. |

The comparison contained exactly one changed test row for reviewed commit
`aac2fb06cb315a392e91e432f3d862607c7e9856`.

| Expected test | Previous effective result | Current effective result | Supplying current run |
| --- | --- | --- | --- |
| `category_filter` | Failed | Failed | B |
| `csv_header` | Passed | Passed | B |
| `row_entitlement` | Explicitly skipped | Failed | B-targeted |

Both original manifest digests appeared in the report. Internal source links
resolved to included run records. The saved acceptance section remained
**Action required**, with recorded final acceptance **No**. The next action
named `category_filter` and `row_entitlement`. The report labels the supplied
CI assertions separately from saved acceptance. Its illustrative run URLs
were not treated as actual CI executions.

The HTML returned by the restored workbench download callback and written to
disk was byte-identical to the installed CLI output. Both had SHA-256
`94f79f1c2531557df872b667485909113a804343e010d1e07d9cdde1b670a96a`.
Native Chrome read that local file successfully. An actual browser upload and
HTTP download round trip was not completed here.

## Verification and reproduction

The existing focused suite passed **35 tests** against source, then the same
**35 tests** passed against the installed wheel. The isolated test harness
copied the existing tests and frozen input files outside the checkout and
redirected only its `APP_PATH` constant to the installed `apps/web/app.py`.
The full stale/recovery regression used the existing Build B fixture and real
download callbacks. A separate installed-app rehearsal inspected all three
stale criteria, checked the saved report's rows, internal citations, digests
and acceptance text, and checked the original packet and saved record hashes.

From the repository, the focused source regression command is

```sh
python -m pytest -q tests/apps/test_ci_status.py tests/apps/test_ci_comparison.py
```

With the development wheel installed and its environment active, execute the
guide's commands from a fresh extraction of the unchanged walkthrough ZIP

```sh
scopeproof --version
scopeproof import-review --input ./inputs/B-review.json --storage-dir ./walkthrough-reviews
scopeproof ci-snapshot c643e15d-4fce-45f6-975d-eff780a093d9 ./inputs/B-targeted-scopeproof-manifest.json --previous-manifest ./inputs/B-scopeproof-manifest.json --storage-dir ./walkthrough-reviews --output ./ci-comparison.html
```

The P1 control behavior is development-only. The public v0.2.9 wheel and its
packet remain unchanged. No code fix, release, outreach, social post or Pages
deployment was performed. These owner-led constructed checks add no evidence
of independent usefulness or repeat use.

## Installed browser follow-up

Completed [PR #314](https://github.com/YuzeJ21/Scope-Proof/pull/314) added a Build B
journey to `tests/browser/test_workbench_ci_comparison.py`. It imports the
original review with the installed CLI, uploads manifests through the actual
workbench, replaces the current input with the existing Build A run, and restores exact-commit
comparison through explicit input selection. It downloads the comparison through
the browser and reads it offline. Assertions cover stale citations, unavailable
controls, the changed and retained results, saved acceptance, input digests,
internal run links, and unchanged saved-review and packet bytes.

The existing engineering CI already discovers this regression. No additional
workflow, example, release or product behavior is needed. Run it in an environment
with Playwright Chromium and loopback socket access

```sh
python -m pytest -q -m browser tests/browser/test_workbench_ci_comparison.py
```

This browser journey checks the real upload and download transport. Earlier
callback expiry remains covered by the installed AppTest regression described
above. The original local dependency reuse and sandbox limitations remain part
of that earlier observation.

## Subsequent CI result

All six required PR CI jobs passed in
[run 46298746188](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46298746188).
The engineering job reported **5,211 source tests passed, 45 skipped**, and
**40 browser tests passed, 15 deselected**. The browser suite included the new
installed Build B stale-input recovery and real-download regression. Archive
rebuild, coverage gate, deterministic checks, installed smoke and candidate
preparation also passed.

| Identity | Value |
| --- | --- |
| Reviewed PR head | `aff84d85216bc62b6977b0edd8b36351476221ab` |
| Tested merge preview | `97c1fe1b793e9edb1a84eec17496f44641fb2d7f` |
| Reviewed, tested and merged tree | `417770f65784da402f3db0519cc6d6fad1705e0e` |
| Merged main commit | `d06582fd844ff3ff51d0680d3c691253283f075b` |

The [post-merge CI run](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46303242557)
also passed all six jobs with the same test counts. The remote browser result
closes the transport gap left by the original local sandbox restriction. The
browser result verifies real uploads and downloads. The earlier AppTest result
verifies callback expiry.

No product blocker was reproduced. The checkpoint is complete and feature work
is paused. Reopen maintenance for a specific reproduced blocker. The public
v0.2.9 release and packet remain unchanged. Releases, outreach, social posts and
Pages deployment remain out of scope. These constructed engineering checks add
no independent-use or repeat-use evidence.
