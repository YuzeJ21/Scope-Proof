# Start here: evaluate ScopeProof

ScopeProof helps a technical reviewer explain and revisit an acceptance decision: which
confirmed requirements have candidate evidence, what remains unresolved, and what changed
since the recorded decision. A PM or requirements owner is the proposed report recipient.
These roles and the value of the workflow have not been independently validated.

Begin with the [two-build walkthrough](#follow-the-constructed-two-build-handoff-before-installing).
Then [continue with the installed v0.2.9 release](#continue-the-walkthrough-with-v029) using
the saved review and CI manifests from the same ZIP.

## Inspect a report without installing

**Earlier v0.2.6 example.** The two-build walkthrough linked above is the current starting point.

[Download the constructed report ZIP](https://github.com/YuzeJ21/Scope-Proof/raw/refs/heads/main/docs/examples/offline-handoff/constructed-v026-review.zip),
extract it, then open its `.html` file in a browser. No ScopeProof installation, server or network
connection is needed to read the downloaded report. The current website's evaluation-guide link
leads here; adding this repository download does not require another Pages deployment.

Expect **Action required**, recorded final acceptance **No**, confirmed revision **2**, and blocker
**AC-03**. Inspect the reasons, next action and recorded decision audit. All actors, decisions,
CI metadata and runtime statements are simulated. Repository/head/source links are synthetic and
do not resolve to a genuine reviewed PR. This report is not an importable saved record or an
export of every historical analysis; recorded earlier acceptance is not current authority.

The [sample provenance and regeneration guide](examples/offline-handoff/README.md) identifies the
actual public v0.2.6 exporter, unchanged constructed input and byte-bound presentation disclosure.
The example supplies zero qualifying-review, genuine-use or runtime-verification evidence.

This is an optional evaluation guide, not a request for the project owner to test the product
or supply qualifying reviews. All verification cited below is automated engineering evidence.

## Choose the right version

### Follow the constructed two-build handoff before installing

[Download the two-build walkthrough ZIP](https://github.com/YuzeJ21/Scope-Proof/raw/refs/heads/main/docs/examples/ci-handoff/reader/constructed-ci-walkthrough.zip),
extract it, and open `index.html`. Compare the supplied CI results, inspect their exact-build
snapshots and manifests, and read the next reviewer action. All three moments retain
**Action required** and recorded final acceptance **No** in their saved reviews.

| Moment | Category filter | Row access | CSV header |
| --- | --- | --- | --- |
| Build A | Passed | Passed | Passed |
| Initial Build B | Failed | Explicitly skipped | Passed |
| Build B after the targeted run | Failed | Failed | Passed |

These are the effective results for each build at each moment. The targeted run executes
only row access. The filter failure and header pass retain their initial Build B run citations.

The snapshots came from the existing private `0.2.9.dev0` candidate at `f8be510`.
Every presented page identifies the constructed example. The original report, input and
producer bytes are preserved beneath a documented presentation disclosure. The
[walkthrough guide](examples/ci-handoff/README.md) explains provenance and reproducible packaging.
These fixture results establish no target-runtime verification, human acceptance or customer use.
The older v0.2.6 report above is unchanged. This example is separate from package and site publication.

### Continue the walkthrough with v0.2.9

Install the verified v0.2.9 wheel using the
[README Quickstart](../README.md#published-v029), through the checksum, installation and version
checks. Keep that environment active. If you started its workbench, stop it with `Ctrl+C`.
Open a terminal in the extracted walkthrough directory containing `index.html` and `inputs/`.
Choose a new `walkthrough-reviews` directory and a new `ci-comparison.html` output path.

Import the complete saved Build B review under its original ID. The command prints a receipt
with review ID `c643e15d-4fce-45f6-975d-eff780a093d9` and reviewed commit
`aac2fb06cb315a392e91e432f3d862607c7e9856`.

```sh
scopeproof import-review --input ./inputs/B-review.json --storage-dir ./walkthrough-reviews
scopeproof ci-snapshot c643e15d-4fce-45f6-975d-eff780a093d9 ./inputs/B-targeted-scopeproof-manifest.json --previous-manifest ./inputs/B-scopeproof-manifest.json --storage-dir ./walkthrough-reviews --output ./ci-comparison.html
```

Open `ci-comparison.html` in a browser. Expect one changed test row, with row access moving
from **Explicitly skipped** in run **B** to **Failed** in **B-targeted**. The category-filter
failure and CSV-header pass retain their **B** citations. The saved acceptance section shows
**Action required** and recorded final acceptance **No**. Inspect the two failing checks next.
The report also lists the previous and current manifest digests.

The import preserves the saved record's bytes and rejects an existing record with the same ID.
If you repeat the exercise, choose a new review directory and HTML output path. The run URLs
are illustrative. Read `inputs/B-ci.json` and `inputs/B-targeted-ci.json` for the fixture's
expected and observed values.

To inspect the same review in the workbench, launch it with the imported directory.

```sh
scopeproof-web --host 127.0.0.1 --port 8501 --storage-dir ./walkthrough-reviews
```

Reopen the review ID from the receipt. In **CI status by criterion**, upload
`inputs/B-targeted-scopeproof-manifest.json` as the current manifest. Select
**Compare with a previous CI manifest**, then upload `inputs/B-scopeproof-manifest.json`.
These commands use the installed release and the constructed ZIP inputs. The original
snapshot provenance is recorded in the [walkthrough guide](examples/ci-handoff/README.md).

### Check a linked issue for changes in development

Before analysis, open **Preview requirements from a linked issue** on a public PR.
Choose the same issue and select **Read public issue** to check its update time.
Refreshing the PR alone leaves the recorded issue revision in place.

If the issue has a newer timestamp, compare its description with your draft. For
long descriptions, use the full preview. To replace the draft, confirm the discard
and choose **Stage updated issue description**. Prepare the new criteria and
confirm them before analysis. When the text matches, **Update revision only**
keeps the criterion edits and still requires fresh confirmation. Reading the issue
alone leaves the draft and its confirmation unchanged.

### Prepare a comparison from separate results in development

Use the unpublished development checkout for this route. For the published v0.2.9
package, follow the two-manifest instructions above. Keep the original result files.
The workbench exports normalized results and excludes raw JUnit logs.

From the [development environment](development-environment.md), launch the workbench
with a fresh, private review directory.

```sh
uv run --locked scopeproof-web --host 127.0.0.1 --port 8501 --storage-dir ./walkthrough-reviews
```

**For a first review**, choose **Load deliberately constructed demo**, inspect the
four draft criteria, enter a reviewer, confirm and run the analysis. Use the dashboard to
inspect gaps and open **Report**. The demo uses a placeholder commit. To try exact-commit
test results, use the separate Build B example below.

**For the constructed rerun**, start from the extracted walkthrough ZIP.

1. Select `inputs/B-review.json` under **Saved review record to import**. Inspect and
   confirm the original review before importing. Reopen it, or reopen the existing
   record if it was imported previously.
2. Open **CI status by criterion** and select **Prepare CI results from individual attempts**.
   Upload `inputs/B-ci.json` as **Initial results**. Select **Include a targeted rerun**
   and upload `inputs/B-targeted-ci.json` as **Rerun results**.
3. Review the three mappings. Check the supplying runs and the two failure observations.
   Confirm the tested commit, attempts and mappings. This confirms the comparison inputs
   only. The recorded status remains **Action required** and final acceptance stays **No**.
4. Expect one new failure and one retained failure. The header still passes from B.
   Choose **Group test results by requirement in the HTML comparison** for a recipient
   who wants the current and previous checks beside each requirement. The local
   development version also shows the saved decision, gate effect and evidence
   gap. A passing header check can still require review. Reviewer names and
   decision notes are excluded from these added fields.
5. Download the HTML to read offline. Retain the **CI comparison file** to reopen the
   pair with the same saved review. **Download prepared manifest** keeps the selected
   history and can supply mapping suggestions for a later review of the same PR and
   criteria. Reusing mappings never imports prior outcomes.

**When reports disagree**, inspect **Conflicting results on the reviewed commit**.
Each row identifies the input, test, requirement, outcome and source. Follow the
run references in the HTML report to check the original results. A later file
that lists only a pass cannot establish that an earlier failure was fixed.
A result on another commit and an explicit skip stay out of this comparison.

Open **Review evidence for a disputed test**. Choose the test and the affected
requirement to see the recorded decision, missing evidence and candidate file
locations. This view leaves the active decision form unchanged. In a grouped
HTML report, the requirement ID links to its review summary and the run ID links
to its source record. The local list of candidate files stays in the workbench.

**If an earlier failure disappears**, check **Earlier failures without a current
result**. Locate the prior failing run and check whether the current input omitted
the result, explicitly skipped the test, removed its mapping or only reported it
on another commit. The dashboard counts this separately from pass/fail conflicts.
Check the original source and obtain a result for the reviewed commit.

**To fill a gap in a saved comparison**, reopen it and choose **Fill a missing
attempt in this comparison**. For example, if the current input contains
attempts 1 and 3, supply the original report for attempt 2 from the same run
and tested commit. Check the preview and confirm. The new comparison keeps
the original input as its baseline. A newly supplied failure that contradicts
a pass leaves the result **Unknown**. Download the new file to keep this history.

**To add a later rerun**, choose **Resume from a saved CI comparison file**,
upload the comparison file and select **Append a rerun to this comparison**.
Check the retained run IDs and sources, then supply just the new result. Review
the saved assignments, map any new tests and confirm the preview. A new download
compares the saved current results with the extended history. Keep the original
file to reproduce the earlier comparison.

Appending requires fewer than five saved attempts, all on the reviewed commit,
with the earlier observations for that commit retained in the current input.
A targeted rerun can omit a test. If it declares an existing test, keep all
its saved requirement links, including links to multiple requirements.
The workbench shows conflicting assignments side by side. When preparing a
new comparison, select the intended links for each disputed test explicitly.
You can assign new tests.
If an earlier link changed or an attempt is duplicated, you can still inspect
and download the original comparison. Prepare a separate comparison from
the original reports with one tested commit and the intended assignments.

**For another confirmed review**, upload up to five JUnit XML reports or up to
five single-run ScopeProof manifests. Use one format and one tested commit throughout.
Cite a distinct source URL for each attempt so the saved history can accept later reruns.
After the first rerun, increase **Additional reruns** to include up to three more
reports. Check the columns in the preview before confirming. The report compares
the initial submission with the combined results. For each workflow run, supply
numbered attempts in ascending order. The preview flags gaps before confirmation,
including those identified by GitHub Actions attempt URLs. Check the original
reports for missing attempts even if all supplied checks passed. The dashboard
and offline report retain the warning when you reopen the comparison. In the
grouped comparison, a requirement citing an incomplete run in the current
input shows the missing attempt numbers. If a replacement report drops a test
from a numbered attempt, check that attempt’s original report even when another
run passed. Results split across jobs on the same attempt and reviewed commit
are considered together. Recheck any acceptance or manual verification flagged
there. The reported result and saved decision stay unchanged.

Keep browser or project names on outer JUnit reports. The importer distinguishes
otherwise identical tests by report name and package. Recheck old mapping templates
when using named reports. Each input is limited to 1 MiB. Each JUnit
file can contain up to 512 uniquely identified cases. For JUnit, enter the run ID,
attempt number, tested commit and HTTPS attempt URL. Use the commit actually checked
out by the tests. A merge build may differ from the PR head. Check partial history,
map every supplied test and confirm. Missing results remain unknown and conflicts
require investigation. An omitted or skipped check cannot erase an earlier observation
on the same commit.

**When reusing mappings**, check the changes table for exact test IDs absent
from the uploads, skipped in every reported observation, new to the template or
assigned differently by a supplied report. Select requirements for new and
disputed IDs. No earlier outcome is carried forward. If the test identity
changed, verify the original suite and test attributes before reassigning it.

**To assign a group of JUnit tests**, open **Map unmapped JUnit tests together**.
Filter by part of a test ID, inspect the list, choose a confirmed requirement and
select **Assign**. A blank filter includes every remaining reported test. Existing
assignments and tests absent from all supplied attempts stay out of the group.
Check the individual assignments before confirming the preview.

**For a downloaded CI artifact**, choose the original report-only ZIP under
**Initial results** or **Rerun results**, then select one report by its path. A ZIP
may contain up to 32 entries including folders, 4 MiB compressed and expanded, and
1 MiB per report. Use ordinary, unencrypted XML or JSON files with simple relative
paths. For a mixed artifact, supply the individual report instead. ScopeProof reads
the ZIP in memory, checks its structure and validates the selected report. Other
files are excluded. Choosing another report, even one with identical contents,
requires a new confirmation. Keep the ZIP for provenance. Only normalized results
are included in the prepared manifest.

To check a ZIP locally, open **ZIP and report fingerprints** and enter the expected
SHA-256 from the original artifact record. A mismatch stops preparation. When
inspected GitHub metadata contains a matching digest, the workbench identifies
the run and matching unexpired artifacts. A match covers the archive bytes only.
If a report cites another GitHub run, check the warning and compare both sources
before confirming. Verify the individual attempt and tested commit independently. Replicating the file
names or using a newly compressed ZIP does not reproduce the original archive.

On a live public PR, an explicit GitHub refresh can preview up to 20 matching runs and
up to 20 artifacts for a run. This is also available when adding a rerun or
filling a missing attempt in a saved comparison. With a JUnit report selected, inspect the matching
attempt and use **Copy run** to fill in its run ID, attempt number and URL for the
initial results or rerun. This clears the tested commit field. Verify the checkout
used by that attempt before entering the SHA. The attempt view does not download archives, authenticate
the supplied files, or infer the tested commit. If GitHub is unavailable, use local
files with their original source references. A changed PR requires a new review.

### Published and development packages

**v0.2.9 is the default evaluation download.** The [GitHub Release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9)
is tagged at `33e4a714305b6fadfbe503484eda06215a04c6c2`. Download the wheel, source archive and
checksum file there. Follow the [README Quickstart](../README.md#quickstart) to verify the wheel
before installing. Current source reports **0.2.10.dev0**, unpublished.

| Path | Identity and capabilities |
| --- | --- |
| Published **v0.2.9** — default evaluation download | [Publicly verified release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9). Adds CLI snapshots and CLI/workbench comparisons for two CI manifests on the same reviewed commit, including a [CI follow-up summary](#download-a-ci-snapshot). Writes v9. |
| Current source **0.2.10.dev0**, unpublished | Development checkout. Use the v0.2.9 tag or release downloads for the verified release. |
| Published **v0.2.8** — earlier verified release | [Publicly verified release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.8) from `7c5603fc59b1e33b199a4f9b3219f11b47eeec7d`. Adds the read-only [CI status view](#inspect-ci-status-for-a-reviewed-build) and [offline CI snapshot](#download-a-ci-snapshot). Writes v9. |
| Published **v0.2.7** — earlier verified release | [Publicly verified release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7) from `e099679ed63309716a7ce4726557ef794bfd5c80`. Includes native v0.2.6 history compatibility, CSV/HTML revision labels and bounded event-scan repair. Writes v9. |
| Published **v0.2.6** fallback | [Publicly verified release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.6) from `68f5c7af9cdaafe97ab72c1a7f6c8784f65a44e1`. Includes decision overview, offline HTML, acceptance rationale, source-conflict explanations and saved requirements comparison; see [v0.2.6 changes](../CHANGELOG.md#026--evaluation-release-build). Writes v9. |
| Historical private **0.2.7.dev0** candidate, unpublished | Its source, version and artifact identities remain historical; it is not final v0.2.7 or public-download verification. The no-install example separately retains its actual public v0.2.6 producer and unchanged input. See the [sample guide](examples/offline-handoff/README.md). |
| Published **v0.2.5** earlier release | [Evaluation release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.5) from `72cac01ea6abb99beaf714396eb610fa39fe84f0`. Writes v9. |
| Published **v0.2.4** | [Earlier release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.4). Writes v5. |
| Historical private **0.2.6.dev0** candidate, unpublished | The [fixed-source packet](releases/v0.2.6-dev0-evaluation-candidate.md) records this development artifact's identities and constructed checks. It is not the final v0.2.6 build or a public-download verification record. |
| Historical private **0.2.5 candidate**, PR #221 | Prepared at `4f12ae02dee277705d17ac6ab94f0a74f99be346` with its own v5 upgrade evidence. See the [dated guide](releases/v0.2.5-evaluation-candidate.md). |

Keep each candidate's recorded identity intact. Final v0.2.7 was rebuilt and verified separately;
its public archives are not renamed development archives.

Back up local reviews before switching versions. The default store is `~/.scopeproof/reviews`.
Do not point an older release at newly saved v9 records or assume downgrade compatibility.
Complete saved records can contain requirements, source excerpts and asserted reviewer details;
share them only when those contents are appropriate to share. Recorded identity is not authentication.

## Inspect CI status for a reviewed build

In the v0.2.9 workbench, run analysis or reopen a saved analysis, then open
**CI status by criterion** above **Summary & Export**. Use a JSON manifest from a CI source
you trust. The panel supplies the review identity and confirmed criteria digest to match.
Manual uploads remain in the workbench session. ScopeProof does not authenticate the producer,
retrieve the referenced runs, or use the manifest to verify criteria or make gate decisions.
The [simulated CI pipeline](#open-simulated-ci-status-from-a-local-folder) can also hand off
manifests through a trusted local folder when you explicitly enable it on a loopback workbench.

```json
{
  "schema_version": "criterion-ci-status-v1",
  "repository": "example/project",
  "pr_number": 17,
  "criteria_sha256": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
  "expected_tests": {
    "AC-01": ["category_filter"],
    "AC-02": ["row_entitlement"]
  },
  "runs": [
    {
      "run_id": "initial",
      "head_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "source_url": "https://ci.example.invalid/runs/initial",
      "outcomes": {
        "category_filter": "passed",
        "row_entitlement": "skipped"
      }
    }
  ]
}
```

Replace the example identity and digest with the values from the review. Map the confirmed
criterion IDs to stable test IDs. Use a distinct run ID for every attempt, a full commit SHA,
and an HTTPS link to the run. Omit an outcome if it is unknown. Use `skipped` only when the
source explicitly reports the omission. The manifest is limited to 1 MiB, 100 runs,
and 4,096 criterion-to-test mappings.

An exact-build pass or failure stays visible if a targeted run skips that test. Conflicting
exact-build results show **Unknown**. Observed results for another build show **Stale**
when the manifest has neither an exact-build result nor an explicit skip. An unmapped
criterion or a missing outcome is **Unknown**. Use the per-test rows to see mixed results
and trace the source runs.

### Download a CI snapshot

Choose **Download CI snapshot** in **CI status by criterion** when the manifest includes
a run for the full reviewed commit and matches the confirmed criteria. Open the HTML
file in a browser to read it offline. It includes the review identity, confirmed criteria,
reported test results and their reasons, and links to cited CI runs. Older runs can still
explain a result marked **Stale**. A manifest containing only older runs remains available
for inspection in the manual upload view.

The snapshot identifies the manifest by its SHA-256 and shows how it was supplied.
The run links are provided by that external source. Opening the report loads no external
resources. Following a run link requires network access. The snapshot does not record
verification or acceptance. The standard acceptance report remains a separate download.

If the configured manifest is replaced or removed, refresh the CI panel before downloading.
For a manual upload, use the button shown after the upload is processed. Resolve pending
review inputs before downloading a current snapshot.

v0.2.9 also shows **CI follow-up** in the workbench and snapshot. It lists
tests with a failure, explicit skip, stale result, or unknown result, along with the mapped criteria,
reason, and cited runs. Criteria without a supplied test mapping are listed separately. Passing tests
remain visible under their criteria.
On narrow screens, each snapshot table scrolls horizontally within the report. Focus the table
region to scroll it with the keyboard.

### Export a CI snapshot from the CLI

The v0.2.9 CLI supports a repeatable export for a saved active analysis.

```sh
scopeproof ci-snapshot REVIEW_ID ./manifest.json \
  --storage-dir ./.scopeproof/reviews --output ./handoff/ci-status.html
```

Supply a local JSON manifest up to 1 MiB and a new `.html` path. The repository, pull request, and
confirmed criteria must match the saved analysis, and the manifest must contain a run for the
reviewed commit. The snapshot identifies this source as **Local file** and hashes the supplied bytes.
The command rejects missing or pending reviews, mismatched manifests and existing output files.
It keeps the saved review and manifest bytes intact. Test execution and acceptance stay in their
existing workflows.

### Compare two CI contexts for the same reviewed commit

The v0.2.9 CLI supports an explicit previous input on `ci-snapshot`:

```sh
scopeproof ci-snapshot REVIEW_ID ./current-manifest.json \
  --previous-manifest ./previous-manifest.json \
  --storage-dir ./reviews --output ./handoff/ci-comparison.html
```

Both local JSON files must match the same saved active review, confirmed criteria and
reviewed commit. Each is limited to 1 MiB. Omitting `--previous-manifest` keeps the
ordinary single-snapshot export. Existing output files and pending reviews are refused.

The comparison shows each test once, with previous/current mappings, effective status
and cited runs. It also shows introduced, absent, changed and retained run records,
including each record's reported commit, URL and outcomes. A reused run ID with different
data is a changed assertion. Previous/current mean the supplied file order, not verified
execution chronology. The report records both manifest digests and the unchanged saved
acceptance status; it does not authenticate results or alter review evidence or gates.

For the existing simulated B review, compare `B-scopeproof-manifest.json` with
`B-targeted-scopeproof-manifest.json`. Row access changes from explicitly skipped to
failed. The category-filter failure and header pass retain their initial-B citations;
the targeted run's explicit skips do not erase those earlier exact-build results.
An A-only manifest cannot serve as the previous input for a B review. Cross-head
comparison remains outside this workflow.

#### Move a comparison between the CLI and the workbench in development

The local development CLI also writes the saved comparison file accepted by
**Resume from a saved CI comparison file**. A comparison file contains both
original manifests, including source URLs and supplied test results. Keep it with
the matching saved review. Use new file paths for each output.

```sh
scopeproof ci-snapshot REVIEW_ID ./current-manifest.json \
  --previous-manifest ./previous-manifest.json \
  --format comparison-json --storage-dir ./reviews --output ./handoff/pair.json

scopeproof ci-snapshot REVIEW_ID --saved-comparison ./handoff/pair.json \
  --format grouped-html --storage-dir ./reviews --output ./handoff/by-requirement.html
```

The second command also accepts a comparison downloaded from the workbench.
Omit the format flag for the standard HTML comparison. The same review ID,
tested commit and confirmed criteria revision are required. Original manifest
files are unnecessary when the comparison file is supplied.

#### Compare from the workbench

In v0.2.9, open **CI status by criterion** for the reviewed build
and load its current CI manifest, either by upload or from the configured local folder.
Select **Compare with a previous CI manifest**, then upload **Previous CI status manifest**.
The previous input is never selected automatically. Both inputs must match the same
confirmed criteria and exact reviewed commit; each is limited to 1 MiB.

If the current upload contains only older runs, use the **Stale** results and cited runs
for context. Replace the **CI status manifest** upload with one containing a run for
the reviewed commit shown in the panel. Then select **Compare with a previous CI manifest**
and upload the previous input again. On development source, the comparison and snapshot download
controls are hidden until the current manifest contains a run for that commit.

The workbench shows each test's previous/current result, mappings and supplying runs,
along with run-record changes and both input digests. Run records include both reported
outcome maps: `{}` means an empty map; **No previous run** or **No current run** means the
record is absent on that side. A changed assertion can retain the effective result supplied
by another run. Choose **Download CI comparison**
to open the complete HTML report offline. The report includes both source assertions
and the recorded acceptance state, with the same boundaries as the CLI comparison.

Replacing or removing either input, changing reviews or leaving comparison mode expires
older downloads. The configured current file is checked again when downloading. Pending
review drafts and conflicting source observations keep the existing export safeguards.
Resolve those inputs and use a fresh download; neither comparison nor download saves a
new review decision. This control is absent from the published v0.2.8 package.

The [consolidated development candidate guide](releases/v0.2.9-dev0-consolidated-candidate.md)
describes the separately retained, unpublished CI package and its exact-source bindings.

See the [comparison boundary and example](development/ci-context-comparison.md).

### Generate manifests with the simulated CI pipeline

From the development checkout with dependencies installed, run the constructed CSV export
rehearsal. Use a new output directory.

```sh
python -m scripts.simulate_ci_manifest ./simulated-ci-output
```

The script creates two fixture Git commits and runs the category filter, row access, and
CSV header checks against synthetic data. The criterion-to-test mapping is set before
execution. The runner writes the raw CI records and validated ScopeProof manifests together
with the ticket and source diff. It also stages exact-build manifests in `manifests/` for the
optional local handoff. A successful command means the rehearsal ran and produced its artifacts.
The failed checks in the table are intentional fixture outcomes.

| Generated manifest | Included runs | Category filter | Row access | CSV header |
| --- | --- | --- | --- | --- |
| `A-scopeproof-manifest.json` | Build A | Passed | Passed | Passed |
| `B-scopeproof-manifest.json` | Build A and initial Build B | Failed | Explicitly skipped | Passed |
| `B-targeted-scopeproof-manifest.json` | Build A, initial Build B, and targeted Build B | Failed | Failed | Passed |

### Open simulated CI status from a local folder

To observe the targeted run arrive after opening B, prepare both constructed reviews and their
initial CI manifests with one command. Preparation requires a new output directory. If you already used the
default command above, choose a different output path throughout this example.

```sh
python -m scripts.simulate_ci_manifest --prepare-workbench ./simulated-ci-output
```

This mode runs only the initial A/B jobs, uses the emitted constructed criteria confirmation,
and saves both confirmed reviews under `reviews/`. Their initial manifests are under
`manifests/`. The command prints the A and B review IDs and a copyable loopback launcher command
using those two folders. Run the printed command in your shell, or in PowerShell on Windows.
The equivalent command using the installed launcher is:

```sh
scopeproof-web --host 127.0.0.1 --port 8501 \
  --storage-dir ./simulated-ci-output/reviews \
  --ci-manifest-dir ./simulated-ci-output/manifests
```

Use a trusted local directory with a canonical path that does not traverse symbolic links.
Reopen A or B using its printed review ID and open **CI status by criterion**. The panel reads
the matching build and confirmed criteria directly from the configured folder. A manual upload
takes precedence while it is present. The folder handoff is available only on explicitly
configured loopback workbenches.

With B open, publish the targeted run from a second terminal.

```sh
python -m scripts.simulate_ci_manifest --publish-targeted ./simulated-ci-output
```

The runner rechecks the initial artifacts before publishing the targeted handoff. Select
**Refresh CI status** in B to see row access change from **Explicitly skipped** to **Failed**.
The filter failure and header pass remain visible at the same reviewed commit. Download
the CI snapshot before and after the targeted run to compare the reported outcome and
its cited run offline.

The handoff reads only the configured local folder. The example run links use
`ci.example.invalid`, and the simulated CI runner executes outside the workbench. The panel
uses the manifest for session display and leaves saved reviews, verification evidence, and
acceptance decisions untouched.

The existing manual preparation path remains available. In another new output directory, run
`--initial-only` to generate A/B artifacts without saved reviews, then create the reviews yourself:

```sh
python -m scripts.simulate_ci_manifest --initial-only ./manual-simulated-ci-output
for build in A B; do
  scopeproof review \
    --fixture "./manual-simulated-ci-output/${build}-fixture.json" \
    --requirements ./manual-simulated-ci-output/ticket-requirements.txt \
    --criteria ./manual-simulated-ci-output/criteria.json \
    --confirmation ./manual-simulated-ci-output/confirmation.json \
    --storage-dir ./manual-simulated-ci-output/reviews
done
```

Launch with that directory's `reviews/` and `manifests/` paths, and use the same directory for
`--publish-targeted`. The default runner still generates all three runs without preparing saved
reviews. Manual JSON upload also remains available without configuring a manifest folder.
All these paths use simulated actors, confirmation and CI outcomes.

## Run the released source

Check the v0.2.9 release tag and the verification record below before using released source.
Use a new directory, Python 3.11–3.13 and [uv](development-environment.md):

```bash
git clone https://github.com/YuzeJ21/Scope-Proof.git ScopeProof-evaluation
cd ScopeProof-evaluation
git checkout --detach v0.2.9
uv sync --extra dev --extra research --locked
uv run scopeproof --version
uv run scopeproof benchmark
uv run scopeproof-web --host 127.0.0.1 --port 8501
```

Confirm that the checked-out commit matches the source named in the Release entry; the launcher
reports version `0.2.9`. The private `0.2.7.dev0` candidate remains historical and unpublished.
For the earlier verified v0.2.6 fallback source, replace the checkout command with
`git checkout --detach 68f5c7af9cdaafe97ab72c1a7f6c8784f65a44e1`. That launcher reports `0.2.6`.
Stop either launcher with Ctrl+C.

## One constructed review, then a handoff

1. Choose **Load deliberately constructed demo**. Keep its constructed source label; if an
   actor field is needed, use an explicitly constructed label rather than a real approval claim.
2. Inspect the four criteria and choose **Apply edits and confirm criteria**, then
   **Run deterministic analysis**. Confirmation is explicit even in a demo.
3. Inspect the candidates and missing evidence. Expected findings are Strong candidate for
   CSV export, Weak candidate for active filters, and No candidate for failure handling and
   `research_exported`. **Action required** is the expected outcome. Do not accept missing work
   just to make the status green. Static test candidates do not prove test execution.
4. Inspect a candidate's exact-head reference and download a report. Confirm the local save
   status before leaving. Reopen the saved ID through **Resume a saved review**; the record
   retains its original decisions and history.
5. Choose **Prepare saved review download**, then **Download saved review
   record**. This complete record is different from an analysis-report JSON download.
6. Start a recipient workbench on a different port and with a separate review folder.
   For an installed v0.2.9 wheel, run
   `scopeproof-web --port 8502 --storage-dir "./recipient reviews"`. In a source checkout,
   prefix the command with `uv run`.
   Upload the record, choose **Inspect uploaded review**, inspect its
   repository/head/confirmation/history, then explicitly consent and choose
   **Import inspected review**. Finally select its ID and choose **Reopen local review**.
   Import alone must not replace open work. A collision or the currently open ID is rejected;
   do not rename the JSON or erase an existing review to bypass it.

The sender-to-recipient path is already exercised by the installed-browser tests; no new human
participation is required to complete this engineering milestone. For real public PRs, use the
[confirmed-source workflow](../README.md#public-pr-cli-workflow). A constructed rehearsal never
becomes a genuine review by substituting a real person's name.

## What is verified, and what is missing

The [v0.2.9 release](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9) points to `33e4a714305b6fadfbe503484eda06215a04c6c2`.
On November 27, 2026 (Toronto), all three assets were downloaded in a signed-out browser.
Their bytes matched the approved [main CI packet](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46097447138/artifacts/15244759635)
and the release asset digests. Both archive hashes also matched the published checksum list:

| Asset | SHA-256 |
| --- | --- |
| `scopeproof-0.2.9-py3-none-any.whl` | `60efa0234b0e3f424b2b65749de4b011b866784529a42fb48f9bfa0a1653bfc9` |
| `scopeproof-0.2.9.tar.gz` | `48077b7f1c0e5d0edd95f1d0c21d4faf3329fb9a5d017bff839d456772919b2e` |
| `SHA256SUMS.txt` | `17037746de8dd53fab6c7d930e2551ee9c99bf668e7984d5518f3b47bc44c1f3` |

Each downloaded package was installed into a separate fresh Python 3.12 environment on macOS
arm64, with dependencies resolved from a local cache. Dependency checks, both version commands,
the installed core fingerprint, and the review and comparison benchmarks passed in each.
[Release-source CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46097447138) separately passed 5,205 source checks, 39 browser checks,
compatibility checks, and archive rebuild parity. These observations cover the tested paths
and environments.

The [v0.2.8 Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.8) records
completed publication from `7c5603fc59b1e33b199a4f9b3219f11b47eeec7d`, all three final assets, and automated anonymous-download,
checksum and fresh-install checks. The
[release-source CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/44805911264)
records the automated checks for the release commit.

The [v0.2.7 Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7) records
completed publication from `e099679ed63309716a7ce4726557ef794bfd5c80`, all three final assets,
anonymous download/hash checks and fresh isolated installations from both public archives.
Its [release-source CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42547822181) passed
4,888 tests, 38 intentional skips and 95.5192% coverage, with seven installed CLI checks,
34 browser-suite checks and Python 3.11/3.13, Windows and locked-environment lanes.
Separately, the exact final wheel passed eight fresh browser cases across seven journey families.
Public-archive installation checks ran on macOS/Python 3.11; Windows CI is not evidence of fresh
Windows installation from those downloaded bytes. These counts belong to the release source,
not later documentation commits. Earlier package checks and private `0.2.7.dev0` candidate
results are separate historical evidence.

The completed public verification in the
[v0.2.6 GitHub Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.6) binds
the public wheel, source archive and checksum manifest to final source
`68f5c7af9cdaafe97ab72c1a7f6c8784f65a44e1`. The release-source main checks passed 4,842 tests
with 95.5067% coverage; installed verification passed seven CLI checks and 32 browser-suite checks.
These are constructed engineering checks, not a count of independent users or full end-to-end
journeys. Current source changes, private candidate checks and earlier-release results do not
establish those published bytes' identity or installed behavior.

The [native v0.2.6 compatibility assessment](audits/2026-11-07-native-v026-compatibility.md)
records the permanent regression outcome completed in PR #272 at main
`069af259ac17b6c555d10b10f36e7211b068aac4`. Its
[resulting-main CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42428549217) passed
4,860 tests, 36 intentional skips, 95.5067% coverage, seven installed CLI checks and 32 browser-suite
checks. That corpus protects future development readers; it does not expand compatibility to every
historical environment or establish downgrade support. The completed PR #273
[revision-label correction](audits/2026-11-07-historical-report-revision.md) uses a selected
analysis's recorded revision in CSV/HTML, preserving `unknown`; it does not turn an analysis-only
report into a complete current review. Pending current-state exports remain blocked. Dedicated
historical JSON/Markdown reports and available download controls are unchanged.

PR #273 resulting main `1d1358097dc34c69c68e93dc5d45066ff4506b1e` passed
[main CI attempt 2](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42441483388/attempts/2):
4,872 tests, 36 intentional skips, 95.5067% coverage, seven installed CLI checks and 32 browser-suite
checks. Attempt 1 retained a 10-second browser-observer timeout before Reopen; two fresh local
journeys passed unchanged before the one failed-job retry. That passing retry did not establish
the synchronization mechanism was fixed. The completed PR #274
[observer investigation](audits/2026-11-07-browser-observer-reopen.md) separates three further
natural baseline passes from a controlled signal-loss replay with the real installed app.
The narrowly supported repair changes only the test's ID commit wait, retaining actual validated
reopening and saved-state/history checks. The exact natural Streamlit transition remains unproven.
PR #274 resulting main `37799a04942e2926bf9c73882a9e0f4e1e44698f` passed
[main CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42450620236): 4,872 tests,
38 intentional skips, 95.5067% coverage, seven installed CLI checks and 34 browser-suite checks.
PR #275 resulting main `388b7dae276253ac015efd852cd510bc3999f9fd` passed
[CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42490554348): 4,872 tests, 38 intentional
skips, 95.5067% coverage, seven installed CLI checks and 34 browser-suite checks. The separately
authorized [Pages run](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42494611672) then deployed
that exact revision. All 12 public files matched source; 20 link destinations, five viewport sizes,
transcript navigation, video playback and captions passed automatic checks. Form creation routes
require GitHub sign-in; none were submitted. That publication left the v0.2.6 package unchanged.

PR #276 completed the no-install sample; its actual v0.2.6 export provenance remains intact.
PR #277 completed the bounded event-scan repair at resulting main `944c791`; see the
[measurement and limits](audits/2026-11-08-history-event-validation.md). Constructed engineering
evidence establishes no customer workload or responsiveness guarantee. The exact `388b7da`
Pages deployment was separate from final package distribution, which did not deploy it.
The v0.2.7 entry-point update was published in [Pages run 42841593805](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42841593805) from `e803614`.
The run identifies that historical site revision separately from the immutable v0.2.7 package
source. The sample and earlier media retain their original producers.

The historical [v0.2.5 public verification record](releases/v0.2.5-public-verification.md) records the downloaded
wheel, source archive and checksum manifest. Both archives passed fresh installation, benchmarks,
and workbench health checks. The downloaded wheel passed the installed CLI checks and a concurrent
sender-to-recipient Chromium handoff. The [release-source CI run](https://github.com/YuzeJ21/Scope-Proof/actions/runs/41900982073)
passed 4,766 tests and 28 browser-suite checks. That browser total includes installed workbench
cases, constructed selection checks, and helper checks.

This verifies engineering behavior on constructed cases. It does not establish time saved,
customer value, independent repeat use, accessibility conformance or a completed beta. The frozen
R-002 candidate result remains 5/20 research criteria, not a production accuracy estimate.
Source can be missed; candidate presence cannot establish correctness. The evaluation-only
[use policy](../USE_POLICY.md), public-only source access and asserted identities limit adoption.

See the [November 2 product assessment](commercialization/product-direction-2026-11-02.md) and
[next-stage roadmap](../ROADMAP.md#current-priorities--2026-11-07). Stage 2 remains active;
Stage 3 stays dormant with external-evidence counts at zero. The v0.2.9 release and
public-download verification are complete. The [manual Pages workflow](https://github.com/YuzeJ21/Scope-Proof/actions/workflows/pages.yml)
records separate publication of the site source. No external contact, personal testing or
qualifying reviews are requested.
