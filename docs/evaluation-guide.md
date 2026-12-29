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

### Work through the reviewer queue in development

Start with **Resume a saved review** → **Load saved review details**. The
**Review inbox** shows the next action on each saved PR on this page. Filter
by **Revisit acceptance** to find recorded decisions with unresolved evidence.
Choose **Open AC-…** to inspect the affected requirement. An unassigned JUnit
failure stays with the review until a reviewer establishes its mapping.
Loading details reads up to ten records of at most 1 MiB each. Reload after
edits. Opening checks the saved record again. This view excludes live GitHub
updates and temporary CI uploads.

To compare builds saved on different pages, use the PR URL to find matches
on one page and choose **Keep matches from this page**. Repeat on another
page or pick IDs under **Reviews across pages**. Choose **Load selected inbox**
to read just those records together, then **Use visible selection for handoff**.
The list holds up to ten IDs in this session and resets if the saved inventory
changes. Check for unavailable details before preparing the handoff.

Use `scopeproof inbox --review-id first --review-id latest` to load specific
IDs together from the CLI. The local CLI shows the same priorities with `scopeproof inbox --page 1`.
Use `--storage-dir` for a custom folder and `--query` for a repository, PR URL
or head on that page. A null work item means the details were unavailable.
The existing `scopeproof list` command still lists only IDs and the storage path.

To hand off several PRs, choose **Saved reviews to hand off** in the inbox.
Read each head and revision separately, including exceptions, unassigned JUnit
issues and prerequisites for a decision. Use **Requirement to inspect** to open
any listed check. **Download review handoff** validates every selected record
again and saves one JSON summary. A changed or missing record blocks the whole
download. Reload details before making a fresh selection.

On a machine without those records, choose **Compare two review handoff
files** or run `scopeproof compare-handoffs A.json B.json`. Choose two
review summaries up to 1 MiB each. File order is yours. Inspect changed
decisions, prerequisite and JUnit warnings and builds present on only one
side. A missing build says nothing about revocation. Check IDs are paired
only within matching saved scopes with full commits, confirmed criteria
and active analyses. **Download file comparison** includes both input
digests, review identifiers and the changed check summaries. Verify the
original records before acting. Neither file can restore acceptance.

When the PR appears under different review IDs or revisions, use
**Inspect builds for the same PR** or add `--inspect-builds ID_A ID_B`.
Choose the IDs in file order. Both must describe the same repository,
PR and source type. Check each build’s recorded decisions, outstanding
checks and JUnit warnings separately. **Download build inspection** keeps
both file digests and only those two records. A repeated check number
does not establish that the requirement stayed the same.

Use **Prepare blank worksheets** to choose open checks across several
saved PRs. Review the exact wording, then opt in to a private ZIP with one
JSON worksheet per chosen review. Open the original ZIP in **Fill a
verification file** with the same reviewer. Under **Worksheets in this ZIP**,
switch between reviews and check unfinished counts. **Prepare return ZIP**
includes partial observations across all worksheets. Review the list before
opting in. Reopen that ZIP to continue later. Switching worksheets keeps
observations separate, including checks with the same ID.

Use **Jump to a worksheet check** to find missing fields and compare cases
that share an artifact reference. The inbox and CLI also flag matching
reference text on eligible returns. Only file numbers, check IDs and
difference flags are shared. Verify the build and execution for each check.
One report can legitimately cover several cases. Different result text
alone does not establish a contradiction.

Choose that return ZIP under **Returned verification sheets** or supply
`--return-sheet scopeproof-returns.zip` in the CLI. Only original ScopeProof
ZIPs are supported. If you unpack the files, return the individual JSON
worksheets together. Keep each worksheet under 512 KiB. ZIP checks confirm
the file structure only. Check the sender and source separately.

The original assignment ZIP contains questions and review identifiers. It omits prior observations,
evidence excerpts and CI files. To include CI context, select status
manifests together and inspect the matches by PR, commit and confirmed
requirements. For two reports on a worksheet, identify the current one.
Review missing results and conflicts before assigning the checks.

In both CLI commands below, optionally add `--plan-ci REVIEW_A current.json`
or `--plan-ci REVIEW_A earlier.json --plan-ci REVIEW_A current.json`. Repeat
for other reviews as needed. Worksheets, the plan and missing-check reissues
carry only the ordered CI fingerprints. Keep the exact files separately
to match with `--manifest` when inspecting returned observations.

In the CLI, omit `--choose` to list available checks first. Review the file
list with the selected IDs and repeat with its `preview_sha256` to create
a new archive. A change to any selected record requires another preview.

```sh
scopeproof handoff REVIEW_A REVIEW_B --plan-checks --reviewer QA \
  --choose REVIEW_A AC-01 --choose REVIEW_B AC-02
scopeproof handoff REVIEW_A REVIEW_B --plan-checks --reviewer QA \
  --choose REVIEW_A AC-01 --choose REVIEW_B AC-02 \
  --sheet-zip PREVIEW_SHA256 --output worksheets.zip
```

To look for tests before assigning them, select **Find tests for selected
checks** or add `--candidate-zip reports.zip` to the preview command.
The search covers up to 256 sentences and needs no prior test mappings.
Check titles that match several requirements, opposing results and checks
without a lead. Add `--title-sentence REVIEW_A AC-01 1` to inspect the case
positions for one sentence. Use `--term export_rows` for a manual search,
or `--name-request` and then `--name-reply names.json` with a trusted
offline assistant. No names or results enter the worksheet. Omit the
search options to preview and issue the original plan.

Keep **Download worksheet plan** separately or save the CLI preview as
`plan.json`. The plan includes IDs and fingerprints. Use **Compare with
worksheet plan** before recording decisions, with the original reviewer and
the same unchanged records. Check missing, incomplete, changed, repeated and
unexpected work separately. Only missing checks appear in the optional new
ZIP. Keep partial returns and use the original plan again for the full set.
A matching plan cannot authenticate a sender or verify an observation.

```sh
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA --worksheet-plan plan.json \
  --return-sheet returned-a.json
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA --worksheet-plan plan.json \
  --return-sheet returned-a.json --missing-zip PREVIEW_SHA256 --output missing.zip
```

**Check selected public PRs** (CLI `handoff REVIEW_A REVIEW_B --check-public`)
requests metadata once per eligible public PR, without credentials. Use it
to find changed heads, bases and tracked PR descriptions. Only confirmed
reviews originally loaded from public GitHub are eligible. A listing failure
leaves the source unknown. The result is a point-in-time comparison. Check
linked issues, fresh CI and files separately. Reopen conflicting records to
refresh their source before preparing new work. Earlier decisions stay saved.

For a dated GitHub issue, choose **Check a linked issue through this PR**
then **Compare linked issue with saved requirements**. The CLI equivalent
is `handoff REVIEW_A REVIEW_B --check-issue-source REVIEW_A`. The selected
PR must reference the issue in the current closing-reference preview. Other
selected reviews of that issue appear for comparison without fetching their
PRs. The report distinguishes a newer timestamp from a wording difference
that could reflect local edits. Reopen the review, refresh the PR and confirm
the requirements again. Matching code cannot resolve an issue discrepancy.
A closed issue or exact phrase match cannot establish a test outcome.

Use **Follow one requirement across builds** to compare multiple saved
analyses with one selected build. Choose the requirement on that build.
Check changed fields and missing IDs. Identical wording under another ID
is shown independently even when an old ID has been reused. Open any
listed requirement to inspect its own record. The comparison download
omits wording, names and notes. Build order does not imply chronology.

If wording and IDs both changed, choose **Other build to inspect** and
select the second requirement yourself. Read the decisions and citations
side by side. **Show saved source excerpts** reveals the local text at each
cited location. A missing location could mean moved code or a different
evidence selection. The download omits paths, source text and reviewer notes.
Use `scopeproof handoff A B --compare-checks A AC-01 B AC-03` for the same
summary. The comparison never carries a decision from A to B.

Select **Compare test links** here or under **Compare saved requirements**.
Choose one confirmed requirement per build and the corresponding CI manifest
for each. For the CLI add `--test-links A.json B.json` to the command above.
Each file needs its own matching requirements and a run on its reviewed commit.
Changing the pair within the saved requirements view keeps both reports.

Read A’s test list first. **Linked elsewhere in B** means the same test ID
appears under another requirement, even if that test passed. **Absent from B**
means no declared link anywhere in B. A declared test with no result still
has a position. Check the numbered runs for conflicts, skips and results on
other commits. **Show local test IDs** reveals names for local inspection.
The download includes positions and fingerprints and omits names and wording.
Confirm what the tests assert before relying on any reported result.

If you don’t know where a rule moved, choose **Find related rules across
this build** before selecting the other requirement. Read the sentences
that match literally or share at least two words. The list can show one
sentence in several requirements. Selecting a lead opens the evidence
comparison and verification questions. No selection or decision transfers.
Use `scopeproof handoff A B --trace A AC-01 --find-rules B` for a private
list with the corresponding comparison commands.

For rewrites, **Ask a local assistant about rewrites** offers a request
containing the anchor and all confirmed wording from the other build.
Inspect it before copying. Use a local assistant with tools disabled.
The CLI accepts `--reviewer QA --rule-request` and `--reviewer QA
--rule-reply reply.json` on the same search. Suggestions can point only to
listed sentences. The list shows up to 20 leads. Larger builds and rules
without a lead can still be compared manually.

Use **Compare individual rules** to choose one sentence on each side, even
when the order and other rules changed too. Compare proposed checks against
both complete requirements. In the CLI, add `--rule-pair 1 2` to compare the
first sentence in A with the second in B. These private guides stay local.

Choose **Build for this rule** to prepare a fresh worksheet for one open
check. It includes that build’s full requirement and the cases generated
for its selected sentence. The other side stays out of the ZIP. A single
rule may leave other parts of the requirement unverified. If no specific
cases are available, you can still issue the full check with a blank
observation. In the CLI add
`--reviewer QA --plan-side other` (or `anchor`) to the `--rule-pair`
command. Keep the redacted plan and repeat the command with
`--sheet-zip PREVIEW_SHA256 --output rule.zip` using its preview digest.

Before issuing the worksheet, choose **Look for tests for this rule** or
add `--candidate-zip reports.zip` to the preview. The search looks for two
distinct words from the selected sentence in a JUnit test title. Inspect
duplicate reports, contradictory outcomes, skips and zero assertions at
the original member and case positions. Check the actual job and checkout
separately. To search another name, add `--term export_rows` or preview
`--name-request` and supply `--name-reply names.json` from a trusted offline
assistant. The request includes only that sentence and a reference bound
to the comparison, reviewer and reports. Omit the ZIP and name options
when issuing. No matching title becomes a mapping or observation.

For optional help choosing sentences, turn on **Suggest sentence pairs locally**.
Review both texts before copying the request to a local assistant with tools
disabled. Paste the JSON reply and choose which pair to inspect. The CLI
equivalents are `--reviewer QA --rule-request` and `--reviewer QA --rule-reply
pairs.json`. Suggestions can only point to existing sentence numbers.
ScopeProof generates the questions locally and sends nothing to a model.

Choose **Check new CI across reviews**. You can reuse a JSON file from
**Download CI comparison file** for its original review alongside reports
for other PRs. Check the previous and current fingerprints in saved order.
For two separate manifests, choose the current file explicitly. In the CLI,
`--plan-ci REVIEW_A comparison.json` replaces both files for that review.
Use `--manifest comparison.json` on return if both planned inputs match
in that order. For inputs shared across reviews, supply the individual
manifests instead. Each embedded manifest still has a 1 MiB limit.

Each **Inspect** button opens that requirement with the
selected review's inputs. A reported pass can still appear here after
a mapping disappears or a parallel job skips the test. Compare any changes
with the original decision. No saved acceptance or gate changes on inspection.

After saving a criterion decision, choose **Next undecided CI check** in
the reviewer queue to open another flagged requirement on the same build.
The selected reports and any confirmed rerun stay in this session while the
saved decision matches. Report downloads pause during drafts. A different
reviewer or conflicting save ends the inspection. Download the comparison
before switching reviews if you want to resume it later.

For live public PRs, choose **Check for later Actions attempts** to compare
numbered runs in current reports with the first page of GitHub metadata.
This explicit request includes the public repository, PR number and head
commit. An unmatched run can be outside the page or linked to another build.
**Inspect later attempts** opens the selected review with its reports and
the checked listing. Verify the job, tested commit and actual results before
revisiting acceptance. Run the same check from the CLI by replacing
`--triage-ci` with `--check-attempts` in the command below.

To check one run directly, select **Cited Actions run** and choose **Check
cited run and artifacts**. This works outside the first page of runs. Check
the saved and latest attempt numbers, missing intervals and up to 20
run-wide artifacts. Compare a local report ZIP with the listed sizes and
SHA-256 digests. A live match lets you inspect mapped test positions and
disagreements locally. Names can suggest an attempt or commit but cannot
establish what ran. **Open cited run in review** starts with a missing
attempt when one exists. Only the selected CI inputs carry forward.

If a direct job link lacks an attempt number, select its current report
row and choose **Look up job attempt**. In the CLI use
`--trace-job REVIEW_A ROW` with the one-based row in the current input.
This sends only public repository, PR, run and job identifiers to GitHub.
**Inspect job report** reopens the affected requirement. An unavailable
job attempt stays unknown, even when the latest run attempt is visible.
Check the original checkout and results before relying on the report.

If the current input cites a numbered job attempt on the reviewed head,
choose **Check job citations** or replace `--triage-ci` with
`--check-jobs REVIEW_A RUN_ID ATTEMPT`. This compares the original rows
in both inputs with up to 20 public jobs for that attempt. **Inspect
disputed execution** opens a requirement where the report claims a pass
or failure for a skipped job. A job missing from a partial page may be
listed later. Neither a listing nor a missing citation establishes execution.

In the CLI, replace `--triage-ci` below with `--check-run REVIEW_A RUN_ID`.
Optionally add `--candidate-zip reports.zip`. GitHub receives only a public
PR lookup and requests for that numbered run and its artifact metadata.
The ZIP, test names, reviewer notes and local identifiers stay local.

Choose **Recover attempts from this inbox report** in the opened review to
add a rerun, recover a missing attempt or supply a parallel job. The current
input becomes the baseline. Recovery is unavailable if that would lose
earlier observations on this commit, changed mappings or conflicting job
citations. Check the tested commit and mappings before confirming. Turn off
recovery to return to the original inputs. Keep the new comparison separately.

To look for missing evidence before assigning any checks, use **Search
one ZIP across reviews** in the CI inbox. In the CLI, add `--candidate-zip reports.zip`
to the triage command below. The search covers current and earlier test
links for every review with supplied reports, including accepted checks
outside the follow-up list. Inspect disagreements first. A member can match
more than one PR. Look for the original job, tested commit and assertions
before using any lead. A possible recovery refers only to the current
mapping and is checked separately from other candidates.

**Inspect original CI for this ZIP match** opens the chosen requirement
with its existing reports and a reminder of the matching positions. The
candidate ZIP stays outside the review. Searching leaves the original queue,
worksheet plans and recorded decisions unchanged.

To try a compatible one-run Actions manifest, choose **Report to prepare
from this ZIP** and **Prepare selected ZIP report**. Only the selected
report accompanies the original inputs into preparation. Check the run,
attempt, job, commit and mapping. The expected digest field checks the
entire searched ZIP. A matching hash alone cannot establish provenance.
A missing attempt goes into the gap, a parallel job beside its siblings
and a later rerun after the saved reports. Confirm the comparison explicitly
or turn off recovery to return to the original inputs. When extending the
current input would drop earlier results or links, only inspection is
available.

For a matching JUnit report, choose **JUnit report to check** and **Provide
source for selected JUnit**. The workbench retains only the selected XML
from the ZIP for this session. No test name establishes the job, attempt
or commit. Check the original checkout and enter the source or paste its
job summary. If you prepare opaque IDs, the local receipt keeps the original
ZIP and XML fingerprints separate from the prepared report fingerprint.
Check the resulting mappings before confirming.

When two PRs or commits cite the same Actions job or source link, compare
their report rows in **Check new CI across reviews** or the shared issue
view. Each citation uses its own input and mappings. **Inspect shared CI
citation** opens only the chosen review and its reports. An opposing result
means that the same mapped test identifier has a pass and a failure.
Two reviews of one PR at the same commit can disagree, even with different
confirmed criteria. In that case **Opposing results on the same build** lists
the affected checks on each side. A third PR citing that job does not make
it a party to the disagreement unless its own mapped results conflict.
Identical copies on one build add no warning. A shared link alone cannot
establish what ran or which result to trust.
A reminder follows the selected review into its criterion and final decision
notes. It refers to the original inbox comparison. Later reruns need a fresh
comparison. If a related saved review changes, the reminder expires without
discarding your draft. Peer reports stay out of this review and its exports.

The CLI lists follow-ups without copying notes, test names or URLs.
Supply earlier then current for a pair. Selected records without reports
are listed separately.

```sh
scopeproof handoff REVIEW_A REVIEW_B --triage-ci \
  --plan-ci REVIEW_A earlier.json --plan-ci REVIEW_A current.json \
  --plan-ci REVIEW_B other.json
```

Use **Prepare checks from CI follow-ups** to preview the eligible open
checks across all pages. Remove any you do not want to assign. The batch
retains the reviewer, report order and fingerprints. Previously accepted
reviews stay available for inspection. To use the same selection in the
CLI, replace `--triage-ci` above with `--plan-checks --from-ci --reviewer QA`.
Narrow it with `--choose` and review the preview before creating the ZIP.

Use **Find decisions to reassess** to compare confirmed snapshots within
each selected PR, even on the same commit. Each baseline has a recorded
decision. If both records contain decisions, check the direction before
opening either one. The list order does not establish chronology. Review
the reason for each flag and inspect the target's saved report counts.
Different requirements allow only a comparison of definitions. Check
unassigned reports and live CI separately.

For several PRs, choose **Prepare reassessment worksheets**. Pick each
baseline and target, check the reasons and narrow the proposed open checks.
Each target gets a separate blank worksheet. Keep the plan with the baseline
IDs and reasons for checking returns. In the CLI, repeat
`--from-reassessment BASELINE TARGET` with `--plan-checks --reviewer QA`.
Use `--choose TARGET AC_ID` for each check to narrow the selection. If a
baseline ID disappeared or now means something else, **Inspect matching
wording** opens its exact text under a different ID. Check the required
evidence level on both sides. Additional matches are optional. Select a
target ID explicitly to include it in a worksheet. The plan records why
it was selected and leaves the new observation blank.

When an earlier decision covers a rule that was rewritten or split, choose
**Earlier decisions to trace** and select the open checks under **Rewritten
checks**. Compare both definitions and required evidence levels. Shared words
only affect the order of suggestions. Each target starts blank, even when
you link several earlier decisions to it. Keep the plan for the comparison
links. Reissuing missing checks from that plan keeps only their own links.

For example, add both `--recheck-link TARGET AC-01 AC-03` and
`--recheck-link TARGET AC-01 AC-04` to `--plan-checks --from-reassessment
BASELINE TARGET --reviewer QA` to revisit two parts of the earlier AC-01.
These links select the two target checks. Use `--choose` for any additional
affected checks. No earlier result or exception applies to the new wording.

For an interaction within one worksheet, turn on **Check requirements
together**. Choose two of its checks in order, then choose overlap, order
or exception. In the CLI add `--check-together REVIEW_A AC-02 AC-01 order`
to the plan. Repeat for another worksheet if needed. Review the question
before export. If only one member is missing on return, its fresh copy
keeps the question and identifies the other check as outside the sheet.
Record observations separately even when the setup is shared.

**Consider local AI pairs** prepares a request from the selected wording
on one worksheet. Review it before copying to a local assistant with tools
disabled. Paste its JSON, inspect the two original checks and any CI
follow-ups, then explicitly add one interaction or turn suggestions off.
For the CLI, add `--pair-request REVIEW_A` to the blank plan command,
replace it with `--pair-reply REVIEW_A pairs.json`, then add
`--use-pair REVIEW_A 1 PREVIEW_SHA256` using the chosen option number
and the pair preview’s digest. Issue the ZIP with the resulting plan
digest. Changing another worksheet, the reviewer, or a planned CI input
requires a fresh request. No model response or observation enters the ZIP.

To add an optional question before downloading a ZIP, select **Consider
local AI questions** and choose a worksheet. Review its wording before
copying the request to a local assistant with tools disabled. Inspect each
question against the original and choose which to include. The plan keeps
the topic and sentence number. The worksheet includes the actual question.

For several worksheets, choose **Use one request for these worksheets**.
The request contains the numbered wording and an opaque reference. Keep
the local list mapping positions to builds separate. The combined request
allows up to 50 checks and 32 KiB. Replies must fit within 8 KiB. In the
CLI, add `--batch-ideas REVIEW_A --batch-ideas REVIEW_B` to the plan, then
repeat it in that order with `--batch-reply FILE`. Inspect the suggestions
and add `--use-question TARGET AC_ID REPLY_SHA256` for each one you want.
A changed worksheet order, reviewer or CI input requires a fresh request.

For a single worksheet in the CLI, add `--idea-request TARGET` to the plan.
Preview a reply with `--idea-reply TARGET FILE` in place of the request.
Keep the reply argument and add `--use-question TARGET AC_ID REPLY_SHA256`
for each selected question. Preview the new plan before exporting its ZIP.
Changing the selected reviews, checks, reviewer or CI reports invalidates
the request. ScopeProof never sends the request.

Turn on **Choose worksheet scenarios** to include several case guides for a
requirement. Each worksheet has its own menu. Review the cases against the
confirmed wording before approving the private ZIP. The plan stores case
IDs so a missing check can be reissued with the same guides. Each check
keeps one blank observation for recording the results of all its cases.

For the CLI, finish any optional question selection first. Add
`--preview-scenarios TARGET` to see the available guides for one worksheet.
Replace that option with `--scenario TARGET AC-01.1 MENU_SHA256` for each
chosen guide. Keep those arguments when exporting the new plan with
`--sheet-zip`. Changes to another worksheet also require a fresh preview.

When two PRs cite one dated GitHub issue, select their confirmed reviews
and choose **Compare saved issue requirements across PRs**. Compare saved
issue dates, source groups and confirmed criteria groups. Different dates
can have identical text, and a reviewer may have edited criteria locally.
Pick a wording to see its exact matches, missing matches, required evidence,
exceptions and outstanding checks. Check rewritten or intentionally split
scope in the original issue. Each decision stays with its own saved build.

Turn on **Compare CI for shared issues** to match one saved comparison or
up to two manifests per participating review. Mark the current file for
each pair. The wording menu counts follow-ups. Inspect failed and skipped
tests, missing results and changes against the saved decision on each PR.
**Open issue check** carries only that review’s inputs into inspection.
A missing report or an empty follow-up list cannot establish verification.
Worksheets pin the selected build’s report fingerprints. Keep the originals
for returns. The shared summary includes fingerprints and check positions
and omits raw reports and test names. For the same comparison in the CLI,
use `handoff REVIEW_A REVIEW_B --shared-issues --plan-ci REVIEW_A OLD.json
--plan-ci REVIEW_A NEW.json --plan-ci REVIEW_B COMPARISON.json`.

If wording is missing on another PR, select the original check and turn on
**Look for rewritten checks**. Search the other PRs for shared words and
inspect possible rewrites, including split rules. The optional assistant
request contains confirmed wording and a fingerprint. Check it for sensitive
data before using a local assistant with tools disabled. Only numbered
sentence pointers are accepted. **Inspect evidence for these issue checks**
keeps decisions and sources separate. A suggestion never closes a missing match.

Use **Open issue check** to inspect a specific decision. To take work offline,
choose a reviewer and the eligible checks for that wording, then preview and
confirm the private ZIP. It contains one blank worksheet per chosen build.
A known source conflict pauses worksheet preparation. **Download shared
issues** covers all issue groups in the selection and omits the wording,
notes and reviewer names. The CLI produces the same summary offline.

**Check evidence shared across builds** finds matching active JUnit files
and identical artifact references on current observations. Inspect the
tested commit for each citation. Multiple uses can refer to one execution.

**Start fresh checks on target** opens the affected checks without copying
observations. A target with recorded final acceptance is inspection only
in this queue. The CLI prints the same comparisons with saved IDs and
fingerprints. Reviewer notes and raw reports stay out of the summary.

When the selection includes different heads of the same PR, choose **Build
to verify** and check **Compare against**. The workbench shows both commits
and the affected requirements before you open either record. **Open affected
checks** revalidates both local records and opens an editable verification
session on the target build. It preselects only affected open checks. If the
requirements changed, only definition differences inform this selection.
Old results and decisions stay with the earlier record.

Return to the same saved IDs and use **Check a previous handoff**. A match
covers the local saved record only. If scope changes, inspect the full review.
When a record changes without a change to the listed checks, inspect its
history for details such as edited notes. The supplied file cannot restore
decisions or open records on its own. The CLI uses the same explicit IDs.

```sh
scopeproof handoff REVIEW_A REVIEW_B REVIEW_C --trace REVIEW_C AC-01
scopeproof handoff REVIEW_A REVIEW_B --reassess
scopeproof handoff REVIEW_A REVIEW_B --shared-evidence
scopeproof handoff REVIEW_A REVIEW_B --shared-issues
scopeproof handoff REVIEW_A REVIEW_B > handoff.json
scopeproof handoff REVIEW_A REVIEW_B --check handoff.json
```

For a private list of possible rewrites including wording, use
`scopeproof handoff REVIEW_A REVIEW_B --issue-rewrites REVIEW_A AC-03`.
Optionally add `--rule-request --reviewer NAME`, then replace
`--rule-request` with `--rule-reply FILE` to inspect a local reply.

When one PR moves to a different build, select the records you want to
compare and turn on **Reconcile a changed selection**. The differences
report keeps changed decisions on retained reviews visible. It lists
omitted and newly selected reviews separately. An omitted record may still
exist. No decision is revoked.

```sh
scopeproof handoff REVIEW_A2 REVIEW_B --reconcile-handoff handoff.json
```

If you also select REVIEW_A and it still matches the original summary, use
**Earlier review and new build** to pick a comparison. Confirm both builds
before opening affected checks. Only selected local records supply evidence.
A possible match in the uploaded summary cannot choose a build for you.

After recording a decision, use **Track progress after decisions** to
compare the original blank ZIP with the selected saved records and any
returned files. Read the response and current check columns separately.
An observation can arrive after a requirement closes. Choose **Compare a
return with a saved decision** to see the returned fields beside a linked
observation. Check the inputs and limitations before revisiting acceptance.
The CLI shows differing field names and missing fields, omitting values.
Repeated or altered assignments stay separate. A matching observation
cannot prove the test ran again. Open the saved decision directly without
staging the return or reissuing a stale plan.

```sh
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA --track-worksheets issued.zip --received returns.zip
```

A completed assignment can leave work on another PR. Select the related
reviews and turn on **Check assignments across shared issues**. Compare the
separate decisions and responses for each wording group. Missing wording
can mean a rewrite. Check for other assignments before selecting open checks
outside these ZIPs. A changed review context pauses new assignments for the
affected issue. Inspect unrequested returns separately.

If work was split across batches, add **Other issued worksheet ZIPs** or
repeat `--also-issued FILE.zip` on both commands below. Keep the same
reviewer and use at most ten sheets within the original combined size
limit. ZIP 1 is the original. Additional ZIPs follow selection order.
A check in more than one ZIP is flagged for separate inspection. No answer
is credited to either batch in that case.

For distinct reviews, turn on **Compare CI reruns with assignments** or
supply `--manifest` and `--compare-rerun` on the tracking command. Use
the original files from any selected ZIP. Proposals need all their
original inputs. Sheet numbers continue across ZIPs in selection order.
Check the shared citation table for opposing results, including on a
build where no rerun was supplied. If two ZIPs contain the same review,
compare their CI separately to avoid attributing a result twice.

In **Assigned CI to revisit**, select a check and choose **Open original
assignment CI**. The saved review opens with its original inputs in order.
The proposal stays separate. Its file number, fingerprint and warnings
remain visible while drafting a decision. If a related record changes,
compare the assignments again before relying on those warnings.

```sh
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA --issue-assignments \
  --track-worksheets issued.zip --received answer.json
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA --issue-assignments \
  --plan-checks --from-assignment issued.zip --received answer.json \
  --choose REVIEW_B AC-01
```

Repeat the second command with `--sheet-zip PREVIEW_SHA256 --output next.zip`
to issue the selected checks. The new ZIP starts blank. Keep the original
assignment and responses for their own records.

For a reassessment, also select the original baseline reviews and supply
the plan under **Trace earlier decisions with the reassessment plan**. In
the command above, add `--trace-reassessment plan.json`. The comparison
groups assigned checks by earlier decision, including reviewer links for
splits and merges. A reused ID can have different wording. Open a missing
check or inspect its baseline separately. The grouping is a reference only.
It cannot reopen a stale plan for reissue or establish that someone verified
a requirement. Use the same plan on both sides of a progress comparison.

To check a new CI report alongside these responses, choose **Compare CI
reruns with assignments**. Supply the original manifests or saved comparisons
and one proposed report per affected worksheet. In the command above add
`--manifest original.json --compare-rerun proposed.json`. Repeat the options
for more inputs. This works even if some checks have no response.

Worksheet numbers follow the blank ZIP. Proposed file numbers and return
file numbers each follow their own input order. Inspect failures, changed
test mappings and shared job citations beside saved decisions. For a private
field comparison, choose the returned observation separately. A historical
assignment describes the earlier build only. A comparison cannot establish
when a test ran or attach CI to a check. Keep the original files for staging.

Choose **Save or compare assignment progress** to keep a local report
without observation text, reviewer notes or raw CI files. The download
includes local IDs and decision status. The regular `--track-worksheets`
output above is the same JSON. Keep it as `earlier.json`. With the original
blank ZIP and the latest returns, upload that earlier file or run

```sh
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA --track-worksheets issued.zip \
  --received returns.zip --compare-progress earlier.json
```

Supply the CI files for this comparison separately. A missing proposal
or return can mean a file was omitted this time. File order is ignored.
Unchanged status cannot tell you whether a private response was edited.
Open the current requirement to inspect the local record. Use the original
progress output for the next comparison. The differences alone cannot serve
as a baseline. The earlier file must fit the 1 MiB handoff limit.

To catch an edited result or a cleared limitation even after a decision,
choose **Compare earlier responses** with both sets of original responses.
Use **Show changed values privately** for one check or open the affected
decision without staging an answer. The CLI equivalent for the summary is

```sh
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA --track-worksheets issued.zip \
  --received latest.zip --earlier-response earlier.zip
```

Repeat each response option for separate JSON sheets. You choose the
order of the two sets. File numbers start at one in each set. The summary
includes local IDs, fingerprints, status and field names. It omits answer
values. A missing file cannot establish that someone cleared an answer.
Inspect repeated returns and mismatched plans separately.

When both answers can be compared with a linked observation, the summary
shows which version matches each edited field. Earlier and latest refer to
your file choices. Matching text cannot establish when the work was done.
Opening a check closes the private values. A reminder follows the check
to the decision and final acceptance controls while the comparison, saved
review and reviewer remain the same.

To prepare a separate follow-up ZIP, include all received files and choose
**Plan still-missing checks**. Only checks with no response that remain open
on the same build are eligible. Restore any original CI manifests in the
same order or omit those checks. Review the original questions and scenarios
and confirm the new download. Keep the fresh plan alongside the ZIP.

In the command above, replace `--track-worksheets issued.zip` with
`--plan-checks --from-assignment issued.zip`. Keep the same `--received`
arguments. Narrow the checks with `--choose REVIEW_ID AC_ID` and restore CI
with `--plan-ci REVIEW_ID FILE`. Preview the new plan before adding
`--sheet-zip PREVIEW_SHA256 --output outstanding.zip`. A later response or
saved decision requires a fresh preview.

To continue your own partially filled work across PRs, choose **Resume
unfinished assignments privately**. Select open checks and restore the
original CI files. Confirm that the ZIP may include private observation
fields. Open it with **Fill a verification file**. Missing and blank checks
start empty. An incomplete return keeps its draft on the original check.
Completed, closed, changed and repeated checks stay out of this working copy.

In the CLI add `--resume-unfinished` to the `--from-assignment` command
for both preview and download. The preview lists check IDs and source file
numbers without draft values. Use its digest with `--sheet-zip` and a new
output file. Keep earlier responses separately. Submitting the old and
updated versions of a check together flags that check as repeated.

To bring back the working copy, keep the earlier files selected and turn
on **Reconcile a resumed return**. Choose the updated ZIP or JSON separately.
ScopeProof lists the source file, added fields and missing fields for each
open check. It keeps each observation intact. An update must leave populated
fields unchanged and cannot replace a complete observation. To keep additions
on unrelated checks, inspect the changed, cleared and added fields. Turn on
**Inspect private conflicting fields** only where you can view the answers
privately. Use **Keep earlier responses intact** for each conflict. This sets
aside the entire updated answer for that check, including new fields. Keep
both originals. Only download after reviewing the private contents.
Inspect the reconciled ZIP by itself against the original assignment.

For the CLI use `--updated-return working.zip` in place of
`--resume-unfinished`. Keep all earlier `--received` files and restore CI
for both retained and updated checks. For conflicts, add `--inspect-conflicts`
to see the field names without their contents. Replace that option with
`--keep-earlier REVIEW_ID AC_ID CONFLICT_SHA256` for each conflict you reviewed.
Use the resulting return preview digest with `--sheet-zip` and a separate
output file.

If a build changed while the worksheets were out, select the replacement
reviews. Under **Returned verification sheets**, choose **Plan fresh checks
from earlier returns**. Pair each earlier file with a target. Check changed
wording and select any additional checks explicitly. The new worksheets
start blank. Review the earlier observations against their original records.

With the CLI, preview the possible targets using
`scopeproof handoff NEW_A NEW_B --plan-checks --reviewer QA --from-returns earlier.zip`.
Then add `--repeat-on 1 NEW_A --repeat-on 2 NEW_B` for the desired pairs.
Add `--unfinished-only` to limit repeats to matching unfinished checks or use
`--choose TARGET AC_ID` for each specific check.

Look under `repeatable` for earlier question positions, case keys and pairs
that still match the target. Add `--repeat-instructions NEW_A` for each
target where you want those instructions again. In the workbench, choose
**Repeat instructions from file** and inspect the regenerated text before
downloading. Only selected matching checks qualify. A pair needs both
members and keeps its original direction even if you reorder the sheet.
Choose new instructions separately on other worksheets. Preview the
plan before exporting the new ZIP. Earlier CI files and observations
stay with their original builds.

Use **Returned verification sheets** to inspect several PRs together.
Choose up to ten files, up to 512 KiB each. Enter the original reviewer name.
Matching uses the review ID and saved context even when
filenames or criterion IDs repeat. **Open return** takes the selected sheet
into its own review. Restore any planned CI inputs, inspect the observation
and stage it separately. Keep the original files until you finish.

```sh
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA \
  --return-sheet first.json --return-sheet second.json
```

The summary lists progress and missing fields without observation text.
A mismatched reviewer or changed revision cannot supply a draft. A duplicate,
invalid or unselected file stops the batch.

You can return separate checks for the same review together. **Open combined
return** keeps the original file order and shows the file number for each
check. Use disjoint checks from the same review, reviewer, revision, commit
and ordered CI inputs. The combined sheet must fit 50 checks and 512 KiB.
Inspect changed plans separately.

When files repeat a check, select one saved review, provide the original
CI inputs and choose **Compare overlapping checks**. Compare field names
first. **Show observations** reveals the selected notes side by side.
Identical notes cannot establish that a test ran. **Download blank recheck**
keeps one matching plan, including its case selections and CI fingerprints.
Neither earlier observation is staged.

For the same comparison in the CLI, add `--compare-returns` to the handoff
command for one review. The summary excludes private field values.
Add `--repeat-overlap AC-03 --overlap-sha256 PREVIEW_SHA256` with the
selected ID and the displayed digest to print its blank sheet.

For a private combined file, preview the sheets with `handoff` and a single
review ID. Supply any planned manifests. Review the file numbers and check
assignments, then repeat with `--combine-returns COMBINE_SHA256` from that
preview. This second command prints the full combined file, including
observations. Redirect it to a new private file. It leaves the original
files and saved decisions unchanged.

If any sheet calls for CI inputs, select the original files together under
**Match original CI manifests**. The inbox matches exact bytes, checks the
reviewed commit and criteria, and lists the file numbers in planned order.
Even a formatting change requires the original file. Supply identical files
only once. A partial pair stays unavailable. **Open return with CI** loads
the complete set for inspection. **Use different CI inputs** keeps the
sheet open and rechecks the evidence before offering to stage anything.

```sh
scopeproof handoff REVIEW_A REVIEW_B --reviewer QA \
  --return-sheet first.json --return-sheet second.json \
  --manifest current.json --manifest previous.json --manifest other.json
```

Choose up to two files per sheet, 1 MiB each. The CLI summary lists
unmatched manifest positions separately. A fingerprint match cannot
authenticate the source, validate a test mapping or approve a result.

Choose **Finish return** beside a partial or blank check in the inbox.
Restore all planned manifests first. With a worksheet open, close it before
starting another. Navigation in the resumed worksheet skips completed entries
and keeps their observations in the private return. Only unchanged, open
checks continue. Choose **Prepare return file**, then **Review these
observations** to inspect the work before staging each observation.

For a smaller private file, use **Prepare unfinished checks only**. This
includes partial notes and omits completed entries. In the CLI, repeat
`verification-session --inspect` with the same inputs and add
`--unfinished PREVIEW_SHA256` using the displayed `unfinished_sha256`.

After saving a decision on a returned check, use **Next returned
observation** to inspect the next complete draft. The workbench rechecks
each item and skips unfinished, changed and closed checks. It never stages
a result on navigation. **Prepare remaining checks** lets you finish the
unchanged entries here or download them. This file includes private
partial and complete observations. Keep the original for earlier entries.

For the same subset offline, inspect the sheet first. When the output
includes `remaining_sha256`, repeat that command with
`--remaining PREVIEW_SHA256`, substituting the displayed value. Keep the
same reviewer, review, file and CI options. Only this second command
prints the remaining sheet with observation drafts.

Keep the handoff private. It includes repository and record identifiers,
heads, decision labels, check summaries and fingerprints. It excludes raw
reports, names of reviewers, requirement wording and decision notes. Choose
up to ten records, at most 1 MiB per record and 1 MiB for the handoff.

After analysis, open **Reviewer queue** on the dashboard. Blocking requirements
come first. Use **Show first** to bring evidence gaps or verification changes to
the top while keeping every follow-up accessible. Each requirement appears once.
When there are several CI issues, choose **Verification** and **Prioritize a CI issue**
to move the affected requirements first. The count refers to the current queue.
Switching reviewers or changing the CI inputs clears this choice.
The dashboard’s **Inspect** link goes directly to the first blocker. Use
**Decision rechecks** to bring recorded decisions with outstanding follow-ups
to the top, including requests for changes. The links take you to the evidence
for each requirement without changing the active decision form.

Choose **Compare saved requirements** for another saved review of the same PR.
The queue identifies current definitions that differ from the baseline, including
requirements with a recorded exception. Matching IDs alone cannot establish
that prior evidence supports the current wording. Switching baselines clears the comparison.

For an earlier revision in the same review, open **Inspect retained analysis**,
choose the revision, then select **Inspect selected historical analysis** and
**Compare with saved current criteria**. The queue labels the earlier decision
as historical when available. It never counts toward the current decision total.
If an earlier ID is absent, check its recorded decision, time and wording above
the comparison. Confirm that the omission was intentional. Matching wording
under a new ID carries no decision forward. Criteria downloads still contain
requirements only.

If a final note cites CI inputs, choose its event under **Check historical CI
fingerprints**. Attach the original manifest, both manifests in their original
order or the saved comparison. If you have just one file of a pair, attach it
in either slot under **Original manifests**. ScopeProof checks the retained
revision and commit, then identifies which input fingerprint the file matches.
The CLI gives the same hint with the single manifest as its file argument.
The pair remains incomplete until both originals match in order.
A changed links fingerprint also requires the
reports or mapping template that supplied those links. Inspect any conflicting
results even when the fingerprints match. These files stay separate from the
current review and its downloads.

For several checks, save the confirmed review locally. Choose **Plan or resume
a verification session** above the queue. **Checks that may share a setup**
lists open requirements that cite the same source lines or map to the same
test with reported results on the reviewed commit. Inspect the citations and
wording before adding a group. You can change the selection afterward.
The CLI option `verification-session REVIEW_ID --reviewer NAME --related`
shows the same groups. Supply the current manifest to include test mappings.

To plan from two saved builds of the same PR, open the build you want to
check, select the baseline and choose **Compare selected saved analysis**.
In the verification session, **Plan from changes** explains which requirements
changed and which earlier decisions need another look. **Add affected open
checks** adds only eligible checks to your selection. Other open requirements
still need attention. Changing either saved record expires the download.

Use `scopeproof compare PREVIOUS_ID CURRENT_ID --format rechecks` for the
same breakdown. Pass the chosen IDs with `--criterion` to `verification-session`.
The order is yours. ScopeProof does not infer which build is newer. If the
criteria or their source differ, use **Compare saved requirements** in the
workbench. Two selected reviews of the same commit can also be compared
from **Review handoff** when the requirements or their source differ.
Choose a target and compare the earlier and current wording before opening
the affected checks. A revision change alone can warrant another review of
unchanged wording. Earlier decisions apply only to their original definitions.
A shared ID cannot establish continuity. Evidence is not compared across
different requirements. The new verification session starts with blank results.

With at least two open checks selected, **Explore interactions** compares
a pair in order. Choose overlap, order or exception. An optional local
assistant can suggest up to five pairs using only the selected wording and
a fingerprint. Inspect the wording first, keep tools disabled and skip
sensitive requests. A suggestion cannot establish a conflict. Choose
**Use only this pair for the session** to keep the ordered interaction
question on both checks. Download the separate private guide only if you
need the additional source and test references.

Version 3 sheets keep the question visible during offline capture and return.
Record observations separately. If one check drops out of an unfinished sheet,
look up its original context before attempting the combination. On another
build, choose the pair again after reviewing both requirements.

In `verification-session`, add `--pair order` to two selected checks for a
manual preview. Alternatively, use `--pair-request` with two or more checks,
then replace that flag with `--pair-reply FILE`. Repeat the preview command
with `--use-pair 1 --pair-sha256 PREVIEW_SHA256` to export two blank checks.
Keep the same reviewer, original selection and CI inputs. With the selected
pair arguments, use `--recovery-plan` to inspect gaps for just those two
checks. For optional questions, add `--idea-request` instead. The request
numbers the two checks in the chosen order, even if the original list had
more entries. Replace it with `--idea-reply FILE` to preview the suggestions.
Keep `--use-question ID` and `--expected-reply-sha256 HASH` with the reply
and pair arguments when previewing and choosing scenarios. Changing the
order or interaction requires a fresh question request.

Choose up to 50 open requirements. Optionally turn on **Plan these checks
with a local AI assistant**. Review the selected wording before copying the
prompt to a local assistant with tools disabled. Skip this step for sensitive
wording. ScopeProof makes no model call. Only the ordered wording and an opaque
fingerprint accompany the instructions.

Paste the JSON reply to compare each proposal with its requirement, the
original question, cited sources and missing evidence. The assistant can
choose one complete sentence and a topic per check. ScopeProof supplies the
question. Review any omitted restrictions and select each additional question
you want. A malformed or stale reply contributes nothing. Unselected checks
retain their original questions. The sheet includes each chosen quote and
topic so ScopeProof can reconstruct the question during capture and return.
Use the same development version on both sides when carrying extra questions.

For the CLI, add `--idea-request` to the session creation command below.
Replace that option with `--idea-reply reply.json` for a local preview.
To produce the sheet, repeat the preview command with `--use-question AC-02`
for each selection and `--expected-reply-sha256 HASH` from the preview.
Redirect only the completed session into the return workflow.

With CI supplied, select the open checks and turn on **Plan CI recovery**.
Download a separate JSON checklist, or add `--recovery-plan` to
`verification-session` with the same checks and manifests. The checklist
locates missing numbered Actions attempts and flags unresolved current tests
by position. For a pair, look at the previous report rows cited for the same
run, attempt and reviewed commit. A row from a parallel job may have no
selected tests. A v2 checklist also identifies observations dropped or replaced
by skips within a previously reported attempt. Use the numbered test positions
in the previous requirement mapping and compare the listed current rows.
An independent pass does not explain the missing execution. Inspect the
original report before using it.

For a public review, **Inspect recovery evidence** checks one numbered
attempt from the checklist. Review the run-wide artifacts separately from
the attempt. **Check cited jobs** compares the first 20 jobs with earlier
citations. Use **Check next 20 jobs** until you locate the job or reach
the 300-job limit. Each page rechecks the PR and attempt. If the listing
is partial, inspect remaining jobs on GitHub. Confirm the actual checkout,
report and test mappings before using results. This checklist cannot supply results. It includes PR, commit, run and requirement identifiers
and manifest fingerprints. Keep it private.

For a missing attempt, choose the producing job, then **Prepare the selected
job report**. Under **CI status by criterion**, supply the report for that
job. Check the actual checkout before entering the tested commit for JUnit.
The workbench reuses the inspected job and original manifest or comparison.
Skipped jobs are excluded. Preparation is unavailable if replacing the earlier
input would drop a conflicting run or mapping. Review the combined results
and confirm explicitly. The combined results stay visible while you draft
and save criterion decisions in this session. Downloads pause during edits.
Save the new comparison file before switching reviewers, opening a final
note, changing reviews or choosing **Return to original CI**.

**Add scenario guides** works with or without an assistant. Choose cases for
limits, conditions, rate windows or prohibitions. Inspect each source sentence,
the proposed inputs and the observation method. The suggestions cover at most
the first five rule reminders for each requirement up to 4,096 characters long.
Define expected results yourself. Include each outcome in the observation and
list untested cases under limitations. Each requirement has one observation
and one human decision.

From the CLI, add `--preview-scenarios` to the selected session command.
Replace it with `--scenarios-sha256 PREVIEW_SHA256` and one `--scenario` per
chosen key, for example `--scenario AC-01.1 --scenario AC-01.2`. Keep the
reviewer, checks, CI inputs and any selected assistant questions unchanged.
Paired checks use version 3. Other sheets use version 2 with scenario guides
and version 1 without them. Use the same development build for capture and return.

Choose **Fill these checks here**. Record what you checked, where, the
artifact reference and what you observed. Leave unperformed checks blank. If the next check used the same environment,
choose **Reuse environment**. Scenarios, artifacts, results and limitations
stay separate.

For a guided check, use **Case to record** to add individual case notes.
**Record actual case result** asks for your input or action and what you
observed. Both are appended with the sentence, focus and case number.
**Record why this case was not run** adds only a limitation. Review the
combined text before returning it. The environment and artifact reference
apply to the whole check. Explain any exceptions and keep the original
evidence separate. A note does not confirm coverage of other cases.

Use **Case note to revisit** in a return preview to reopen the exact case
on a worksheet or in a pack. Review missing labels, partial entries,
unrun cases and repeated or mixed labels. Continue editing to clarify a
note or add an observation. A limitation remains in the draft until you
edit it. The CLI inspection and handoff summaries list the same case
numbers without exposing observation text. The labels are editable.
Inspect free-form notes and original evidence before deciding what ran.

Choose **Prepare return file** and then **Review these observations** to
inspect the draft in the same workbench. Nothing is saved automatically.

To work separately, download the verification session instead. It contains
the selected wording and questions. Keep it private. Under **Start Review**
choose **Fill a verification file** and enter the same reviewer. This works
without opening the PR or its saved review. **Prepare return file** and
**Download return file** preserve partial observations for later. Reopen the
file to continue at the first unfinished check. Keep files under 512 KiB.
Download your changes before closing the workbench.

For a worksheet ZIP, supply all original manifests or saved comparisons
once under **Original CI files for this ZIP**. Use **Jump to a worksheet
check** to inspect a conflict, gap or lost observation. Switching worksheets
keeps the report selection and your drafts separate. A missing input hides
that worksheet’s results until the full set matches. An altered or unknown
file blocks the selection. No report files travel in the return ZIP.

Use the same files in the offline CLI. The first command lists follow-ups
across the ZIP. The second shows the report rows for one check.

```sh
scopeproof worksheet-ci checks.zip --reviewer QA \
  --manifest comparison.json --manifest other.json
scopeproof worksheet-ci checks.zip --reviewer QA --sheet-number 2 --criterion AC-01 \
  --manifest comparison.json --manifest other.json
```

For a session planned with CI, open **Inspect original CI** beside the
offline check. Select the original manifest files in either order. Use the
test positions and report rows to locate conflicts, skips and missing
attempts. A matching file does not authenticate the worksheet or establish
what a reviewer observed. These files stay out of the return. The equivalent
offline command for two reports is

```sh
scopeproof worksheet-ci checks.json --reviewer QA --criterion AC-01 \
  --manifest current.json --manifest earlier.json
```

If a rerun arrives during verification, keep the original reports selected.
Open **Check for CI changes since assignment**. Supply a new manifest
for the same PR, criteria and commit or a comparison starting from the
exact last assigned file. Inspect conflicting results across all inputs,
dropped rows, mapping changes, skips and attempt gaps for each check.
Use **Follow the original retest list** to find each assigned test in the
proposed mappings. Check repeated results, changed claims on an existing
source and rows citing a different source separately. Changing a job label
or a step anchor cannot establish a new execution. A different source can
still report a skip or duplicate an earlier result. Check the actual job.

The proposed report stays separate from the assignment and return. In
the command above, replace `--criterion AC-01` with
`--compare-rerun updated.json`. To target one worksheet in a ZIP, also
specify `--sheet-number`. In the comparison, `retests` follows the original
worksheet-wide plan order. Match `retest_plan_sha256` to the preview of
`--plan-retests` without a criterion filter.

Use **What still needs investigation** to rebuild the list from proposed
mappings. Check new failures even when the original list was empty. A pass
that only repeats or revises an original citation stays flagged for an
assigned retest. A pass on a different source can still conflict with a
prior failure. Removed links and requirements without a proposed mapping
remain visible separately. Inspect source changes and missing reports
even when no tests remain on the list.

For a private lookup choose **Show follow-up test IDs for local lookup**.
In the CLI, repeat the single-worksheet `--compare-rerun` command with
`--reveal-test-ids` and the `preview_sha256` inside `next_retests`. For a ZIP,
select one `--sheet-number` and use only its proposed report. The lookup
uses the current proposal and original files. It cannot reassign tests or
change observations.

To locate reports for newly mapped or still disputed tests, choose **Find
mapped tests in a report ZIP** for a single worksheet or **Search a report
ZIP across worksheets** for a batch. In the CLI, add `--candidate-zip
reports.zip` to `--compare-rerun` without the private ID lookup. Under
`follow_up_reports`, match the proposed positions to numbered ZIP members.
Check duplicate files, different mappings and results that disagree with
the proposal or earlier reports. JUnit alone cannot establish the tested
commit. The lookup never imports results or changes your return.

For a pack, use **Compare new CI reports across worksheets** or repeat
`--compare-rerun FILE` without a sheet number. Choose one proposed manifest
or continued comparison per affected worksheet. Numbers identify uploads
in the order supplied. **Jump to a worksheet check** flags conflicts,
lost results and changed mappings. Missing inputs never narrow an ambiguous
match. A mismatched file prevents the entire rerun preview. The original
evidence remains available.

If several worksheets match, inspect each proposed file fingerprint and
choose its worksheet from the matching reviews. The CLI lists eligible sheet
numbers and a preview digest. Repeat the command with
`--rerun-sheet FILE_NO SHEET_NO PREVIEW_SHA256` for each ambiguous file.
The same option works when tracking issued worksheets across ZIPs. Count
worksheets in ZIP order. A choice applies only to this batch. Changing the
proposals or restored worksheets requires a fresh preview. You cannot redirect
a saved comparison. **Reviewer selected** records a routing choice only.
Check the job, tested commit and mapping independently.

When different builds cite the same Actions job or report link, compare
the previous, current and proposed row numbers across worksheets. A rerun
can conflict with a report on another worksheet even when that worksheet
has no rerun. The check list flags opposite outcomes for the same mapped
test. Only selected checks with their original inputs restored participate.
These warnings stay outside the return.

Choose **Plan retests for this worksheet** to group tests shared by several
assigned checks. The list includes conflicts, failures, skips even alongside
a pass, missing results, results only on other commits and lost executions.
Removed links use earlier positions and stay out of the current lookup list.
Review missing attempts separately. Even an empty list cannot verify a build.

For a local preview in the CLI, use the same original files as above.

```sh
scopeproof worksheet-ci checks.zip --reviewer QA --sheet-number 1 \
  --manifest comparison.json --plan-retests
```

For a single JSON sheet omit `--sheet-number`. Add `--criterion AC-01` to
focus on one assigned check. To see the private test IDs in preview order,
repeat the command with `--reveal-test-ids PREVIEW_SHA256`, or choose
**Show exact test IDs for local lookup** in the workbench. These are manifest
identifiers. Check the actual runner names before use. They stay out of
the returned worksheet.

To find a missing report, use **Find mapped tests in a report ZIP** or
add `--candidate-zip artifact.zip` to the command above. Compare the
member numbers with `scopeproof inspect-ci-artifact artifact.zip` in the
original order. The workbench shows file names locally. Check skipped
tests, duplicate reports and disagreements before choosing the report in
the import flow. Confirm the original job, checkout and test mapping.
The ZIP search leaves the worksheet and original CI history unchanged.

For a pack of several worksheets, add the original CI files, then choose
**Search a report ZIP across worksheets**. The CLI equivalent is

```sh
scopeproof worksheet-ci checks.zip --reviewer QA --scan-workbook \
  --manifest comparison.json --manifest other-pr.json --candidate-zip artifact.zip
```

The index lists matching check IDs by worksheet and mapping. It omits file
names, test names and outcomes. `not_searched` identifies worksheets without
a complete set of original inputs. A test can appear on several PRs.

For an eligible single-run manifest, `recovery` identifies a possible missing
attempt, later rerun or parallel job relative to the assigned current report.
Use **Inspect an Actions lead** to open the worksheet and check in place.
Check each candidate separately. Two options may cite the same job.
JUnit, repeated bytes and changed check mappings remain available through
**Inspect report leads on worksheet**. A match never attaches a report,
switches the active draft or fills an observation.

Omit `--criterion` to scan all checks on one worksheet in a single pass.
For example, use the first worksheet in a handoff with its pinned comparison.

```sh
scopeproof worksheet-ci checks.zip --reviewer QA --sheet-number 1 \
  --manifest comparison.json --candidate-zip artifact.zip
```

Read each row against its own mapping. **Conflicts** flags pass and failure
within the ZIP. **Opposes original** flags a ZIP outcome opposite to one
on the matching head in the original file. **Skip only** means no pass or
failure was found for that test in the ZIP. Missing positions and absent
mappings are separate. Choose **Inspect ZIP members for** to trace another
check without leaving your current draft. Check duplicate bytes and warnings
before following a lead. A repeated test name in JUnit cannot identify a build.

Return the file under the same review and decision reviewer. Check the head,
revision and wording. Choose **Inspect** for a requirement and stage one
observation at a time. Inspect the E3 draft before saving or requesting changes.
A changed check must be planned again. A separate decision can close one check
while others stay open. Importing a session grants no approval. E4 still
requires a human decision. Session matches check context, not authorship.

Use the same local review folder and reviewer in the CLI. The second command
lists progress and missing field names without printing the observations.

```sh
scopeproof verification-session REVIEW_ID --reviewer "Local reviewer" --criterion AC-01 --criterion AC-02 > checks.json
scopeproof verification-session REVIEW_ID --reviewer "Local reviewer" --inspect checks.json
```

If the build or confirmed revision changed while you were offline, return the
old file on the new saved review of the same PR with the same reviewer. Under
**Plan fresh checks for this build**, review the differences. Matching open
IDs, wording, required levels and questions are preselected. Choose changed
checks individually. **Download fresh verification session** starts with
blank observations using the current requirements and any current CI inputs.
Keep the original file to inspect its notes against the original build.

If wording appears under another open ID, compare the earlier and current
questions and required evidence levels. Use **Add AC-02 as a blank check**
for a selected target such as AC-02. This works for individual worksheets
and earlier packs. Identical wording cannot establish that the scope stayed
the same. New IDs stay out of the automatic unfinished selection.

The CLI previews the differences without showing private observations.
Use the returned `preview_sha256` to repeat the matching open checks. To
select different checks, start a new session with explicit `--criterion` IDs.

```sh
scopeproof verification-session NEW_ID --reviewer QA --replan old.json
scopeproof verification-session NEW_ID --reviewer QA --replan old.json --repeat-matches PREVIEW_SHA256 > fresh.json
```

To narrow the second command, add `--repeat-unfinished` for missing or
incomplete observations, or repeat `--repeat-check AC-01` for specific matches.
To choose a new ID listed in an earlier check’s `same_wording`, add
`--repeat-as AC-01 AC-02` with the earlier ID first. This selects only the
named current checks and any explicit `--repeat-check` selections. It
cannot be combined with `--repeat-unfinished`.
The preview lists earlier cases that can be regenerated from the same confirmed
criteria. Add `--repeat-case AC-01.3` for a listed case on a selected check.
For a listed question use `--repeat-question AC-02`. The preview gives its
sentence number and focus without copying the requirement. Use
`--repeat-interaction 1` for the first listed pair and select exactly its two
checks in order. Both must still match. A change to any confirmed criterion
retires these choices, even if one check still matches.

In the workbench, inspect each optional question against the current evidence
and choose which instructions to repeat. **Select unfinished matches** narrows
the checklist to missing or incomplete observations. All new checks start
blank. A filled observation says nothing about its outcome.

Use the same current CI options on both commands. A changed file, review or
CI input requires a new preview. Replanning cannot stage a returned result.

If you have supplied CI results, the session carries the manifest hashes in
order. Keep those files separately. For a sheet planned against one report,
open that report as **Previous** and the rerun as **Current**. For a sheet
planned against a pair, restore that exact pair. Use **CI for returned check**
to compare outcomes, inspect the cited attempts and resolve missing or disputed
results. A later reported pass leaves the manual check open. Staging pauses
when the planned inputs are missing or reversed.

In the CLI add `--manifest original.json` when creating the sheet. On return,
add `--previous-manifest original.json --manifest rerun.json` to the inspection
command, or use `--saved-comparison comparison.json`. The inspection shows
numbered tests and report rows without copying test names or observed results.

Under **Criterion Review**, open **Plan this check** for an unresolved requirement
on a fully loaded, confirmed commit. Copy the proposed check and inspect the
supplied CI attempts alongside it. When comparing definitions, **What changed
for this check** shows earlier wording, changed fields and any retained decision
for the selected requirement. This history stays out of the copyable plan and
the assistant request. **Inspect saved lines** shows each cited
test line with any visible skip or expected-failure warning. For an open
check, **Criterion resolution** also shows marked sources before you decide,
even with the plan closed. Check the actual assertions and which cases ran. Current HTML and Markdown review exports
include the same guidance under **Proposed check**. With one explicit count
such as “above 10 items”, the plan can suggest inputs of 9, 10 and 11. For
“between 2 and 10 files”, check 1, 2, 3, 9, 10 and 11 files. Confirm which
endpoints count and what should happen at each input. Other combinations of
numbers, rates and unqualified counts get no examples. Keep CI files separately.
For saved JUnit failures, errors or skips, the plan shows the first affected
case in each active import and the counts mapped to this requirement. It also
flags a mapped pass when the same label has different results. Check these
links separately from any newly supplied CI. Corrected links follow their
current assignment and withdrawn imports stay in history.
The plan leaves observations, mappings and decisions for you to record.
If a reviewer, decision or note changes during **Save resolution**, check
the displayed requirement and draft before submitting again. A delayed
click from a cleared form cannot add a decision.

To retrieve one check offline, run
`scopeproof plan-check REVIEW_ID --criterion AC-01 --storage-dir ./reviews`.
Add `--expected-state-fingerprint SHA256` with the `state_fingerprint` from
`scopeproof history` to refuse a changed record. The command reads only the
current saved analysis. It cannot run a test or record a decision.

Add `--saved-comparison ./handoff/pair.json` to inspect reported attempts
alongside this check. You can also use `--manifest ./current.json`, with
`--previous-manifest ./previous.json` when you have both original inputs.
The CLI shows mapped test identifiers and run IDs
locally. Compare the input hashes, reported commits and run rows before
relying on a result. A passing test moved to another requirement leaves
the original link missing. If you use test ideas, supply the same comparison
for the request and reply. The request always omits CI details.

Keep that same fingerprint for the next `resolve`, `verify-runtime`,
`scope-file`, `import-junit` or `final-acceptance` command. Pass it with
`--expected-state-fingerprint` alongside any required `--criteria-revision`.
This catches another reviewer's save even within the same revision. If it
fails, inspect the new decision and evidence before preparing a fresh action.
Each successful change invalidates the old fingerprint. Without the option,
the revision check alone cannot detect changes within that revision.

After acceptance, an exception or manual verification, **Test markers on
current sources** keeps skip and expected-failure warnings visible at final
review and in HTML and Markdown. Each warning cites a current source location.
An isolated decorator cannot identify which case ran. Review the original
report even when no CI files are attached to this session.

To check a changed requirement, compare a retained revision or saved baseline
with the current review. In **Plan this check**, choose **Prepare a change
worksheet** when the two confirmed versions differ by one supported count
limit, rate, condition or explicit negation. For a change from “Guests can
edit” to “Guests cannot edit”, plan a positive control and check the same
action against each version. Decide what counts as a change and how long
to observe it. If only the rate window changed, replay one synthetic
sequence around each window boundary. If only the scope changed, vary one
identity at a time. Set expectations for both versions before testing. Each
case leaves room for the actual commit, observation and evidence reference.
When only the required evidence level changes, use the same control to
reassess the unchanged wording. For E1 or E2, cite the source and describe
what it shows. For E3 or E4, record the tested commit, environment and
actual result. E4 also requires explicit human acceptance. Earlier decisions
stay with their original review.
The comparison stays local and earlier wording stays out of assistant requests.

For a retained revision, use the history position and state fingerprint
from `scopeproof history`. Replace the example position and criterion with
your selections. This command prints the same worksheet without saving a decision.

```sh
scopeproof export-criteria-changes "$REVIEW_ID" --history-position 1 \
  --expected-state-fingerprint "$STATE_FINGERPRINT" --worksheet AC-01
```

For a blank worksheet, open **Plan this check** and **Choose a worksheet focus**.
Select **Repeat** to compare one action with a second attempt, or **Boundary**
to check the limits in the confirmed wording. For analytics, choose **Event**
to compare the trigger, a repeat and a related action outside the trigger.
Define the observation window, expected counts and field names first. Keep
raw payloads out of the worksheet. Use the same questions offline
with `scopeproof plan-check REVIEW_ID --criterion AC-01 --focus repeat`.
When separate sentences specify different count limits, **Choose a limit to
check** prepares cases for one sentence. Offline, use `--focus boundary`
to see the numbered choices and add `--limit-number 2` to select the second.
For a numbered choice or a manual shortcut from an assistant preview, keep
`--expected-check-context` and its value in the copied command. This prevents
a reordered list from selecting a different rule. If the saved review,
criterion, reviewer or CI inputs change, preview the choices again.
For a rate such as “Allow at most 3 requests per minute per user”, choose
**Rate** and **Choose a rate to check**. Use a simulated clock and synthetic
counters. Plan independent counts of 2, 3 and 4 in one window, then compare
a window change and a second user. Record how retries count and whether the
window is fixed or rolling. ScopeProof leaves expectations and outcomes blank.
Offline, `--focus rate` lists supported sentences. Add `--sentence-number N`
to choose one. An assistant rate question requires that whole sentence,
including any scope. If the count or window is ambiguous, use the generic
worksheet and define the limits yourself.

For “Guests cannot delete invoices”, choose **Prohibition** and select
the sentence, or use `--focus prohibition --sentence-number N`. Plan a
positive control with a safe synthetic example to show the observation
method can detect a change. Reset the setup and check the restricted action
over a defined window, including delayed effects. If the control fails or
the window is incomplete, an empty result is inconclusive.

For a condition such as “Save unless locked”, choose **Condition** and
**Choose a condition to check**. Offline, `--focus condition` lists eligible
sentences. Add `--sentence-number 3` to select sentence 3 in the original
wording. Define which condition varies and which stay fixed. If a rule
contains multiple conditions, use the blank fields to define the check.
Keep `--expected-state-fingerprint` on both commands to pin the same review.
The worksheet keeps the full requirement visible. No assistant or reply is needed.
Both manual and assistant worksheets flag gaps, contradictions, test markers
and saved JUnit checks by count. Inspect the details in the plan. The counts
stay out of the assistant request.
It leaves the observation and reviewer decision unchanged.

If a check reveals a problem, open **Record optional external verification (E3/E4)**,
enter what you actually observed, and select E3. Choose **Save observation and
request changes** to link the result to a blocking decision, even when the
requirement calls for E4. Offline, use `verify-runtime` with `--request-changes
--level E3` and the observation fields. A later successful verification keeps
the original observation in history.

To repeat the check on this commit, choose **Reuse scenario and environment**
in an empty verification form. Confirm both fields before recording a new
artifact, observation, reviewer and any limitations. The earlier result remains
visible while you work. Preparing a recheck never changes a decision.

Offline, review the failed check in the current report. For the same setup,
replace `--scenario` and `--environment` in `verify-runtime` with
`--reuse-setup --expected-state-fingerprint FINGERPRINT` using the
`state_fingerprint` from `scopeproof history REVIEW_ID`. Supply a fresh result,
artifact reference, reviewer, level, note and any limitations. Include
`--request-changes --level E3` if the problem persists. Reuse stops if the
review changes or the criterion no longer has a linked open failure.

If the artifact reference matches the earlier one, check whether it points
to a separate execution. If the scenario or environment changed, confirm
that the original failure is still covered. The workbench flags these
differences as you edit. The CLI prints cautions separately from its JSON
after saving. The readable decision history retains the comparison.

For another perspective, turn on **Explore test ideas with a local AI assistant**.
Inspect the request before copying it to a local assistant with tools disabled.
Only the selected requirement and an opaque context value accompany the instructions.
Skip this step if the wording contains sensitive details. ScopeProof makes no model call.

Paste the JSON in **Assistant reply (JSON)**. The assistant can pair up to three
exact phrases with topics such as permissions or retries. ScopeProof supplies
the questions. Compare each one with the full wording, especially exceptions
and negative conditions. A matching phrase only locates text. It establishes
no coverage. Keep negative instructions with the actions they qualify,
including intervening words such as “must not automatically export”.
Keep “No guest is allowed to export invoices” intact. Quoting only “allowed
to export invoices” would reverse the rule.
Quote the whole sentence for a list such as “Guests cannot edit or delete
invoices”. A negative condition such as “If the token is not valid, show a
warning” still needs review. It does not trigger a prohibition shortcut.
The preview points to sentences with recognized conditions, negative
instructions or numeric limits outside the selected quotes. Each worksheet repeats this
check for its own question. Review the full requirement even when no
reminder appears. Changing reviewer, requirement or CI context clears the panel.
Under **Prepare a test worksheet**, select one question to copy proposed
cases with the exact requirement, revision and reviewed commit. A **Manual**
option beside a sentence number opens a separate check for a recognized
condition, prohibition, count limit or rate outside the assistant’s quotes.
One sentence can have more than one check. For “Guests cannot delete unless
approved”, compare approved and unapproved cases, then check separately
that a denied request leaves the item intact. For “Do not retry when offline”,
compare online and offline behavior and check for delayed retries. The rule
alone does not say that an online retry is required.
**Also check** offers another focus for a rule already quoted. For example,
a repetition question about “Never retry” still leaves a prohibition check.
The CLI preview lists equivalent flags under **Other checks for quoted wording**. Use them in place of `--idea-reply FILE`
and keep the same review fingerprint. For other cases, select
**Choose my own focus**. The reply stays open
while you prepare a worksheet from the full requirement. A valid reply
with no ideas opens the focus selector directly. Check that each
case applies before using it. For a boundary question, select the phrase
containing the limit. ScopeProof checks the full sentence and proposes a case
for each distinct count around the selected endpoints. If the quote omits
the numbers or the sentence has competing limits, the cases stay generic.
Confirm which endpoints are included. Write down the expected result first, then
record observations and artifact references separately after a real check.
Changing the reply clears this choice. The worksheet leaves the verification
form untouched. Requests and replies stay out of saved reviews and review exports.

For a local checklist of reported results, select **Include CI rechecks in
worksheet** after choosing a question. Resolve a pending source check or
rerun first. Offline, add `--include-ci-rechecks` with `--focus` or
`--worksheet` and supply a manifest or saved comparison. Each
test position refers to the requirement in the input identified by its hash.
Report rows restart at 1 for each input. A pass can appear beside an
explicit skip or a row with no result. Check those rows in the original
reports before relying on the pass. The checklist flags repeated sources,
missing or unconfirmed attempts and changed results for the same job.
If an attempt number is absent, two unique citations of the same GitHub
job, run and commit can still show a lost observation. Check the previous
report row even when another job reports a pass for that test.
A source warning unique to the previous input appears under its hash.
When original reports are attached, it can also flag identical report
bytes and ZIP source warnings. Reopening a manifest alone cannot recreate
those file checks. When original JUnit reports are open
in the workbench, the checklist flags current test positions with wording
or source marker warnings. These session checks expire when the reports
are removed. The checklist omits run IDs, test
names and links. It stays out of assistant requests.

For the same workflow offline, inspect the request locally before sharing
any wording. Use the same reviewer label for both commands.

```sh
scopeproof plan-check REVIEW_ID --criterion AC-01 --reviewer QA --idea-request
scopeproof plan-check REVIEW_ID --criterion AC-01 --reviewer QA --idea-reply ./reply.json
```

Use `--idea-reply -` to read up to 8 KiB of UTF-8 JSON from standard input.
The CLI validates the entire reply before showing numbered questions beside
the plan. For conditions such as “only if” or “unless”, quote the whole
sentence so a restriction stays with its action. If it exceeds the 160-character
quote limit, use a manual worksheet for that check.
Keep timing restrictions such as “only before approval” with the action.
For a single clear boundary, choose the condition sentence to compare the
action immediately before, at and immediately after the event. Specify how
to order simultaneous events and record any uncertainty.
Add `--worksheet 2` to the reply command to print just the worksheet
for question 2. To protect the selection against reordering, copy the
`--worksheet N --expected-reply-sha256` options and hash from the preview,
replacing `N` with the question number. This checks the exact reply bytes,
including line endings. If the file or pipe changes, preview the questions again.
A changed saved record or reviewer requires a fresh request. The workbench
uses its own session context, so its replies stay separate.

When importing JUnit, **Compare JUnit names with requirements** uses the same
local wording model as CI preparation. Check the case ID, shared words and
confirmed text. For a wording conflict, compare the original case ID with the conflicting
requirement and the reason the suggestion was withheld.
The model ignores outcomes and leaves both pickers empty. Duplicate test
identities, redacted names, inconsistent counts or more than 512 cases can
prevent name comparison. You can still map a valid import manually.

If a developer used different terminology, enter the reviewer and importer,
choose a mapping target and leave the case picker empty. Open **Explore
alternate test names**. For example, try `idempotency_key` when a requirement
describes avoiding duplicate submissions. The search checks adjacent words
in unstaged case titles and ignores class names, suite names and parameter
values. Inspect the original wording warnings and assertion. Choosing one
case fills the picker. Stage and confirm the mapping separately.

```sh
scopeproof find-junit REVIEW_ID results.xml --criterion-id AC-02 \
  --reviewer QA --importer QA --term idempotency_key
```

Optionally replace `--term idempotency_key` with `--name-request`. Review
the wording before copying to a trusted offline assistant with tools disabled.
Use `--name-reply reply.json` for a private result with matching case IDs.
The request contains the confirmed wording and an opaque context code.
Skip sensitive wording. Changes to the report, review, target or people
require a new request. Workbench requests also depend on staged mappings.

For a report-only ZIP use `find-junit REVIEW_ID results.zip --archive` with
the same criterion, reviewer, importer and search options. Optionally supply
`--archive-sha256 HASH`. The listing preserves member and case positions
and flags unreadable reports and identical copies. It omits paths, test
names and outcomes. A missed name cannot rule out a relevant test.

With matching PR source loaded, choose **Search loaded source for a test
name**. Use the same manual term or inspected suggestion even when there
are no matching unstaged titles. Compare alternate spellings in implementation
and test files. Select the spelling, file and line to inspect nearby code.
A definition cannot establish execution. This inspection leaves the case
picker and citations unchanged. Loaded source stays out of the prompt.

Use **Inspect cited source by case ID** to check the saved test declarations
for an uploaded name. Compare all listed locations, any skip or expected-failure
markers, and the requirements that cite them. A Python function match can cover
several parameter cases. Check the individual inputs and assertions against
the original report before relying on a result.

Choose a requirement and use **Select suggested cases** to fill an empty picker
with available case IDs for that requirement. Cases already staged, ambiguous
matches and cases with source warnings stay out of this selection. Review
the selected IDs and remove any you disagree with before staging. The report
still includes unassigned cases when you save it.

When a selected suite already has some staged links, use **Select only**
to keep just the unassigned cases in the picker. Check their IDs before
staging. Existing links and cases outside the selection stay unchanged.

To move links in one step, choose a new target and select only individual
cases already staged for other requirements. Check the reported results,
source and destination IDs, and any warnings. Choose **Move selected case links**
to update the draft. Saving the import remains a separate action.

To remove links from a staged suite, choose **Staged criterion to edit**. Under
**Case links to remove**, check each case ID and outcome, then choose
**Remove selected case links from draft**. The remaining cases keep their
links. You can stage the removed cases for a different requirement before
saving. Leaving the case picker empty offers removal of the whole mapping.

When you select a suite or a case, the workbench checks its names against
your chosen requirement even with suggestions off. Check any wording conflicts
and declarations cited only for a different requirement. Compare **Mapping to
check** with **Cited for** by case ID. Staging the mapping keeps these reminders visible
in the session. The checks leave your explicit choices unchanged.

When mapping an imported JUnit report, check the confirmed requirement text and
the class beside each test name. **Staged JUnit mappings** groups outcomes by
draft requirement. Check the first case listed for each group, including
**Unassigned**. If the proposed report and an active import show different
results under matching labels, the preview lists their case IDs and assignments
together. The preview omits a saved import ID for proposed cases. Saving keeps those unassigned cases without creating links.
If the same suite, class and test name have different results in one report,
compare the case IDs with the original configurations. A matching name alone
cannot establish a retry. The mapping preview, acceptance panel, HTML and
Markdown show the separate outcomes. Withdrawn reports retain the links
that applied at withdrawal in HTML and Markdown.

**Saved JUnit results**, HTML and Markdown also flag different outcomes across
active imports when the suite, class and test labels match. Check the import ID,
case ID and active assignment together. The reports may cover different
configurations. This comparison excludes generated suite labels and redacted
placeholders and does not infer execution order.

For a read-only local check, run
`scopeproof junit-imports REVIEW_ID --storage-dir REVIEWS --results`.
The versioned JSON contains current assignments, case outcomes, totals, artifact
and review fingerprints, and the reviewed commit. A null criterion ID means
unassigned. Compare `repeated_label_group` within one import and
`cross_import_group` across active imports in this output only. Group numbers
can change when reports are withdrawn. Keep the import and case IDs together.
When `warning_codes` includes `pass_without_assertions`, look for cases with
`zero_assertions_reported` set to `true`. If none are marked, the warning
applies to the report without identifying a case. An absent flag cannot
establish that assertions ran. With
`declared_counts_differ`, the XML totals disagree with the case rows.
ScopeProof counts the rows. Compare the original report before relying on
a pass. A missing warning field in an older view means the warnings are
unknown. This view omits test names, reviewer names, notes and raw uploads.
Without `--results`, the command still returns the original audit catalog.

For a saved JUnit failure, error or skip, use the import ID and first case on
the queue card. Open the requirement and expand **Recorded imported JUnit results**
to inspect the assignment and its history. A pass in a separate import does
not clear this reminder. The dashboard points to unassigned failures, errors
and skips before recommending acceptance or a download. No requirement is
inferred for an unassigned result.
If a mapped pass shares a label with a different outcome, use **Inspect saved
JUnit results** on its queue card. Compare the import and case IDs to see
which result is actually assigned. A label warning alone leaves the recorded
decision and gate unchanged.

In **Correct saved JUnit mappings**, check the confirmed wording, selected
cases and reported results before removing or replacing a group. When
different results share a label, compare their draft assignments, including
cases that became unassigned. For labels shared with another active report,
**After correction** shows the proposed assignment alongside unchanged links
in the other imports. To retain existing links while adding cases, use
**Keep existing cases and add**. For cases assigned elsewhere, choose the
destination and the cases, then use **Unassign** to remove only their links
to other requirements. The selection stays open. Stage the destination
separately or clear both the criterion and cases to leave them unassigned.
Check the saved and staged requirement for each changed case, then confirm
the whole import with a reviewer and reason. Staging alone changes no saved result or decision.

Use **Inspect AC-01 CI attempts** on the AC-01 card when CI is supplied. Check
the mapped test and each numbered report row against its commit and source.
If a disputed test moved to other requirements, **Mapped elsewhere** shows
the conflicting report rows and their actual mapping positions. The plan,
queue and focused decision draft keep those rows separate from this
requirement's own results.
If **Check test markers** appears, compare the cited declaration with the
original JUnit case and assertion. A reported pass can reflect an expected
failure. A name match alone cannot show whether a marker applied to this case.
ScopeProof also flags direct `pytest.skip()` and `pytest.xfail()` calls on a
cited line or immediately inside a cited test. Check the report for the same
case and commit before relying on a pass. The flag leaves the result unchanged.
Results from other commits are labelled separately. Changing the reviewer or
inputs closes the details. Save or discard pending edits to switch requirements. Removing an input clears
its temporary flags. Inspecting or sorting the queue leaves decisions and the gate unchanged.

Under **Verification**, use **Find requirements with failed or skipped attempts,
conflicts, missing results or changed mappings** to inspect multiple requirements at once.
With two inputs, choose **Mappings only in this input**. Inspect **Previous**
to find removed links or **Current** to find added links. The other input’s
column shows where the same test remains linked. Positions count from 1 within
a requirement. A reordered link stays out of this filter. A mapped test can
appear even without an execution result.
Choose **Conflicting outcomes** to compare passes and failures within the input
or across both inputs. **No result on this commit** separates missing mappings,
missing outcomes and results available only on another commit. Explicit skips
appear in their own filter. Choose **Accepted or verified** to
check prior decisions or **Skips with a pass** to find skips that an effective
pass can obscure. Match the row numbers to the cited runs below. For a pair,
switch inputs to inspect the earlier mappings. Only results on the reviewed
commit count. In the missing results view, **Other commits only** lists any
excluded observations by row number. Match them to the separate table of
excluded runs to check the tested commit and source.
Use **Filter by requirement or test ID** to narrow the rows by a case-sensitive
part of an ID. Open **Test IDs for follow-up** to copy the visible IDs once each,
in table order. Unmapped requirements have no ID to copy. Compare JUnit IDs with
the original test cases before choosing a runner command. Changing the filter
leaves the full comparison download and recorded decisions unchanged.

### Explain one requirement in development

Open **Explain this requirement** beside **Reviewer note** in a complete
saved review. Compare the confirmed wording and cited source lines with
linked observations, active JUnit assignments and any supplied CI results.
For a disputed result, check the numbered reports in each input. A report
supplied today does not establish which evidence a past reviewer saw.
Write your own reasons in the note. Opening the brief saves nothing.

The CLI accepts a current manifest, a pair, or a saved comparison.
Omit CI options to inspect just the saved review.

~~~sh
scopeproof explain REVIEW_ID --criterion AC-01 --storage-dir ./reviews \
  --manifest current.json --previous-manifest previous.json
~~~

Choose **Question the evidence** for a manual prompt about coverage,
scope, execution or consistency. For an optional second perspective,
preview **Ask a local assistant which assumptions to question**. Only the
confirmed wording and an opaque context code appear in the request.
Inspect it for sensitive text before copying it into a local assistant with
tools disabled. No model connection is made. Paste the JSON under
**Decision questions**. The assistant can select sentence numbers and topics
only. ScopeProof connects those choices to the local evidence and shows
which wording was left out. Review the complete brief before deciding.

```sh
scopeproof explain REVIEW_ID --criterion AC-01 --challenge consistency
scopeproof explain REVIEW_ID --criterion AC-01 --reviewer QA --challenge-request
scopeproof explain REVIEW_ID --criterion AC-01 --reviewer QA --challenge-reply reply.json
```

Supply the same CI options for the request and reply. Changing the review,
reviewer, requirement or input files requires a new request. Keep CLI
requests in the CLI and workbench requests in that workbench.

For an open check, select **Cases from this question**. A manual question
covers the full requirement. For a reviewed reply, compare each sentence
with the numbered questions and the cases you chose. Use **Cases outside
the reply** to add a local scenario for an omitted sentence, even when the
reply suggested nothing. Plan separate checks for wording without a local
scenario. You can choose up to 20 cases in total. The cases come from
local rules and have not been run. **Fill question worksheet here** opens
blank observations. You can also download the worksheet for offline use.

In the CLI add `--preview-cases` to the reply command above or to a manual
challenge with `--reviewer QA`. Replace the preview flag with
`--cases-sha256 PREVIEW_SHA256 --case AC-01.1` using a listed case ID.
For a reply, inspect `sentences` for omitted wording and use
`--additional-case AC-01.2` for an ID listed in `additional_options`.
Choose cases from either list or both. Repeat each flag for more cases.
Save the JSON as a verification session.
The sheet contains confirmed wording, chosen instructions and any planned
CI fingerprints. It omits the assistant reply and decision notes.

### Inspect CI while writing an acceptance note in development

Under **Final review acceptance**, **Saved JUnit results** shows active imports
by artifact and current requirement assignment, even without an open CI file.
The first case to inspect is the first failure, error or skip in that row's case
order. Use **Inspect saved JUnit cases** to open the group by requirement and
import. In a mixed group, clear **Only failures, errors and skips** to include
passes. Unassigned cases have their own group. Case IDs can repeat across
imports, so use the artifact fingerprint to distinguish them.
**Counts differ** flags an import whose declared totals disagree with the case
rows. Inspect the original XML even if every displayed case reports a pass.
The queue and proposed checks identify the affected import for each current
assignment. A discrepancy alone cannot identify a failed case.
Corrections replace earlier links and
withdrawn imports stay in history. HTML and Markdown handoffs show unassigned
counts and the case IDs of failures, errors and skips under each artifact.
A draft lists affected requirements you have yet to name, separately from
rechecks for the supplied CI inputs. Naming a requirement leaves the check
open. Saved results leave the gate and the CI fingerprints in your note unchanged.

Open **Add final acceptance note** after reviewing the CI results. Expand
**Inspect CI evidence from when this note opened** beside the note to check
the confirmed requirement text, candidate locations, evidence gaps and reviewer
checks. Each requirement appears once above the detailed test and run tables.
Choose **Inspect a requirement in this draft** to compare its mappings across
inputs and read its cited lines and limitations. Clear the selection to see all
requirements again. This filter leaves rechecks, run details, any submitted test
trace and the criterion selected for a decision unchanged.
Compare the required level with the static candidate level and any verification
linked to the recorded decision. A passing CI report cannot raise that recorded
level. Source citations help you locate code. They cannot establish test execution.
Previous and current identify the supplied inputs. Check their fingerprints and both
sides of a dispute. The numbers beside each test refer to rows within that
input. Use the matching row to check the run ID, source and reported commit.
A test can retain an earlier pass even if a later attempt skipped or omitted
it. While a rerun awaits confirmation, **Baseline** identifies the last saved
input. Both the tables and any fingerprints you insert exclude the unconfirmed
rerun. **Rechecks when this note opened** lists flagged decisions with their
suggested checks. A reported pass can still need review when the linked JUnit
title conflicts with the requirement or a test declaration carries a marker such
as a skip. These local checks stay out of the shareable CI comparison. For two
supplied inputs, the draft also shows how the test results or mappings differed.

When a draft mentions a candidate ID such as `EV-AC-01-02`, check the
current requirement, location and commit beside the note. IDs can be reused
across analyses. If the last retained analysis also cited that ID in a known
revision, the draft shows what changed in the citation or requirement.
The workbench also lists IDs absent from current findings.
This check works without a CI upload and leaves the decision to you.

A saved JUnit case ID such as `suite-0001-case-0002` can identify different
tests across imports. The draft shows every matching import in this revision for
the first 20 distinct case IDs. Include the intended import ID in your note.
Check the reported outcome and current link. Withdrawn results are historical.
Decision history in the workbench, Markdown and HTML checks the first five distinct
case IDs in each note against its own revision. Imports and links can change after
a decision. Use the original report to confirm what the reviewer saw.

Once applied in the note editor, edits stay in the current session when you
inspect or replace CI inputs. Changing inputs can expire the evidence while
leaving the text intact. Switching reviews or reviewers, clearing the note or
closing the session discards the draft. Only an explicit acceptance or
revocation records the note in review history.

If you change the reviewer or CI evidence while submitting a decision, the
workbench pauses the action even when you have no draft. Check the displayed
reviewer and results before submitting again. An expired draft still checks
newly pasted references against the current review. Its input hashes remain
unchecked until the corresponding evidence is available.

When **Add final acceptance note** is available, you can choose **Test to
trace in the next decision draft** in the filtered attempts view. Opening the
note shows that test across both inputs, including any removed assignment.
The choice leaves your note blank. Changing the filter or CI inputs clears it.

To switch tests, choose **Trace a test in this draft** and then **Keep
draft in this session**. The last submitted test appears above the note with
its linked requirements, confirmed wording, recorded decisions and suggested
checks. Compare the numbered mapping positions across inputs even when there
are no runs. **Not mapped** means the selected test has no link to that
requirement in that input. Check each attempt’s result, reported commit and
matching source citations separately. Changing the CI inputs clears the selection.

**Checked report** and **Report SHA-256** identify the XML or JSON checked for
that input. Compare the prepared XML for opaque IDs. **Manifest only** means
the row has no checked report, even if another input lists the same run ID.
These report hashes stay out of the generated note paragraph. A matching
hash cannot establish that the test ran twice.

With the historical CI snapshot visible, keeping your draft checks explicit
requirement IDs such as AC-01 against the confirmed revision. It flags unknown
IDs and lists rechecks the submitted text does not name. This is a local text
check. Mentioning an ID leaves the recheck open. Review the suggested action
and decide what to include in your own words.

If you started the note before adding CI results, attach a matching manifest
or prepare and confirm the reports under Verification. To inspect both inputs
from a saved comparison, select **Resume from a saved CI comparison file**
and choose the file. Choose **Inspect CI evidence with this draft** to see the
results beside your text. Reruns and downloads stay locked for that comparison.
Closing the note clears the file selection.

This historical view lasts only for this note and reviewer. Changing the inputs
or losing the reviewed source invalidates it. Downloads stay locked while the
note is open. Only an explicit action records acceptance or revocation. The
snapshot stays out of the saved review. You can inspect a manifest with no runs
or only older commits, but inserting fingerprints requires a run for the reviewed
commit in the current input. Keep your draft, attach the matching file and refresh.

If the snapshot expires, check the current manifest and any previous manifest
under Verification. For prepared reports, confirm the corrected source and test
mappings again. For ZIPs the workbench can recheck the report against the
same previously inspected GitHub metadata. The timestamp identifies that
historical lookup. If the metadata is unavailable or changed, finish or clear
the note before inspecting the artifact again. For confirmed reports or direct
inputs covering the reviewed commit, select **Refresh CI evidence for this draft**.
The refreshed snapshot leaves your note
and any earlier fingerprints intact. For an unchanged paragraph inserted by
ScopeProof in this draft, choose **Replace draft fingerprints with refreshed
inputs** to update just that paragraph. Review the revised note before submitting
it. Edited references, pending rerun notices and rejected input notices require
manual review. Correct or remove a rejected comparison file before refreshing.

Before attaching CI, you can keep a draft to check requirement IDs against the
confirmed revision. For a pasted fingerprint paragraph the workbench can compare
the commit and criteria. The input hashes remain unchecked until you attach the
reports and inspect them in the draft.

The workbench checks the fingerprint paragraph from the first inspection.
It identifies changed commits, criteria, input files and test links, and warns
if the paragraph is partial or repeated. If a new mismatch first appears as
you submit, or the displayed evidence expires, the workbench pauses the decision
and keeps your note. Review the warning before submitting again. You can retain
older fingerprints as historical references.

To identify these inputs later, select **Insert CI fingerprints into note**.
Review or edit the added text before saving. It lists the reviewed commit,
criteria revision and hashes of the criteria and supplied manifests. If you
changed a supplied assignment, it includes a **Changed links SHA-256** line
for those differences and the fingerprints of the sources that declared them.
The same hash appears in the prepared HTML. Only the text you keep travels
with your decision in review history and standard reports. Keep your original
reports and any mapping template separately. To compare them later,
reopen the review and attach the same manifest or comparison in Verification.
For a manifest with changed links, choose **Compare supplied test links**.
Attach the single-run JSON reports or mapping template that declared the links.
The workbench checks each report against the current run, including its URL,
commit and outcomes. A template supplies assignments only. Remove an invalid
file or clear this option before downloading or checking a note.
**Final review acceptance** compares the reviewed commit, criteria revision,
criteria fingerprint and ordered inputs with the latest final decision note
in this revision. It needs one intact fingerprint paragraph in that note.
When an earlier note has fingerprints, **Compare an earlier decision note**
shows its result alongside the latest decision. The earlier note stays superseded.
Changing the attached inputs clears that selection.
If a draft has a different or incomplete paragraph, insertion leaves it
unchanged. Check for detached criteria or input hash lines too. An extra line
outside the paragraph prevents a match. If replacement is unavailable, edit it
or remove it before inserting the current fingerprints.
A match compares editable text and cannot establish that a test ran.

### Start with a PR description in development

After loading a public PR, open **Preview requirements from this PR**. With an
empty draft, choose **Use PR description as an unconfirmed draft**. Staging a
PR or linked issue with an **Acceptance Criteria** heading opens a checklist
preview. For a plain list, turn the preview on yourself. Check the proposed
items and select **Prepare listed criteria**. Review each requirement and confirm
the criteria yourself. A checked box in the PR supplies no test evidence.
The preview flags crossed-out wording by item ID and line. Preparation retains
the text. Edit or remove withdrawn requirements before confirming the set.
The original ticket stays attached even if you revise a criterion.

Check eligibility rules and edge cases outside the list before preparing it.
**Include other source lines** appends only the lines you choose, in source
order. Keyword cues highlight some restrictions. Read the surrounding text
as well. The picker offers up to 200 additional printable lines of at most
4,096 characters each and skips headings, indented code, fenced examples,
comments and crossed-out wording. The combined list still allows 100 items.

**Check for overlooked requirements** compares numbers, conditions and
shared words. A tie leaves the whole list in view as the comparison target.
Review each original line before adding it. The comparison can miss rules.

Run `preview-checklist --compare-lines` with the requirements file for the
same questions locally. For optional offline AI assistance, select up to
ten listed items and 20 surrounding lines you are comfortable copying.
Inspect the exact request first. ScopeProof sends nothing. The assistant
can choose positions and question topics only.

```sh
scopeproof preview-checklist --requirements ticket.md --against AC-01 --consider-line 2 --idea-request
scopeproof preview-checklist --requirements ticket.md --against AC-01 --consider-line 2 --idea-reply reply.json
```

Repeat `--against` on both commands to compare several checklist items at
once. In a multi-item reply, `target` is the item's position in your selection
and `position` is the surrounding line's position in the request. Both start
at one. The same line can raise questions for several items. A change in
target order requires a fresh request.

The reply preview preserves assistant choices in `questions`. Read
`line_review` for local questions alongside them, including any cues outside
the request. Identical questions for the same item appear once. The additional
rows use line numbers and IDs to avoid copying unselected wording. An empty
reply cannot rule out an omission. Use the original source line number to
include a suggestion, never its position in the request.

For the same draft offline, inspect `other_lines` in the preview. Substitute
the displayed `source_text_sha256` and the line numbers you choose.

```sh
scopeproof preview-checklist --requirements ticket.md
scopeproof prepare-criteria --requirements ticket.md --output draft.json \
  --checklist-sha256 SOURCE_SHA256 --include-line 2 --include-line 9
```

A changed file requires a new preview. Preparation leaves the draft
unconfirmed. No line selection establishes that a requirement was tested.

A ticket may include fenced examples and standalone HTML comments outside its
**Acceptance Criteria** section. Preview keeps the original line numbers. The
list must be flat, with one requirement per line. If a block interrupts the
list, preview stops so you can check the missing context before preparing it.

To revisit a PR, paste its URL into the PR field and open **Resume a saved review**.
Choose **Find** for that PR to load just the selected page of up to ten local records.
You can also paste the URL into the loaded page’s search box. Compare the matching
heads and criteria revisions before selecting a review. This lookup does not
contact GitHub or establish which head is current.

The draft uses the PR URL and a fingerprint of the original description. Editing
the PR can change that fingerprint even when the code commit stays the same.
Refreshing the PR preserves your draft. If the description changes or is cleared,
confirmation and analysis pause until you update the revision or supply another
requirements source. Re-entering your name alone cannot confirm the old revision.
For `scopeproof review --pr`, a confirmation that names this PR and records a
`PR description SHA-256` revision gets the same check before evidence retrieval.
The fingerprint covers the original description, including any text omitted from
the prepared checklist.

After a human reviews the normalized criteria, the local CLI can derive this
revision from an exact UTF-8 copy of the PR body (up to 1 MiB). Keep the original
line endings and final newline. Supply the requirements you actually reviewed
separately. The following command makes no network request.

```sh
scopeproof prepare-requirements-confirmation --requirements requirements.txt \
  --source-uri https://github.com/OWNER/REPO/pull/42 --pr-description-file description.md \
  --confirmed-by "Authorized reviewer" --output confirmation.json
```

Use your own name or role. If you edited the normalized criteria, include
`--criteria criteria.json` here and on the review command. The confirmation
stores the description fingerprint and leaves the original text in your file.
For a saved review sourced from that description, **Load matching reviewed source**
checks its fingerprint even at the same code commit. If it differs, choose
**Check current head** to revisit the requirements. The saved decision stays intact.
**Refresh GitHub runs** and attempt inspection also check the description before
and after reading metadata. A changed description stops the preview and requires
a fresh review of the source.
Compare the new text against your draft. To replace it, confirm the discard and
choose **Stage updated PR description**. Prepare and confirm the new list. If
you already prepared the new wording, **Update revision only** keeps your
criterion edits and clears the previous confirmation.

When both descriptions contain readable checklists, the comparison highlights
wording unique to either list and changes in position. Repeated wording stays
grouped with its source lines. Compare both sides of a rewrite yourself. The
comparison uses the draft requirements before any criterion edits and ignores
checkbox marks. Open **What replacement will discard** to copy the current
wording, priorities, required evidence levels and unsubmitted add or split
inputs before starting over. Further edits clear replacement consent.

**Changes outside the checklist** groups exact lines by section and shows
where their counts changed, even if the checklist stayed the same. Read each
side of a rewrite separately. A suggested ID refers to the proposed draft.
Use **Include surrounding lines from update** to add a new condition without
discarding your edits. Review the resulting IDs before staging.

For PR and linked issue checklists, **Update description and keep criterion edits**
is available when the original items still match in order and each prepared
criterion still points to its original line. Review the surrounding changes
before using it. This updates the source lines and keeps local wording, priority
and evidence levels. Confirm the revised draft before analysis. A checked box
cannot supply a decision.

When an update adds or moves items, inspect the proposed checklist and choose
**Stage reconciled checklist**. Exact, unique wording keeps the earlier ID
and edits. New items get new IDs in the revised list. A previously selected
line outside the list must still match its wording and section. Check for new
restrictions with **Include surrounding lines from update**. Finish pending
additions or splits first. Duplicates and incomplete anchors still require
manual comparison.

For a removal or rewrite, compare the original wording with your earlier
draft and review the proposed replacement. Choose **Earlier requirements to
retire** for each unmatched ID you agree to leave out of this draft. Any
change to the preview clears that selection. Rewrites start with a fresh
ID and default evidence level. Check priority and evidence expectations
before confirming. Staging clears confirmation and preserves saved reviews.

For an offline draft, compare both ticket files and inspect the proposed
source lines, IDs, wording and required evidence levels. To save, repeat
with the displayed preview digest and a fresh output path.

```sh
scopeproof reconcile-checklist --requirements ticket.md --criteria draft.json \
  --updated revised.md
scopeproof reconcile-checklist --requirements ticket.md --criteria draft.json \
  --updated revised.md --apply PREVIEW_SHA256 --output revised.json
```

In `surrounding_changes`, use the line numbers to inspect the two source files.
The preview omits the unselected text. If `surrounding_incomplete` is true,
compare the full sources manually because the preview cannot account for
all surrounding lines. Use `--include-line 6` on both commands to add line 6
of the updated ticket.
If the preview lists unmatched rows, add `--retire AC-02` to the apply
command for an unmatched AC-02. Repeat once per unmatched ID. You can
leave the original draft in place by skipping the apply command.

Changes to either ticket or the edited criteria require another preview.
Confirm the new draft against the revised source before analysis.

### Check a linked issue for changes in development

Before analysis, open **Preview requirements from a linked issue** on a public PR.
Check the selected closing phrase against the indicated PR description line.
The picker skips simple negations, single-line strikethroughs and recognized
code examples. It suggests up to five local issues. A phrase alone cannot
establish that GitHub linked the issue or that its requirements apply.
Choose the same issue and select **Read public issue** to check its update time
and state. For closed issues, check the closure reason before staging a draft.
A completed issue cannot verify this PR. Reopen the preview and read the issue
again to check for a change in status.

When both descriptions contain a supported checklist, compare their exact
wording and source lines after reading the issue. A similar line may have
a different limit or exception. Check repeated and crossed-out wording
in the originals. If a listed item appears exactly once outside the other
list, you can select that line before staging the other source. For example,
**Stage PR description with selected lines** keeps the PR body, its revision
and its own line numbers. The issue remains a separate reference. Review
the selected lines in the draft before preparing and confirming criteria.

Even when both lists match, check **Outside both lists** for possible
limits, conditions and restrictions. The comparison points to related
lines on the other side. Review both originals. Choosing **Other rules**
adds only lines from the source you stage. The CLI lists source positions
in `outside_rules` without copying the surrounding prose.

For two local files, compare them before choosing a draft source.

```sh
scopeproof preview-checklist --requirements pr.md --compare-source issue.md
```

Use the selected file’s hash and its own line numbers with `prepare-criteria`.
The comparison cannot combine two sources or verify any result.

Refreshing the PR alone leaves the recorded issue revision in place. If the
draft’s issue is among the first five eligible references, the refreshed
preview starts there. If it is outside that list, check the source separately
before confirming. Absence from the preview does not establish removal.
After reopening a saved review, choose **Check current head**, then read the
linked issue explicitly. Differences at the saved timestamp may reflect local
edits. Compare both versions before choosing **Keep saved wording for
reconfirmation** or staging the issue description. Both choices leave the
old review intact. A newer timestamp requires a revision update or a different
source.

After confirming the revised criteria, run analysis and save the fresh
review. Choose **Reassess changed requirements** to compare the two saved
definitions and open the affected checks. An earlier decision refers to the
earlier wording. Review each new check against the refreshed build and
record your own observations. If either record changed, reopen the saved
reviews before comparing them.

When you stage an issue in this session, the workbench also checks for a change
in the original description at the same timestamp. Editing your local draft
does not trigger this warning.

If the timestamp advances or the issue text changes, compare it with your draft. For
long descriptions, use the full preview. To replace the draft, confirm the discard
and choose **Stage updated issue description**. Prepare the new criteria and
confirm them before analysis. When the description matches the prepared text,
**Update revision only** keeps the criterion edits and requires fresh confirmation.
If you pasted the new description over an earlier draft, prepare the new text first
or discard the paste to keep the original revision. Reading the issue alone leaves
the draft and its confirmation unchanged. Once a change is observed, confirmation
and analysis pause for that source, even if you preview another issue. Return to
the changed issue to review the update. Typing its new timestamp alone cannot
attach a changed description to the old draft. If the issue no longer contains
requirements, supply another source and confirm the revised criteria.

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
   gap. For manual decisions, compare the recorded verification level with
   the requirement. Only the observation linked to the current decision counts.
   A CI pass cannot raise E3 to E4. Reviewer names, decision notes and private
   observation details are excluded from these added fields.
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
on another commit. Open **Review evidence for an earlier failure** and choose
the test. For a changed mapping, choose a requirement to see its position
in each input, the recorded decision and any evidence gaps. Inspecting these
details leaves the active decision form unchanged. Check the original source
and obtain a result for the reviewed commit.

**To fill a gap in a saved comparison**, reopen it and choose **Fill a missing
attempt in this comparison**. For example, if the current input contains
attempts 1 and 3, supply the original report for attempt 2 from the same run
and tested commit. Check the preview and confirm. The new comparison keeps
the original input as its baseline. A newly supplied failure that contradicts
a pass leaves the result **Unknown**. Download the new file to keep this history.

For a live public PR, choose **Refresh GitHub runs** in **Find GitHub Actions
attempts** while filling a gap. The picker offers missing numbers from the
saved input when the matching run on the reviewed head covers that range.
If the saved run is outside the first page, choose **Look up cited run**.
This requests one run by number and rechecks the PR before and after the
lookup. A run excluded from that page for a conflicting association cannot
be recovered this way. Refreshing the list clears the separate lookup.
Choose **Inspect missing attempt** to check the public metadata. Review the
producing job before uploading its report. After uploading JUnit, **Copy run**
can fill the identifiers and source link. Verify and enter the tested commit
yourself. GitHub can list artifacts from other attempts in the same run.

When adding a rerun, **Refresh GitHub runs** also checks for higher attempt
numbers on cited workflows. For example, if you saved attempt 1 and GitHub
lists attempt 4, inspect attempts 2 through 4. The picker starts at 2.
The listed requirements and rows belong to the saved file. A later attempt
might run only a subset of those tests. Use **Inspect later attempt**, then
check the producing job and tested commit before adding its report.
Use **Look up cited run** if the workflow is outside the returned page.

To locate gaps offline, run
`scopeproof list-ci-runs REVIEW_ID MANIFEST.json --missing-attempts`.
For a saved pair, replace the manifest with `--saved-comparison FILE` and
optionally add `--input previous`. Use `--criterion AC-01` to focus on
workflows with other reports linked to that requirement. This does not tell
you which tests ran during the missing attempt.

**If you saved only a prepared manifest**, choose **Prepare CI results from
individual attempts** and **Start from a prepared manifest**. Attach the JSON
you saved and supply just the new attempt. For a missing earlier number, select
**Fill a missing attempt in this manifest** first. Check the retained sources
and mappings before confirming. A manifest carries the supplied runs for the
PR and criteria. It lacks the earlier side of a comparison and any reviewer
decisions. Use the comparison file when you have both inputs.

**To add a later rerun**, choose **Resume from a saved CI comparison file**,
upload the comparison file and select **Append a rerun to this comparison**.
Check the retained run IDs and sources, then supply just the new result. Review
the saved assignments, map any new tests and confirm the preview. A new download
compares the saved current results with the extended history. Keep the original
file to reproduce the earlier comparison.

For a mixed ZIP, use **Find mapped tests** to locate a check. The picker
offers later attempts of saved runs, missing attempts or other jobs on
the selected attempt, according to your recovery choice. Shortcuts require
a matching one-run JSON report with an explicit Actions citation. Choose
a member to preview it. Verify the job and checkout before confirming.
For renamed tests, choose **Search JUnit titles** before picking a member.
Select a requirement and enter an alternate name or inspect an optional
local suggestion. Check every matching report, including duplicates. Choosing
**Inspect JUnit member** fills the ordinary picker. Verify the original
source and confirm each mapping separately. Reusing
the ZIP for additional reports keeps earlier choices in the history check.

**To restore several reports together**, supply the first file and set
**Additional reports**. For example, if the saved history includes attempts 1
and 4, use the missing-attempt option and add attempts 2 and 3 in order. For
parallel jobs in attempt 2, cite a distinct numbered GitHub job link for each.
Use the same format for the new reports. The five-report limit includes the
saved history. Use append mode for later reruns.

When several reports share a ZIP, upload it once. Turn on **Find mapped
tests in missing attempt ZIP**. For the selected requirement, inspect
one-run JSON reports that cite a missing GitHub Actions attempt on this PR,
commit and criteria revision. Check the saved test positions and any
disagreements. **Choose member** selects only that report for the preview.
For JUnit, select the file and supply its provenance separately.

Set **Additional reports**, choose **Use the first ZIP for additional report
2**, then select the next file. The preview flags shared archive bytes.
Check the original jobs before treating reports as separate executions.

Inspect each source, tested commit and mapping in the combined preview.
Confirm once for the whole selection. A changed upload needs a new confirmation.
The previous side of the new comparison is the exact saved current input.
Keep the HTML alongside the comparison JSON for source fingerprints.

If earlier test links changed, choose **Compare supplied test links** after
opening a saved comparison or a prepared manifest. Reattach the reports or
mapping template that declared those links. The original differences remain
visible when you add a rerun or fill a gap. Changing the reattached reports
requires a fresh confirmation. The new HTML retains the differences. The
comparison JSON still contains only the two manifests and review identifiers.

Opening a final acceptance or revocation note closes the resumed comparison
and expires its downloads. An unconfirmed rerun is discarded. To keep a confirmed
rerun or recovered attempt, choose **Download updated comparison file** beside
**Add final acceptance note** first. Reattach that file to inspect both inputs again.

Appending requires fewer than five saved attempts, all on the reviewed commit,
with the earlier observations for that commit retained in the current input.
A targeted rerun can omit a test. If it declares an existing test, keep all
its saved requirement links, including links to multiple requirements.
When preparing a new comparison, the workbench keeps undisputed links
selected even if a rerun omits a test. It shows conflicting assignments side
by side. Choose the intended links for disputed tests and check the suggested
mappings before confirming. You can assign new tests.
If an earlier link changed or an attempt is duplicated, you can still inspect
and download the original comparison. Prepare a separate comparison from
the original reports with one tested commit and the intended assignments.

**For another confirmed review**, upload up to five JUnit XML reports or up to
five single-run ScopeProof manifests. Use one format and one tested commit throughout.
Cite a distinct source URL for each attempt so the saved history can accept later reruns.
After the first rerun, increase **Additional reruns** to include up to three more
reports. Check the columns in the preview before confirming. The report compares
the initial submission with the combined results. For each workflow run, supply
numbered attempts in ascending order. For separate jobs in the same GitHub
Actions attempt, use **Include a targeted rerun** to add another report
in the same format. Cite a distinct numbered job link for each report, such
as `/actions/runs/91/attempts/1/job/41` and `/actions/runs/91/attempts/1/job/42`
on the reviewed repository. For JUnit XML, **Fill from URL** copies the run and
attempt numbers. Enter the commit tested by each job and check the mappings.
ScopeProof keeps each job ID in its report label. For single-run JSON, give
each report a distinct label. A job link without an explicit attempt number
cannot fill the JUnit fields. Check the listed job IDs before confirming.
Disagreements stay unknown.

A JUnit case with embedded retries can hide earlier failures. ScopeProof
stops at the first such case and gives its suite and case numbers, counted
from one within the report and suite respectively. Check the original job.
Supply separate reports only when you can identify each attempt. Do not
strip retry markers or invent attempt numbers to make a report importable.

The preview flags gaps before confirmation,
including those identified by GitHub Actions attempt URLs. Check the original
reports for missing attempts even if all supplied checks passed. The dashboard
and offline report retain the warning when you reopen the comparison. In the
grouped comparison, a requirement citing an incomplete run in the current
input shows the missing attempt numbers. If a replacement report drops a test
from a numbered attempt, check that attempt’s original report even when another
run passed. Results split across jobs on the same attempt and reviewed commit
are considered together. When checked reports have identical bytes or their
ZIP source needs review, the affected workflow’s earlier gap stays unconfirmed.
A saved manifest alone cannot repeat those file checks.
Recheck any acceptance or manual verification flagged
there. The reported result and saved decision stay unchanged.

Keep browser or project names on outer JUnit reports. The importer distinguishes
otherwise identical tests by report name and package. Recheck old mapping templates
when using named reports. Each input is limited to 1 MiB. Each JUnit
file can contain up to 512 uniquely identified cases. For JUnit, enter the run ID,
attempt number, tested commit and HTTPS attempt URL. In **Find GitHub Actions attempts**,
the first number identifies the run. A number after the workflow name, such as
**Build #90**, is its sequence number. Inspect the trigger and workflow ID when
available. Use the run ID from the URL and the commit actually checked
out by the tests. A merge build may differ from the PR head. Check partial history,
map every supplied test and confirm. Missing results remain unknown and conflicts
require investigation. An omitted or skipped check cannot erase an earlier observation
on the same commit.

When adding another JUnit report in the same session, you can keep manual
assignments for unchanged earlier files and sources. Check the retained links,
assign new tests and confirm the updated preview. Earlier confirmations and
download links expire.

**When reusing mappings**, check the changes table for exact test IDs absent
from the uploads, skipped in every reported observation, new to the template or
assigned differently by a supplied report. Select requirements for new and
disputed IDs. **Changed test links** compares your selections with each report
and the mapping template. A template contributes links only. Confirm each affected
requirement, especially when a failed test moves. This table stays visible in the
decision draft. Keep the HTML snapshot or comparison with the prepared JSON.
HTML preserves changed links and the SHA-256 of each newly selected XML or JSON
report. Compare the report itself, even when it arrived inside a ZIP. Check the
original jobs before counting identical files as separate executions. **Saved
manifest only** means the earlier report bytes were unavailable. The prepared
JSON retains the selected links and results without the original assignments or
report fingerprints. A mapping template contributes no results. If a new JUnit ID has
the same displayed name as a saved test, suggestions show the earlier IDs and
requirements. Compare the suite, file and case attributes before choosing a
requirement. The old test stays separate even if the new test passes.

**To assign a group of JUnit tests**, open **Map unmapped JUnit tests together**.
Filter by part of a test ID, inspect the list, choose a confirmed requirement and
select **Assign**. A blank filter includes every remaining reported test. Existing
assignments and tests absent from all supplied attempts stay out of the group.
Check the individual assignments before confirming the preview.

When outcomes differ, **Filter by reported outcome** can narrow that list.
**Pass and failure** keeps both observations for the same test ID in view.
**No result in a report** identifies an omission, separate from an explicit skip.
Inspect each open report and its tested commit before interpreting a difference.
This filter excludes saved results and leaves suggestion scoring unchanged.

**Suggest requirements from test names** compares each unassigned JUnit case name
with the confirmed wording, including when adding a rerun. It runs locally using
word overlap weighted by how distinctive each word is across the requirements
(TF-IDF). It ignores outcomes and failure messages. At least two meaningful words
must match. Weak or competing matches can produce **No suggestion**.
For two to five competing matches, compare the shared terms and confirmed
wording in requirement ID order. Larger groups show a count. Filter by test ID
to inspect one case at a time. No destination is preselected. When a single
visible test has a suggestion, **Add suggested link** puts it in the draft.
Choose a different destination to override it. Confirmation is still required.
The matcher withholds suggestions when it detects conflicting English negation,
explicit HTTP statuses or opposing actions such as allowing and denying an export,
importing and exporting records, uploading and downloading files, enabling and
disabling a feature, or including and excluding a field. It also
flags opposing states such as public and private, active and inactive, locked
and unlocked, or required and optional. If the test and requirement name
different file formats, such as CSV and PDF, check which format the test
actually exercises. The matcher recognizes CSV, TSV, JSON, XML, PDF, XLSX
and DOCX. A shared option such as PDF in “CSV or PDF” permits a wording
match. In HTTP or endpoint wording, different methods such as GET and
POST can rule out a link even if both name the same status code. Inspect
the original request and assertion. These checks apply to similar saved
examples too. When only one requirement has enough shared wording but the
test contradicts it, **Conflicting requirement** shows what to check against
the original assertion. The destination stays empty. The matcher distinguishes an exact status
such as `HTTP 200` from a threshold such as `HTTP > 200`.
On upload, wording before a period in
the case title can reveal a conflict. A shortened case title gets no suggestion.
A limit such as “latency ≤ 500 ms” can rule out “latency over 500 ms.”
The comparison distinguishes explicit count units such as 10 files versus
10 rows, both ends of a range such as “between 2 and 10 files”, time units,
and rates such as “at most 30 requests per minute” and
“at most 30 requests per hour.” A matching count and window can still
describe different scopes. For example, a per-user case conflicts with a
per-account limit. The matcher checks each scope and time window for
swapped minimums, maximums and counted items, even when two limits use
the same number. This also applies to saved examples. ScopeProof makes no unit conversions.
Check shorthand and missing scopes or windows manually.
For simple bracketed names such as `batch[csv_header]`, the matcher scores
only the name before the bracket. Parameter values can reveal a contradiction
but cannot add matching words. Only recognized pytest-style names qualify
for grouping or a Python function lookup by that prefix.
Numbers never increase a match score.
The matcher cannot infer which behavior the test verifies.
Compare the shared words with the full requirement and check the actual assertion.
A name alone cannot establish coverage. Nothing is assigned, confirmed or
exported by viewing suggestions. Use **Filter by suggestion** to inspect one group
or the tests without a suggestion. **Requirements without links** narrows a mixed
list to suggestions for requirements that have no tests assigned yet.
**Already linked** counts saved and draft links for the suggested requirement,
regardless of results. A cleared template link no longer counts. The test ID
filter narrows that group. When the visible set changes, choose a destination
again before assigning it.

**Wording to check** appears when an assigned JUnit name shares at least two
meaningful words with a requirement but differs on negation, opposing actions,
HTTP status or an explicit numeric limit. This includes signed thresholds and
different size units such as MB and MiB. The check does not convert units.
It also covers reused links present in the open JUnit files. **Title signs**
lists the numeric signs in title order while the corresponding report is
open or reattached. They stay in the session, including while you inspect
the link in a decision draft. A negative case can be intentional.
Read the assertion before confirming. Edit a draft link in the test picker
or start a separate comparison to change a saved assignment. The check
does not use results, change links or establish coverage.

When reusing a template, turn on **Use saved JUnit mappings as examples** to
compare similar names locally. If conflicting wording or limits prevent a
suggestion, compare **Saved example to inspect** with the new case and the
confirmed requirement. Numeric signs such as `>=` can disappear from displayed
IDs. The workbench shows the signs in title order for open reports only.
**Saved label only** means the original title is unavailable.
If an edited example prevents a suggestion,
compare **Saved links** with **Draft links**. Up to five affected examples
appear together per test. Larger groups show a count. You can keep your edits
and choose a destination manually. Draft links never supply training examples.

Use **Choose suggested links** to select individual tests, even after filtering
to one requirement. Check each pairing against the full requirement and apply
the chosen links to the draft. When suggestions are on, choosing one destination
previews any cases with a different suggestion or none. Check the wording
warnings and source citations against your chosen destination. With suggestions
off, the same checks appear for every case in the selection.
To link only part of that group, select a **Destination requirement** and turn on
**Choose specific tests**. Select the cases to stage, including any without a
suggestion. Clearing the list leaves the assignment unavailable until you
choose a case or switch back to the whole group.
Changing the reviewer or editing a mapping clears the pending selection.
You can edit the draft before confirming the tested commit and attempts.

The suggestion table shows the number of matching source locations and which
requirements cite them. Use **Filter by static source** to narrow a mixed list
to cases with multiple locations, visible markers, parameters or no cited
declaration. **Only cited elsewhere** flags a name suggestion when the matching
declarations are cited exclusively for other requirements. Inspect the assertion
before choosing a destination. Filters work together. Changing the visible set
clears pending assignments. Missing citations do not establish that a test is absent.

Use **Inspect saved test declarations** to compare a visible test with cited
Python source, a literal JavaScript or TypeScript test title, or a simple Go
test declaration at the reviewed commit. For Go, inspect all cited locations
with that name in `_test.go` files. A package or subtest cannot be identified
from a parent name. Check the original report for a visible `Skip`, `Skipf`
or `SkipNow` call. The workbench also recognizes a named `*testing.T`
parameter when its call appears on the declaration or immediately below it.
A source marker alone cannot establish whether a test ran or was skipped.
During JUnit preparation, an exact title takes priority. For a
pytest-style name such as `test_filter[guest]`, the workbench can also show a
cited Python function with the same base name. Check that case’s parameter
and assertion separately. Matching a function never combines the results
or links of its cases. This lookup stays in memory.

With matching PR source loaded, use **Look for a reported test in loaded
source** during mapping or in the queue. Choose a case from a checked report
to search eligible test files beyond the saved citations. Inspect the file,
line and nearby assertions on the reviewed commit. Multiple hits require a
choice. The picker shows up to 20 locations. A Python function match alone
leaves the individual parameter unresolved. Opaque IDs and normalized
labels alone cannot start this search. The report may describe a different
commit, so verify the producing job before relying on the result.

For a dispute, missing retest or decision draft, use **Inspect loaded source
for this case** on a test with a checked original name. During import you
can choose **Inspect uncited case ID** even if the analysis missed its test.
Use **Find possible implementations** to look for definitions matching calls
near the test in loaded Python, Go or JavaScript and TypeScript source.
Select a location to read its surrounding lines. Check module, receiver and
inputs yourself. Lines can belong to another case. Name matches cannot show
which code executed. Inspection leaves drafts, mappings and evidence unchanged.

After assigning a case, use **Inspect linked test declarations** to check its
source alongside the current requirement links, even when there are no unassigned
tests left. A rerun lists only cases in the open report with matching saved
declarations. The picker resets when the source, reviewer or links change.

When tracing a test from the queue, a dispute or a decision draft, the workbench
uses the original name match from a confirmed upload or a successfully rechecked
report. It also remembers when that name had no matching declaration. With
only a saved manifest, a normalized label may match several declarations.
Reattach the original XML under **Check saved run reports** to compare names
again. These source matches stay in the current session.

**Mapping caution** flags conflicting wording on a specific requirement and
test, even after you confirm a mapping or reattach a matching report. Check
whether the assertion intentionally covers a negative case. Even when the
test passed, the acceptance note shows which current requirement links need a
wording check. The caution stays in the session and leaves the reported
outcome and decision unchanged. The offline CLI can repeat this check
locally with the original report.

**Parameter group** identifies related cases in the open JUnit files. Compare
the individual outcomes and the **Case check** column. If one parameter
failed and a different one passed, verify the failed case separately. Reused
mappings and saved results cannot supply a missing case result.

Check disabled, focused and expected-failure markers against the original report.
A pass for `test.failing`, `test.fails` or `test.fail` can reflect an expected
failure. Inspect the assertion before relying on that result. For Python,
the source view checks the line immediately above the cited test for pytest or
unittest decorators. A one-line condition may contain calls or tuples. ScopeProof
does not evaluate it. A marker can be conditional or outside the saved excerpt.
It cannot change a reported outcome. A cited Playwright group such as
`test.describe.skip` or `test.describe.only` can flag a selection restriction.
Jest’s focused aliases `fit` and `fdescribe`, including `.each`, also prompt a
check for tests left out of the run. For single-line `.each` and Vitest `.for`
tables, source lookup prefers a matching assertion over the title. Table
titles cannot identify individual cases.
For Vitest calls to `skipIf` or `runIf`, check the environment and individual
cases in the original run. ScopeProof leaves conditions unevaluated.
Dynamic titles and suite names cannot identify a JUnit case.

When the reviewer queue or disputed test panel uses a saved display label,
punctuation or spacing may be missing. Treat these matches as leads. Compare
the file, suite and case in the original report. Each location lists all
requirements that cited it. Reading source cannot establish which test ran
or that a requirement is covered.

When adding a JUnit rerun or reusing a mapping template, turn on **Use saved
JUnit mappings as examples** to compare against saved links. For a name with
no wording match, a local nearest-neighbor classifier looks for two distinct
similar names under the same JUnit name prefix in the saved assignments.
They must share at least two words with the new test and agree on a single
requirement. When the same test ID appears in the current XML, a conflicting
limit or negation in the case title can block a suggestion even when the
saved display label lost the comparison sign. Without the XML, check the
original assertion. A saved label ending in an underscore may contain a parameter
value. It can flag a disagreement but cannot count as an independent example.
Distinct IDs with the same display label in the current reports receive no
suggestion, even after filtering or mapping one. A competing close example prevents that
suggestion, even when the wording alone would point to one requirement. The
**Why** column explains which information supported a suggestion or why it was
withheld. Inspect both saved IDs and the assertions before choosing a link.
The matcher ignores outcomes and sends nothing to a model service. It saves
no training data. Draft links never count as examples. Editing a similar
template assignment pauses the affected suggestion and clears the destination. A new reviewer must opt in separately.

**To produce a small report in GitHub Actions**, see the inactive
[JUnit job example](../examples/github-actions/junit-report.yml) for a ScopeProof
development checkout. It targets two pytest checks. Adapt the selection to your
own test job. The job checks out the PR head explicitly and records the checkout,
attempt URL, archive digest, artifact ID and XML digest in the job summary.
A failed test still fails the job and can produce a report. The example passes
`--pytest-exit-code` from the same pytest invocation to the preparation command.
Exit 0 requires no JUnit failures or errors. Exit 1 requires at least one.
Other codes, mismatches and invalid reports stop preparation before upload.
This check cannot establish that the report covers every intended test.

With the development wheel installed, prepare a report locally without a source
checkout. Use a new destination file.

```sh
scopeproof prepare-junit-report raw-junit.xml --output results.xml
```

For several jobs, keep the original XML reports separate. Select **Search
loose XML** while working on one worksheet or a pack to inspect them in
memory. To make a separate report-only ZIP for offline use, run

```sh
scopeproof pack-junit-reports unit.xml integration.xml --output reports.zip > receipt.json
scopeproof pack-junit-reports integration.xml unit.xml --receipt receipt.json --check reports.zip
```

The inputs become `report-01.xml`, `report-02.xml` and so on. Each command
prints a receipt with the original and prepared fingerprints, duplicate
members and counts of repeated or conflicting test IDs. Keep the receipt
with the original reports. **Download JUnit pack receipt** in the worksheet
editor produces the same JSON. To restore the pack, supply **Original JUnit
pack receipt** and select the XML files in any order, including all copies.
The second command also checks the original XML hashes, restores order and
recomputes the entire receipt. Use `--output rebuilt.zip` instead of
`--check reports.zip` if the old ZIP is unavailable.

If you received only the ZIP and receipt, supply **Receipt for received ZIP**
when searching one worksheet or the whole workbook. A mismatch stops that
search and leaves observations untouched. **Download received ZIP comparison**
produces the same JSON as this offline check.

```sh
scopeproof inspect-junit-pack reports.zip --receipt receipt.json
```

The comparison checks the ZIP and ordered member digests, counts, duplicate
reports and opposing results. It cannot check original XML, ID mode or who
prepared the files. Both files could have changed together. Verify the source
and tested commit separately before using a report.

Without a receipt, `--check` compares prepared bytes in input order.
Changed diagnostics can produce identical prepared reports. Use the same
ID mode when restoring. Review retained names before sharing or add
`--opaque-ids` to both commands. A matching receipt cannot authenticate
an upload or establish the tested commit.

Keep each file within 1 MiB and the batch within 32 reports and 4 MiB,
including the final ZIP overhead. One rejected input stops the whole batch.
Keep original job references separately. The local ZIP has its own digest
and cannot replace the original Actions download for source verification.

The single-report command and [existing script](../scripts/prepare_junit_report.py) accept one
JUnit file within the limits above. They strip diagnostic text and properties,
then check that every test identity and outcome survived. When a passing case
explicitly reports zero assertions, ordinary and opaque preparation keep that
zero. The queue, decision draft and HTML identify the affected run and
test position while the report is attached, even if another job reports a pass.
Reattach the matching report when reopening a manifest. The manifest contains
only the outcome. For a separately saved JUnit import, ScopeProof retains an
explicit zero on the passing case. Draft citations and decision history show
the warning after reopening the review. Older imports with only a report warning
cannot identify which case it concerned. Inspect the original test and how its
runner counts assertions. A missing count says nothing about what was checked. For a suite or report declaring an
assertion total, every case must supply its count, including skips and failures.
These counts must be nonnegative integers of up to 20 digits and add up to
each declared total. Older preparation receipts can
still be checked against the original input and exact earlier output digest.
If the input uses file paths for identity, generate a fresh report without
those attributes. For pytest,
the example sets `-o junit_family=xunit2 -o junit_logging=no`. Check the resulting
names and mappings before reuse. Use only public-safe test names, class names
and suite or package names. Ordinary preparation rejects path-like or URL-like
report names and packages, including those on the outer XML element. Choose
`--opaque-ids` explicitly to replace every identity. The example uploads only
`results.xml`. Keep the original logs in their existing system. The summary
provides a source to inspect and cannot establish execution on its own.

On the local workbench, if names contain paths or the identity depends on file
attributes, choose **Prepare opaque IDs** after selecting the original XML or
ZIP member. Preparation runs in memory. A new source or member needs a new
selection, including when diagnostic text alone changed. To do the same in the CLI, use
`scopeproof prepare-junit-report raw-junit.xml --opaque-ids --output results.xml`.
This replaces **all** names with stable SHA-256 pseudonyms and retains case order
and individual outcomes. The IDs are linkable, and someone who knows the inputs
can recompute them. Keep original reports local. Use the same option for each
attempt, check each case against its original and confirm the new mappings.
For **XML case**, count test cases from 1 across all suites in each file.
Select opaque IDs under individual requirements. Name suggestions and bulk
assignment exclude those IDs. Reordering a rerun can change the case number
while the ID stays the same.
Reattach the prepared XML when checking saved results. Preparation cannot
establish the tested commit or prove that a requirement passed.

Add `--show-fingerprints` to `prepare-junit-report` for a local JSON receipt
after the output is created. Keep the original XML digest if you need to
distinguish files that differ only in discarded diagnostics. When preparing
opaque IDs in the workbench, expand **JUnit preparation receipt** and copy
the JSON. Keep it locally with the original XML or ZIP. Either receipt works
with **Use JUnit preparation receipt** and the CLI's `--preparation-receipt`.
The original digest stays out of the prepared manifest and HTML.

To check a downloaded ZIP without extracting it, run
`scopeproof inspect-ci-artifact artifact.zip`. The JSON lists the archive
SHA-256 and candidate paths. The command checks the container only. Select
the exact XML path, including folders. Omit `--opaque-ids` to keep ordinary IDs.
Both commands accept `--archive-sha256` with the digest from the CI provider
or the inspected ZIP. Using it during preparation rejects a replacement ZIP
even when the selected filename is unchanged. A matching digest identifies
the archive bytes and cannot establish which commit was tested.

If you only have the **Report SHA-256** from an earlier HTML report, use
`scopeproof inspect-ci-artifact artifact.zip --report-sha256 REPORT_DIGEST`
to find matching XML or JSON paths. The workbench also shows them when you
enter **Prior report SHA-256** before choosing a member. This looks for exact
report bytes. If the earlier report was rebuilt, use its preparation receipt
or search for the original XML with `--original-xml-sha256` instead. Select
the intended member and check the saved run before relying on its results.

```sh
scopeproof prepare-junit-report artifact.zip --member tests/results.xml --opaque-ids --output results.xml
```

If the job summary includes **JUnit XML SHA-256**, set `XML_SHA256` to its
64 hexadecimal digits and `ZIP_SHA256` to the archive digest. Check both
when selecting the report. Inspection lists every matching XML path, including
identical copies. Choose the exact member from the job. Preparation checks the
original bytes again before stripping diagnostics or replacing names.

```sh
scopeproof inspect-ci-artifact artifact.zip \
  --archive-sha256 "$ZIP_SHA256" --original-xml-sha256 "$XML_SHA256"
scopeproof prepare-junit-report artifact.zip --member results.xml \
  --archive-sha256 "$ZIP_SHA256" --original-xml-sha256 "$XML_SHA256" --output prepared.xml
```

**For a downloaded CI artifact**, choose the original report-only ZIP under
**Initial results** or **Rerun results**, then select one report by its path. A ZIP
may contain up to 32 entries including folders, 4 MiB compressed and expanded, and
1 MiB per report. Use ordinary, unencrypted XML or JSON files with simple relative
paths. For a mixed artifact, supply the individual report instead. ScopeProof reads
the ZIP in memory, checks its structure and validates the selected report. Other
files are excluded. Choosing another report, even one with identical contents,
requires a new confirmation. Keep the ZIP for provenance. Only normalized results
are included in the prepared manifest.

**To use the example job summary** with several reports in the ZIP, choose
**Find initial XML by GitHub job summary** and paste all the **ScopeProof inputs**
lines together. Check the matching paths and select the job’s report. For
a single report or an older summary, select the XML first and choose
**Use GitHub job summary** for that upload. The workbench checks the reported PR
head against the review, the attempt URL against the repository and the ZIP
digest against the uploaded bytes. The **JUnit XML SHA-256** line checks the
selected XML inside the ZIP before any local preparation of opaque IDs.
A mismatch stops confirmation and leaves draft test mappings available.
If the commit, ZIP and attempt fields match, the workbench lists XML paths
with the pasted digest. Check the path against the job before switching files.
Older three- and four-line summaries lack the XML check. Verify the selected
member separately, especially when several reports share an archive.

The preview and decision draft show the uploaded ZIP hash separately from
the selected report hash. A reported artifact ID comes from the pasted
summary. A live listing for a different run in this repository that contains
the same ID stops confirmation, as does a conflicting digest or size on the
inspected run. Check the job and ZIP even if a different
artifact matches. Missing or expired entries cannot confirm the ID.
The decision draft and HTML keep that warning. If GitHub supplies no
digest for the reported ID, check any attempt suggested by its name against
the cited job. A name alone cannot establish which attempt produced the ZIP.
Changing the ID keeps draft mappings and requires fresh confirmation. The pasted ID
stays out of the manifest. Even offline, summaries that share an artifact ID
must agree on the run and ZIP digest. They can identify separate reports
inside that archive.

For parallel jobs, paste each job’s link in the
**numbered job URL** field beside its summary. The repository, run and attempt
must match the summary. A job link alone cannot establish which ZIP it produced.
Check the selected report and checkout before confirming the source and test
mappings. These local checks make no GitHub request and cannot authenticate
the summary or establish that a test ran. Changing the job or attempt requires
fresh confirmation.

To check a ZIP locally, open **ZIP and report fingerprints** and enter the expected
SHA-256 from the original artifact record. A mismatch stops preparation.
Replacing the file keeps this check active for the attempt. Clear the digest
if you intend to use a plain report instead. When inspected GitHub metadata
contains a matching digest, the workbench identifies
the run and matching unexpired artifacts. A match covers the archive bytes only.
If all live digests are available and none matches, the shortcut to copy the run
is unavailable. Citing that run manually carries a warning into your decision
draft. Recheck the original download. Missing or incomplete listings cannot
establish a mismatch.

Check the warning if the report cites another run or attempt, or if a matching
artifact uses the example's name pattern (such as `junit-77-attempt-1`) with
a different run or attempt. A conflicting name pauses **Copy run** for this ZIP.
If all matching names point to one earlier attempt in the inspected run, open
the suggested attempt to check the original job summary. You can still enter
the source manually. Confirm the tested commit separately. Matching names
alone cannot establish provenance.

For an open PR, inspection shows the GitHub test merge alongside the workflow
head when GitHub reports the same distinct test merge before and after the
lookup. A matching ZIP whose name includes that full merge SHA also pauses
**Copy run**. The merge can change over time. Check the original job checkout
before using any report, even if its name includes the PR head.

When GitHub returns contradictory artifact metadata, **Copy run** pauses
for ZIPs. Enter the source manually after checking the job. A ZIP citing
that run carries a warning into the decision draft and HTML. An unavailable
listing alone does not establish a conflict.

Recompressing a report can change the ZIP digest. If the inspected metadata
raises a ZIP source warning, keep the downloaded HTML snapshot or comparison.
It records the warning, ZIP digest and lookup time. The manifest and comparison
JSON omit that inspection. Rebuilding from those files alone cannot reproduce it.

On a live public PR, an explicit GitHub refresh can preview up to 20 matching runs and
up to 20 artifacts for a run. Check the reported ZIP size and name hint before
downloading. If several live artifacts share a ZIP digest, compare their job
summaries before counting separate executions. When you upload that ZIP,
the matching artifact IDs and warning follow the confirmed input into the
decision draft and HTML handoff. The name alone cannot assign an attempt. These checks are available when adding a rerun or filling a missing
attempt in a saved comparison. Reattach an older ZIP under **Check saved run
reports** to compare it with the inspected listing even if the new report
is a plain file. A changed warning requires confirmation again.
With a JUnit report selected, inspect the matching
attempt and use **Copy run** to fill in its run ID, attempt number and URL for the
initial results or rerun. This clears the tested commit field. Verify the checkout
used by that attempt before entering the SHA. The attempt view does not download archives, authenticate
the supplied files, or infer the tested commit. If GitHub is unavailable, use local
files with their original source references. A changed PR requires a new review.
If the inspected attempt is marked skipped, the run’s artifacts may belong
to another attempt. ScopeProof pauses both copy shortcuts for that attempt.
A new report claiming a pass or failure for the exact skipped attempt cannot
be confirmed during that inspection. JUnit mappings stay editable while you
locate the producing job and check the report against its source.

For a local JUnit report, paste the exact GitHub Actions attempt URL from the
job summary and select **Fill from URL**. This copies only the run ID and attempt
number for the reviewed repository and clears the tested commit. Check the
checkout SHA separately, enter it and confirm the mappings. No GitHub request
is made by this shortcut.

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

In development builds, **Attempts to inspect** lists the reports behind missing
attempt and repeated source warnings. Each row shows the tests the report
mentions, their outcomes and the mapped requirements. When a test has a pass
or failure, **Why** also counts other reports that explicitly skipped that test
on the reviewed commit. In the workbench, choose **Inspect CI criterion** and
follow the links for **Other skipped reports** to investigate those skips.
Only the runs supporting the effective result appear in **CI runs**.
Empty reports identify no tests.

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

#### Recheck a saved run in development

Open the manifest or saved comparison and select **Check saved run reports**.
With two inputs, select **Previous input** to inspect an earlier report against
its own outcomes and mappings. This inspection stays in the workbench. Only
checks of **Current input** can attach report hashes to exports or decision
notes. Switching inputs clears selected reports and expected hashes.
Match the saved report ID, requirements, commit and job to the original results.
The table shows which source links need correction before a report can be checked.
Choose the runs to check, then attach XML, single-run JSON or the original
report-only ZIP for each run. Select the exact member and enter **Prior ZIP
SHA-256** from the CI provider if available. For a numbered GitHub attempt
or job, **Check GitHub job summary** accepts all five **ScopeProof inputs**
lines from the example workflow. It checks both digests and shows the reported
artifact ID locally. Confirm the producing job separately.

If you prepared the results locally and now have the original JUnit file, choose
**Rebuild XML with original names** or **Rebuild opaque XML** according to how
the saved tests were named. **Use JUnit preparation receipt** sets this mode
and checks all recorded hashes from a single paste of the JSON receipt. Any
manual hashes and GitHub summary must agree with it. Without a receipt, use
**Prior original XML SHA-256** to check the original bytes separately.
Leave rebuilding off when attaching an already prepared file.
While that run stays selected, changing the file or ZIP member retains the
expected hashes. Before choosing a member, paste the receipt, job summary
or prior original XML hash to see matching paths in the ZIP. Identical copies
can match. Verify the path in the producing job and choose it explicitly.
Rebuilding requires a fresh choice for each member. To
switch to a prepared report, clear any original-file hashes you no longer
intend to check.
HTML includes the checked report hash. ZIP hashes, paths and original XML
digests for rebuilt reports stay in the workbench. When checked reports come
from the same ZIP, the workbench and HTML flag the affected report rows.
Compare them with the original jobs before counting separate attempts.
Copy **Report SHA-256** from the earlier HTML
if available. A mismatch pauses CI downloads until you correct the selection
or clear the check. After the selected files match, **Inspect saved test
declarations** uses names from the open XML to find cited test source, including
Python functions behind parameterized cases. The exact name hints stay in
memory. The check cannot change saved results or test links.

To find the saved run ID from the CLI, list the current input for one requirement.

```sh
scopeproof list-ci-runs REVIEW_ID --saved-comparison ./handoff/pair.json \
  --criterion AC-01 --storage-dir ./reviews
```

Omit `--criterion` for all runs. You can also supply a current manifest and
optionally `--previous-manifest` in place of `--saved-comparison`. Listing
reads no report files. It identifies source problems and counts supplied tests,
including skips. Use the exact run ID and report hash to check the file.

```sh
scopeproof check-ci-report REVIEW_ID --saved-comparison ./handoff/pair.json \
  --run-id 88/attempts/2 --report ./results.xml \
  --report-sha256 REPORT_DIGEST --storage-dir ./reviews
```

Add `--input previous` to **both** commands to find and check an earlier
report. The default is `--input current`. Even if the same run ID appears in
both inputs, the selected input supplies its own outcomes and mapping positions.
A match with an earlier report leaves the current results and decision unchanged.

A current manifest can replace `--saved-comparison ./handoff/pair.json`. Add
`--previous-manifest previous.json` to make both inputs available. If they disagree on
the run, attempt or tested commit for the same GitHub job, resolve that
conflict before rechecking its report. Other jobs remain available. Without
prior digests, only normalized test identities and outcomes are compared.
If results differ, the CLI and workbench show the saved and attached outcomes
side by side. **AC-01 #2** means the second test under AC-01 in the saved
manifest. In HTML with report fingerprints, find this position beside the test
in a snapshot or under **Current criteria** in the comparison table. Positions
refer to that manifest only. In the workbench, use **Mapping position**
in the preparation preview, criterion inspector, queue or acceptance draft.
In a comparison, look at the row for the correct input. Positions can change
between inputs. An XML case number refers to the attached file.
Full test IDs determine the match, even after reordering. Extra cases cannot
supply new mappings. An error and a failure both count as failed. Exit 0 means agreement, 1 means a
difference and 2 means invalid input. Even exact agreement can include failed
or skipped tests. Verify the job and tested commit separately. The command
leaves the review and reports unchanged.

Add `--check-junit-wording` to check readable JUnit names against the confirmed
requirements for this run. The command lists saved mapping positions and
reasons without printing the names. It skips this check for mismatches, JSON
and reports without readable names. A warning does not change the exit code.
Short or unrelated titles can leave a conflict undetected. Inspect the assertion
and the original job even when no warnings appear.

To check a report inside its original ZIP, replace the report argument with
`--report artifact.zip --member tests/results.xml --archive-sha256 ZIP_DIGEST`.
Supply the GitHub artifact digest with or without its `sha256:` prefix. The
archive and selected report have separate hashes. To reproduce a local
`prepare-junit-report` from the original XML or ZIP, add `--rebuild-report`
for original names or `--opaque-ids` for pseudonyms. ScopeProof then
rebuilds the prepared XML in memory and checks its hash against the prior
report hash. To check the original bytes too, supply `--original-xml-sha256`
with `original_xml_sha256` from the preparation receipt. Changes to discarded
output can leave the rebuilt XML unchanged. Omit both options when supplying
the already prepared XML.

If you kept the JSON receipt from the workbench or CLI, find the original
XML inside a ZIP without copying the hashes by hand.

```sh
scopeproof inspect-ci-artifact artifact.zip --preparation-receipt receipt.json
```

This checks any ZIP hash in the receipt and lists paths matching the original
XML bytes. Choose the path from the producing job. In `check-ci-report`, use
`--preparation-receipt receipt.json` in place of rebuild flags and manual
digests to reproduce the naming mode and compare both XML hashes. A ZIP
receipt also requires the original ZIP and `--member`. The receipt contains
no job or commit identity. Check these separately.

For a saved GitHub attempt or numbered job, save the five **ScopeProof inputs**
lines from the example workflow as UTF-8 text. Add `--job-summary inputs.txt`
to the ZIP command with `--member`. This checks the repository, PR head, run
and attempt, then compares both ZIP and original XML digests. Additional digest
arguments must agree. When rebuilding, `--report-sha256` still refers to
the rebuilt XML. Verify the reported artifact ID against the producing job
yourself, especially for parallel jobs sharing one attempt.

To include these fingerprints in a new HTML snapshot or comparison, add
`--run-report 88/attempts/2 ./results.xml` to `ci-snapshot`. Repeat for up to
five distinct runs in the current manifest. Each file must match all saved
results for its run. HTML reports the hash of the file you supply now. Check
it against the earlier HTML before treating it as the same file.

#### Compare supplied assignments offline in development

To inspect a test that may have moved, attach the JSON reports that declared
its links. This works with a single prepared manifest, two manifests or a saved
comparison. Reattach a mapping template separately if you used one.

```sh
scopeproof ci-snapshot REVIEW_ID --saved-comparison ./handoff/pair.json \
  --link-report ./first.json --link-report ./rerun.json \
  --mapping-template ./earlier-manifest.json \
  --format grouped-html --storage-dir ./reviews --output ./handoff/links.html
```

Each of up to five reports must match a separate current run, including the
tested commit, run ID, URL and every reported outcome. JUnit XML has no
declared links. A template contributes only mappings. Only differences from
sources you supply appear in HTML. The check cannot establish which files
were originally uploaded or whether the tests actually ran. The saved review
and JSON remain unchanged.

#### Check a decision note offline in development

Use `check-ci-note` to compare an exported pair against the latest acceptance
or revocation in the saved review's current criteria revision.

```sh
scopeproof check-ci-note REVIEW_ID --saved-comparison ./handoff/pair.json --storage-dir ./reviews
```

You can also supply `./current-manifest.json` and, for two inputs,
`--previous-manifest ./previous-manifest.json`. The command checks the reviewed
commit, criteria revision, criteria fingerprint and original file bytes in order.
If the note includes a changed links fingerprint, supply the same files that
declared those links with the [link comparison options](#compare-supplied-assignments-offline-in-development).
A matching prepared manifest alone cannot reproduce that fingerprint. Even a
formatting change to an original report can change its hash. Earlier notes
without changed links still work with their original manifests.
The command prints a local comparison without copying the reviewer note or writing a report.
To find which decision cited the files, add `--all-decisions`. Each line shows
the event number, criteria revision, recorded time, decision and comparison.
The most recently appended decision appears first and determines the exit code,
even when only an older acceptance matches. To check that older event on its
own, use `--decision-event N` with its number from this list or **Resolution history**.
By default both options cover only final decisions in the active criteria revision.
The output labels the recorded action and whether a later decision superseded it.
In older reviews a criterion decision could follow final acceptance without
a revocation. **Resolution history** shows the original event numbers on
both sides, even when filtered. The workbench and readable reports flag
this order beside an active acceptance. The fingerprint check shows the
later event on the affected decision line, even when both files match.
Check that decision before relying on the acceptance.
A false flag counts as a revocation only when the previous final decision in
that revision recorded acceptance. Otherwise the output describes the flag itself.
The default never falls back to an earlier acceptance if a revocation lacks hashes.
Exit code 0 means the editable fingerprints match. Code 1 means the identifiers
differ or the requested decision lacks a usable reference. Code 2 means the command
or inputs were invalid. A match cannot establish that tests ran or that the review
is currently accepted. Matching lines flag reported failures, conflicting
results, earlier failures without a current retest and changes attributed to
the same GitHub job. They identify requirements that lost a test mapping,
even if another requirement still cites that test. They also flag disputed
sources, incomplete attempt history, skips alongside passes, and missing
results for mapped tests on the reviewed commit.
Inspect the original files for details. These warnings omit test names and
leave the exit code unchanged.

#### Trace a decision across revisions

Run `scopeproof decision-history REVIEW_ID` to inspect recorded decisions
without the original CI files. Use `--criterion AC-01` to follow an ID even
after removal, or `--final-only` to see review-level decisions. **Final action**
distinguishes revocation from a false flag with no preceding acceptance in
that revision. **CI inputs to locate** describes the files cited by a complete
fingerprint paragraph, including original mapping sources when needed.
Check **CI reference check** for mismatches before comparing files. A file
list alone cannot establish that those files exist or agree with the note.
To inspect one event, add
`--decision-event N --expected-state-fingerprint HASH` to the unfiltered command
using its original number and the listing's `state_fingerprint`. List again if
the saved review changes.

When files from several decisions are mixed together, open **All events**
and choose **Locate files cited by final decisions**. Or run
`scopeproof locate-decision-ci REVIEW_ID current.json earlier.json pair.json`.
Supply up to ten original manifests or saved comparisons in any order.
Numbers in the index refer to that file order. Save the order separately
if you need it later. The index omits the names and input hashes.

Read each event independently. A saved pair must match its own revision
and both cited inputs in order. Loose files can identify one missing role
without validating a pair. Review warnings even when all files are present.
A decision that cites changed links still needs its source reports or
mapping template in `check-ci-note`. A match on an earlier acceptance
cannot override a later revocation.

To follow one ID without uploading again, choose **Trace a requirement
across decisions** or add `--criterion AC-01`. This version 2 index shows
the last recorded decision on that ID before each final action in the same
revision. A change to the current definition is flagged separately.
Inspect the cited input positions and report rows, including opposing
results and explicit skips. Numbers restart in each file. A matching ID
cannot establish the same requirement or test across revisions. When cited
inputs or original mapping sources are missing, the trace withholds results.

If the wording moved, select the current ID, then **Compare earlier
requirement IDs**. Inspect the old and current wording and required levels.
Choose at most one other ID per retained revision. The same wording can
occur more than once. No suggested match is selected automatically.

```sh
scopeproof locate-decision-ci REVIEW_ID pair.json --criterion AC-03 --previous-options
scopeproof locate-decision-ci REVIEW_ID pair.json --criterion AC-03 --revision-check 1 AC-01
```

These options produce a version 3 index. Read `previous_checks` for the
available IDs and fields that differ from the current check. Repeat
`--revision-check` for other retained revisions. Each original ID trace
stays in `trace`. The additional `compared` trace shows only the selected
revision’s own event order, decision and cited rows. An old exception or
result cannot resolve the current check.

Start without CI files to see which reports are missing. In the workbench
choose a current check before uploading. **Search earlier wording** looks
for shared language in a retained revision with other IDs. If the wording
changed substantially, **Prepare a local rewrite request** shows the
current requirement and every confirmed requirement from that revision.
Inspect the wording first. Use a local assistant with tools disabled.
ScopeProof makes no model call. You can also select an ID manually.

```sh
scopeproof locate-decision-ci REVIEW_ID --criterion AC-03 --previous-options
scopeproof locate-decision-ci REVIEW_ID --criterion AC-03 --find-earlier 1
scopeproof locate-decision-ci REVIEW_ID --criterion AC-03 --find-earlier 1 --reviewer QA --rule-request
scopeproof locate-decision-ci REVIEW_ID --criterion AC-03 --find-earlier 1 --reviewer QA --rule-reply pointers.json
scopeproof locate-decision-ci REVIEW_ID --criterion AC-03 --revision-check 1 AC-01
```

The search prints private wording. Valid replies point only to sentences
in the original selection. Choose an ID yourself to inspect the saved
decision and missing roles. Supply the original files with the same ID
selection when available. A file-free index has no CI results.

#### Search decision files across saved reviews

In the review inbox, select two to ten saved reviews. Choose **Find files
cited by decisions across reviews** and supply up to ten original manifests
or saved comparisons in any order. Switch **Decision history to inspect**
without uploading again. Pick an optional requirement and earlier ID to
trace conflicts and revocations. The equivalent CLI command is

```sh
scopeproof locate-decision-ci REVIEW_A pair.json report.json --also-review REVIEW_B \
  --criterion AC-03 --revision-check 1 AC-01
```

Repeat `--also-review` for more records. The first ID is the focus for
the trace and optional `--expected-state-fingerprint`. The search lists
all records with their fingerprints. File numbers follow the supplied order.
A citation can match just one side of a comparison. Inspect missing roles
at the event before drawing conclusions. A saved pair can be incompatible
with one review and valid in another. Files that no selected review can
read may belong to a different review.

The JSON download omits filenames, report contents and reviewer notes.
Changing the selection or a saved review expires the old download. This
inspection does not attach a report to the active build or change a decision.

To compare snapshots, select **All events** in **Resolution history** and
choose **Download decision history JSON** at each point. Alternatively save
the unfiltered output of `scopeproof decision-history REVIEW_ID`. These files
contain review IDs, dates and comparison details. Inspect them before sharing.
Choose **Compare two decision histories** or run
`scopeproof compare-decision-histories A.json B.json` with complete files
for the same review (up to 1 MiB each). Neither route needs the original store.

Look for intervening revocations even when the last actions match. After the
first mismatch, inspect both sequences separately. Event numbers follow saved
order even when clocks disagree. A change in status, retained position or
derived checks is reported separately for matching events. Open the original
records to investigate differing fingerprints. These exports cannot establish
lineage, identify tested commits or restore decisions.

To see which decisions preceded one final action, choose its individual
**Final acceptance** event in **Resolution history** and select **Download
final decision brief**. In the CLI use `--decision-event N` with the saved
fingerprint and `--output decision.html`. The private brief includes the
confirmed wording for that revision. It uses saved order, lists later events
separately and identifies changed, absent or newly added requirements.
Use `--include-note N` only to include that final event’s own note. The brief
cannot recover the exact evidence the reviewer saw or a historical checkout.

The JSON keeps timestamps, revision numbers, comparison warnings and referenced
IDs including JUnit import IDs. It omits reviewer names, full notes, evidence
URLs and test bodies. Treat it as local review material. A recorded decision
cannot prove execution.

To check an earlier final decision, run `decision-history` with `--final-only`.
Use the event's `history_position`, `event_number` and the same listing's
`state_fingerprint`. A missing history position means no eligible retained
analysis was located. Use the original files or their saved comparison.

```sh
scopeproof check-ci-note "$REVIEW_ID" --saved-comparison ./handoff/pair.json \
  --history-position "$POSITION" --decision-event "$EVENT" \
  --expected-state-fingerprint "$STATE_FINGERPRINT"
```

ScopeProof checks the files against that confirmed revision and retained
commit. A match means the editable identifiers agree. It cannot establish
which checkout the reviewer saw, whether tests ran or whether the current
revision is accepted.

After a match, choose **Inspect historical CI positions** in the workbench.
Offline, add `--criterion AC-01` to `check-ci-note` with the event number and
saved-state fingerprint. Keep `--history-position` for a retained revision.
The view lists each mapped position and its results in report order, including
skips alongside passes. Source and attempt history warnings identify the
report rows that supplied results for this requirement in each input.
An earlier warning stays beside the earlier file even if a later report
fills the gap. For two inputs, follow the same identifier to its
position in the second file. An equal position alone cannot establish a
retest. Test names and run URLs stay out of this view.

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

In the development workbench, **Decisions to recheck** compares both supplied results
for each flagged acceptance or manual verification. Follow **Recheck AC-01** for
the corresponding queue card when AC-01 is listed. The grouped HTML comparison
includes the same test changes. A shared test can lose one requirement link while
retaining others. A pass can also remain visible when a replacement report shows
only a skip for a previously executed test on the same attempt. Inspect the cited
jobs before deciding whether the earlier decision still holds.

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
