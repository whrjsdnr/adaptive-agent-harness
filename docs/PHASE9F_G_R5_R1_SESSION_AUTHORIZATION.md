# Phase 9F-G-R5-R1 — Session authorization separation

## Cause and permission model

The pinned R5 source CLI required `INVOKE_TOOL` for OPEN_INTERACTIVE_SESSION.
This conflicted with the trial's prohibition on issuing Tool approvals. No Live
request or session was created in R5, and that BLOCKED receipt remains unchanged.

The new additive IntegrationAction is `SESSION_OPEN`. It authorizes only the
reviewed local Session/SQLite initialization or resume operation. It does not
satisfy the existing TOOL, CONNECT or PACKAGE gates. Those gates still require
exact action, scope digest, granted status and unexpired authorization.

| Action | Scope | Does not authorize |
| --- | --- | --- |
| SESSION_OPEN | Exact private DB path, source/context/config/policy, directory identity, fresh or resume mode | Tool dispatch, network, Artifact publication |
| INVOKE_TOOL | Existing exact Tool review and immutable durable Intent binding | Provider submission, package publication |
| CONNECT_NETWORK | Exact request body, model and reviewed budgets | Tool dispatch, local package publication |
| PACKAGE | Existing exact reviewed filesystem/publication operation | Provider submission or Tool execution |

## Initialization path

The CLI derives a `SessionOpenScope` from static local evidence before requesting
SESSION_OPEN. `session_open_review` performs no SQLite writes. After a grant,
`open_authorized_session` rebuilds the scope, rechecks the grant, and uses the
existing private directory/SQLite boundaries. No user code or registry Tool is
dispatched to derive this initialization metadata.

The directory must already be owned by the user and mode 0700; SQLite files must
be regular, owned, mode 0600 with one hard link. Directory walking rejects
symlinks and path escape; the scope pins device/inode/owner. A new DB cannot
overwrite an existing file. Resume requires an existing safe request-budget
ledger; missing quota state is never silently reset by this entry point.

An exclusive 0600 `session-open-<approval-id>.json` marker records consumption
before SQLite creation or a resume write. A failed/partial initialization retains
its marker and requires investigation and a new review, not automatic retry.
SQLite initialization and the filesystem marker cannot form one atomic
transaction; ordering conservatively consumes approval first. OPEN/RESUME audit
rows include the grant hash and approval ID. The marker is a local initialization
use guard, not a Tool reservation or a successful API-request receipt.

The existing Session constructor remains a trusted-host Python primitive for
compatibility; it is not an untrusted caller entry point or an authorization
issuer. The public interactive CLI uses the new authorized entry point.
Protection against malicious code running under the same UID is not a sandbox
guarantee. The new gate does not weaken managed installation or Agent Runtime.

## JSON and database compatibility

Existing action strings are unchanged, including INVOKE_TOOL and CONNECT_NETWORK.
Legacy approval JSON round-trips without action rewriting. Legacy TOOL approvals
cannot be automatically converted to SESSION_OPEN. A reader that consumes a new
SESSION_OPEN approval must support the new enum member; older readers correctly
reject that new value rather than treating it as another permission.

SQLite `user_version` and existing OPEN/RESUME event kinds remain unchanged.
SessionOpenScope is review metadata, not a new SQLite payload kind. No old DB,
receipt, marker or approval is migrated. The changed code and policy hashes
invalidate earlier execution reviews. Historical DBs retain read-only inspection
support; stale policy/context cannot acquire fresh execution authority by resume.

## Offline verification and next Live plan

Mock tests cover private initialization, fresh approval on resume, duplicate
approval markers, partial failure, path/symlink/hardlink safety, missing budgets,
expiry/tamper, legacy JSON, and each forbidden cross-action combination. The
source CLI Mock E2E uses SESSION_OPEN on both launches, one CONNECT wire fixture,
zero TOOL grants, zero dispatch and an identical PENDING Intent after restart.

The new Live review uses a separately prepared empty private directory whose
identity is pinned. Preparing that empty directory creates no Session, SQLite,
request ledger or execution marker. Thus the future CLI launch needs only its
SESSION_OPEN setup review and one exact CONNECT approval; it does not need a
PACKAGE setup grant or any Tool execution grant. Resume gets a new SESSION_OPEN
approval. `/resume-tool` stays in review-only mode and grants no Tool authority.

Price evidence is the preserved official model documentation reviewed during R4;
its original timestamp/hash is retained, not presented as a new online check.
The new review expires no later than that price evidence window. Live credentials,
account/model access and actual Intent persistence remain unverified. No real API,
Tool, Docker, Agent or SOC operation occurs in this phase. Phase 6A remains
BLOCKED / INCONCLUSIVE.
