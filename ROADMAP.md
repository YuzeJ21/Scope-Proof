# ScopeProof Roadmap

ScopeProof is a reviewer-first public-repository evidence assistant. The deterministic engine,
local workbench, CLI, exports, benchmark, packaging, and protected CI are engineering evidence only.
They do not prove
runtime correctness, adoption, or beta readiness.

This roadmap separates owner-led productization from external validation. Stage 1 is
`closed_not_pursued_by_owner` with all external-evidence counts at zero. Stage 2 is
`owner_led_productization_active`, with v0.2.9 published and publicly verified. Current entry
points identify that release. The separately authorized website publication uses the manual
Pages workflow.
These engineering outcomes do not create customer validation. Stage 3 is dormant and gated.
The owner is not pursuing personal testing or qualifying participant reviews.

## Next stages and longer-term direction

Proposed sequence as of December 29, 2026. These are engineering targets
within Stage 2. Timing depends on the evidence at each step.

**Product goal.** A returning reviewer can explain why a requirement was
accepted, what changed and exactly which check would resolve the remaining
uncertainty. The reviewer makes every decision. The handoff should let
another person reconstruct the reasoning offline.

### Next build — guide one review from start to reassessment

Give the workbench three entry points for a new PR, a saved review and a
returned handoff. Use the existing inbox and decision history to show the
highest-priority unresolved check, why it matters and one action to take.
Keep the PR, build and confirmed revision visible. Open advanced tools
when they help answer the selected question.

Use a constructed two-build walkthrough. Change a requirement ID, omit a
failed test from a rerun and return a corrected observation. A reviewer
should reach the disputed check within two choices after selecting the
records, inspect both versions, preserve the draft and export a decision
without selecting the same file twice in the session. Require confirmation
again when the scope changes. Measure time to the first inspectable report
against the existing five-minute target and keep simulated timings separate
from any future independent observation.

### Next evaluation candidate — improve evidence discovery and recovery

- **Retrieval.** The frozen R-002 baseline found candidates for 5 of 20
  criteria. Build independent cases for omitted implementation and test
  evidence, including realistic but irrelevant matches. Compare candidate
  coverage and precision with the existing engine. Require an explanation
  for every miss, unchanged deterministic gates and zero unexpected Ready
  results on the constructed cases. Keep frozen inputs and thresholds fixed.
  Scoring R-003 still requires separate owner approval of the proposed labels.
- **GitHub Actions.** Demonstrate one authorized public report-only artifact
  within the existing limits. Follow a job and attempt to the tested commit,
  distinguish PR head from merge checkout and confirm the test mapping.
  Show exactly what to recover when a report is missing or too large.
  Preserve contradictory results until a reviewer resolves the discrepancy.
- **Installed workflow.** Verify the same candidate through the CLI, installed
  workbench and a supported browser. Compare exports, reopen after restart,
  exercise failed saves and confirm stale downloads stay expired. Record
  real artifact, simulated network and browser evidence separately.

### Longer term — make reassessment useful across reviews

1. **Explain changes in one place.** Bring the old decision, confirmed
   wording, changed evidence and remaining verification into one comparison.
   Link every reason to its source and support direct navigation to a fresh
   check. Measure repeated uploads and steps to the first affected decision.
2. **Offer optional local assistance.** Combine existing sentence searches,
   test suggestions and verification questions. Let reviewers inspect the
   exact source, reject a suggestion or work entirely without a model.
   Compare assisted and unassisted recovery on the same constructed tasks.
   Reject unsupported citations and stale replies without affecting gates.
3. **Carry decisions across PRs.** Let a reviewer follow one issue through
   several selected builds and a portable handoff. Show which decisions
   need attention and which checks are still unassigned. Test independent
   changes, overlapping returns and revocations without copying acceptance
   or retaining raw CI uploads.

Keep deployment, external evaluation, private repositories and multi-user
hosting behind separate owner decisions. Revisit them only when the local
workflow demonstrates a concrete need.

## Current priorities — 2026-12-27

| Area | Verified scope | Next decision or check |
| --- | --- | --- |
| Evaluation | v0.2.9 is the published evaluation release. Its two-build walkthrough remains available. | Keep the download and website distinct from the development checkout. |
| GitHub candidate | [Draft #317](https://github.com/YuzeJ21/Scope-Proof/pull/317) at `de7b830` builds on [#316](https://github.com/YuzeJ21/Scope-Proof/pull/316). [CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/49728880018) passed all six jobs on merge candidate `0201f85`, including 41 packaged browser tests. | These results cover the two-input review. Keep later local changes separate until their own browser checks pass. |
| Local workbench | The installed development wheel at `22972c0` passed a constructed [five-attempt review](docs/evaluation-guide.md#prepare-a-comparison-from-separate-results-in-development) in Streamlit AppTest. After correcting a duplicate URL and disputed mappings, three earlier downloads stayed expired. The CLI and workbench produced identical grouped HTML, including after reopening. Saved review and comparison bytes stayed unchanged. | Repeat the five-attempt review in a supported browser. Check edited mappings, revoked downloads and grouped decisions. |
| Missing attempts | In Streamlit AppTest, the installed wheel at `4f82103` rejected attempt 4 for a gap between 1 and 3. After confirmation, attempt 2 from a constructed ZIP exposed a pass/fail conflict. The result stayed **Unknown** and final acceptance stayed **No**. The reopened workbench and CLI produced identical grouped HTML. | Verify the missing-attempt upload and expiry of the previous downloads in a supported browser. |
| Acceptance and CI | In constructed reviews with the installed development wheel at `9c5c84f`, Streamlit AppTest flagged insufficient verification beside recorded acceptance and paused fingerprint comparisons when a CI file was rejected. Reanalysis downloads expired together on a storage conflict or draft. The [offline CLI](docs/evaluation-guide.md#check-a-decision-note-offline-in-development) matched the grouped workbench report byte for byte, distinguished reversed inputs and checked decision history without changing the saved record. | Verify draft recovery after a failed save, correcting a rejected upload and download expiry in a supported browser. |
| Source attribution | In Streamlit AppTest, the installed development wheel from `c2bd574` loaded public PR #317 at `de7b830` without confirming criteria or starting analysis. The client matched [run 49728880018](https://github.com/YuzeJ21/Scope-Proof/actions/runs/49728880018) to the head. Its artifact exceeded the 4 MiB ZIP limit. With constructed ZIPs, the installed wheel at `5687f82` checked [job summaries](docs/evaluation-guide.md#prepare-a-comparison-from-separate-results-in-development) and numbered job links. The CLI kept a pass/fail conflict **Unknown**. Streamlit AppTest refreshed a [decision draft](docs/evaluation-guide.md#inspect-ci-while-writing-an-acceptance-note-in-development) with historical GitHub metadata and retained the conflicting attempt hint. | Verify a public ZIP from the [report-only example](examples/github-actions/junit-report.yml) or an equivalent attempt within the limit. Confirm the tested commit separately. Check draft refresh and download expiry in a supported browser. |
| Owner pilot | The hosted pilot tests exercised restart and recovery using constructed data. | The Mac still needs persistent installation, an owner-controlled TLS choice and an encrypted off-machine recovery destination. |
| Retrieval | The workbench locates omitted implementation lines even when tests or documentation cite the name. Names cited in documentation or contracts also stay searchable in supported test files inspected during analysis. Lookup prioritizes whole identifiers and exact Python test declarations. In Python, JavaScript and TypeScript it can suggest a camelCase call or declaration with the same ordered words for either missing source type. An exact test citation still allows a separate implementation suggestion, including simple PascalCase classes in all three languages and JavaScript or TypeScript components declared with a function body or a function binding, including simple TypeScript annotations such as `React.FC<Props>` or `(id: string) => void` and generic functions, methods and arrows with simple constraints such as `T extends Models.Order`. For Go implementations, lookup can suggest matching function and method names when the body starts on the same line. In Go tests, a matching exported call takes priority over the test name alone. Names found only in recognized comments remain searchable, including inline JavaScript and TypeScript block comments. For plain-language requirements, a citation in one source type leaves the other searchable when the analysis inspected it. A last-resort suggestion can explain a singular or plural spelling (such as category and categories) when the same line also matches a separate word exactly. For simple JavaScript and TypeScript tests, a title or disabled declaration can prompt a search for both the implementation and an assertion. Reports flag these matches and comment-only test mentions even when implementation candidates are missing. These reading suggestions leave the eight-candidate limit and gate unchanged. R-003 criteria are confirmed. The proposed 2,116 labels are separate. | Await owner approval of those labels before scoring. Preserve the frozen thresholds. |

### Stage 2 reviewer workflow goals

The next evaluation should answer one question. Can a returning reviewer
identify what changed, locate the evidence and explain a fresh decision
without reconstructing the earlier review by hand?

Use these prompts in order when choosing an independent engineering change.
Start with the first scenario that still fails. Preserve the existing approval
boundaries and use constructed reviews for automated checks.

1. **Return to a PR.** Start with the PR URL and a page of similar saved
   reviews. Find every exact match in one local lookup. Let the reviewer
   choose a head. Compare saved wording with an explicitly reread issue,
   preserve draft edits and require fresh confirmation before a new analysis.
2. **Reassess a decision.** Start with a recorded decision and a partial
   rerun. Point to the first affected requirement, the precise report rows
   and what remains unknown. Follow a disputed test across a changed mapping.
   Preserve earlier decisions and prevent stale downloads from becoming current.
3. **Plan only the missing checks.** Give the local assistant one confirmed
   requirement. Challenge a reply that omits a restriction or quotes it for
   another purpose. Offer distinct, reviewer-selected questions for each
   supported rule. Keep results blank and the evidence record unchanged.
4. **Verify the handoff.** Run the return journey against an installed wheel.
   Compare the workbench and CLI exports byte for byte. Verify expired
   downloads and unchanged original records. Track browser results separately.

The installed development wheel at `91444cd5` passed a constructed return
journey in Streamlit AppTest. The PR head and issue wording changed. After
fresh confirmation, all four earlier downloads stayed expired, the original
record was unchanged and HTML, Markdown, CSV and JSON matched the CLI.
The GitHub responses were simulated. Live retrieval and browser navigation
remain separate checks.

### Next reviewer journey in development

Start with a [local inbox and verification session](docs/evaluation-guide.md#work-through-the-reviewer-queue-in-development).
Find the recorded decision that needs attention across saved PRs, inspect its
evidence and choose open checks for offline verification. Return a partial
sheet with the original CI report and a rerun. Compare the reported outcomes,
stage one observation and record a human decision. Leave unrelated work open.

Group open checks by a shared source citation or current CI mapping. Use
the guided form in the same workbench or resume a partial file without
loading the PR. Compare optional local assistant questions with the full
confirmed wording and evidence. Carry selected questions through the session
while keeping each result and decision separate.
Preview optional interaction suggestions per worksheet against the full
plan. Keep CI follow-ups local and select the order before issuing checks.

Explore overlapping rules, exceptions and order effects between two open
checks, even without a shared citation. Review a manually selected pair
or a local assistant suggestion. Keep the ordered question on both blank
checks through offline capture and return. In the CLI or workbench, inspect
CI gaps for just the chosen pair and include individual questions alongside
scenario guides. Record observations separately and choose the pair again
if the build changes.

Take multiple reviewer-selected scenarios for one requirement into an
offline session. Compare actual outcomes with the original wording during
capture and return. On a new build, select unfinished matches or individual
checks and regenerate chosen cases when the confirmed criteria still match.
Every fresh observation starts blank. During capture, record each case’s
actual inputs and observations against its guide. Record unrun cases only
as limitations and keep the combined draft editable before return.
Revisit missing, partial, unrun or repeated case labels across the pack
without interpreting note presence as execution or coverage.

Compare two saved builds of a PR and plan a session from changes. Inspect
affected decisions alongside other open checks. When requirements differ,
review the changed wording separately. Compare the two selected requirements’
CI links using a manifest per build. Locate missing and reassigned tests,
conflicting reports and skips without applying old mappings to new wording.
When an offline check has the same
wording under another open ID, compare the question and required evidence
level before adding a blank check. No earlier decision carries forward.

Hand off work across selected PRs from the inbox or CLI. Open a specific
check, keep different heads and unassigned results separate, then compare
a returned handoff with the selected local records. When the selection
changes, keep the retained decisions visible, account for added and omitted
builds and explicitly choose a local pair for fresh checks. Without local
records, compare two exported summaries offline. Inspect changed human
decisions and report warnings within each matching review scope.
Choose two builds of the same PR across offline files, including different
review IDs. Inspect recorded decisions and outstanding checks separately.

Before assigning checks, search JUnit titles by sentence across selected
PRs without a mapping. Flag ambiguous matches and conflicting case results
and inspect individual test positions without populating observations.
Prepare blank worksheets across selected PRs in one private ZIP. Keep each
review's chosen checks and scenarios separate and revalidate every record
at download. Reissue missing checks with the selected cases intact.
Inspect the supplied CI across reviews and plan eligible follow-ups with
the original file fingerprints. Search one ZIP against both current and
earlier links before issuing worksheets. Inspect conflicting leads even
for accepted checks with no pending CI follow-up. Carry one selected
Actions report or a selected JUnit file into the existing comparison
preview without uploading the ZIP again. Keep JUnit source fields blank
until the reviewer supplies the job context. Recheck provenance and
require explicit confirmation. Flag opposite results for the same test
and job in separate reviews of one build, even across confirmed revisions.
Keep those disagreements separate from conflicts across PRs or commits.
Open the assignment ZIP offline, inspect
the original reports beside each check and return separate drafts in one
ZIP or as individual JSON files. Keep the original plan to identify missing,
repeated, changed and unrequested checks across the selected reviews.
Before decisions, reissue absent checks from the original plan. After
decisions, compare the issued ZIP with all returns and plan only missing
checks still open on the same build. Restore original CI inputs in order.
For private continuation, select missing, blank and incomplete checks across
the assignment. Keep each partial draft only with its original open check
and confirm the private fields before downloading a working ZIP.
Reconcile the updated copy against the earlier returns. Keep complete
observations intact and flag any changed answer before download.
Compare progress for the same issued ZIP across work sessions. Find
changed decisions and omitted inputs even when the return order changes.
Compare the original responses privately, including after a decision.
Share which fields changed without exporting the answers. Compare both
versions with the saved observation and retain only a reminder while deciding.
Inspect proposed CI beside a returned observation without attaching the
proposal. Route ambiguous reports explicitly across matching worksheets
and issued ZIPs. Keep saved comparisons pinned to their original reviews.
Rebuild the retest list from the proposed mapping, including
tests that passed in the assignment and now fail.
Open the original assigned CI from a rerun comparison. Keep the proposal
separate and retire the comparison if a related build changes.

Check the selected public PRs once on request. For numbered Actions runs,
look for later attempts even when the supplied reports passed. Inspect the
listed attempts on the affected review and confirm the actual reports.
Look up a cited run outside the first page. Compare a local report ZIP
against live artifact digests and sizes, inspect contradictory results
and open the missing attempt before the later rerun.
Compare numbered job links with the public attempt and open any
requirement reporting execution on a skipped job.
Trace an unnumbered job link to its public job. Show later attempts only
when the job supplies its own number and keep the original input intact.
Revisit recorded decisions
after head, base or tracked PR description changes. Keep unavailable
metadata, untracked issue text and CI separate from this comparison.
Compare confirmed wording across distinct PRs citing the same dated issue
offline. Inspect different decisions and missing matches. Open one check or
prepare separate blank worksheets without transferring evidence between PRs.
Compare issued ZIPs with those PRs after decisions. Flag overlapping
requests without crediting one response twice. Compare reruns across
distinct reviews in separate ZIPs, including conflicting results on shared
sources and their effects on earlier decisions. Issue selected open checks
outside the supplied assignments separately. Keep unexpected returns and
changed contexts out of new assignments.
For a live comparison, check the closing reference before and after the
explicit issue read. Distinguish
a newer revision from local edits. Keep the discrepancy visible after a PR
reload until a fresh issue comparison and explicit reconfirmation.

Follow one requirement across selected builds. Inspect reused and absent
IDs beside separate matches for identical wording. When wording and IDs
both change, select the two checks explicitly. Compare their saved citations
and decisions side by side. Search for a rewritten rule across another
build even if the old ID still exists. Inspect local suggestions before
choosing a sentence. Look for matching JUnit titles across a local ZIP,
inspect conflicting results and issue a blank check even when there are
no generated cases. Keep source text, test names and decision notes out
of the comparison download.

Reassess recorded decisions across the selected PRs. Compare saved snapshots
of the same PR even when only test mappings changed. Inspect accepted targets
separately or open blank affected checks on an undecided target. For split
or combined requirements, link earlier decisions to rewritten open checks
explicitly. Preserve those links when reissuing missing checks from the plan.
After decisions, compare the original ZIP and plan with current answers.
Group outstanding checks by earlier decision without reviving the old plan.
After a public PR check, use a stale build as history and start fresh checks on a
selected saved target that matches the observed head and base.

Restore several missing CI attempts or parallel job reports in one pass.
If a later attempt is already saved, choose **Add parallel jobs to a saved
attempt** in the manifest or reopened comparison. Select the original run and
attempt, then supply distinct numbered job links. A whole-attempt report
cannot stand in for an individual job. On a public PR, **Check jobs for this
attempt** lists 20 jobs at a time beside matching saved rows. Choose
**Check next 20 jobs** to inspect more while retaining earlier skip warnings.
The preview holds up to 300 jobs per attempt. Load up to 300 artifacts
from the whole run separately, 20 at a time. Search loaded file names,
IDs and live ZIP digests locally. For a ZIP with multiple reports, locate
mapped tests across the saved requirements before choosing a member.
Use the selected requirement to locate missing attempts, later reruns or
other jobs from a saved attempt in one-run JSON reports. Choose several
reports from the same ZIP without uploading it again.
During offline verification, plan retests from one worksheet's original
reports. Group shared test positions, inspect skips alongside passes and
check lost executions separately. Reveal exact IDs for local lookup only
on request. Compare a proposed rerun with the original assignment. Follow
the retest list across changed mappings and distinguish repeated results
from changed claims on an existing source or a different citation.
Surface lost reports, changed mappings and contradictions
without changing the return. Match incoming reports across the pack
and jump to the checks affected by conflicts or changed mappings.
Search a report ZIP across worksheets once, flag shared test IDs
and inspect each build separately. Recover member order from a local
receipt and verify every original XML digest, including duplicates and
changes hidden by diagnostic removal. When only the ZIP and receipt arrive,
check member fingerprints and counts before searching, with original XML and
ID mode explicitly unverified. Jump to a matching check for a possible
missing Actions attempt, later rerun or parallel job without switching drafts. Compare skips, missing positions and
contradictions with the original mappings while keeping drafts intact.
Copy a job link
to JUnit results and verify the checkout separately. A listing does not
establish which jobs produced reports.
Review a combined preview against the saved baseline. Check sources, tested
commits, conflicts and assignments before confirming.

Find missing Actions attempts from a saved history offline or inspect a
matching public run on request. If the cited run is outside the first
page, look up that run directly. Verify the original job and tested commit
before relying on its report.

When adding reruns, check each cited Actions run for later attempt numbers
even when saved reports have no gaps. Link earlier report rows and mapped
criteria without treating public metadata as a new test result.

For selected open checks, take a separate CI recovery checklist offline.
Locate earlier rows citing a missing attempt on the reviewed commit and
inspect their jobs without assuming those rows cover the same tests.
Trace dropped observations and skips to earlier test positions and current
report rows even when a different job still reports a pass. From that
checklist, inspect a specific public attempt and compare cited job IDs
with its job listing. Keep results blank until the reports are verified.

Choose the target review from two heads or two requirements revisions
on the same commit. Inspect the earlier decision beside its own definition,
then open the target with affected checks selected and results blank.

Replan an offline checklist or a multi-PR return ZIP when builds change.
Pair each earlier file with a selected target. Inspect matches, changed
wording and closed requirements. Carry only selected current checks into a
fresh session and leave every observation on the build where it was made.
Choose earlier questions, case guides and ordered pairs again when the
confirmed criteria and corresponding open checks still match. In a multi-PR
pack, repeat eligible instructions per target and inspect the new worksheets
together. A partially selected pair never carries its interaction forward.

Search across eligible loaded files for a symbol or phrase. Compare static
implementation and test matches, then inspect the first matching line outside
the requirement's automatic citations without changing retrieval or gates.
Explore an alternate name manually or choose a local assistant suggestion
anchored to a full confirmed sentence. Compare spellings across loaded
implementation and test files before inspecting a specific line. Use the
same name from a JUnit search to inspect loaded source even when no
unstaged case title matches. Search all supported JUnit titles in a mixed
report ZIP before picking a member. Compare matching case positions and
duplicate reports. Choose a case and confirm its link separately.

Inspect a requirement beside the human decision or with `scopeproof explain`.
Compare cited sources, linked observations and reported results without
including draft notes or changing a decision.

Match returned verification sheets across selected PRs. Inspect separate
checks for the same review together when their contexts agree. Preserve
the original file positions, restore planned CI and stage each observation
individually. When two sheets repeat a check, inspect differing fields and
prepare a blank repeat without choosing either result.

Resume an unfinished check directly from the inbox with matching CI inputs.
Keep completed observations intact or export only the unfinished checks
and partial drafts for follow-up.

Challenge a decision explanation with manual questions or let a local
assistant suggest which sentences to compare. Inspect conflicting results
by input and test position without putting evidence or notes in the prompt.
Compare each sentence with the reply and choose local scenarios for
omitted rules. Keep the worksheet blank even if the assistant chose nothing.

Match a selection of original CI manifests to returned sheets by exact
bytes. Inspect only the complete inputs in the order planned for each PR.
Changing the reviewer retires the open return and its downloads.

Continue through a returned sheet after individual decisions. Move to the
next matching observation or continue just the unchanged checks, keeping
partial work and the original CI context.

Before choosing a draft, compare the PR and linked issue checklists. Locate
exact wording outside either list and preserve the chosen source's line
numbers. Inspect rewritten limits and exceptions separately.
Check restrictions outside both lists even when the listed wording agrees.
Stage selected lines only from the chosen description.

Review the source around a PR or issue checklist before confirmation. Select
additional lines with their source positions in the workbench or CLI.
Compare likely omissions with checklist wording or use an optional offline
assistant to choose questions about specific source lines. Compare multiple
selected checklist items together. Keep local cues visible even when the
assistant overlooks a line or asks a different question. Only an explicit
selection adds original wording to the draft.

Compare changes outside the list by section, even when all checklist items
stay the same. Review the affected wording and add new conditions to the
updated draft without discarding edits or reusing the earlier confirmation.

Preview additions and moves in a revised checklist. Preserve reviewer edits,
IDs and required evidence levels for unique matches in the workbench or CLI.
When an item disappears or changes, review the earlier edits, explicitly
retire each unmatched ID from the draft and add any new surrounding lines.
Confirm the revised source before analysis.

### Product focus

[Qase](https://docs.qase.io/en/articles/9123660-requirements-traceability-matrix) and
[TestRail](https://support.testrail.com/hc/en-us/articles/9683956908436-Reports-FAQs)
connect requirements to tests. [GitLab](https://docs.gitlab.com/ci/testing/unit_test_reports/)
compares test failures across builds. ScopeProof's priority is a review handoff that
shows which exact attempts support each result, which decisions remain open and
where a passing result still leaves an evidence gap.

[CircleCI](https://circleci.com/docs/api/v2/index.html) tracks tests with different
outcomes on the same commit. The local workbench now cites both sides of these
disagreements even when a replacement file drops an earlier failure. The
conflict filter shows the other input’s report rows and requirement links for
the selected tests. Supplied reports alone cannot establish why a result changed.

For conflicting results, the workbench, standalone snapshot and grouped
comparison label each cited run with its reported outcome. The result stays
**Unknown**. Grouped comparisons link skipped jobs separately. An earlier
failure without a retest opens its own inspection view with the affected
requirements and local decisions. Comparisons flag accepted or manually
verified requirements for recheck when
their citations rely on missing results. Explicit attempt numbers in GitHub job
links count toward the history. The workbench and offline CI reports show the run,
attempt and job identified by each GitHub link. Parallel jobs can share an attempt.
Use one whole-attempt report or distinct job reports. Combining both leaves
recovery of that attempt unconfirmed. A report's position never supplies a
missing attempt number.
When two inputs attribute different results for a test to the same GitHub job,
reviewers can check both citations from either affected requirement, even
when a parallel job makes the overall result look unchanged.
The workbench and CLI can also check an original report against either input
of a saved comparison. Historical checks use that input's test assignments
and cannot supply current report fingerprints.
A checked JUnit pass reporting zero assertions also flags the linked decisions
for recheck, with run and test positions in the draft and offline reports.
The workbench flags reports selected from identical ZIP uploads,
including reports reattached to saved runs, even when their contents differ.
The queue, decision draft and grouped HTML
identify the affected requirements by report row, including skips that a
separate pass can hide. Local reuse alone adds no ZIP hashes or paths to the
HTML. The manifest retains only normalized results.
When only the previous input reused a source link, comparisons retain that
warning beside the affected requirements without flagging the current links.
If a replacement file loses a middle or final
attempt, the comparison identifies the requirements it covered, including
explicit skips, even when a separate test run passed. A filled gap requires
distinct reports with outcomes and retention of the original attempts for that
workflow. The dashboard points reviewers to Verification before suggesting
acceptance or a report download.

In Criterion Review, **Plan this check** gives reviewers a local, copyable
question for one open requirement. The plan preserves confirmed wording,
the reviewed commit and missing evidence. Cited test lines remain separate
from external observations and explicit human acceptance.
Reviewers can choose a worksheet focus in the workbench or CLI to plan
contrasting cases and record expectations separately from observations.
A rate worksheet keeps one confirmed sentence intact while comparing
synthetic counts around a threshold, a window change and a second scope.
A worksheet can include CI rechecks by manifest hash and test position.
When tests move, the previous row points to the same identifier’s current
position. New and removed mappings stay distinct from outcome changes.
Numbered report rows preserve skips, missing results and other commits.
The checklist keeps conflicts, failures without a retest, repeated sources
and incomplete histories visible. Checked files can add warnings for ZIP
sources or identical report bytes. The checklist omits test names and run
links, and the assistant receives no CI data.
When two confirmed versions differ only in a supported count limit, the queue
and Markdown comparison suggest counts around both limits. A change from
“at most 10” to “below 10” highlights 10 itself. For a single rate change,
the worksheet compares counts, time windows or scopes without converting
rates or generating live traffic. When the same action gains
or loses a condition such as “only if approved”, reviewers can check both
sides of the condition. For an edited condition, the comparison suggests
cases that distinguish the earlier wording from the current one.
For a single edit such as “can” to “cannot”, reviewers can compare the
same action under both versions and check their observation method.
Reviewers can copy an unrun worksheet with both revisions and separate
expected results for each case. If only the required evidence level changes,
the worksheet asks for current sources or observations at the new level.
An E4 check still requires explicit human acceptance for the reviewed commit.
For retained revisions the CLI offers the
same check through `export-criteria-changes --worksheet AC-01`.
The assistant still sees only the current wording in its request.
After questioning a decision, choose unrun cases for the selected sentences
or the whole requirement. Start a blank worksheet with the original CI
fingerprints without copying the reply or reopening a completed decision.
If a check fails, the workbench and CLI can save the observation and request
changes together. The failure remains in history after a later verification.
An optional local assistant can select phrases in that requirement and suggest
which test questions to consider. ScopeProof checks each quote and the current
review context before showing questions. Reviewers can open a manual check
directly for a condition, count, rate or prohibition outside the assistant’s
quotes. If the assistant quotes a rule but selects another focus, the
workbench and CLI also offer a separate question for that rule.
Prohibition checks ask reviewers to validate their observation
method with a safe control before interpreting an absent effect.
The workbench keeps the exchange in the session. The [offline workflow](docs/evaluation-guide.md#work-through-the-reviewer-queue-in-development) uses
`plan-check` for one current requirement. A reviewer can pin both the check
and the next CLI decision to the same saved record fingerprint. The numbered
question preview also supplies a reply hash to pin a worksheet selection.

The installed development wheel at `5e84c08` checked the [public test-reporter
artifact](https://github.com/dorny/test-reporter/actions/runs/51689432390/artifacts/17810382930)
against its GitHub digest. Direct import rejected path-like names. Opt-in
[opaque preparation](docs/evaluation-guide.md#prepare-a-comparison-from-separate-results-in-development)
retained 234 distinct reported passes in memory. No tested commit or requirement
mapping was established. The workbench shows XML case positions separately for
each open report and leaves opaque IDs to the reviewer.

Reviewers can inspect [local JUnit suggestions](docs/evaluation-guide.md#prepare-a-comparison-from-separate-results-in-development)
based on test names and confirmed wording. The saved JUnit import workflow
also shows these suggestions by case ID. Reviewers can inspect matching
declarations and fill an empty picker for a chosen requirement. Staging the
cases and saving the import remain separate actions. Reviewers can move or
unstage individual case links from a suite without dropping any reported results.
For reruns or reused templates,
an optional local classifier shows two similar saved examples when requirement
wording alone gives no match. Conflicting HTTP statuses (including alternatives
such as 200 or 403), numeric limits or exclusions, rate scopes and windows,
edited examples and matching display names with different IDs can prevent
a suggestion. Reviewers can see which words prompted a check, including
opposing states such as signed in and logged out or conditions such as
before and after approval. Numbers cannot improve a match score.
Before mapping tests, reviewers can filter suggestions by source match and
inspect missing citations, ambiguous names, parameters and test markers.
For Go reports, exact names can lead to several cited test functions.
Reviewers can inspect each location and check visible skip calls against
the original report before linking a requirement.
For ambiguous names, both JUnit workflows highlight terms that distinguish
the tied requirements without selecting a destination.
They can choose individual cases within a requirement. A bulk assignment
shows which suggestions it would override. Reviewers can check citations and
wording against their chosen destination before assigning a subset.
After assignment, the workbench flags conflicting wording on draft and reused
JUnit links for inspection, including when every test already has a link.
The queue and acceptance draft keep the affected links visible even when all
mapped tests pass. When a checked JUnit name matches a marked declaration
cited for its assigned requirement, the queue points to the source line and
the draft flags the requirement. These checks stay in the session.
For pytest-style parameter cases, the mapping table flags a pass for a different
case and keeps a failed or skipped case visible with its own reported results.
The confirmation preview, verification plan, queue and decision draft show
which requirements cite a matching declaration at the reviewed commit.
They distinguish a missing match from an unchecked name and flag declarations
cited only for another requirement.
During mapping and queue inspection, use the uploaded title to look for
uncited declarations in eligible loaded test files. Inspect nearby assertions
at the reviewed commit and keep ambiguous locations separate from mappings.

The queue, dispute panel and decision draft use the original name match from
a confirmed or reattached report. They distinguish a match on a Python function
from an exact case title and flag the weaker match available from a saved label.
Outcomes do not influence the matches. The reviewer chooses new and disputed
assignments. A later rerun can omit a test, but a report that declares that
test must retain every saved link to extend the comparison.

The development [reviewer queue](docs/evaluation-guide.md#work-through-the-reviewer-queue-in-development)
groups blockers, evidence gaps and verification changes by requirement. It distinguishes
unanswered requirements from recorded decisions that need another look.
Active saved JUnit failures, errors and skips link to the affected requirement
even without a new upload. The mapping preview, acceptance panel and readable
handoffs flag unassigned cases and different outcomes under repeated labels
within each JUnit report. The acceptance panel and HTML and Markdown exports
also distinguish matching labels with different outcomes across active
imports, including corrected and unassigned cases. The read-only
`junit-imports --results` view lists the active outcomes and group IDs without
including case names or reviewer notes. When a saved passing case reports
zero assertions, the workbench and offline reports keep its case ID visible
through reassignment. Older report warnings alone cannot identify the case.
Saved comparisons show which reports have inconsistent counts and the reported
outcomes of cases that changed assignments. The queue and Markdown handoff
distinguish newly linked cases from those no longer linked to a prior decision.
A removed failure does not establish a passing retest.
A saved contradiction stays visible alongside passing CI. New comparisons use
fingerprints to flag changes to recorded contradictions and missing evidence
for previously decided requirements. Removing a note from a finding cannot
establish that the underlying concern was resolved. Reviewers can inspect
local decision history while investigating a dispute or focusing on a
requirement in an acceptance or revocation draft. The CI snapshot excludes
the decision notes. The full history can be narrowed to final decisions, a
criterion across revisions (including removed IDs), or a specific event number.
Comparisons still refer to the original history. The read-only
`decision-history` CLI exposes the same filters across revisions without note
text and requires a matching saved-state fingerprint for event lookup.
Compare two complete JSON histories offline with **Compare two decision
histories** or `compare-decision-histories A.json B.json`. This exposes
intervening revocations and divergent sequences while keeping changes to
earlier events’ status and comparison details separate.
To share one requirement offline, filter a saved review to that ID and choose
**Download requirement timeline**, or add `--criterion AC-01`,
`--expected-state-fingerprint SHA256` and `--output decision.html` to
`decision-history REVIEW_ID`. This includes earlier wording where retained,
decision changes and available current evidence, including paths and test
references. Notes are omitted unless one is selected (`--include-note EVENT`).
Inspect its contents before sharing. Historical events do not identify a tested commit.
A complete CI reference identifies which original files and mapping
sources to locate without copying their identifiers into this listing.
Locate the original manifests or saved pairs for multiple decisions in one
batch with `locate-decision-ci` or **Locate files cited by final decisions**.
Inspect missing roles, changed links and conflicting results independently
for each recorded event, including superseded and revoked decisions.
Trace one requirement ID through the same files. Compare its definition
and prior decision at each final action alongside numbered report rows.
When the wording moved, inspect a different earlier ID at each retained
revision. Keep the same-ID history visible and any old exception separate.
Start with the confirmed wording before recovering files. Use optional
local sentence suggestions to inspect rewrites. Keep results missing
until the exact cited reports have been located and checked.
[Search a mixed batch across selected reviews](docs/evaluation-guide.md#search-decision-files-across-saved-reviews)
and inspect a specific historical decision without attaching its reports
to a current review. Keep partial matches and later revocations visible.
For a known retained revision, `check-ci-note` can compare the original
CI inputs with a specific historical decision using the same fingerprint.
In offline HTML, current decisions link directly to their recorded events. HTML and Markdown compare each decision
with the preceding event for the same target and criteria revision. Prior events
identify their replacement or the last decision for that target in the revision,
using recorded order even when timestamps disagree. When an earlier decision
has a known revision, the workbench and readable reports flag
changed wording, priority, evidence requirements or a missing ID against the
confirmed revision. When only the order changed, prior final decisions show the
first position that moved and explain why the criteria fingerprint changed.
If only the source text changed, history distinguishes that edit from a
change to the confirmed criteria without exposing the previous source text.
Draft notes identify the current source locations of cited candidate IDs.
After saving, history and readable reports keep missing candidate and
requirement IDs visible for decisions in the active revision. Where both
analyses are available, they also retain warnings about a reused candidate
ID or JUnit case position against the preceding retained revision. The
comparison stays with the decision when a later revision becomes current.
For IDs mentioned in earlier notes, history flags missing citations and changes
in the retained analyses without reproducing old source lines.
No decision transfers to a reused ID. Reviewers
can add the reviewed commit and fingerprints of the confirmed criteria and CI
inputs to a decision note before saving. When two consecutive final decisions
include these fingerprints, history shows which identifiers changed. It also
flags an omitted or unreadable paragraph and differences from the active review.
For prior decisions with a retained confirmed revision, history checks the
cited criteria fingerprint against that revision without inferring a checkout.
The workbench identifies which file
from a pair was reattached and warns when the previous and current reports
are reversed. The [note workflow](docs/evaluation-guide.md#inspect-ci-while-writing-an-acceptance-note-in-development)
keeps the uploaded files out of review history. Grouped CI reports keep
reviewer names and notes private.

Earlier failures without a current result are distinguished from contradictory
results. The dashboard and comparison reports identify skipped tests, missing
results, removed mappings and results from other commits.

The development CLI now opens workbench comparison files offline, creates
reusable pairs and exports the same grouped report. Adding a rerun still
requires explicit source and mapping confirmation in the workbench.

CI comparisons flag a lost requirement link even if the test remains mapped to
another requirement. Reviewers can filter either input for unique links, see
where the same test remains mapped and trace it into a decision draft.
During preparation, the queue and decision draft identify
links changed from a supplied report or template. The prepared HTML retains
the original links and source fingerprints alongside the selected links. Keep
it with the JSON to see when a failed test moved to another requirement.
Reviewers can [reattach the reports that declared those links](docs/evaluation-guide.md#compare-supplied-assignments-offline-in-development)
in the workbench or CLI. Decision notes can include a fingerprint of the
changed links. A matching manifest alone cannot verify that fingerprint.

The workbench and `list-ci-runs` identify the report IDs associated with each
requirement and flag disputed job sources before upload.
The workbench and CLI can [recheck a saved run](docs/evaluation-guide.md#recheck-a-saved-run-in-development)
against an XML or JSON report, including one selected inside a report-only ZIP.
They compare each test ID and outcome separately from prior report and archive
hashes. Reviewers can rebuild JUnit reports in memory with original names or
opaque IDs and check the original digest separately from the prepared report.
The workbench and `inspect-ci-artifact` can locate ZIP candidates by an earlier
HTML report hash or original XML hash. Reviewers choose the path explicitly.
For a numbered GitHub attempt, the five example summary fields bind both file
checks to the saved source. Reviewers still verify the producing job.
Reattached reports restore file types and report fingerprints in HTML.
When outcomes disagree, the workbench and CLI identify the affected saved
mappings. The reviewer queue flags those requirements until the source check
is resolved or cleared. It identifies a report, original XML or ZIP hash
mismatch separately, even when all outcomes match.
For matching JUnit files the CLI can optionally flag
conflicting wording by saved mapping position. HTML with report fingerprints
shows these positions without carrying the local wording checks.
Saved results, decisions and gates remain unchanged.
The workbench does not save the uploaded reports or ZIP paths.

Saved review comparisons show changes in active JUnit assignments, runtime
observations and the IDs linked to decisions. When a previously active source
reference changes or becomes inactive, the queue and Markdown comparison flag
the affected prior decision. Older records with unknown reference history do
not trigger this reminder. When both reviews have a decision, a changed
evidence link also prompts a recheck. The comparison distinguishes added,
replaced and removed links from changes to recorded runtime observations.
When both file inventories are available, the reviewer queue and Markdown
report identify changed file assignments for each prior decision, even on
the same commit. Editing a scope note alone does not trigger a recheck.
These comparisons leave human decisions and gate results unchanged.

Saved comparisons check candidate and JUnit commit identities on both sides
and validate live GitHub links against the recorded source location. A change to
the PR base prompts reviewers to revisit prior decisions even when the head
stays the same. Older comparisons without a recorded base keep that fact unknown.
The installed CLI and Streamlit AppTest matched on a constructed base change
and an omitted CI attempt at `17f2e92`. At `d2fe263`, dropping one test from a
retained attempt flagged the affected acceptance. Restoring the test in a second
job cleared the warning and expired both old downloads. Grouped HTML and saved
comparison files matched byte for byte across both tools, and the saved review
stayed unchanged. The CommonMark check at `929e452` preserved indentation
changes and displayed embedded markup as text.

In the installed workbench at `d2fe263`, Streamlit AppTest refreshed a constructed
PR with a new head. The issue link and revision stayed visible, and analysis
required fresh confirmation. After a source change interrupted the issue lookup,
switching PRs required explicit discard consent. Further edits invalidated that
consent. A failed request without new source facts preserved the prior confirmation.

The workbench checks the active review before fetching optional files. In
AppTest, a changed head blocked acceptance and queued exports even when the
file request failed. In the installed wheel at `7ccba2b`, a constructed PR base
change showed both commit IDs. Loading matching source directly on the blocked
review restored access without changing the saved record. Earlier downloads
stayed expired, including those offered during the conflict. New JSON, HTML,
Markdown and CSV reports matched the CLI byte for byte.

AppTest verified that switching saved reviews clears evidence filters and
selects the new review’s first unresolved blocker. New and edited requirements
link to the current review’s decision controls. Check these links in a supported
browser after switching reviews. Also verify that the saved conflict citations
stay visible while a later rerun awaits confirmation.
Keep multi-PR summaries, aggregate trends and configurable acceptance policies
deferred until a recurring need establishes how they should work. Stage 3 remains
dormant. The dated checkpoints below retain their original test evidence.

## Protected single-owner pilot — 2026-11-30

The owner authorized a bounded implementation stage around one complete
review-to-report journey. This prepares an opt-in pilot; it authorizes no
deployment, multiuser access, private repositories, billing, outreach or new
release. It adds no independent-use or repeat-use evidence and does not start
Stage 3.

| Priority | Deliverable | Acceptance criteria |
| --- | --- | --- |
| P0 · Implemented; locally verified | Protect one owner-controlled workbench. | One explicit credential protects every HTTP and WebSocket route, including upload and download. TLS is required, the listener remains loopback-only, and no alternate unprotected listener or forwarded-identity bypass is introduced. Preserve the core evidence and acceptance rules. |
| P0 · Implemented; locally verified | Make storage and recovery explicit. | Require a private persistent review directory and matching store identity. Refuse a missing/replaced store and concurrent pilot maintenance. Back up only validated saved records; restore exact bytes and history into a new directory without overwriting existing data. Reopen after restart and recovery. |
| P1 · Installed TLS browser verified | Complete the existing Build B journey through the protected boundary. | Reopen the original B record, upload current and previous manifests, download and inspect the comparison, and preserve saved bytes and **Action required / No**. Reopen/export after process restart; regenerate the comparison after backup/restore. Record in-process, AppTest and actual-browser observations separately. |

The [pilot runbook](docs/pilot/single-owner.md) records setup, the changed
server-data boundary, recovery steps and remaining usability gaps. The default
local workbench and published v0.2.9 remain available under their existing
boundary. The [installed-browser gate passed on 2026-12-02](docs/audits/2026-12-02-pilot-browser-passed.md)
against `5d5c6dfa90db9d9b97af822f2b8beaddbdcbef43`: **1 passed in 58.85s**,
exit 0, with no failures, errors or skips. Retained log and JUnit results agree.
This completed the constructed journey over real loopback HTTPS, including
protected uploads/downloads, restart reopening, backup recovery, exact saved
bytes and zero attempted external requests. It does not establish public
hosting, operator certificate trust or independent user validation.

Local verification passed 511 focused source/regression tests (2 opt-in browser
checks skipped) and all 229 pilot tests against an installed development wheel
outside the checkout. The installed environment reused existing dependencies.
Native ASGI transport, AppTest recovery and active-volume-loss guards passed.
The successful normal-Terminal browser run additionally performed fresh
dependency installation under project constraints; it was not lockfile-bound.

The [2026-12-02 browser verification attempt](docs/audits/2026-12-02-pilot-browser-verification.md)
returned 1 setup error before wheel installation because the default build
cache was not writable. A separate loopback-bind probe was also denied. The
attempt added no browser/recovery verification or reproduced product defect.
The subsequent normal-Terminal run resolved this execution boundary.
The prepared `bash scripts/verify_pilot_browser.sh` helper checks those local
prerequisites, isolates dependencies/caches and preserves the actual gate
result. Redirecting the build cache allowed an offline wheel build locally;
the helper then supported the successful browser run outside the sandbox.

The [first actual installed-browser run and configuration fix](docs/audits/2026-12-02-pilot-native-configuration.md)
record a normal-Terminal run against `6c18f45`: the complete journey assertions
passed before the final no-external-request check failed on three blocked
Streamlit metrics-configuration requests (1 failed in 65.11s). Native ASGI
startup now explicitly loads the intended typed Streamlit settings. A real
WebSocket regression reproduced and verified the disabled usage-statistics flag;
511 source/regression tests and 229 installed-wheel pilot tests passed after
the fix. The corrected normal-Terminal rerun subsequently passed the unchanged
no-external-request assertion and closed the gate.

The [December 5 follow-up](docs/audits/2026-12-05-owner-pilot-stage-rehearsal.md)
added guided setup checks, a complete copied-set verifier, a saved CI comparison
file containing both original manifests, and exact-commit source search beside
missing static evidence. After restarting, a reviewer can explicitly reattach the
single comparison file to the same review. The expanded installed browser journey
passed against the newly pinned wheel with a fixture certificate and constructed
credentials.

## Historical checkpoint — 2026-12-06

The public evaluation release is [v0.2.9](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9)
from `33e4a71`. GitHub [main](https://github.com/YuzeJ21/Scope-Proof/commit/17de539ffda4b2c189e3fe2be8e20e635933777b)
is at `17de539` with [passing CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46336149358).
It includes the [closed Build B verification checkpoint](https://github.com/YuzeJ21/Scope-Proof/pull/315).
The [GitHub pilot branch](https://github.com/YuzeJ21/Scope-Proof/commit/0f7044ca68d971242a9f159d7d8304e7bc8ed0c0)
contains earlier pilot work. The December 5 follow-up is local to the pilot checkout.

The owner selected the **current Mac only**. The [operating plan](docs/pilot/operating-plan.md)
covers persistent paths, localhost certificate options, retained CI inputs and exports,
credential rotation, and recovery. The persistent installation, operator certificate
choice, and encrypted off-host destination remain open.

| Priority | Next stage | Completion evidence |
| --- | --- | --- |
| P0 · Engineering checkpoint | Preserve the locally verified pilot changes as one reproducible source snapshot. | Reconcile the local follow-up with GitHub `main` and the published pilot branch. Bind the source snapshot, pinned wheel, checksum, tests, and browser evidence. If the pilot is proposed for integration, run required CI on that exact source. |
| P1 · Owner installation pending | Set up loopback-only HTTPS and persistent storage on the selected Mac. | Use the [guided setup](docs/pilot/operating-plan.md#guided-owner-setup) in an interactive Terminal with the owner's chosen localhost certificate. Verify normal-browser trust, review reopening and CI reattachment after restart, and live credential rotation against the actual owner store. |
| P2 · Local recovery passed | Recover from an owner-selected encrypted off-host copy. | The [local drill](docs/audits/2026-12-05-owner-pilot-stage-rehearsal.md) matched all 17 payload hashes and restored the exact review and report. Retain the matching recovery scripts, frozen packet, and installer with the recovery materials. After the destination and key recovery are agreed, read back the encrypted copy and restore into a fresh environment without relying on the original checkout or store. |
| P3 · Public evaluation maintenance | Align the product page and demo transcript with the published evaluation release. | Both website entry points still link to v0.2.8. Update and verify the v0.2.9 links and release copy. Public deployment remains a separately authorized Pages step. |

The [latest exact-wheel browser run](docs/audits/2026-12-05-owner-pilot-stage-rehearsal.md#exact-wheel-browser-pass)
passed in 64.871 seconds. It verified protected browser access, credential
rotation, restart and reopening, CI reattachment, and local recovery while
preserving **Action required / No**. The pinned `0.2.10.dev0` wheel SHA-256 is
`f0e0a8d799bc0a52aabfe033ba4693252e3a1984ee2df233bfbe02d2377e072b`.

Keep feature work paused until the pilot exposes a reproducible workflow gap.
The [constructed handoff comparison](docs/audits/2026-11-29-v029-handoff-baseline.md)
reduced recipient triage from two documents to one. Sender preparation time,
independent usefulness, and repeat use remain unmeasured. Stage 3 remains dormant.
The [frozen static benchmark](docs/research/r002-swebench-verified/summary.md)
retrieved candidates for 5 of 20 criteria. Exact-commit search makes a missing
candidate easier to investigate. Automatic retrieval coverage remains at its
recorded benchmark level until it is measured again.

<a id="current-priorities--2026-11-07"></a>

## Historical checkpoint — 2026-11-27

### Next implementation stages — 2026-11-29

The public v0.2.9 release and its signed-out evaluation walkthrough are complete.
These Stage 2 priorities addressed confirmed handoff and onboarding friction.

| Priority | Deliverable | Acceptance criteria |
| --- | --- | --- |
| P0 · Implemented in development | Publish CLI re-review comparison files atomically. | `scopeproof compare --output` uses the existing atomic writer for JSON and Markdown. A write failure leaves no partial report, and retry at the same path produces the complete report. Existing destinations and both saved reviews are preserved. The stdout command still produces the same report. |
| P1 · Implemented in development | Guide reviewers out of a CI comparison that cannot run. | A current manifest with only older heads still shows its Stale statuses and cited runs. The workbench explains that reports require a run for the exact reviewed commit and withholds the comparison controls. Selecting a matching current manifest restores the comparison path and previously invalidated downloads stay expired. |
| P2 · Verified locally | Give public evaluators one current onboarding route. | The README leads with v0.2.9 and distinguishes the historical artifacts. Starting from the existing ZIP, an evaluator can verify the release, import the saved B review, and reproduce the comparison with the released wheel and supplied manifests. Keep dated evidence and fixture bytes intact. |
| P3 · Completed in [#314](https://github.com/YuzeJ21/Scope-Proof/pull/314) | Close the Build B browser transport gap in existing CI. | Import the unchanged packet with the installed CLI. Use real browser uploads to retain stale results and citations, hide unavailable controls, restore exact-commit comparison explicitly and download its HTML. Read that report offline, verify its three effective results and saved acceptance, and preserve the saved review and all packet files. Keep expired-callback coverage in the existing AppTest regression. Record the exact CI outcome with the integration PR, then pause feature work. |

The P2 command replay used the checksum-matched v0.2.9 wheel in an isolated
environment with existing local dependencies. It imported the original B record
and executed the guide's comparison command from the extracted ZIP directory.
Both input digests appeared in the output, all 14 archived files retained their
bytes, and existing review/report destinations were refused on repeat.

The merged P0–P2 source in #313 also passed an
[installed development Build B rehearsal](docs/audits/2026-11-29-installed-build-b-rehearsal.md).
Stale results and citations remained visible, unavailable controls were hidden,
exact-commit recovery restored comparison, and expired callbacks stayed expired.
The comparison preserved saved acceptance and review bytes. The focused 35-test
suite passed against source and again against the installed wheel. Local browser
transport was blocked by the sandbox; CLI, installed AppTest and reading the
exported HTML were verified. No product blocker was reproduced. Pause feature
work and reopen maintenance for a specific reported blocker.

Subsequent [PR #314](https://github.com/YuzeJ21/Scope-Proof/pull/314) closed the
browser transport gap and merged at `d06582fd844ff3ff51d0680d3c691253283f075b`.
All six [PR CI jobs](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46298746188)
passed, including **5,211 source tests** with 45 skipped and **40 browser tests**
with 15 deselected. The tested and merged trees matched. The
[post-merge CI run](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46303242557)
also passed. The [audit's subsequent CI result](docs/audits/2026-11-29-installed-build-b-rehearsal.md#subsequent-ci-result)
records the exact source identities. This checkpoint is complete. Stage 2 stays
in maintenance, with feature work paused until a specific blocker is reproduced.
Releases, outreach, social posts and Pages deployment remain outside this work.

Independent usefulness and repeat use remain unmeasured. Evaluate Stage 3 only
under a separately authorized plan for a source-authorized public PR and
subsequent use. Scope broader access or integrations when that work identifies
a recurring constraint.

### Shipped and verified through v0.2.9

Stage 2's CI handoff source is integrated through #308. Its main CI passed and retained the
consolidated `0.2.9.dev0` candidate. PR #309 prepared the final-version source.
[Published v0.2.9](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9) now has verified anonymous downloads
and fresh installs. The site was not redeployed.
The [current product and market assessment](docs/commercialization/product-direction-2026-11-23.md)
compares this workflow with native GitHub controls, ticket-aware code review, and managed test
traceability. The [constructed two-build walkthrough](docs/evaluation-guide.md#follow-the-constructed-two-build-handoff-before-installing)
reproduces the friction: all three tests pass on A, while B has one failure and one explicit
skip. The targeted rerun changes the skipped test to failed on the same B commit. In v0.2.8 a
reviewer opens the workbench to export each snapshot and checks each criterion separately.

| Priority | Deliverable | Acceptance criteria |
| --- | --- | --- |
| P0 · Shipped in v0.2.9 | [Export an exact-build CI snapshot from the CLI](docs/evaluation-guide.md#export-a-ci-snapshot-from-the-cli). | Use a named saved review and bounded local manifest. Match the confirmed criteria and reviewed commit, preserve both input files, and write a new offline HTML report atomically. Refuse pending reviews, incompatible inputs and existing outputs. Verify A, initial B and targeted B with an installed wheel. |
| P1 · Shipped in v0.2.9 | Show CI follow-up in the workbench and offline snapshot. | Use the same projection for both. Show failing, skipped, stale and unknown tests once each, with all mapped criterion IDs and cited runs. Identify unmapped criteria. Keep the detailed view, externally supplied provenance, and existing gate and saved state. |
| P2 · Maintained no-install example | [Inspect the two-build workflow before installing](docs/examples/ci-handoff/README.md). | Reuse the completed private candidate's exact reports and constructed inputs. Show both exact commits, the targeted rerun, next reviewer actions and original producer identity. Verify reproducible packaging and offline desktop/phone reading. Keep the v0.2.6 example and R-002 intact. Package and site publication remain separate. |
| P3 · Shipped in v0.2.9 | [Compare supplied CI context for one reviewed commit](docs/evaluation-guide.md#compare-two-ci-contexts-for-the-same-reviewed-commit). | An explicit previous-manifest flag produces one offline comparison of effective results, mappings and run records. Both inputs match the same confirmed saved review and exact head. Preserve input bytes, decisions and gate; cite both digests; distinguish retained results from introduced or modified assertions. Verify source, installed CLI and offline browser behavior. |
| P4 · Shipped in v0.2.9 | [Compare CI contexts in the workbench](docs/evaluation-guide.md#compare-from-the-workbench). | Explicitly compare the displayed current manifest with an uploaded previous manifest using the same core. Bind downloads to both exact inputs and active review context, recheck configured inputs before/after rendering, and preserve changed-source, saved-record and pending-draft guards. Verify source, Windows and installed browser behavior. |
| P5 · Integrated in #308 | Explain changed CI run outcomes inline. | Show both reported outcome maps, preserve literal identifiers and deterministic ordering, distinguish empty maps from absent records, and explain outcome-only changes that retain an effective result. No saved decision or gate change. |
| P6 · Completed in #308 | [Retain a consolidated unpublished evaluation candidate](docs/releases/v0.2.9-dev0-consolidated-candidate.md). | Build/rebuild wheel and source archive from the clean checkout. Require exact agreement with installed CLI and browser-fixture wheels, validated source inventories, passed test observations and an isolated source-wheel probe. Preserve a strict manifest, checksums and both archives; distinguish PR previews from the separately rebuilt main artifact. |
| P7 · Published and publicly verified | [Prepare v0.2.9 for publication review](docs/releases/v0.2.9-publication-review.md). | Freshly build final-version archives, verify source/rebuilt/installed wheel bindings and all existing checks, and record exact main artifact identities and release notes in the PR. Keep publication separate and preserve development candidates. |
| Gated · Independent use and private workflow design | Determine whether the handoff reduces work for a reviewer outside the project. | Require separate authorization and genuine independent use. A reviewer can explain what changed, decide what to check next and choose to reuse the workflow. Scope private access, provenance, retention and use rights only for a demonstrated need. |

### Next stages after this source milestone

1. **Consolidated candidate completed.** #305–#308 are integrated. Main
   `f13370dbd1543dffde44e20b6441e0b376fa349b` passed full verification and retained the
   [0.2.9.dev0 packet](https://github.com/YuzeJ21/Scope-Proof/actions/runs/46085238542/artifacts/15239509431).
   Its archives, producer and recorded observations remain unchanged.
2. **Distribution completed.** The published, publicly verified `0.2.9` evaluation release
   points to `33e4a714305b6fadfbe503484eda06215a04c6c2`. The [public verification record](docs/evaluation-guide.md#what-is-verified-and-what-is-missing)
   binds all three downloads and both installed checks. Use the existing [no-install walkthrough](docs/examples/ci-handoff/README.md)
   as the first evaluation path. Fix only friction reproduced against the released workflow.
3. **No-install evaluation path verified on November 28.** [PR #311](https://github.com/YuzeJ21/Scope-Proof/pull/311)
   fixed the ZIP links. Both links delivered the existing archive byte for byte when followed
   from `main` while signed out. The [rehearsal](docs/audits/2026-11-27-v029-no-install-rehearsal.md)
   identified what changed, the recorded acceptance status, and the two failures to inspect.
   Stage 2 stays in maintenance. Reopen feature work when a specific blocker is reproducible.
4. **Stage 3 adoption decision.** Independent usefulness and repeat use remain unmeasured.
   No participant contact or personal testing is initiated. A limited beta requires a separately
   authorized plan and genuine observations; constructed checks supply no validation credit.
5. **Stage 4 expansion decision.** Use recurring, demonstrated access or handoff constraints to
   scope private access, sharing, retention or integrations. These remain gated options.

The owner asked for a fresh project review and movement to the next roadmap priority on
November 27. The reproduced gap was manual comparison of before/after CI snapshots in the
existing guide. P3 addresses that named reviewer outcome; it was not added merely because prior
checks were green. It changes no gate/evidence rule and does not reopen closed candidate work.
The subsequent request to execute the next stages authorized source integration and P4's
workbench controls. It did not create independent-use evidence or authorize publication/outreach.

### November 19 release work

The November 26 review located the completed private v0.2.9.dev0 candidate outside the
checkout. Its two-build reports are reused, not rebuilt. The maintained repository example
adds upfront simulation labels, recorded review status, next reviewer actions, inspectable
input files and permanent provenance/reproducibility regressions. It changes no core evidence
rule or gate. This closes the no-install evaluation path on development source; it does not
establish independent usefulness or authorize another feature queue, release or deployment.

The published, publicly verified `0.2.8` evaluation release was built from
`7c5603fc59b1e33b199a4f9b3219f11b47eeec7d` after PR #302.
[Release-source CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/44805911264) and the
[v0.2.8 Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.8) identify the
checks and public archives. The website source links to that release and includes LinkedIn
preview metadata. [Post-merge CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/44811537369)
passed at `9c530daf6a5569e1a24998d60d45e3eb3f373bbb`. The
[Pages deployment](https://github.com/YuzeJ21/Scope-Proof/actions/runs/44811573736) published that
revision, and automated checks verified the public files, download links and crawler metadata.
LinkedIn's rendered Featured preview remains unverified.

- PRs #293–#295 added criterion-level CI status, simulated manifest generation, and local
  exact-build handoff. The workbench treats the manifest as external context.
- [PR #296](https://github.com/YuzeJ21/Scope-Proof/pull/296) bound saved-review reads to the
  requested record ID across both direct and locked reads.
- [PR #297](https://github.com/YuzeJ21/Scope-Proof/pull/297) added the
  [two-build preparation command](docs/evaluation-guide.md#open-simulated-ci-status-from-a-local-folder),
  which creates both reviews and prints the matching loopback launch command.
  [PR #298](https://github.com/YuzeJ21/Scope-Proof/pull/298) stabilized the installed
  acceptance-note browser test.
- [PR #299](https://github.com/YuzeJ21/Scope-Proof/pull/299) made draft invalidation
  apply to current reports in every format. [PR #300](https://github.com/YuzeJ21/Scope-Proof/pull/300)
  added the offline CI snapshot for the exact reviewed build.
  [PR #301](https://github.com/YuzeJ21/Scope-Proof/pull/301) repaired the browser observer's
  empty-store Review ID field selection.

Prioritize reviewer integrity first. A constructed AppTest replay showed that a saved Ready
report could still be rendered by an earlier download callback after the workbench observed
a criterion draft and disabled the current buttons. The callback can already be in use by a
download in progress. A separate two-build rehearsal also showed an offline handoff gap.
Build B's row-entitlement check went from explicitly skipped to failed after the targeted rerun.
Its saved review and ordinary HTML acceptance report had identical bytes before and after the
rerun, so the recipient could not see the new CI context in that report.

These engineering stages are part of owner-led productization. The limited-beta decision
remains in [Stage 3](#stage-3--limited-beta).

| Stage | Priority and deliverable | Acceptance criteria |
| --- | --- | --- |
| 1 — complete on source | P0 · Retire older current-report downloads when the workbench observes a review draft. | Recheck draft authority before and after rendering. Earlier controls stay expired after discard. Fresh downloads work after resolving the draft, and discarded inputs preserve saved bytes and decisions. |
| 2 — complete on source | P1 · Share a standalone [CI status snapshot](docs/evaluation-guide.md#download-a-ci-snapshot) for one reviewed build. | An offline recipient sees the full reviewed SHA, confirmed criteria, per-test outcomes and reasons, and cited CI runs. The report labels the manifest as externally supplied and records its digest. Stale download controls fail closed. The constructed A, initial B, and targeted B checks preserve the saved review and gate. |
| 3 — complete | P2 · Build and verify final v0.2.8 from reviewed main. | Pin the version and commit, build and checksum the archives, and verify clean installs, native v9 reopening, and packaged browser journeys. |
| 4 — release and site verified | P2 · Publish the verified evaluation release and align its entry points. | Anonymous archive and install checks passed. The updated public site, release links and crawler metadata passed live checks. Actual LinkedIn Featured rendering remains open. |

Keep architecture work tied to a reproduced defect or measured constraint. Additional adapters,
schema changes and format parity need a demonstrated reviewer outcome. Product usefulness and
repeat use remain open research questions.

### Completed development-source work through PR #295

| Order | Reviewer outcome | Engineering finish line |
| --- | --- | --- |
| Stage 2 — source fix | Keep a saved analysis and its review history intact when fresh source observations contradict it. | Pause criterion, runtime, JUnit and file-scope submissions and local saves in the conflicted workbench context. Keep read-only history, draft recovery and explicit source recovery available. |
| Stage 2 — source fix | Require E4 for new manual verification of an E4 criterion. | Reject E3 verification in the workbench and CLI. Earlier records remain readable and transferable with their recorded verdict. New final acceptance requires corrective verification or an explicit reviewer decision under the existing rationale rule. |
| Stage 2 — source fix | Guide reviewers to the actual prerequisites when final acceptance is unavailable. | Use the same eligibility rules to show applicable blockers together, including failing checks and unresolved file scope. Link to the existing scope controls. |
| Stage 2 — source fix | Explain final-acceptance prerequisites in offline review handoffs. | Full HTML and Markdown reports show simultaneous blockers and flag older below-level verification alongside its recorded verdict. Analysis-only reports retain their snapshot context. |
| Stage 2 — source fix | Keep current reports and local saves consistent while a file-scope decision is pending. | Pause current saves and report downloads until the draft is saved or discarded. Expire earlier report controls while keeping read-only scope inspection available. |
| Stage 2 — source fix | Find recorded E3 and E4 verification in the evidence matrix. | Match the exact candidate or current linked verification level, display them separately, and flag earlier verification below the confirmed requirement. |
| Stage 2 — source fix | Keep a pending scope decision with the file it describes. | Require an explicit save or discard before selecting a different file. Keep diff paging available and reject stale selector requests without moving the draft or unpausing current downloads. |
| Stage 2 — source fix | Share the saved revision and history shown in the workbench. | Bind preparation to displayed saved details, require refresh and reselection after a change, and expire earlier controls when the selection changes. Preserve direct-ID transfer and exact saved bytes. |
| Stage 2 — source fix | See the next action for an E4 criterion wherever it is reviewed. | Point missing E4 to explicit human acceptance for the reviewed commit, distinguish current linked E4 from older below-level verification, and respect read-only and final-acceptance states. |
| Stage 2 — source fix | Record external verification against the criterion the reviewer inspected. | Retire the verification form on context changes, clear, or save. Reject delayed input and Save actions, and recover an interrupted save without duplicating verification. |
| Stage 2 — source feature | See CI status by confirmed criterion for the reviewed build. | Show pass, fail, explicit skip, stale, or unknown from a bounded [CI manifest](docs/evaluation-guide.md#inspect-ci-status-for-a-reviewed-build). Link to the run and preserve the review and its gate. Verify the original two-build scenario with automation. |
| Stage 2 — constructed rehearsal | Generate the manifest as part of the simulated CI run. | The [two-build runner](docs/evaluation-guide.md#generate-manifests-with-the-simulated-ci-pipeline) publishes validated JSON from executed synthetic checks and explicit omissions. Keep the targeted run bound to Build B and verify the workbench handoff with automation. |
| Stage 2 — constructed rehearsal | Open matching simulated CI status from a trusted local folder. | [Opt in on a loopback workbench](docs/evaluation-guide.md#open-simulated-ci-status-from-a-local-folder). Read the matching build and criteria and refresh after the targeted run. Keep the view read-only and retain the manual upload path. |

Updated 2026-11-11: Stage 2 now covers source-context accuracy. A constructed multi-hunk
diff reproduced distant lines appearing beside an exact citation in the workbench and reports.
New automatic candidates use consecutive head lines for context. The regression covers gaps on
both sides and retains the original citation and evidence level.

CLI-created reviews with E0 or E4 requirements can reopen in the workbench. The criterion
editor includes the saved level alongside E1 through E3 for that row. Reopening preserves
the saved review, and changing the required level still requires explicit confirmation.

Updated 2026-11-10: PR #278 completed final v0.2.7 at release source
`e099679ed63309716a7ce4726557ef794bfd5c80`; publication and public-download verification completed
on 2026-11-09. PR #276 completed the constructed report download at main `c749917`;
PR #277 completed the bounded saved-history event-scan repair at main `944c791`.
The [measurement and limits](docs/audits/2026-11-08-history-event-validation.md) remain constructed
engineering evidence. Both implementation scopes are complete.
The [v0.2.7 Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7) records
the final wheel, source archive, checksum manifest, anonymous download checks and fresh installs
from both public archives. Its [release-source CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42547822181)
passed 4,888 tests, 38 intentional skips and 95.5192% coverage, with Python/Windows lanes.
Public-archive installs were checked on macOS/Python 3.11, not Windows. These are automated
engineering results, not genuine-use evidence. The private `0.2.7.dev0` candidate stays historical
and unpublished; verified v0.2.6 remains an earlier fallback.

The owner separately authorized the bounded README, evaluation-guide, roadmap and website
alignment, including review, green exact-head/main checks, Pages publication and automatic
public verification. The [manual Pages workflow](https://github.com/YuzeJ21/Scope-Proof/actions/workflows/pages.yml)
records the site revision separately from the package source. The previous publication at
`388b7da` remains historical evidence; the sample retains its actual v0.2.6 producer.

The product direction is **explain and revisit an acceptance decision**. Confirmed intent,
exact-head evidence, explicit gaps, recorded decisions and later comparison form the working
product; acceptance checking alone is not distinctive. The [November 2 product and market review](docs/commercialization/product-direction-2026-11-02.md)
documents direct overlap and adoption constraints without claiming superiority or demand.

| Stage and order | Concrete outcome | Finish line or boundary |
| --- | --- | --- |
| Stage 2 — completed on source | Carry complete normalized criteria from preparation into an automated CLI review without rebuilding intent. | Source-bound editable draft; explicit confirmation; stable IDs/order/priority/type/source metadata and required evidence levels; malformed/stale rejection before ingestion/writes; automated and independent agent review plus exact-head CI. See the [bounded assessment](docs/audits/2026-11-02-typed-criteria-handoff.md). |
| Stage 2 — completed on source | A recipient can transfer and safely reopen a saved review through supported CLI controls and the existing workbench. | Preserve complete record bytes, history and provenance; validate versions and gates; bounded regular files; atomic no-overwrite import under the original ID; installed reopening and independent automated review. See the [transfer assessment](docs/audits/2026-11-02-saved-review-transfer.md). |
| Stage 2 — completed on source, PR #250 | Complete sender-to-recipient saved-review handoff entirely in the local workbench. | Explicit saved-record download, upload inspection, byte-bound consent/import and existing guarded reopen; original history/provenance preserved, collisions and stale callbacks rejected. See the [workbench handoff assessment](docs/audits/2026-11-02-workbench-review-handoff.md). |
| Stage 2 — completed, PR #251 | Make the accumulated workflow coherent to evaluate. | One [evaluation entry](docs/evaluation-guide.md) with the release/source version map and a constructed handoff. |
| P0 — distribution verified at `72cac01` | Package the accumulated reviewer workflow and verify an upgrade from the public writer. | Matching direct and source-built wheel bytes, isolated installs, artifact hashes and a constructed native v5-to-v9 upgrade on copies. Each packet names its source commit. |
| P1 — workbench folder selection in v0.2.5 | Run sender and recipient workbenches on one computer using separate review folders. | Explicit launch option, visible selected folder and installed browser handoff with both instances under one OS account. |
| P2 — publication complete | Publish v0.2.5 as a downloadable evaluation release. | The public wheel, source archive, and checksum manifest matched the verified candidate. Both archives passed fresh installation. See the [release verification](docs/releases/v0.2.5-public-verification.md). |
| Stage 2 — completed on source, PR #254 | Keep later saved-review edits from being deleted under earlier consent. | Bind workbench confirmation to the selected file and recheck it under the store lock. Require fresh consent after a change, including when metadata is unavailable. |
| Stage 2 — completed on source, PR #255 | Explain differences between reviews with the same verdict. | Workbench and Markdown/JSON show newly reported, no longer reported, and persistent reasons from both validated analyses. Older comparisons distinguish missing context from an empty reason list. |
| Stage 2 — completed on source, PR #256 | Let a recipient open a complete acceptance report offline without installing ScopeProof. | Workbench downloads the validated HTML report with exact-head status, reasons, and next actions ahead of evidence and audit history. Apply the existing click-time export guards. |
| Stage 2 — completed on source, PR #257 | Capture why a reviewer recorded or revoked final acceptance. | Workbench adds an optional note to the existing attributable audit event and keeps unsubmitted notes out of saved records and reports. |
| Stage 2 — completed on source, PR #259 | See what is blocking a decision as soon as an analysis finishes or a saved analysis reopens. | Show the reviewed head, recorded verdict, blockers, recorded final acceptance, and local save status. Open the first blocking criterion and distinguish recorded results from matching source and refresh-required status. |
| Stage 2 — completed on source, PR #261 | Find unresolved file scope even when criteria or checks determine the verdict. | Show the inspected-path count and a bounded preview, distinguish unavailable inventory, and link to the existing scope controls without changing a review or draft. |
| Stage 2 — completed on source, PR #262 | Keep an obsolete acceptance report from being treated as current when later source loading fails. | Apply a confirmed same-PR contradiction before optional candidate loading. Preserve the saved record, expire authoritative downloads, and distinguish unknown transport outcomes. |
| Stage 2 — completed on source, PR #263 | Start a same-PR re-review with the saved requirements and source details ready to confirm. | Copy only revalidated same-PR requirements into editable drafts, clear the confirmer, and require fresh confirmation before running a new analysis. |
| Stage 2 — completed on source, PR #264 | See how recorded requirements changed between separately saved analyses of one PR. | Require an explicit baseline and validate both saved records. Show heads, source details and criterion changes in a read-only view while keeping the evidence comparison guard. |
| Stage 2 — completed on source, PR #265 | Share the recorded requirements changes with a recipient who has neither saved review. | Download Markdown with both record IDs and heads, the baseline position, source provenance, and criterion changes. Validate both records again at download time and expire old selections. |
| Stage 2 — completed on source, PR #266 | Inspect an uncited changed file and continue comparing saved analyses, checking the current head, or navigating to the next blocking criterion. | Selecting a file or diff page keeps those actions available. An unsubmitted disposition or explanation still pauses them. Explicit scope decisions and exact-head gate rules stay in force. |
| Stage 2 — completed on source, PR #267 | Know why a saved analysis requires refresh when fresh observations conflict. | The decision overview distinguishes an observed different head, changed check details at the reviewed head, and explicit non-public visibility. Keep the explanation in the current session and preserve the saved review and export guards. |
| Stage 2 — completed on source, PR #268 | Recover when a selected saved analysis cannot be used for evidence comparison. | Explain which relationship check failed or when records need to be reopened or reselected. Point to requirements-only comparison for eligible same-PR criteria or source differences. Preserve exact-head and comparison rules. |
| Stage 2 — completed on source, PR #269 | Keep an unsubmitted scope decision with its review when a replacement, source load, or criteria change would invalidate it. | Require saving or explicitly discarding the draft before changing its context. Discard in place and keep read-only inspection available. Preserve recorded decisions and report rules. |
| Stage 2 — publication and public verification complete | Deliver the consolidated v0.2.6 evaluation workflow as downloadable artifacts. | The [v0.2.6 Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.6) identifies final source `68f5c7af9cdaafe97ab72c1a7f6c8784f65a44e1`, wheel, source archive, checksum manifest and completed public-download verification. No further release follows automatically. |
| Stage 2 — completed on source, PR #272 | Preserve rich native v0.2.6 saved-review histories as development readers change. | Immutable records from the actual public writer, provenance-bound generation, active and unconfirmed historical-only states, complete-state preservation through load/copy-only resave/transfer/reopen, active reports and pending current-report denial, Linux/Windows CI and independent engineering review. Resulting main `069af259ac17b6c555d10b10f36e7211b068aac4` is verified. See the [bounded assessment](docs/audits/2026-11-07-native-v026-compatibility.md). No current data-loss defect was asserted. |
| Stage 2 — completed on source, PR #273 | Show the recorded criteria revision in CSV/HTML reports of explicitly selected analyses. | Use the validated bundle's revision, including `unknown`, instead of inventing revision 1. Preserve full-state labels, pending current-report denial, producer/history and analysis-only boundaries. Resulting main `1d1358097dc34c69c68e93dc5d45066ff4506b1e` passed CI attempt 2; the initial browser timeout remains documented. See the [revision-label assessment](docs/audits/2026-11-07-historical-report-revision.md). |
| Stage 2 — completed on source, PR #274 | Stop a browser test from rejecting a committed saved-review ID solely because a generic rerun signal was missed. | Retain actual validated reopening, saved-state/history checks and the same timeout. Natural baseline passes and controlled signal-loss replay remain distinct; the precise natural Streamlit transition remains unproven. Resulting main `37799a04942e2926bf9c73882a9e0f4e1e44698f` passed CI. See the [observer assessment](docs/audits/2026-11-07-browser-observer-reopen.md). |
| Stage 2 — source and publication complete, PR #275 | Find the then-current verified evaluation release and understand saved decisions, offline handoff and revisiting from the existing website. | Main `388b7dae276253ac015efd852cd510bc3999f9fd` passed CI, then separately authorized Pages run `42494611672` deployed that exact revision. All 12 files matched source; 20 link destinations and desktop/mobile/media checks passed. The [earlier source-only assessment](docs/audits/2026-11-08-evaluation-page-alignment.md) retains its historical boundary. The subsequent v0.2.7 alignment was published in [Pages run 42841593805](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42841593805). |
| Stage 2 — complete, PR #276 | Inspect an actual acceptance report before installing ScopeProof. | [Downloadable constructed HTML](docs/examples/offline-handoff/README.md), generated by the verified public v0.2.6 exporter from the unchanged native active record. Preserve Action required, explicit simulation/synthetic-link labels, strict input/recipe/raw/presented provenance, offline rendering/no-network checks, independent review, exact-head/main CI and public repository-download verification. No application feature, package or Pages deployment. |
| Stage 2 — complete, PR #277 | Bound repeated event scans in saved-history validation. | Ordered per-revision projection retains all validation and complete state; resulting main `944c791`. See the [assessment](docs/audits/2026-11-08-history-event-validation.md). Constructed timings are not a UI or customer-workload guarantee. |
| Stage 2 — publication and public verification complete, PR #278 | Deliver final v0.2.7 with verified public downloads. | Final source `e099679ed63309716a7ce4726557ef794bfd5c80`, three public assets and completed anonymous-download/fresh-install checks are recorded in the [Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7). The later entry-point/site update leaves those package bytes unchanged. |
| P3 — Stage 3 dormant | Determine whether independent practitioners find the acceptance handoff useful and reuse it. | Genuine independent-use evidence and separate authorization. |

### Product and architecture checkpoint

The completed consolidated milestone is the **published, publicly verified `0.2.6` evaluation release**:
**explain a saved acceptance decision, share it offline, and safely revisit it after changes**.
The verified v0.2.5 fallback source is `72cac01`. The later PR #254–#269 source outcomes above
are included in v0.2.6 and absent from v0.2.5. See [v0.2.6 changes](CHANGELOG.md#026--evaluation-release-build)
and the [version guide](docs/evaluation-guide.md#choose-the-right-version).
The [private `0.2.6.dev0` candidate packet](docs/releases/v0.2.6-dev0-evaluation-candidate.md)
remains a historical unpublished artifact. Its checks do not verify final v0.2.6 bytes.
The owner-authorized final v0.2.6 publication and automatic public-download verification completed
on 2026-11-07, without personal testing or qualifying reviews. The
[GitHub Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.6) is authoritative
for availability, final source `68f5c7af9cdaafe97ab72c1a7f6c8784f65a44e1`, all three assets and
completed public verification. The former default was the published, publicly verified `0.2.7`
evaluation release from `e099679ed63309716a7ce4726557ef794bfd5c80`; its
[Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7) records all three
assets and completed public verification. Later documentation changes do not alter those bytes.
The private `0.2.7.dev0` candidate remains historical and unpublished.

[PR #272](https://github.com/YuzeJ21/Scope-Proof/pull/272) completed native released-writer
compatibility at resulting main `069af259ac17b6c555d10b10f36e7211b068aac4`.
[Resulting-main CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42428549217) passed
4,860 tests with 36 intentional skips, 95.5067% unrounded coverage, seven installed CLI checks
and 32 browser-suite checks. These are constructed engineering checks, not independent-use
or qualifying-review evidence. The corpus and frozen research remain immutable.

[PR #273](https://github.com/YuzeJ21/Scope-Proof/pull/273) completed CSV/HTML revision labels at
main `1d1358097dc34c69c68e93dc5d45066ff4506b1e`.
[Main CI attempt 2](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42441483388/attempts/2)
passed 4,872 tests, 36 intentional skips, 95.5067% coverage, seven installed CLI checks and 32
browser-suite checks. Attempt 1 passed its other checks but retained one 10-second observer wait
timeout before Reopen; two fresh local journeys passed unchanged before the one failed-job retry.
The passing retry did not prove that timing issue repaired. This investigation adds three further
natural baseline passes and a separate controlled signal-loss replay with the real installed app.
The replay supports the scoped test wait repair; the precise natural Streamlit transition remains
unproven. These results do not change product-stage or genuine-use evidence.

[PR #274](https://github.com/YuzeJ21/Scope-Proof/pull/274) completed that scoped test repair at
main `37799a04942e2926bf9c73882a9e0f4e1e44698f`.
[Resulting-main CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42450620236) passed
4,872 tests, 38 intentional skips, 95.5067% unrounded coverage, seven installed CLI checks and 34
browser-suite checks. CodeQL and base-advance checks also passed. This closes that selected
investigation; it does not reopen a general observer-hardening queue.

[PR #275](https://github.com/YuzeJ21/Scope-Proof/pull/275) completed evaluation-page source
alignment at main `388b7dae276253ac015efd852cd510bc3999f9fd`.
[Resulting-main CI](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42490554348) passed
4,872 tests, 38 intentional skips, 95.5067% coverage, seven installed CLI checks and 34 browser-suite
checks. The separately authorized [Pages run](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42494611672)
published that exact revision. Public byte/link/render/media verification passed; this closes both
the source and publication milestones without advancing product validation.

| Priority | Gap and action | Completion criterion / decision |
| --- | --- | --- |
| Final v0.2.7 distribution complete, PR #278 | Published final `0.2.7` from `e099679ed63309716a7ce4726557ef794bfd5c80` after automatic checks and independent engineering review. | The [Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7) binds final source, all three assets, completed anonymous downloads and fresh isolated installs. No personal testing or qualifying reviews; package publication did not deploy Pages. |
| v0.2.7 entry-point alignment complete | At that publication, the README, evaluation guide, roadmap and site identified v0.2.7 as the evaluation download. | [Pages run 42841593805](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42841593805) published `e803614`. The November 18 check confirmed that the live page names and links v0.2.7. |
| Historical final v0.2.6 distribution complete | Published the consolidated workflow from one fixed final-version source commit. | Final wheel, source archive and checksum manifest were publicly downloaded and verified. Release-source main checks passed 4,842 tests with 95.5067% coverage; installed checks passed seven CLI checks and 32 browser-suite checks. Use the Release entry for source and exact artifact identities; the historical dev0 packet is not a substitute. |
| Lifecycle consolidation complete | Confirm intent, analyze, record decisions, save, share offline, observe source changes, prepare fresh requirements and compare. | Consequential transition checks, including stale downloads, source contradictions and pending scope drafts, are retained. The release preparation queue is closed; no additional parity feature is selected. |
| Native released-writer compatibility complete, PR #272 | A published v0.2.6 rich saved history remains intact under the verified development reader. | Two immutable, provenance-bound actual-writer records now run in Linux/Windows CI. Complete-state and producer/history preservation, copy-only resave, transfer, reopening, active reports and pending current-report denial are covered. Exact-head and resulting-main checks passed. This closes the durable coverage gap; no current data-loss repair or further corpus generation is selected. |
| Selected-analysis revision labels complete, PR #273 | CSV/HTML reports use the validated selected bundle's recorded revision, including `unknown`. | Full-state labels, pending current-report denial, producer/history and analysis-only boundaries remain intact. Dedicated historical JSON/Markdown and download controls are unchanged. Exact-head and resulting-main checks passed; the initial browser timeout remains recorded separately. |
| Browser synchronization complete, PR #274 | A settled saved-review ID was rejected by a test waiting for a generic script-state transition. | The scoped control wait retains actual reopening and history checks at the same timeout. Exact-head and resulting-main checks passed; natural and controlled evidence stay separate. No further observer task is selected. |
| Earlier evaluation website complete, PR #275 plus authorized publication | The then-current page identified v0.2.6/source0.2.7.dev0 and described save/share/revisit. | The exact `388b7da` publication was publicly verified. The subsequent v0.2.7 alignment was published in [Pages run 42841593805](https://github.com/YuzeJ21/Scope-Proof/actions/runs/42841593805). |
| No-install evaluation example complete, PR #276 | An evaluator can download a constructed handoff report before installation through the existing guide. | Actual public v0.2.6 export provenance, labelled boundaries, deterministic ZIP/HTML, offline rendering and public download checks passed. Resulting main c749917 passed CI with 4,884 tests, 38 skips and 95.5124% unrounded coverage. Preserve the sample's original producer; current release/site alignment does not regenerate it. |
| Measured history constraint — complete, PR #277 | Repeated full-history event scans are bounded by ordered per-revision projection at main `944c791`. | Separate constructed cases reproduced the constraint below the unchanged cap. All projection/gate/evidence/temporal validation remains; regression, independent engineering review and exact-head/resulting-main checks close the scope. Local largest-case comparison preparation measured 12.191 → 3.924 seconds; this is not a UI guarantee or customer workload. See the assessment. |
| R-002 omission classification complete | The [existing miss taxonomy](docs/research/r002-swebench-verified/miss-taxonomy.md) classified the 15 frozen misses: 14 threshold rejections and one lexical mismatch. | Frozen inputs/results and the 5/20 candidate baseline stay unchanged. Do not repeat classification, retune or relabel R-002. No new retrieval change or separately labelled holdout is selected. |
| Conditional architecture follow-up | Workbench session-state guards remain distributed; complete-state validation/serialization and memory costs remain after the bounded event-scan repair. Stores reject records above 64 MiB; that cap is not a responsiveness guarantee. Filesystem operations depend on platform support. | Retain existing stale-state, Windows and storage regressions. The measured event-scan repair does not authorize further extraction, caching or storage changes. Require another consequential reproduced constraint before such work. No rewrite, database or multiuser service is selected. |
| Stage 3 — dormant | Usefulness, operator/recipient fit and independent reuse are unproven. | Genuine independent-use evidence and separate authorization; no personal testing or qualifying reviews are requested by this roadmap. If such evidence is not pursued, remain an engineering reference/evaluation product. |

**Product strengths:** explicit intent, inspectable gaps, exact-head history and portable decision
handoff already form a coherent engineering demonstration. **Product limits:** local setup,
public-only intake, evaluation-only use rights, asserted identities and unvalidated usefulness
constrain adoption. Acceptance-criteria checking overlaps with existing review tools; the lifecycle
is a hypothesis worth explaining, not established differentiation.

**Architecture strengths:** the deterministic core is independent of the workbench, persistence
and exports are schema-validated, stale operations fail closed, and target code is not executed.
**Architecture limits:** producer identity and current validation are different; there is no
historical executable replay. Candidate verification must preserve the producer and name the
installed reader separately. No policy/schema change is required merely to verify v9-to-v9 upgrade.

No additional adapter family, accounts, hosted processing, billing or generic code review is
needed for this outcome. Licensing expansion, authenticated collaboration and private-repository
support require a separately chosen product direction. Do not start them automatically.

### Reusable goal prompts

**Executed consolidation goal — retain as a reproducible prompt:**

> Create and pursue a bounded ScopeProof consolidation and evaluation-candidate goal. Establish
> live main and public-release identities; reconcile the changes since v0.2.5 and close completed
> milestones. Build unpublished `0.2.6.dev0` wheel and source artifacts from a fixed commit. Verify
> clean installations, source-built parity, actual published-v0.2.5 writer compatibility on copied
> constructed records, installed CLI/browser journeys, frozen benchmarks and required CI. Preserve
> producer/history/provenance and all AGENTS.md evidence, confirmation and fail-closed boundaries.
> Record artifact hashes, source identity, results and limits; obtain independent engineering
> review, merge only after exact-head checks pass and verify main. No personal testing, qualifying
> reviews, publication, deployment or outreach. Stop when the candidate evidence is reviewable.

**Executed native released-writer compatibility goal — closed by PR #272:**

> Create and pursue one bounded ScopeProof compatibility goal. Establish unpublished `0.2.7.dev0`
> source separately from public v0.2.6. Use the verified actual public v0.2.6 writer to produce
> explicitly constructed rich active and unconfirmed saved histories through supported APIs.
> Retain immutable record bytes, reproducible generation and schema-validated artifact provenance.
> Make complete state, producer identities, history and existing decisions a permanent regression
> contract through load, copy-only resave, complete-record transfer, recipient reopen and exports.
> Exercise the contract through existing Linux/Windows CI, obtain independent engineering review,
> merge on green exact-head checks and verify resulting main, then stop. This closes a durable
> coverage gap, not a demonstrated current data-loss defect. Preserve all evidence/confirmation
> gates, public-release guards and frozen R-002. No personal testing, qualifying reviews, new
> publication, deployment, outreach, parity feature queue or repeated R-002 investigation.

**Executed historical-analysis revision-label goal — closed by PR #273:**

> Create and pursue one bounded ScopeProof report-correction goal. Reproduce the CSV/HTML
> revision-label error using an explicitly selected retained analysis from the immutable native
> v0.2.6 corpus. Render the validated bundle's recorded criteria revision, including `unknown`,
> without fabricating a current ReviewState. Preserve current-state labels, pending-report denial,
> analysis-only boundaries, producer/history provenance, schemas, deterministic gates and frozen
> R-002. Add regressions, run required automated checks at the existing 95% coverage floor and
> packaged journeys, obtain independent engineering review, merge on green exact-head CI and
> verify resulting main, then stop. Keep source at unpublished `0.2.7.dev0`; public v0.2.6 is
> unchanged. No personal testing, qualifying reviews, new release, deployment, outreach or
> additional report format/download path.

**Executed browser synchronization goal — closed by PR #274:**

> Create and pursue one bounded ScopeProof browser-observer investigation. Preserve the captured
> CI timeout and passing rerun evidence; attempt a bounded natural reproduction and keep those
> observations separate from clearly labelled controlled signal-loss replay with the real installed
> app. Repair only the demonstrated test synchronization defect: use the server-computed saved
> review ID commit outcome, retain the empty/disabled precondition, actual validated reopening and
> saved-state/history assertions, and keep the same timeout. Do not relax the generic observer,
> add blind retries or change product/core/gate behavior. Preserve source `0.2.7.dev0`, public v0.2.6,
> frozen R-002 and native records. Run required automated checks at the existing 95% coverage floor,
> independently review, merge on green exact-head CI and verify resulting main, then stop. Do not
> claim the exact natural Streamlit mechanism is known. No personal testing, qualifying reviews,
> new release, deployment, outreach or new product feature.

**Executed website alignment goal — closed by PR #275 and separate publication:**

> Create and pursue one bounded ScopeProof evaluation-entry goal. Verify live main and public
> release identity; close PR #274 in current guidance. Correct the existing static page to
> distinguish public v0.2.6 and unpublished 0.2.7.dev0, route readers to the evaluation guide,
> and explain saved decisions, offline HTML handoff and revisiting. Preserve earlier constructed
> media with accurate scope, evidence boundaries, evaluation-only rights and dormant Stage 3.
> Check desktop/mobile private previews, links, existing contracts and required CI; independently
> review, merge on green exact-head checks and verify resulting main. Preserve manual-only Pages.
> No personal testing, qualifying reviews, publication, deployment, outreach or new feature.

**Bounded no-install sample goal — retain as a reproducible prompt:**

> Create and pursue one ScopeProof evaluation-artifact goal. Generate a self-contained HTML report
> with the verified public v0.2.6 exporter from the existing immutable constructed active record.
> Keep Action required and final acceptance No; add only a prominent simulation/synthetic-link
> disclosure and separately bind input, recipe, raw export and presented bytes with strict Pydantic
> provenance. Link the repository download before installation in README/evaluation guide. Verify
> offline desktop/mobile rendering and no network, automate tests and independent review, merge
> after exact-head checks pass and verify resulting main and public download. Preserve frozen
> benchmarks and historical records. No package release, Pages deployment, personal testing,
> qualifying reviews, outreach or Stage 3 claim. Stop after this artifact; no new feature queue.

**Authorized final v0.2.7 publication goal:**

> Rebuild final `0.2.7` artifacts from fixed final-version source; recheck artifact hashes,
> compatibility, automated tests, independent engineering review and exact-head/resulting-main CI. Publish only that
> downloadable evaluation release, then independently fetch and verify the public wheel, source
> archive and checksum manifest and repeat isolated installed checks. Preserve evaluation-only
> positioning. Do not deploy, contact participants or claim genuine-use evidence or Stage 3.

The implementation notes below describe each historical milestone. Their then-unreleased wording
is dated evidence; the current priorities and version guide above govern the present direction.

## Current operating decision

**Current source/package version is 0.2.10.dev0**, unpublished. The published, publicly verified
`0.2.9` evaluation release comes from `33e4a714305b6fadfbe503484eda06215a04c6c2`. Its
[Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9) records the final source and archives. The
[evaluation guide](docs/evaluation-guide.md#what-is-verified-and-what-is-missing) records completed
public-download and installation verification. Earlier verified
[v0.2.7](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7) and
[v0.2.6](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.6) retain their own release
sources and checks. The private `0.2.7.dev0` candidate remains historical and unpublished.
The [v0.2.4 verification record](docs/releases/v0.2.4-public-verification.md) and the
[PR #221 private candidate guide](docs/releases/v0.2.5-evaluation-candidate.md) preserve their
own source and artifact identities.
The [native saved-review upgrade rehearsal](docs/research/2026-10-29-v023-v024-upgrade.md)
verified one constructed published-v0.2.3 writer → published-v0.2.4 reader history: original
facts and linked decisions survived, while missing changed-file inventory correctly changed
both old Ready gates to Needs review. That question is closed and required no product fix or
policy change. The [covered-suite maintenance record](docs/audits/2026-10-29-verification-performance.md)
addresses observed verification delay with a measured CI-only engine change, unchanged coverage
accounting and all existing gates. That CI-only question is closed by merged PR #218. The
[dependency-floor assessment](docs/audits/2026-10-29-runtime-dependency-floor.md) then found that
the historical Streamlit minimum cannot use the maintained Pillow baseline, and reproduced a
separate browser upload defect at exactly 1 MiB. Current install guidance names the maintained
dependency constraints, including the locked Pydantic baseline after broader source checks exposed
R-002 strict-validation failures at Pydantic 2.8.0. The published package's metadata still permits
that incompatible older combination in v0.2.4. PR #219 integrated the upload repair shipped in v0.2.5, letting the
full-size artifact reach the unchanged fail-closed parser limit, with unit and installed-browser
regressions. The [source declaration alignment](docs/audits/2026-10-29-dependency-baseline-alignment.md)
now enforces the maintained Pydantic, Streamlit and direct Pillow floors, retaining all resolved
lock versions. These are verified baseline choices, not proven earliest compatible versions.
The older-stack
browser observation remains partial because its saved-review selector differs from the current
test helper; it is not a full compatibility pass. The upload, dependency, CI and candidate
preparation questions are closed. The v0.2.6 distribution and public verification are complete.
PR #272 closed the native released-writer compatibility contract and PR #273 closed CSV/HTML
revision labels. PR #274 closed its bounded browser wait repair; PR #275 and the separately
authorized exact-revision Pages publication closed the website milestone. PR #276 completed
the no-install constructed report example. PR #277 completed the measured saved-history
validation repair. PR #278 completed final v0.2.7 build/distribution; current-entry alignment and
the separately authorized Pages publication are described in the
[current priorities](#current-priorities--2026-11-07). This remains evaluation
distribution, not a Stage 3 beta. No personal testing or qualifying reviews are required. No further release,
deployment, outreach or participant program follows automatically.

Maintain the confirmed-criteria → exact-head candidate evidence → missing evidence → reviewer
decisions → re-review workflow. Its usefulness and primary-operator hypothesis (engineer or
technical QA reviewer, with a PM or requirements owner receiving the report) remain unvalidated.
The [market comparison](docs/commercialization/market-comparison-2026-11-02.md) documents substantial
overlap, including Tiden, CodeRabbit, Qodo, Qase, Spec Kit, and Kiro; it supports no novelty or
superiority claim.

On 2026-10-30 the owner asked to review product gaps and continue development instead of repeating
maintenance and release preparation. Stage 2 therefore follows named reviewer outcomes with
automated acceptance evidence. Finish the selected milestone, its checks and current-document
alignment before selecting another item. Do not generate an endless queue, repeat closed
investigations or request participant reviews to create activity. Additional adapters,
authenticated identity and integrations remain separately scoped options.

## Current release and validation state

The GitHub Release record is authoritative for publication availability.
[Published v0.2.9](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9) points to `33e4a714305b6fadfbe503484eda06215a04c6c2`.
The [evaluation guide](docs/evaluation-guide.md#what-is-verified-and-what-is-missing) records
completed public verification. Current source reports `0.2.10.dev0`, unpublished. Earlier verified
[v0.2.7](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7) and
[v0.2.6](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.6) retain their own sources and
checks. ScopeProof v0.2.5 is published as an earlier verified release. Historical private
`0.2.7.dev0` and `0.2.6.dev0` candidates retain their recorded identities.
The permanent native v0.2.6 regression corpus is engineering evidence only and does not create
independent-use evidence, another release or Stage 3 credit.

The table and integration notes below preserve dated engineering references. They are not a
moving-head ledger. The PR #247 resulting-main baseline (`5b9860b`) has twenty-five browser checks: eleven installed-wheel
Chromium cases, eight constructed Streamlit selection checks, and six helper/capture checks.
Dated five-check CI results below remain
historical results, not current suite counts.

The [2026-10-28 browser maintenance investigation](docs/audits/2026-10-28-browser-maintenance.md)
separates reproduced helper/download defects from the original missing-dropdown trigger, which
remains unexplained. That bounded maintenance did not change stage or release status.

The [2026-10-30 JUnit selection follow-up](docs/audits/2026-10-30-junit-browser-recovery.md)
records the recurring multiselect verification failure and bounded helper recovery. It adds no
product milestone or genuine-use evidence; the original popup-disappearance cause remains unproven.

The [2026-10-28 CI maintenance slice](docs/audits/2026-10-28-ci-required-gate.md) addresses
documented skipped-dependency gate risk and observed serial verification delay. The unchanged
engineering workload runs independently; the final required `verify` check accepts only success
from all five engineering lanes. This does not reduce verification or create a feature queue.

The owner-authorized [CSV decision-handoff slice](docs/superpowers/specs/2026-10-29-csv-decision-handoff-design.md)
addresses a reproduced product gap: CSV previously omitted the review-level reason and next action
when accepted criteria still required final acceptance. Six appended JSON-array columns preserve
the existing gate context on each criterion row. This is included in published v0.2.4 and remains
engineering evidence only; it does not advance Stage 3 or change the historical v0.2.3 package.

The [candidate-selection completeness slice](docs/superpowers/specs/2026-10-29-candidate-selection-completeness-design.md)
discloses eligible, shown and omitted candidate counts around the unchanged eight-candidate
selector. Historical counts remain unknown. This adds explanation across the workbench and
exports without changing retrieval, gate decisions, frozen research or stage status.

<details>
<summary>Release baseline and dated integration references</summary>

The rows below preserve dated integration and pre-v0.2.4 preparation snapshots. Their source
versions and availability statements are historical; use the candidate guide and GitHub Releases
for the current source identity and publication availability.

| Area | Snapshot state |
|---|---|
| Published install | v0.2.3 GitHub Release with wheel, source archive, and checksum manifest |
| Active source line | Unreleased `0.2.4.dev0`; no v0.2.4 release, tag, or package publication exists |
| Post-PR #207 resulting-main snapshot (2026-10-27) | `8f01cf237b75da30796d1879f3fbde7b8a5ef6d5`; [CI run 40431365174](https://github.com/YuzeJ21/Scope-Proof/actions/runs/40431365174) passed 2,581 tests, 2 intentional skips, 95.0534% unrounded coverage, and 5/5 packaged-browser checks. Pages did not run or create a deployment for this merge. See the [dated engineering record](docs/portfolio/2026-10-27/verification.md). |
| Post-PR #202 resulting-main snapshot (2026-10-26) | `e1f798a05940c39f9aea1f7fbf62ece5f4f7b73e`; [CI run 40204676870](https://github.com/YuzeJ21/Scope-Proof/actions/runs/40204676870) succeeded with 2,523 passed, 2 intentional skips, 95.06% coverage, and 5/5 packaged-browser checks |
| 2026-10-25 observed main | `f586d90b72a14fd19d5a0add01f3d05532a88955`; integrity and portfolio draft work remains separate from the published v0.2.3 release |
| Post-PR #193 resulting-main snapshot (2026-08-13) | PR #193 product-source baseline at `432371c4faec0b790f70fec32b4d3fc4d5132cfa` (PR head `8bb407079a0ff7098d2fc18af3d75b216725df2e`, base `9426e8714ffd2c3742bb074ae26fc788f1049c63`) |
| Post-PR #196 resulting-main snapshot (2026-08-17) | Exact PR #196 head `5a6a25a6dff23cdfa8dcb4023b83144078620610` landed in merge `8387156fd6f6e90eef7caf58881b0cc5bb62b111`; hosted resulting-main CI run [`32093041685`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/32093041685) succeeded as the exact-head engineering record |
| Post-PR #197 resulting-main snapshot (2026-08-18) | Exact PR #197 head `5a69af4e92e2720adc524a32ea8c4eb94d013cb8`, base `8387156fd6f6e90eef7caf58881b0cc5bb62b111`, and merge `789950dc63d80ec24d8bca5974a3ae52955b1c4f`; resulting-main CI [`32194734107`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/32194734107), CodeQL [`32194733033`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/32194733033), Pages [`32194734125`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/32194734125), and base-advance [`32194734440`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/32194734440) succeeded as the dated engineering record. PR #197 owner workflow consolidation is complete and does not claim customer validation. |
| Verified product baseline | PR #184 release integration landed on `main` at `448c42758ea139bf9203cbf1bb04b02b02ae412c` |
| Product verification | Full product-code verification is bound to `fb74d4bbb402f4de3e2fabb56ce28c948214f8c2`; package, install, installed-benchmark, and health artifacts are bound to `81598899fcd85df58ab22f9212f2e8382f4a5e5f`. |
| Release integration evidence | PR #184 release integration at `448c42758ea139bf9203cbf1bb04b02b02ae412c`; exact-main CI, CodeQL, and Pages all succeeded, and `origin/main` matched at the 2026-08-08 branch-start snapshot |
| Integration authority | PR #184 exact-main CI run `30854382641`, CodeQL run `30854382413`, and Pages run `30854382659` verify the release integration |
| Historical source integration | PR #183 integrity/reviewer-loop source merge at `cd362a85a558645a0f56d6540f6bf035e5821809`; runs `30847416893`, `30847415556`, and `30847417705` remain historical source-integration evidence |
| Snapshot verification | Hosted resulting-main CI run [`31704668247`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/31704668247) at exact PR #193 tree `432371c4faec0b790f70fec32b4d3fc4d5132cfa` recorded 2,251 passed, 2 intentional skips, and 95.22% coverage |
| Snapshot engineering checks | Resulting-main CI run [`31704668247`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/31704668247) covers Python 3.11, Python 3.13, Windows, installed-wheel, deterministic benchmark, and packaged-browser checks; CodeQL run [`31704666031`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/31704666031) and Pages run [`31704668164`](https://github.com/YuzeJ21/Scope-Proof/actions/runs/31704668164) also succeeded |
| Product validation | Stage 1 closed as not pursued with every count at zero; owner-led Stage 2 is active without customer-validation claims |

Verify live GitHub and current release records before relying on publication state. Engineering
milestones may proceed through owner-led Stage 2, but they remain engineering evidence rather than
customer validation.

After the v0.2.3 release, PR #185 merged core-backed CLI lifecycle parity and packaged Chromium
proof at `30177733ef312ced22e6a2e57e3df6fdb1e92507`; PR #187 merged Python 3.13 plus bounded
keyboard/focus and zoom engineering evidence at `c548759b5464ad5bb98baf1e996397f241dfc455`; and
PR #188 merged verified-public provenance enforcement at
`077f9351283b319b82854ad1df95eac7ce614e21`. CLI lifecycle parity is implemented;
verified-public provenance enforcement is implemented. These changes form the `0.2.4.dev0`
development line and earn no Stage 1 credit.

PRs [#199](https://github.com/YuzeJ21/Scope-Proof/pull/199) through
[#202](https://github.com/YuzeJ21/Scope-Proof/pull/202) merged the bounded JUnit adapter,
urllib3 and GitPython lock updates, and the integrity work. The resulting-main
[CI run 40204676870](https://github.com/YuzeJ21/Scope-Proof/actions/runs/40204676870)
succeeded at `e1f798a05940c39f9aea1f7fbf62ece5f4f7b73e` with 2,523 tests passed,
2 intentional skips, 95.06% coverage, and 5/5 packaged-browser checks. The
[2026-10-25 integration disposition](docs/audits/2026-10-25-integrity-integration-disposition.md)
remains a historical pre-merge review. These changes are on the unreleased `0.2.4.dev0`
development line and provide engineering evidence only.

PR #189 established the post-release development identity; PR #190 preserved comparison
relationship integrity; PR #191 remediated the GitPython dependency and security issue; PR #192
bounded same-origin GitHub pagination; and PR #193 hardened cross-platform identity-bound alpha
storage. The dated post-PR #193 resulting-main snapshot at
`432371c4faec0b790f70fec32b4d3fc4d5132cfa` is the PR #193 product-source baseline, not a
declaration of perpetually current `main`. These are engineering changes on `0.2.4.dev0`, not a
new published release; v0.2.3 remains the published release and none earns Stage 1 credit.

PR #194 aligned the dated status record without turning it into a moving-head claim; PR #195 closed
Stage 1 as not pursued and activated owner-led Stage 2 without customer-validation claims; PR #196
added the exact-head informational Check lifecycle with bounded default-base repair; and PR #197
completed owner workflow consolidation. PR #198 adds blocker-first decision-handoff ordering and
places the selected criterion evidence and controls before the secondary evidence matrix as a
bounded Stage 2 follow-up. This remains Stage 2 engineering work and does not claim customer
validation.

The current bounded JUnit adapter slice adds the first separately typed, non-executing evidence
adapter across the core, CLI, local workbench, saved records, exports, comparison, and installed
browser proof. It accepts only bounded local bytes, stores sanitized exact-head and criteria-bound
context, requires explicit human mapping, and never changes gate inputs or creates E1–E4, CI,
runtime, decision, acceptance, correctness, or customer-validation claims.

</details>

### Verification and evidence boundaries

- Engineering checks do not prove acceptance-criteria correctness.
- CI Windows evidence is not a real Windows desktop workflow.
- Browser automation is not screen-reader or WCAG-conformance evidence.
- Reviewer identity remains asserted, not authenticated.
- The GitHub Action remains opt-in and informational. Its neutral-only
  `ScopeProof evidence summary (informational)` is exact-head and criteria-source bound, is not a
  required branch-protection check, and does not create customer validation. It does not prove
  correctness, does not prove runtime behavior, does not prove accessibility, and does not prove
  demand or adoption. Stage 1 remains at 0/5 qualifying reviews, 0/3 independent practitioners,
  0/3 public repositories, 0/3 independently observed under-ten-minute completions, and 0/2
  reuse-intent signals.
- ScopeProof never executes target-repository code.

### Storage-maintenance boundary

`atomic_files.py` is large and transactionally complex, and its existing regression coverage is
strong. Portable storage may fail closed on filesystems without required hard-link behavior, and
ambiguous filesystem ownership must be preserved rather than deleted. Future filesystem-behavior
changes require a separate design, test-first decomposition, and owner approval; do not weaken
identity-bound cleanup or atomicity to simplify the implementation.

## Stage 0 — Reviewer-first product reset

Status: prior PR #177 repairs remain historical engineering evidence. PR #180
merged the exact-head runtime-evidence repair, PR #181 aligned the
documentation, PR #182 merged product convergence, and PR #183 merged the
integrity/reviewer-loop source work. PR #184 then merged the v0.2.3 release
integration at `448c42758ea139bf9203cbf1bb04b02b02ae412c`; the peeled tag and
release baseline resolve to the same commit. `origin/main` also matched at the
2026-08-08 branch-start snapshot. The GitHub Release record is
authoritative for publication availability. None of this engineering evidence
advances Stage 1, which remains at zero.

- [x] Acceptance-coverage vocabulary separates candidate strength from reviewer decisions.
- [x] Standard flow is public PR → confirmed criteria → coverage → decisions → export.
- [x] Live reviews and genuine-alpha records require an explicit verified-public repository fact;
  private, ambiguous, and legacy-unverified sources fail closed for Stage 1.
- [x] Enforce at the core boundary that manual verification records runtime
  evidence and its decision atomically, and reject unpaired reconstructed
  bundles or states at every trusted boundary.
- [x] Enforce at the core boundary that final acceptance requires complete
  ingestion, passing observed CI, and a current accepted decision for every
  criterion.
- [x] Encode unchanged-candidate paths, transmit the exact head SHA separately,
  and reject malformed or unanchored candidate responses.
- [x] Bind every effective E3/E4 manual decision to one immutable runtime
  evidence ID and matching repository, PR, head, criterion, reviewer, and level.
- [x] Migrate version 1/2 records to version 3 without inventing manual links;
  legacy-unlinked decisions remain auditable and require reconfirmation.
- [x] Bind each new criteria confirmation to an immutable source URI, optional
  revision, exact source-text digest, ordered normalized-criteria digest,
  confirmer, and timestamp. Version 1–3 records migrate to version 4 without
  invented provenance and remain fail-closed until reconfirmed.
- [x] Project runtime identity through the workbench and JSON, Markdown, CSV,
  and HTML exports while retaining Pydantic validation.
- [x] Project criteria-source provenance through the CLI, advanced Action,
  workbench, alpha record, local persistence, and all validated exports.
- [x] Reject malformed or cross-object gate input deterministically before it
  can be evaluated, including duplicate identifiers, coverage mismatches,
  foreign resolution identifiers, and provenance-digest contradictions.
- [x] Bind qualifying alpha outcomes to a fully revalidated saved review,
  genuine public-GitHub origin, exact PR head, criteria snapshot, and immutable
  one-time outcome; fixture, demo, research, and legacy-unknown origins remain
  ineligible.
- [x] Provide an offline confirmation-preparation command that calculates
  exact requirement hashes, refuses overwrite, and never needs a paid API.
- [x] Simplify the workbench and public-alpha surfaces with supported theme
  settings and progressive disclosure while preserving safety copy, focus
  treatment, and deterministic gate behavior.
- [x] Clean the public product page for desktop and narrow screens, including a
  readable mobile header and a valid local favicon without changing the
  evidence boundary.
- [x] Optional alpha feedback stays separate, local, consent-controlled, and off by default.
- [x] Re-review comparison preserves both bundles and reports head, evidence, decision, and status
  changes.
- [x] The GitHub Action remains an advanced, non-default preview.
- [x] **Software license decision:** the evaluation-only use policy remains unchanged and no
  open-source license is granted.

## Completed engineering evidence — does not advance Stage 1

- [x] R-001 records a hash-bound public-PR engineering comparison with corrected observed-CI
  aggregation and explicit E2 eval-definition intent. It does not establish test execution,
  runtime verification, acceptance, or Stage 1 credit.
- [x] R-002 records a deterministic 20-case, 12-repository static baseline with frozen
  benchmark-owner research criteria and labels, immutable references, zero unexpected Ready
  outcomes, and two identical offline runs.
- [x] R-002 executed 20/20 cases with zero failures, skipped cases, or rerun mismatches. It
  recorded 18/22 benchmark-label candidate precision, 5/20 criterion candidate coverage, and
  41/41 missing-evidence explanation completeness.

These cases, repositories, outcomes, and timing contribute zero genuine Alpha reviews,
participants, repositories, timing observations, False Ready rate evidence, or reuse signals.
R-002 is engineering evidence only. It contributes to owner-led engineering work but not customer
validation or optional external-discovery evidence.

## Current engineering track — v0.2.3 Evidence Quality

Status: the earlier candidate and PR #177 repairs remain merged history. PR #179
merged the first workbench UX change, PR #180 merged exact-head runtime-evidence
hardening, PR #181 aligned post-merge documentation, PR #182 merged product
convergence, and PR #183 merged the integrity/reviewer-loop source work at
`cd362a85a558645a0f56d6540f6bf035e5821809`. PR #184 merged the published
v0.2.3 release integration at `448c42758ea139bf9203cbf1bb04b02b02ae412c`.
The GitHub Release record is authoritative for publication availability. This
engineering and release work earns zero Stage 1 credit.

- [x] Add validated retrieval outcomes and one deterministic diagnostic per criterion.
- [x] Record searched terms, identifiers, paths, evidence types, inspected-line counts, filtering
  counts, and accepted-candidate counts without changing retrieval behavior.
- [x] Persist diagnostics in new reviews while preserving historical reviews without inventing
  diagnostics.
- [x] Render diagnostics in the workbench, CLI-created reviews, constructed demo, and Markdown,
  JSON, CSV, and HTML exports.
- [x] Prove existing evidence IDs, scores, references, findings, and gate decisions are unchanged.
- [x] Prove the completed R-002 canonical inputs and result remain byte-identical.
- [x] Classify R-002 misses only after diagnostics exist. Convert genuine retrieval defects into
  separate constructed regression fixtures.
- [x] Reject ineligible final-acceptance and unpaired manual-verification
  events in the core lifecycle, with regression coverage.
- [x] Preserve exact-head candidate retrieval across URL metacharacters and
  Unicode paths, with request-level regression coverage.
- [x] Require immutable runtime identity for new E3/E4 records and fail closed
  on duplicate, missing, foreign-repository, wrong-PR, wrong-head, or mismatched
  resolution links.
- [x] Keep legacy runtime history visible while deterministically requiring
  active-head reconfirmation instead of guessing an association.
- [x] Show complete passing CI observations with skipped checks as an explicit
  visible limitation without changing their deterministic check state.
- [x] Restore autosave recovery for bundle-less revised reviews with stale
  criterion-detail drafts, without mutating review state or enabling exports
  before reanalysis.
- [x] Require an exact, typed criteria-source snapshot before new analysis,
  automated review, export, alpha outcome, or final acceptance can proceed.
- [x] Preserve legacy version 1–3 records without fabricating provenance and
  require explicit source reconfirmation before they can regain eligibility.
- [x] Reduce first-use and public-alpha page density without hiding evidence,
  limitations, labels, controls, or the reviewer confirmation step.
- [x] Fail closed when GitHub provides no inspectable changed-file patch instead
  of treating a missing patch as a complete empty file.
- [x] Restore saved-review source identity for a one-click current-head check,
  connect matrix cards to criterion detail, and require a note for acceptance
  below the required candidate-evidence level.
- [x] Make all five re-review candidate classes inspectable in the workbench and
  add validated comparison Markdown and JSON downloads.
- [ ] Freeze a new holdout before using it to evaluate a retrieval algorithm change. R-003 design
  is complete; cohort generation and later criteria and label confirmations remain distinct
  evidence-integrity gates.
- [x] Complete fresh packaging, clean-install, and a bounded accessibility and platform audit in
  the available environment before calling v0.2.3 an internal release candidate; unsupported
  environments and interactions remain explicitly unverified.
- [x] Keep publication as a separate owner-controlled decision.

Do not retune against the frozen R-002 cohort, weaken thresholds, add model-generated verdicts, or
promote search diagnostics into evidence or correctness claims.

The [earlier status audit](docs/releases/v0.2.3-status-and-next-stages.md) retains the feature
ledger before v0.2.5. See [current priorities](#current-priorities--2026-11-07) for the next stage.
Current official-source
competitive research is maintained separately in the
[current official-source market comparison](docs/commercialization/market-comparison-2026-11-02.md).
Historical current-main package, security, and environment evidence is recorded
in the [post-merge release-readiness audit](docs/releases/v0.2.3-post-merge-release-readiness.md).
The merged product-tree evidence is recorded in the
[exact-head verification audit](docs/audits/exact-head-runtime-evidence/verification.md).
The merged PR #182 convergence source and its deliberately separated
historical-candidate exact-target evidence are recorded in the
[product-convergence verification audit](docs/audits/v0.2.3-product-convergence/verification.md).
The merged PR #183 ingestion and reviewer-loop source evidence is recorded in the
[integrity and reviewer-loop verification audit](docs/audits/v0.2.3-integrity-reviewer-loop/verification.md).

## Stage 1 — Genuine public alpha

Status: `closed_not_pursued_by_owner`.

Stage 1 did not pass. On 2026-08-14, the owner chose not to pursue the external public-alpha
program. Closure changes no measured count, satisfies none of the former exit conditions, and
creates no customer, adoption, usability, timing, reuse, demand, pricing, or willingness-to-pay
evidence.

Current measured state:

- 0/5 qualifying reviews.
- 0/3 independent practitioners.
- 0/3 public repositories.
- 0/3 independently observed under-ten-minute completions.
- 0/2 reuse-intent signals.
- Zero participant False Ready observations across zero participant reviews; this is
  not a validated False Ready rate.

Former exit conditions, preserved as unmet historical targets:

- [ ] Five completed reviews on genuine public pull requests.
- [ ] At least three independent practitioners across product, QA, or engineering roles.
- [ ] At least three public repositories.
- [ ] At least three participants reach an inspectable coverage report within ten minutes.
- [ ] Misleading candidate matches and material friction are recorded, not hidden.
- [ ] Zero confirmed False Ready outcomes.
- [ ] At least two independent participants state an intent to use ScopeProof again.

Only source-owner-confirmed criteria from public requirements, a genuine public pull request, an exact reviewed head SHA, a saved
review, and a validated local outcome record count. Constructed demos, owner-authored synthetic
cases, technical smokes, release downloads, and GitHub activity do not count.

The [concierge host checklist](docs/alpha/concierge-host-checklist.md) remains available only for
optional voluntary external feedback. Using it does not reopen Stage 1 or create stage credit.

### Archived external-evidence distinctions

These distinctions remain binding if optional external research is separately authorized:

- Preparation is not outreach: prepare public, source-safe materials and qualification records
  before contacting anyone, but do not contact, recruit, or message a participant without that
  separate authorization.
- Inbound submissions are not recruited participants: retain the source and authorization path for
  each case and do not count an inbound lead as recruited use.
- Observed completion evidence is not self-reported timing: independently observe the complete
  review-to-inspectable-coverage-report interval before crediting the under-ten-minute count.
- Qualifying reviews are not demos, tests, maintainers, bots, or repository activity: only the
  documented non-owner, public-PR, source-owner-confirmed, exact-head, saved-review, validated-
  outcome path can credit a count.

## Stage 2 — Owner-led productization

Status: `owner_led_productization_active`.

The owner authorized owner-led productization on 2026-08-14 and on 2026-10-30 delegated the move
from maintenance to a short product-development queue. This status does not claim customer
validation. Each milestone addresses an inspectable gap in the implemented reviewer workflow,
with a user outcome and automated completion evidence. A gap in the implementation is a reason
for a bounded engineering improvement, not proof that practitioners need or will adopt it.

| Order and status | Reviewer outcome and current gap | Automated finish line |
| --- | --- | --- |
| M1 — implemented in source: scope-aware re-review | Explain changed-file scope across reviewed heads. Candidate-only comparison previously omitted the changed-file inventory, so an uncited file could appear without a corresponding candidate delta. | Deterministic, Pydantic-validated scope comparison in the workbench and comparison JSON/Markdown; constructed regressions for inventory differences, explicit rename metadata, unresolved paths and historical unknown inventory; relevant full-suite, coverage, lint, package/browser and exact-head CI checks. Keep gate semantics and reviewer decisions unchanged. |
| M2 — implemented in source: durable saved comparison | Reopen a saved review and explicitly select another saved record or a retained compatible historical analysis. Changed heads can live in distinct saved records. | Validated read-only selection bound to both saved-state fingerprints; explicit compatibility checks; stale selection/download invalidation; unchanged saved JSON bytes and decisions; core, AppTest and installed-browser restart/reopen/download regressions. |
| M3 — implemented in source: reviewer-selected references | Explicitly cite an already-ingested exact-head static location omitted by conservative matching, with criterion mapping, reviewer and rationale, and audited correction/withdrawal. Usefulness remains unvalidated. | Separate non-gating, Pydantic-validated references/events; source/fingerprint/provenance checks; bounded selection/history; safe v7 persistence and legacy rejection; core, report, AppTest and installed-browser save/restart/reopen/download regressions. Preserve automatic findings, confidence, scope coverage, decisions and runtime truth. |

M1 is implemented by [PR #222](https://github.com/YuzeJ21/Scope-Proof/pull/222); its review and
exact-head integration checks are recorded there. Finish its outcome, regression coverage,
required checks and documentation, then stop that slice. M2's source implementation now restores
explicit saved-baseline access without reanalysis or a record-format change. M3 adds separately
attributed non-gating static references under its [bounded design](docs/superpowers/specs/2026-10-30-reviewer-selected-evidence-design.md).
Saved references remain viewable/exportable after reopen; new selections require matching loaded
source. They do not resolve missing automatic evidence or uncited changed files. Do not expand the queue or repeat candidate preparation to
manufacture progress. Required defect and dependency upkeep may interrupt the sequence when
needed. Do not make the owner test the product, recruit qualifying reviews or reopen Stage 1.

The verified engineering foundation includes confirmed criteria, immutable candidate references,
explicit missing evidence, fail-closed scope gates, reviewer decisions, local persistence and
exports. Independent usefulness, operator/recipient fit, repeat use and demand remain unknown.
None of these milestones supplies genuine independent-use evidence or advances Stage 3.

After PR #226, the owner authorized one bounded follow-on: **recorded selected-reference context
in saved re-review comparisons**. M3 deliberately excluded that context from comparisons; the new
source adds a separate attributed previous/current view and exact full-record presence distinctions
to the workbench and comparison JSON/Markdown. It never infers cross-head equivalence, carries a
decision forward, or changes automatic counts, findings, scope or gates. Missing historical
comparison projections stay unavailable rather than becoming invented empty snapshots. See the
[bounded follow-on design](docs/superpowers/specs/2026-10-30-selected-reference-comparison-design.md).
This completes this selected outcome, not an open-ended fourth-milestone queue. The owner then
explicitly selected **historical baselines from other saved reviews**. Unreleased source now adds a
per-record active/history selector, with record/head/revision identity and whole-record fingerprint
binding through locked preparation and downloads. Historical-only records and compatible histories
beneath incompatible active analyses remain selectable; changed records require explicit reselection,
without falling back to another analysis. See the [bounded history design](docs/superpowers/specs/2026-10-30-foreign-history-baseline-design.md).
After PR #228, the owner selected **file-scoped source reference paging**. Unreleased source now
uses an eligible-file catalog and pages of 100 eligible lines per selected file, reaching beyond
the legacy global first 1,000. Explicit line choice, exact-source/fingerprint revalidation, the
4,096-byte line and 32-reference limits, and existing source exclusions remain in force. Switching
file/page clears the line choice; static references remain non-gating. See the [bounded paging
assessment](docs/audits/2026-10-30-paged-source-references.md). This completes that selected outcome;
broader adapters, accounts, hosted processing and external validation retain separate gates.

The next owner-delegated gap review selected **continue a reopened saved analysis with matching
source**. The prior current-head reload reset the analysis even when source identity was unchanged.
Unreleased source now provides a separate explicit source attachment, preserving confirmation,
decisions, producer identity and saved bytes while enabling further static-reference selection.
Complete source/CI facts, bounded recorded unchanged paths and optimistic saved-state checks must
match. Newly observed contradictions suppress current workbench authority and exports without
rewriting the historical gate; current-head re-review remains explicit. See the
[bounded continuation assessment](docs/audits/2026-10-30-resume-reviewed-source.md).
This is the selected outcome, not a new standing queue or evidence of independent usefulness.

The owner next selected **audited correction and withdrawal of selected references**. The
unreleased source retains immutable original records and appends attributed terminal events.
Correction links a fresh source-validated replacement; withdrawal works on a reopened record
without source. Workbench, reports and saved comparisons show lifecycle status and history,
separately from original-record presence counts. New records use version 7; older records gain
no invented events and load without rewriting. Limits are 32 active references, 128 retained
records and 128 events per analysis. See the [bounded audit design](docs/superpowers/specs/2026-10-30-selected-reference-audit-design.md)
and [engineering assessment](docs/audits/2026-10-30-selected-reference-audit.md).
This completes a correction/review outcome; it creates no standing feature queue or Stage 3 credit.

The next owner-delegated gap review selected **find saved reviews by validated recorded details**.
Unreleased source now offers explicitly loaded ten-record pages and page-scoped search by
repository, PR, head, revision or ID, shared by reopen and foreign-comparison selection.
Preview work is capped at 1 MiB per record and 10 MiB per request. Unavailable previews retain
ID-only access; direct reopen keeps full validation. Filename/owner identity and preview-state
checks prevent retargeted or stale choices. History selection, evidence, gates and record v7
remain unchanged. See the [bounded discovery assessment](docs/audits/2026-10-30-saved-review-discovery.md).
This completes another selected reviewer outcome without a persistent index, release or Stage 3 claim.

The next owner-delegated gap review selected **inspect recorded reviewer decision and runtime
context in compatible comparisons**. Previously, comparison reduced criterion resolutions to
decision labels, hiding same-label changes in notes, attribution or linked observations. Unreleased
source now provides separately validated previous/current snapshots in the workbench and comparison
JSON/Markdown, with complete latest criterion resolutions and retained runtime records. Complete
record distinctions remain separate from existing enum deltas, candidate changes, decision-review
logic and gates. Explicit runtime links are preserved; legacy links remain unknown. Review-level
final acceptance and full event history are outside this slice. See the [bounded assessment](docs/audits/2026-10-30-decision-context-comparison.md).
This completes the selected reporting outcome without changing record v7, release status or Stage 3.

The next owner-delegated gap review selected **inspect and hand off one retained historical
analysis without a compatible active analysis**. Saved data was intact, but comparison-only access
excluded pending records with no active bundle and changed criteria. Unreleased source now provides
an explicit read-only history selector, historical-only JSON/Markdown and separate producer/current
validation identities. Full-record/history-position/analysis fingerprints and callback leases reject
stale or retargeted choices. Unknown revisions remain unknown; missing historical provenance keeps
reports unavailable under existing policy. Current drafts, active analysis, decisions, gates,
comparison compatibility and record v7 stay unchanged. See the [bounded assessment](docs/audits/2026-10-31-historical-analysis-inspection.md).
This completes one inspection/handoff outcome without a new release, standing queue or Stage 3 claim.

The next owner-delegated gap review selected **inspect saved requirements changes**. Revising
requirements archives the analysis, while evidence comparison correctly refuses changed criteria.
Unreleased source now compares one explicitly selected retained analysis's criteria with the current
saved revision, even while unconfirmed. Complete field/position/source/provenance distinctions and
requirements-only JSON/Markdown remain separate from evidence comparison. Same IDs are recorded
keys, not semantic continuity; unknown provenance stays unknown. Exact saved-state and both snapshot
fingerprints plus deferred leases reject stale selections. No decision carry-forward, criteria
confirmation, analysis, storage mutation or gate change occurs. See the
[bounded assessment](docs/audits/2026-10-31-criteria-revision-changes.md).
This completes one requirements-inspection outcome; publication and Stage 3 retain separate gates.

The next owner-delegated gap review selected **find static references by source content before
choosing a line**. The existing chooser exposed line numbers before excerpts. Unreleased source
now supports literal, case-insensitive search across eligible lines of one explicitly selected,
already-ingested file. Counts and bounded 100-line physical-coordinate previews precede explicit
selection; no match selects nothing, and query/file/page/context changes clear dependent choices.
Existing eligibility, exact-head append checks, attribution, static/non-gating boundaries, record
v7 and frozen research remain unchanged. This is source navigation, not a retrieval algorithm or
repository-search claim. See the [bounded assessment](docs/audits/2026-10-31-source-reference-search.md).
This completes one source-selection outcome without a release, standing queue or Stage 3 advance.

The next owner-delegated gap review selected **headless retained-analysis handoff**. The local
workbench could inspect/export retained history, while CLI export required current criteria and
could not select a historical position. Unreleased source now provides a typed `history` metadata
catalog and explicit `export-history` JSON/Markdown with a mandatory saved-state fingerprint and
one-based position. Existing historical services recheck owner, full state and analysis identity;
the consumer lock covers rendering/publication. Pending criteria stay unconfirmed, missing
historical provenance still blocks full reports, output creation is atomic/no-overwrite, and saved
bytes, decisions and gates stay unchanged. See the [bounded handoff assessment](docs/audits/2026-10-31-cli-historical-analysis.md).
This completes one automatic-workflow outcome without publication, a standing queue or Stage 3 credit.

The following owner-delegated review selected **headless saved requirements-change handoff**.
After historical CLI export, scripts still could not explain the old-versus-current saved criteria
when evidence comparison correctly refused changed or pending requirements. Unreleased source now
adds `export-criteria-changes`, reusing the existing history catalog, explicit position/full-state
fingerprint, requirements-only services and JSON/Markdown policy. Missing provenance remains
unknown without relaxing full acceptance reports; pending criteria stay unconfirmed. Lock-bound
publication and atomic no-overwrite output preserve saved bytes, decisions and gates. See the
[bounded requirements handoff assessment](docs/audits/2026-10-31-cli-criteria-changes.md).
This finishes one selected script-recipient outcome, not an ongoing parity queue or Stage 3 claim.

The next owner-delegated review selected **recorded final acceptance in comparisons**. Existing
gate labels and criterion-decision context did not expose the recorded review-level flag; two
Conditional analyses can differ in acceptance. Unreleased source now adds separate typed
previous/current values with owning identities and derived change status to the workbench and
comparison JSON/Markdown. Older missing context remains unavailable. Analysis snapshots do not
retain acceptance actors, times, rationale or event association, so those stay explicitly unknown;
No is never translated into revoked or never accepted. Gates, decisions, v7 records and frozen
research remain unchanged. See the [bounded inspection assessment](docs/audits/2026-11-01-recorded-final-acceptance.md).
This completes one informational outcome without a release, standing queue or Stage 3 advance.

The next owner-delegated gap review selected **inspect loaded changes before a file-scope
decision**. The existing form showed names and prior decisions but no source beside its explicit
within/outside choice. Unreleased source now provides a source-bound, read-only diff preview with
base/head coordinates, rename metadata and bounded 100-record pages. Skipped/truncated or
ambiguous content remains unavailable; overlong records have explicit omissions. Switching files
clears dependent decision drafts, and review/source changes clear the target. Reopened records
without source retain explicit unavailability and the existing matching-source attachment path.
This changes no saved decision, citation, gate, record version or frozen research. See the
[bounded assessment](docs/audits/2026-11-01-scope-file-inspection.md). This completes a direct scope
inspection outcome, not a standing parity queue or evidence of genuine independent usefulness.

The next owner-delegated gap review selected **map one JUnit artifact to multiple criteria before
one import**. The prior workbench mapped every selected scope only to the inspected criterion,
while duplicate-artifact protection correctly prevented importing that report again. Unreleased
source now stages explicit target/scope choices, previews the canonical assignments and supports
criterion-group removal/clear before one unchanged lifecycle append. Complete review/artifact
binding expires stale choices, overlapping ownership is rejected without changing the prior
draft, and unsubmitted choices block Save. Existing parser, duplicate protection, saved imports,
record v7, gates, decisions, runtime truth and frozen research remain unchanged. See the
[bounded assessment](docs/audits/2026-11-01-junit-multi-criterion-draft.md). Saved-import correction
is a separate future lifecycle decision; this is one completed import outcome, not a standing
adapter/parity queue or genuine-use evidence.

The next owner-delegated gap review selected **readable decision-audit handoff**. Markdown
previously reduced resolution history to target/outcome/note, and HTML omitted that history.
Unreleased source now preserves recorded event IDs, asserted actors/times, revision and
Current/Superseded/Prior revision status, evidence declarations and runtime links in both readable
formats. Append order determines applicability; timestamp order does not. Bundle-only and retained
analysis exports explicitly lack complete event history, and no historical head/provenance or
acceptance-event association is inferred. Existing validation, JSON/CSV, record v7, gates,
decisions, runtime truth and frozen R-002 stay unchanged. See the
[bounded assessment](docs/audits/2026-11-01-readable-resolution-audit.md). This completes one report
recipient outcome, without a release, ongoing format-parity queue or Stage 3 credit.

The owner next selected **consistent workbench decision-audit display** for schema-valid mixed
legacy events. The workbench and readable reports now share the same target-based field projection:
review flags stay explicit `final_acceptance=true/false`, criterion decisions retain their own
meaning, and extra recorded fields are visible as not applied to that target. Event identity,
asserted metadata, missing/empty values and timezone uncertainty remain inspectable without
reinterpreting stored history. Append order and existing deterministic status classification stay
unchanged. The [bounded assessment](docs/audits/2026-11-01-workbench-resolution-audit.md) records
isolated AppTest and installed-browser verification, including reopening/download without record
writes. This closes the concrete display discrepancy found during PR #242; it does not create a
parity queue, new release, genuine-use evidence or Stage 3 advancement.

The next owner-delegated gap review selected **retire a mistaken saved JUnit import with audit**.
Two independent source assessments reproduced that saved imports lacked a recovery action, while
draft edits only affected unsaved mappings. Unreleased source now offers whole-import withdrawal
after source-free reopening and through fingerprint-bound CLI commands. Immutable original results
and mappings remain inspectable with asserted withdrawal attribution. Workbench, readable/JSON/CSV
reports and previous/current comparisons distinguish Active/Withdrawn; withdrawal is a recorded
context change, never deletion or new runtime evidence. Existing duplicate-artifact protection and
the20-retained-import limit remain; replacement, reactivation and same-byte remapping are excluded.
That withdrawal milestone introduced v8 with explicit bounded audit arrays and v1–7 read
compatibility without fabricated events. Decisions, final flags, gates and frozen research stay unchanged. See the
[bounded assessment](docs/audits/2026-11-01-junit-import-withdrawal.md). This closes one selected
recovery outcome, without a standing adapter queue, publication or Stage 3 credit.


The owner next selected **correct mistaken saved JUnit mappings with audit**, extending recovery
beyond whole-import withdrawal. Unreleased source retains the complete original import and appends
explicit replacement mapping snapshots in the same ordered audit stream. Source-free workbench
staging and fingerprint-bound CLI commands use confirmed criteria and retained cases, with explicit
whole-import confirmation. All consumers distinguish original/effective mappings and preserve
removed/intermediate-group audit; comparison detects mapping cycles as context changes. Gates,
runtime, recorded decisions/final flags, duplicate protection and frozen research stay unchanged.
Current saves use v9; v1–8 remain readable without invented correction events or load-time writes.
Twenty retained corrections per analysis are bounded separately from twenty imports/withdrawals,
so saturated correction history cannot prevent terminal withdrawal. The
[bounded assessment](docs/audits/2026-11-01-junit-mapping-correction.md) records migration,
consumer, installed and integration evidence. No reparse/replacement/reactivation, release,
qualifying-use evidence or Stage3 advancement is included.


The next owner-delegated gap review selected **continue a reopened review after confirmed criteria
edits**. Archiving the old analysis correctly removed its current verdict, but also disabled source
attachment and prevented fresh analysis in the same review. Unreleased source now supports an explicit
matching-source continuation for confirmed pending revisions, retaining the review ID, revised
criteria, old analyses and audit. Full-state/source leases and locked completion reject stale or
conflicting input. New analysis carries no prior manual/runtime/import context or acceptance; known
complete source and bounded recorded unchanged paths remain required. See the
[bounded assessment](docs/audits/2026-11-02-pending-analysis-continuation.md). Typed CLI criteria input
and portable record transfer were considered and deferred as distinct later outcomes. This closes one
existing lifecycle workflow without creating a parity queue, release or Stage3 credit.

The [automatic source-coordinate repair](docs/audits/2026-10-30-git-source-coordinates.md)
addresses the concrete non-LF separator defect found during M3 review. It corrects new automatic
references while preserving historical evidence and frozen research; it is bounded defect upkeep,
not a fourth product milestone or a retrieval-performance claim.

PR #197 owner workflow consolidation is complete: public PR and constructed-demo entry remain
clear, explicit criteria confirmation remains unmistakable, and stable unresolved-criteria queue
actions select the matching criterion. PR #198 adds blocker-first unresolved decisions and places
the selected criterion evidence and controls before the secondary evidence matrix. This bounded
Stage 2 follow-up preserves every evidence boundary and keeps optional external research
secondary.

The bounded JUnit adapter is the first implemented non-executing adapter. Its locally supplied
results remain exact-head/provenance-bound, separately rendered, explicitly mapped, and
non-gating. Coverage summaries, contract reports, deployment records, and other adapter families
remain separately scoped future decisions.

The 2026-10-26 changed-file scope integrity work on the unreleased `0.2.4.dev0` source carries an
exact-head inventory into the deterministic gate. An uncited inspected file stays unresolved until
an attributable reviewer decision explicitly places it outside confirmed criteria, while skipped
files remain partial and historical unknown inventories fail closed. The original constructed
scope-expansion label and frozen R-002 record remain unchanged. See the
[Stage 3 readiness assessment](docs/releases/2026-10-26-stage3-readiness-assessment.md) for the
engineering evidence boundary and missing independent-use gate.

The [Stage 2 productization packet](docs/commercialization/stage2-readiness-packet.md) is the
operating boundary. External commercial discovery is optional and separate from owner-led
productization. It is not required to continue Stage 2 and needs separate owner authorization
before outreach or participant contact.

Stage 2 status does not authorize a merge, release, tag, package publication, outreach, participant
contact, R-002 retuning, R-003 generation, billing, accounts, private-repository support, hosted
source processing, generic code review, security scanning, automatic fixes, or paid APIs. Existing
explicit merge authorization remains in force; Stage 2 status itself grants no new integration
authority. Deployment is also a separate owner decision.

The [30-day Design Partner Sprint](docs/commercialization/design-partner-sprint.md) is an optional
research protocol, not a productization gate. The
[market-positioning hypotheses](docs/commercialization/market-positioning-hypotheses.md) remain
unvalidated hypotheses unless genuine attributable evidence is later collected.

## Stage 3 — Limited beta

Status: dormant and gated by a separate owner decision after Stage 2 engineering evidence is reviewed.

The 2026-10-26 readiness assessment is an engineering review only. No genuine independent repeat
use has been observed, so Stage 3 has not started.

On 2026-10-27 the owner reaffirmed that qualifying participant reviews and personal product
testing are not being pursued. Automated reviewers, browser journeys, and constructed cases must
not stand in for independent use. Stage 3 therefore remains gated under the current direction;
do not initiate outreach, a beta, or a release to manufacture progress.

Stage 3 may define a bounded release candidate or beta only through a new owner-authorized plan.
Owner-led productization cannot be presented as customer validation, and no release, tag, or
publication is implied by Stage 2 progress.

Exit conditions:

- Repeat use occurs on a later PR without project-owner prompting.
- Reviewers can explain and act on candidate status without mistaking it for correctness.
- Re-review comparison is used to inspect a changed head rather than relying on stale evidence.
- Repeated friction is classified by source loading, criteria, coverage, decisions, export, or
  integration.
- Product changes are traceable to genuine observations and have regression coverage.
- Confirmed False Ready remains zero.

## Stage 4 — Evidence-guided expansion decision

Status: gated by a separate owner decision and evidence appropriate to the proposed expansion.

Only recurring behavior can justify broader scope. Candidate directions include clearer
requirements intake, better evidence explanations, and narrower collaboration handoffs. Private
repositories, billing, accounts, and paid LLM APIs require a separate owner decision and are not
implied by beta progress. Generic code review, security scanning, and auto-fix features remain
excluded under [AGENTS.md](AGENTS.md).

Stage 4 requires a named constraint, evidence appropriate to that constraint, and separate owner
approval. Missing external evidence remains missing; engineering work does not turn into customer
evidence.

## Honest stop and pivot rules

- Stop the current slice after its named reviewer outcome and required checks are complete.
  Select subsequent work from the bounded order above; do not invent a follow-up feature, repeat
  a closed investigation or rebuild the completed candidate merely because checks are green.
- Unsupported platform rows may remain unsupported; absence of an environment is not a mandate
  for repeated attempts or for personal testing.

- Do not create synthetic validation or present constructed fixtures as human validation;
  do not invent users and outcomes.
- Do not create recurring external-evidence monitors merely to manufacture activity.
- Do not execute pull-request code or promote implementation evidence to test or runtime proof.
- Do not weaken deterministic gates to improve apparent completion.
- Do not broaden the evaluation-only use policy without a new explicit owner decision.
- If optional genuine sessions occur, preserve negative and incomplete results without rewriting
  them as productization success.
