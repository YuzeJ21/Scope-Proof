# Changelog

This file highlights user-visible changes from the active development line. Authoritative notes,
artifacts, and checksums for published versions remain on the
[GitHub Releases page](https://github.com/YuzeJ21/Scope-Proof/releases).

It intentionally does not reconstruct historical releases from memory. Consult each Git tag and
its linked release entry for the exact published source and assets.

## Unreleased

Development source is `0.2.10.dev0`.

### Local changes after draft #317

- Compare an initial upload and up to four reruns. Reopened reports retain
  warnings when numbered attempts are missing. Conflicting results stay unresolved.
- See both sources when results on the same commit disagree, including when a
  replacement file omits an earlier failure. A reported pass leaves that
  disagreement open for review. The dashboard flags these disputes while
  keeping the counts for the current input separate.
- Keep earlier failures visible when a replacement file skips a test, omits it,
  drops its mapping or only provides a result from another commit.
- Inspect the evidence, gaps and decision for a disputed test without switching
  the active decision form. Grouped HTML links disputes to the affected requirements.
- Reopen a workbench comparison offline with `ci-snapshot --saved-comparison`.
  Use `--format grouped-html` for a requirement report or `--format comparison-json`
  to move a manifest pair into the workbench.
- Append a rerun to a saved comparison for the same commit, keeping prior
  assignments and results without uploading all original files again.
- Keep equal test names from distinct JUnit report scopes separate. Recheck
  mappings prepared with older versions for named reports. Filter and assign a
  group of unmapped JUnit tests to one confirmed requirement in a single step.
- Review new, missing, skipped and reassigned tests when reusing a mapping
  template. A conflicting assignment now requires a fresh choice.
- Check explicit GitHub Actions sources and compare local ZIP fingerprints with
  artifact metadata. A different supplied checksum blocks preparation.
- See the decision, gate effect and evidence gap for each requirement in the
  grouped handoff. Revisit recorded decisions that still need work on a new commit.

### [Draft #317](https://github.com/YuzeJ21/Scope-Proof/pull/317)

- Preview flat Markdown or Jira checklists with their source lines. Confirm the wording
  before running the review. Switching from the sample to a new PR clears the sample criteria.
- Use the dashboard to locate gaps, outstanding decisions and reported CI failures.
  Compare the saved decisions and evidence for changed commits.
- Prepare a CI snapshot or rerun comparison from separate JUnit XML reports, one-run
  manifests or the original walkthrough results. Reuse mappings with explicit confirmation.
  Original reports and downloaded comparisons retain separate identities.
- See outcome changes separately from source, commit and mapping changes. Choose a
  requirement-by-requirement HTML handoff when the recipient needs test and source links
  beside the confirmed wording.
- Inspect related code and test definitions when a criterion has no automatic candidate.
  The reviewer controls selection. These suggestions cannot change acceptance.
- Preview linked issue descriptions, workflow attempts and run-level artifact metadata
  for supported public GitHub reviews on demand. Copy the inspected attempt reference
  into JUnit intake and supply the actual tested SHA separately.
- Choose one report from a local CI artifact ZIP without extracting it. Changing the
  archive or selected path requires confirmation again.
- Get specific pilot preflight guidance for an unavailable installer, an earlier kit,
  an unrecognized installer or an unavailable local port.

## 0.2.9 — Evaluation release

[Published v0.2.9](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.9) from
`33e4a714305b6fadfbe503484eda06215a04c6c2`. See the [public verification record](docs/evaluation-guide.md#what-is-verified-and-what-is-missing)
for anonymous downloads, exact hashes and fresh installation results. The earlier
`0.2.9.dev0` candidates retain their own original versions and archive identities.

Changes since public v0.2.8:

- Inspect previous/current reported outcomes directly in the workbench's CI run comparison,
  including empty or absent run assertions and changes that retain an effective test result.
- Retain an unpublished consolidated evaluation candidate from successful CI, with exact
  source/archive identities, source-built wheel parity and bindings to tested package bytes.
- Compare the workbench's displayed CI manifest with an explicitly uploaded previous
  manifest, then download the same offline comparison as the CLI. Both inputs and the
  active review bind the download; changes or pending review drafts expire older controls.
- Compare two supplied CI manifests for the same saved review with
  `ci-snapshot --previous-manifest`. The separate offline report shows changed effective
  results, test mappings and run records, cites both inputs, and leaves acceptance unchanged.
- Inspect the two-build CI handoff without installing. The maintained constructed example
  reuses the private candidate's original snapshots and inputs, adds explicit simulation labels
  and next reviewer actions, and retains acceptance status separately from CI results.
- Export a CI snapshot from a saved review and an explicit local manifest with `scopeproof ci-snapshot`.
- See CI follow-up in the workbench and offline snapshot, with one row per unresolved test and
  separate identification of criteria without a test mapping.

Stage 1 remains `closed_not_pursued_by_owner` with zero external-use evidence. Stage 3 remains
gated by genuine independent-use evidence and separate authorization.

## 0.2.8 — Evaluation release build

Published from `7c5603fc59b1e33b199a4f9b3219f11b47eeec7d`. The
[v0.2.8 Release entry](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.8) records the
final wheel, source archive, checksum manifest and completed public verification.

Changes since public v0.2.7:

- Inspect pass, failure, explicit skip, stale and unknown CI outcomes by confirmed criterion for
  the reviewed commit. Results come from an externally supplied manifest and leave the review and
  gate unchanged.
- Prepare both simulated builds with one command, then open their exact-build CI results in the
  loopback workbench. The simulator can produce and hand off manifests from a trusted local folder.
- Export a standalone read-only HTML CI snapshot for the reviewed commit, with the confirmed
  criteria, run links and manifest digest. It records external CI context separately from evidence
  and acceptance decisions.
- Require saved-review reads to match the requested record ID. Opening a review draft invalidates
  older download controls for current reports in every format.
- Candidate excerpts in new analyses use consecutive lines at the cited commit. When a diff
  omits a neighboring line, the excerpt stops at that gap.
- Reopen CLI-created reviews with E0 or E4 requirements in the workbench and display their
  saved evidence levels in the criteria editor.
- The workbench points reviewers with missing E3 evidence to the external verification form
  for the reviewed PR head.
- The workbench pauses decision and evidence submissions and local saves when fresh source
  observations conflict with a saved analysis. Review history remains available to inspect.
- New manual verification must meet the criterion's required level. A previously recorded
  E3 verification for an E4 requirement needs correction before new final acceptance.
- Final acceptance guidance shows applicable prerequisites together, including failing checks
  and unresolved changed-file scope, beside the acceptance control.
- Full HTML and Markdown review reports show the same final-acceptance prerequisites.
  Previously recorded below-level verification is flagged alongside the recorded verdict.
- A pending file-scope decision pauses local review saves and current report downloads.
  Saving or discarding the draft restores the controls with fresh download links.
- The evidence matrix filters by static candidate level or current linked external verification
  level. Cards display those levels separately and flag verification below the requirement.
- An unsubmitted file-scope decision stays with its file until saved or discarded. Diff paging
  remains available while the file selector is paused.
- Preparing a saved-review download checks the displayed saved details. If the record changed,
  refresh the details and select it again before preparing a new download.
- The criterion queue, detail, and evidence matrix explain how to supply missing E4 verification,
  inspect recorded E4, or correct an earlier below-level verification.
- Delayed external verification inputs and Save actions expire when their form is retired.
  Switching criteria cannot attach a previous form's evidence to the new criterion.

Saved-review format remains v9. Frozen R-002 inputs and results are unchanged. Simulated workflows
and package checks supply automated engineering evidence only.

## 0.2.7 — Evaluation release build

Source/package identity: `0.2.7`. The [GitHub Release record](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.7)
is authoritative for publication, final source, assets and public-download verification. Use
v0.2.7 only when that record includes the wheel, source archive, checksum manifest and completed
public verification; otherwise use verified v0.2.6. The private `0.2.7.dev0` candidate remains
historical and unpublished; its archives are not final release assets.

Changes since public v0.2.6:

- Reduce repeated event scans when validating saved histories by grouping already validated
  events once per revision (#277). Preserve event order, full validation, gate predicates,
  producer/history and all acceptance/revocation rules. Constructed local measurements are not
  latency, memory or maximum-history guarantees. See the [bounded assessment](docs/audits/2026-11-08-history-event-validation.md).
- Add a no-install constructed HTML handoff sample, generated with the verified public v0.2.6
  exporter from the unchanged native active record. Bind input/recipe/raw/presented bytes,
  prepend a simulation disclosure and link the download before installation. The report stays
  Action required with no recorded final acceptance. This repository artifact adds no application
  feature, release, Pages deployment or genuine-use evidence.
- Align the static evaluation website source with public v0.2.6 and unpublished 0.2.7.dev0,
  route readers to the evaluation guide, and explain saved decisions, offline HTML handoff and
  revisiting. Label the retained video as an earlier constructed coverage example. Source
  integration and private preview checks do not deploy the website or publish another package.
- Repair the saved-review continuation browser test's ID-commit synchronization: wait for the
  server-computed Reopen control while retaining actual validated reopening, state/history checks
  and the existing timeout. This test-only repair addresses a controlled replay of the observed
  missing rerun signal; it does not establish the precise natural Streamlit failure mechanism or
  add a product feature. See the [observer assessment](docs/audits/2026-11-07-browser-observer-reopen.md).
- Correct CSV/HTML criteria-revision labels for explicitly selected validated analysis bundles:
  use the recorded revision and preserve legacy `unknown` instead of defaulting to revision 1.
  Keep full-state labels, pending current-state export denial, producer/history provenance and
  analysis-only history boundaries. This adds no report format or workbench download control.
  See the [revision-label assessment](docs/audits/2026-11-07-historical-report-revision.md).
- Finalize package identity as `0.2.7`; public v0.2.6 and the private `0.2.7.dev0` candidate retain
  their original source, version and artifact identities.
- Add a permanent compatibility regression corpus produced by the actual public v0.2.6 writer,
  covering rich active and unconfirmed saved reviews, retained histories, copy-only resave,
  complete-record transfer and exports. This test-only work preserves existing evidence gates
  and producer identities; it does not fix a demonstrated current data-loss defect or add a
  product feature. See the [bounded assessment](docs/audits/2026-11-07-native-v026-compatibility.md).

Saved format remains v9 and ruleset remains 2.0.0. Frozen R-002/native inputs and results remain
unchanged. Automated engineering checks do not establish customer validation or a completed beta.

## 0.2.6 — Evaluation release build

Source/package identity: `0.2.6`. The [GitHub Release record](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.6)
is authoritative for publication availability, final source identity, assets and public-download
verification. Use v0.2.6 downloads only when that record includes the wheel, source archive,
checksum manifest and completed public verification; otherwise use the verified v0.2.5 fallback.
The private `0.2.6.dev0` candidate remains a historical, unpublished artifact with its own identity.

Changes since public v0.2.5 (`72cac01`):

- Show a decision overview after analysis and reopening: reviewed head, recorded verdict,
  blockers, unresolved changed-file scope, final acceptance and local save status (#259, #261).
- Explain newly reported, no longer reported and persistent gate reasons when comparing saved
  analyses, including cases where the verdict stayed the same (#255).
- Download complete validated HTML acceptance reports from the workbench for offline recipients;
  record optional final-acceptance and revocation rationale in the existing audit (#256, #257).
- Preserve confirmed same-PR source contradictions even if later candidate loading fails;
  explain refresh requirements and refused evidence comparisons without changing saved records
  or weakening report guards (#262, #267, #268).
- Prepare saved same-PR requirements as editable, unconfirmed drafts. Compare requirements from
  separate saved analyses and export their differences with source provenance (#263–#265).
- Keep changed-file inspection read-only and protect pending scope decisions from context changes
  until explicitly submitted or discarded (#266, #269).
- Refuse deletion under stale consent after a concurrent saved-record edit (#254), fix Windows
  concurrent save locking (#260), and stabilize a constructed browser popup-recovery check (#258).
- Align published-versus-development guidance (#253); consolidate the roadmap, bounded goals and
  historical evaluation-candidate verification. Source changes alone do not establish publication.

Saved-record format remains v9. These changes do not change core gate predicates or turn static
candidates into runtime verification. Historical R-002 inputs and results remain frozen.

## 0.2.5 — Downloadable evaluation release

Published from `72cac01ea6abb99beaf714396eb610fa39fe84f0`. Adds complete saved-review handoff,
separate workbench review folders, typed criteria, saved comparison and attributed audit workflows.
See the [release and assets](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.5) and
[public verification](docs/releases/v0.2.5-public-verification.md).

### Development milestones before publication

- Choose another saved review, then its active or historical analysis as a comparison baseline.
  Bind displayed choices to complete saved-record fingerprints and recheck them under locks, so
  history replacement/removal/reordering or reference changes require reselection. Support useful
  retained history even without a compatible active analysis. Comparisons remain read-only; no
  gate, decision, record migration, frozen research or release change follows.

- Include separately attributed selected-reference context in saved re-review comparisons,
  workbench and comparison JSON/Markdown. Distinguish identical complete records from records
  present only on one side, without inferring cross-head equivalence or changing automatic
  evidence, scope, gates or decisions. Retain historical missing-context visibility and saved-record
  fingerprint invalidation; no record migration or public release follows.

- Correct automatic candidate line numbers and context for embedded non-LF separators in changed
  patches and unchanged source. Preserve Git LF/CRLF and no-final-newline semantics, prevent
  embedded diff markers from becoming fake current-head evidence, and retain saved historical
  coordinates and frozen R-002 results. See the [source-coordinate repair](docs/audits/2026-10-30-git-source-coordinates.md).
- Select an already-ingested exact-head source line for a confirmed criterion, with reviewer and
  rationale. Keep references separate from automatic candidates, findings, gates, scope closure,
  decisions and runtime proof. Retain attributed references in saved records and all review
  exports; adding after reopen requires loaded source. Save record version 6 with legacy-safe
  migration and reject pre-version-6 selected attribution. Public v0.2.4 is unchanged.
- Reopen saved reviews and explicitly compare a compatible other record or retained historical
  analysis. Bind selection and deferred downloads to both saved-state fingerprints, preserve
  original JSON bytes and decisions, and expire comparisons after record or selection changes.
  A new installed-wheel journey restarts the workbench and verifies both source types and exports.
- Explain changed-file inventory metadata, current unresolved file scope, prior attributable scope
  decisions and ingestion limits in re-review comparisons, comparison Markdown/JSON and the local
  workbench. Inventory comparisons do not establish content equality or transfer a decision.
  Gates, saved-record format and frozen research remain unchanged. The owner-directed Stage 2
  roadmap now prioritizes bounded workflow improvements; Stage 3 remains dormant.
- Prepare the final-version v0.2.5 evaluation candidate and private exact-main wheel/source
  verification packet. Public install remains v0.2.4; no tag, Release, asset upload or deployment
  is performed by preparation. See the [candidate guide](docs/releases/v0.2.5-evaluation-candidate.md).
- Align source requirements with the verified maintained baseline: Pydantic `>=2.13.4,<3`,
  Streamlit `>=1.66.1,<2`, and direct Pillow `>=13,<14`, retaining HTTPX `>=0.27,<1` and every
  resolved lock version. This excludes known incompatible older combinations without changing
  application behavior or the public v0.2.4 package; see the [alignment record](docs/audits/2026-10-29-dependency-baseline-alignment.md).
- Let a valid exact-1-MiB JUnit artifact reach the workbench's existing byte check. Retain rejection
  of larger files before reading or parsing, and preserve all review decisions and evidence gates.
  Clarify maintained installation constraints without changing published v0.2.4 bytes or metadata;
  see the [version-bound assessment](docs/audits/2026-10-29-runtime-dependency-floor.md).
- Reduce measured coverage overhead in the Python 3.12 CI job using a verified SysMonitor
  collector, with real thread/subprocess accounting regressions and timing diagnostics. Preserve
  the full suites, coverage targets, unrounded 95% floor and all required gates. This changes no
  application behavior; see the [bounded maintenance record](docs/audits/2026-10-29-verification-performance.md).
- Retain a native published-v0.2.3 saved-review fixture and offline upgrade regression after a
  successful constructed rehearsal with the published v0.2.4 reader. History and linked decisions
  survive while unknown changed-file scope prevents Ready. No engine or policy change was needed;
  see the [version-bound observation](docs/research/2026-10-29-v023-v024-upgrade.md).
- Complete v0.2.4 post-release upkeep: advance the development identity, align active installation
  and support guidance with the published release, preserve final-version reuse safeguards, and
  record version-bound public verification. This closeout changes no engine policy or gate behavior.
  See the [v0.2.4 public verification record](docs/releases/v0.2.4-public-verification.md).

## 0.2.4 — Downloadable evaluation release

Published as [v0.2.4](https://github.com/YuzeJ21/Scope-Proof/releases/tag/v0.2.4) from
`11bcdc66f7d8f5a29055688208de1ed337eed07f`, with its wheel, source archive, and
`SHA256SUMS.txt` verified in the [public verification record](docs/releases/v0.2.4-public-verification.md).
See the [release preparation and upgrade notes](docs/releases/v0.2.4-evaluation-candidate.md).

### Product strategy

- Operate Stage 2 as bounded maintenance of an engineering reference product, with a finish line
  for each demonstrated defect, required upkeep task, or named research question. Refreshed
  acceptance-evidence competitor research and operator hypotheses; Stage 3 stays dormant and gated.
- Closed Stage 1 as `closed_not_pursued_by_owner` with all five external-evidence measurements
  still at zero; Stage 1 did not pass and no customer validation is claimed.
- Activated owner-led Stage 2 productization as `owner_led_productization_active`. External product
  or commercial discovery is optional and separate, and requires its own owner authorization before
  outreach or participant contact.

### Post-release engineering

- Repaired packaged-browser selection synchronization to require a committed dropdown selection,
  with bounded rerun waits and constructed regression cases; deferred workbench downloads now
  avoid unnecessary reruns ([PR #211](https://github.com/YuzeJ21/Scope-Proof/pull/211)). The
  constructed dismissal case is not proof of the original intermittent failure's cause.
- Required every one of the five parallel CI lanes to report explicit success before the final
  `verify` gate can pass; failed, cancelled, skipped, missing, or unexpected results fail closed.
  CodeQL remains separate ([PR #212](https://github.com/YuzeJ21/Scope-Proof/pull/212)).
- Appended validated review-level gate reasons, blocking/conditional/unresolved criteria, resolved
  exceptions, and next-action guidance to every CSV criterion row as JSON arrays. Existing
  spreadsheet-formula neutralization remains in place; these columns explain the gate without
  changing it ([PR #213](https://github.com/YuzeJ21/Scope-Proof/pull/213)).
- Disclosed eligible, shown, and omitted candidate counts for the existing bounded selection in
  the workbench and reports. Persisted diagnostics retain `eligible_candidate_count`,
  `candidate_limit`, and `omitted_candidate_count`; historical missing counts remain unknown,
  never zero. The limit remains eight and selection behavior is unchanged
  ([PR #214](https://github.com/YuzeJ21/Scope-Proof/pull/214)).
- Documented saved-record format v5 and conservative pre-v5 reassessment, with backups and export
  retention recommended before upgrading and no downgrade-compatibility promise.
- Capture an optional, validated core Python source fingerprint for new analyses and expose it in
  exports. Preserve unknown historical identity; a newly attached analysis updates only its active
  producer metadata while retaining archived identities. Declare ruleset `2.0.0` for the
  already-merged changed-file scope policy without changing gate behavior. The source digest is
  not a dependency/environment fingerprint, signature, or execution attestation.
- Preserve trace, screenshot, accessibility snapshot, and server log on a failed constructed
  packaged-browser journey, with failure-only CI artifact upload. The earlier intermittent
  dropdown failure was subsequently addressed in the bounded browser synchronization repair above.
- Added a bounded, local JUnit XML adapter that accepts bytes only, rejects unsafe or over-limit
  structures, persists only sanitized exact-head/provenance-bound results, and requires explicit
  human criterion mapping. Imported results remain external non-gating context: they never become
  E1–E4, observed CI, runtime verification, a reviewer decision, final acceptance, or correctness.
  CLI inspection/import, Streamlit save/reopen, validated JSON/Markdown/HTML/CSV exports,
  deterministic comparison, and an installed-wheel loopback-only Chromium round trip share the
  same core contracts. Raw XML, output bodies, failure bodies, paths, URLs, and attachments are
  neither persisted nor exported.
- Capped retained JUnit imports at 20 per review and each warning or limitation at 1,000
  characters each. A new analysis cannot inherit imports from an earlier criteria revision.
- Consolidated the owner decision handoff around blocker-first unresolved decisions and a direct
  pre-matrix criterion handoff. This is a bounded Stage 2 workflow clarification, not a claim of
  acceptance-criteria correctness or runtime verification.
- Consolidated the owner workflow around visible public-PR and constructed-demo entry points,
  explicit criteria confirmation, unresolved-decision progress, and direct criterion navigation.
  Optional alpha-feedback controls now live under research options, constructed demo records remain
  explicitly segregated, and evidence types remain separate. Added a documentation index that
  distinguishes current operating guidance from historical evidence snapshots, and refreshed the
  official-source market comparison without claiming customer or market validation.
- Limited analysis concurrency to redundant same-PR, same-head runs while leaving every revocation
  writer runnable. The publisher revalidates the live pull immediately before mutation and
  neutralizes its exact Check if identity or applicability changes after the write. Default-base
  invalidation queries only labeled, same-base eligible PRs before enforcing the 110-PR cap; even
  with five Check-list pages per head, the worst-case path is bounded to 992 GitHub API requests.
  Copyable workflows now invoke a pinned installed entry point, and the
  base-advance example does not check out or import target-repository code.
- Added a cross-platform, fail-closed alpha-storage boundary: POSIX rehearsal persistence keeps its
  descriptor-relative protections, while portable creates, outcome updates, and CLI reports use
  exclusive publication and process-safe mutation claims. Creates and updates now share the same
  target-name claim so an interrupted update rollback cannot overwrite a racing create. Rollback
  removes only empty directory ancestors created for the failed write, and create publication
  rejects a parent-directory identity change between temporary setup and claim acquisition. A
  committed mutation no longer reports failure when claim cleanup or its final directory sync is
  interrupted; unsafe identity changes still surface and any unremoved claim remains fail closed.
  Portable filesystems without hard-link support fail closed explicitly. A hosted Windows package,
  CLI, and storage lane verifies the portable path without claiming a Windows desktop workflow or
  Stage 1 credit.
- Bound public GitHub file and commit pagination to the exact HTTPS API origin and expected
  repository endpoint, rejecting ambiguous, escaped, cyclic, or over-budget traversal before an
  optional session token can be forwarded. File and commit truncation remains ordered, explicit,
  and fail-closed evidence.
- Updated the transitive GitPython lock from 3.1.57 to 3.1.59 after GitHub reported six
  Dependabot alerts fixed in 3.1.58 and upstream documented five additional security fixes in
  3.1.59. The repository contract now rejects lower versions. GitPython remains an indirect
  Streamlit dependency.
- Added CLI lifecycle parity for criterion resolution, atomic external E3/E4 runtime-evidence
  recording, final acceptance, and changed-head comparison over validated local records.
- Enforced a strict saved-record envelope and lifecycle-output validation. Failed commands do not
  mutate saved records, and low-evidence acceptance notes share one fail-closed core policy across
  CLI and Streamlit.
- Added an installed-wheel packaged Chromium regression at 1280×720 and 390×844 with exact
  Playwright 1.62.0, isolated local storage, loopback-only networking, and console/page-error
  assertions.
- Added Python 3.13 package, CLI, deterministic-benchmark, and exact workbench-health engineering
  coverage in both a genuine local CPython 3.13 environment and protected CI.
- Added a keyboard-only installed-workbench path with visible-focus assertions and
  bounded native 200% zoom evidence on the tested macOS/Chrome configuration.
- Enforced verified-public provenance before a live GitHub source can be persisted, exported, or
  counted toward Alpha. Private, ambiguous, malformed, and legacy-unverified sources fail closed.
- Centralized comparison eligibility in the core: repository and pull-request identity, exact
  reviewed heads, ordered criterion definitions, and criteria-source provenance must remain
  compatible. CLI and Streamlit now reject stale comparison bases without carrying decisions or
  mutating saved reviews.

These changes are ScopeProof engineering evidence only and earn zero Stage 1 credit. Real
screen-reader operation, Windows desktop, Linux desktop, non-Chromium browser behavior, and WCAG
conformance remain unsupported.

## 0.2.3 — Evidence integrity and reviewer loop

### Product convergence source work

- Failed closed when GitHub omits, nulls, or empties a changed-file patch: the
  unavailable path is excluded, named as skipped, and makes ingestion partial
  instead of appearing as a complete empty diff.
- Prepared reopened reviews for a one-click current-head check, including their
  bounded unchanged-candidate paths, without carrying prior decisions forward.
- Connected every evidence-matrix card to criterion detail and added candidate
  count, rationale, missing-evidence, and recommended-action context.
- Required an attributable note when a reviewer accepts below the criterion's
  required candidate-evidence level; the note never raises that level.
- Exposed changed candidates first, collapsed exact Unchanged candidates, and
  added validated Markdown and JSON re-review comparison downloads.
- Reduced primary-page density by collapsing optional source revision and local
  storage details and limiting constructed-demo disclosure to the demo context.
- Bound every new criteria confirmation to an immutable source URI, optional
  source revision, exact requirements-text digest, ordered normalized-criteria
  digest, confirmer, and timestamp. Missing or changed provenance fails closed
  to `Needs Review` rather than inheriting prior certainty.
- Advanced local review storage to version 4. Version 1–3 records remain
  readable without invented criteria-source provenance and require explicit
  reconfirmation before analysis, export, or final acceptance can become
  eligible again.
- Carried the typed criteria-source snapshot through the workbench, CLI,
  trusted-base Action preview, alpha evidence record, JSON persistence, and
  JSON, Markdown, CSV, and HTML exports.
- Simplified the workbench and public-alpha page hierarchy, moved optional
  evidence-matrix filters into progressive disclosure, and aligned supported
  Streamlit and public-site visual tokens without hiding safety copy or
  changing deterministic gate behavior.
- Updated the copyable Action source-candidate pin to the final immutable
  v0.2.3 integrity commit `d553791cba83d9f756b2adce22bd814872b73ea2`. This source-install pin was
  independent from the then-current v0.2.1 release-package guidance and remains
  independent from the conditional v0.2.3 release-asset install path.

These changes are engineering source work only. They create zero Stage 1
credit and do not establish customer, market, accessibility, platform,
security, or target-repository runtime validation.

### Integrity repairs

- Added immutable `runtime_evidence_id`, repository, pull-request, and reviewed
  head provenance to every new E3/E4 runtime record and linked manual decision.
  Trusted boundaries require the link to resolve exactly one matching record.
- Advanced local storage to record version 3. Version 1/2 runtime records gain
  deterministic identities, but legacy manual decisions remain unlinked rather
  than receiving an invented association. Their gate becomes `Needs Review`
  with `runtime_verification_reconfirmation_required` until active-head
  verification is recorded again.
- Projected validated runtime identity and legacy-unlinked recovery through the
  workbench and JSON, Markdown, CSV, and HTML exports, retaining formula and
  safe-rendering protections.
- Added a visible skipped-check warning for complete passing observations
  without changing deterministic CI state, plus a bundle-less draft-clear path
  that preserves authoritative review state, resumes autosave, and keeps
  exports unavailable until reanalysis.
- Rejected ineligible positive final-acceptance events at the core lifecycle
  boundary and independently validate final-acceptance prerequisites before
  persistence, comparison, presentation, or export.
- Restricted `MANUALLY_VERIFIED` decisions to the atomic external-verification
  path and require matching runtime evidence for the same criterion, reviewer,
  and claimed evidence level at every trusted bundle/state boundary.
- Encoded bounded candidate paths, transmitted the immutable head SHA through
  a separate HTTP `ref` parameter, validated full lowercase commit SHAs, and
  failed closed on malformed or unanchored content responses.
- Added regressions for the reproduced False Ready paths, maliciously
  reconstructed states, persisted/exported/comparison boundaries, `?`, `#`,
  `%`, spaces, Unicode, traversal, and actual transmitted request provenance.
- Restricted same-head Action comment updates to comments attributed to the
  GitHub Actions bot, moved Pages write/OIDC permissions to the deployment
  job, and made the repository Action use the checked-in locked environment.

The PR #177 repairs remain historical public-main evidence. PR #180 merged the
newer exact-head runtime-evidence repair as product commit
`2a320df966eff30c05a2b1dce607a247201fa165`. Independently verified PR head
`ed9f9c0cf6b7cf7cc25403d6138e7a8391f55e0f` has the same tree,
`add81a2d0ba7e64f8e4318a1959bbe7e6e4acfc8`. This merge restores the Stage 0
engineering foundation; it does not publish v0.2.3, establish customer
validation, or determine whether the published v0.2.1 package is affected.

PR #181 merged documentation-only post-merge alignment as
`eaa66c5979e2a71769d58f0699537da474094d06`; CI, CodeQL, and Pages succeeded.
This is repository-tree CI only and does not establish release assets,
checksums, a tag, a GitHub Release, or Stage 1 evidence.

### Changed

- Updated the transitive GitPython lock from 3.1.52 to 3.1.57 after GitHub reported five
  high-severity advisories. GitPython remains an indirect Streamlit dependency; no direct runtime
  dependency or target-repository execution path was added.
- Fixed the advanced Action publisher so same-head reruns find an existing ScopeProof marker beyond
  the first 100 issue comments instead of creating a duplicate audit comment.
- Added deterministic per-criterion retrieval diagnostics across stored reviews, the workbench,
  CLI-created reviews, the constructed demo, and JSON, Markdown, CSV, and HTML exports. Diagnostics
  explain the search path but remain explicitly non-evidentiary.
- Added a frozen-result R-002 miss taxonomy: 14 threshold rejections and one unsupported evidence
  form, with no retuning or rescoring of the completed benchmark.
- Added evidence-delta guidance that requires revisiting prior decisions after relevant re-review
  changes, plus a compact candidate-strength summary, unresolved-criteria queue, and visible
  keyboard-focus treatment.
- Completed the
  [R-002 SWE-bench Verified static engineering benchmark](docs/research/r002-swebench-verified/summary.md):
  20 historical public PRs across 12 repositories, frozen research labels, two byte-identical
  offline runs, zero unexpected Ready outcomes, and no target-code execution.
- Added the self-contained public-alpha participant quickstart install path from PR #172, pinned
  to the verified public v0.2.1 wheel. Participant setup and benchmark success are engineering
  evidence only; they did not publish v0.2.2 and do not advance Stage 1.
- Restored the safe first-use hierarchy so the deliberately constructed demo entry appears before
  public-PR-only inputs and remains visible in the initial desktop viewport.
- Expanded the deliberately constructed comparison benchmark from one changed-head case to two
  paired cases, adding exact Unchanged coverage while preserving all core classification rules.
- Corrected observed-CI aggregation for empty legacy status aggregates, surfaced relevant static
  eval definitions as E2 test intent, and recorded the hash-bound R-001 Microsoft public-PR
  engineering comparison.
- Renamed the R-001 acceptance-criteria record so GitHub cannot misclassify research prose as a
  Python dependency manifest.

### Boundaries

- R-002 measures static engineering behavior against benchmark-owner research labels. It is not
  customer precision, correctness, runtime verification, acceptance, or Stage 1 evidence.
- The added case and its runtime result remain engineering evidence only. They do not advance
  Stage 1 or constitute correctness, customer, market, participant, or external-use evidence.
- R-001 records public engineering research only: no Microsoft code was executed, skipped eval
  checks are not runtime proof, and its `blocked` result carries zero Stage 1 credit.

## 0.2.1 — Re-review evidence integrity

### Added

- Deterministic re-review evidence classification for Unchanged, Relocated, Modified, Added, and
  Removed candidates, with conservative ambiguity fallback.
- Two-sided JSON, Markdown, and Streamlit comparison output anchored to previous and current
  immutable evidence references.
- A checked-in comparison benchmark and `scopeproof comparison-benchmark` command.
- Evidence-gated commercial-discovery and inbound design-partner documentation.

### Changed

- Public-alpha intake is inbound-only through the public GitHub issue form; stale direct-message
  and follow-up instructions were removed.

### Boundaries

- The comparison corpus is deliberately constructed engineering evidence. It does not advance Stage 1,
  prove correctness, establish external use, or constitute customer or market validation.
- No paid API, LLM, billing, private repository, account, fork test, email, direct message,
  automated outreach, scraping, synthetic validation, generic review, security scanner, or
  automatic fix capability was added.

## 0.2.0 — Reviewer-first product reset

### Changed

- Reframed the primary product as acceptance coverage for PR reviewers, using Strong candidate,
  Weak candidate, No candidate, Analysis incomplete, Reviewer verified, and Rejected language.
- Human-readable review status is now Action required, Review incomplete, Accepted with
  exceptions, or Review complete; persisted enums remain backward compatible.
- Standard review is the default. Participant qualification and outcomes appear only in an
  optional Alpha feedback session.
- Visible GitHub checks are labelled Observed CI state; neutral and skipped checks no longer count
  as passing.

### Added

- Bounded neighboring context for evidence candidates without changing immutable matched lines.
- Atomic external verification that records runtime evidence and its attributable decision
  together.
- Deterministic final-acceptance prerequisites for complete ingestion, passing observed CI, and
  current accepted decisions across all criteria.
- Explicit bounded unchanged-file candidate paths and immutable re-review comparison.
- Inline local alpha-case creation, one-outcome collection, and separate report and quote consent.

### Boundaries

- This release does not claim genuine participant validation or beta readiness. The truthful state
  remains `waiting_for_inbound_public_alpha_submission` until the roadmap's external gates are met.
- No paid LLM API, private repository, billing, account, fork testing, untrusted-code execution,
  generic review, security scan, or automatic fix capability was added.

## Published releases

See [all ScopeProof releases](https://github.com/YuzeJ21/Scope-Proof/releases) for versioned notes,
wheel assets, and checksum files. A changelog entry alone is not release or verification evidence.
