# ScopeProof privacy and private-repository readiness

## Current boundary

The default ScopeProof workbench is local-first and public-repository only.
An optional GitHub token exists only in the active CLI process or Streamlit
session: it is never stored in local review JSON, exports, fixtures, or command
output. ScopeProof provides no managed hosted service, multiuser account
system, GitHub App, or private-repository ingestion.

This remains the default local boundary. The opt-in development pilot described
below adds an owner-controlled server storage boundary, not private-repository
support or a managed ScopeProof service.

## Retention and deletion

This table describes the default local workbench. The opt-in pilot stores its
saved records on the operator-selected host as described in the following section.

| Data | Location | Retention / deletion |
| --- | --- | --- |
| Public PR metadata, excerpts, evidence, findings, decisions | User-selected local JSON review directory after save | Delete one exact app-owned record with `scopeproof delete REVIEW_ID` or the workbench; ScopeProof has no hosted copy. |
| Optional GitHub token | Process/session memory | Cleared at process/session end. |
| Requirements and reviewer notes | In memory and saved local review, if saved | The saved copy is deleted with its local review record. An open review remains in session memory as unsaved work until replaced or the session ends. |
| Action events/logs | Repository owner's GitHub environment | Owner controls retention; ScopeProof must not print tokens. |

Saved records contain repository identity, immutable SHAs, excerpts, and human
notes. Users control this local data and should use a protected directory.
Deleting a local review record does not remove separately exported files,
backups, or secure-media remnants; users must manage those copies separately.

## Opt-in protected single-owner pilot

The development `scopeproof-pilot` entrypoint wraps all HTTP and WebSocket
routes with one owner's HTTP Basic credential over TLS. Uploads, downloads,
media and health routes use the same boundary. It has no signup, multiuser
account system, private-repository ingestion or automatic deployment. See the
[single-owner runbook](pilot/single-owner.md).

Using this entrypoint relocates saved public PR data, excerpts, requirements and
reviewer notes to an explicitly configured, owner-controlled server directory.
The pilot validates the directory's identity and owner-only permissions. This
is server storage; the default local-only data statement must not be applied to
an operator's hosted instance. ScopeProof does not create a managed hosted copy.

The private pilot configuration stores one owner username and an scrypt
password verifier and salt outside review storage. It does not store the
plaintext password. TLS keys stay outside review storage as well. Optional
GitHub tokens keep their existing process/session-only handling and are not
added to saved reviews or backups. Authentication grants access to the instance;
saved reviewer names and runtime assertions remain recorded claims.

Pilot backups contain validated saved records, including their excerpts and
notes, with exact bytes and content hashes. They exclude authentication
configuration, TLS material and environment data. They are plaintext and
unsigned; the owner controls backup protection, off-host retention and deletion.
Deleting a live record does not remove earlier archives or downloaded reports.
Restore targets a new directory and must be followed by a reopen/report check.

The owner must stop the pilot before offline maintenance. Credential rotation
uses a new private configuration and a server restart. Browser-cached Basic
credentials and existing exported copies need separate operator handling. This
pilot does not provide authenticated approval, a tamper-proof audit ledger,
shared tenancy or an enterprise retention service.

## Future private posture

Prefer local CLI or in-repository GitHub Actions, not a hosted service. A future
private slice must use user-provided credentials or GitHub-native secrets,
remain read-only, never persist tokens, and keep public/offline operation.

Minimum read scope: `contents: read` and `pull-requests: read`. No
administration, workflow, deployment, package, organization, or broad write
scope is acceptable. A future comment/check adapter needs separate review and
may never use elevated credentials for fork-origin pull requests.

## Threat model

| Threat | Current control | Required before private support |
| --- | --- | --- |
| Token in records or reports | Tokens are excluded from schemas and exports | Redaction regression tests for every adapter/log path. |
| PR code execution | ScopeProof only reads GitHub data | Preserve; runtime evidence needs its own isolated design. |
| Fork credential exposure | Repository workflow uses the trusted base definition and never checks out or executes PR head code; planner returns no fork write plan | Continue payload fixture tests. Fork testing is permanently excluded for this single-account public alpha, and no external fork-run claim is made. |
| Stale/wrong evidence | Immutable head-SHA links and head-change detection | Mandatory stale-head warning for current claims. |
| Residual source data | No hosted copy; local user-owned records; tested deletion removes exactly one safely named regular record, requires explicit workbench confirmation, and leaves an open review only as unsaved session work | Preserve atomic-delete, neighboring-record, confirmation, and session-memory regression coverage. |

## Audit and operating rules

Local `ReviewState` keeps criteria revisions and append-only resolution events;
new analysis history records also identify the criteria revision that produced
each analysis. Migrated legacy history explicitly reports revision lineage as
`unknown` when the producing revision cannot be proven; ScopeProof does not
infer or recover that missing lineage. This is an audit trail, not a tamper-proof
ledger. A private pilot must retain the ruleset version and source SHA, request
least privilege, never upload code or notes to ScopeProof infrastructure, keep
forks non-mutating, and test secret redaction, no-token persistence, deletion,
and public/offline compatibility.
