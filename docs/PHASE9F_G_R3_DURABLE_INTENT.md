# Phase 9F-G-R3 — Durable Tool Intent and safe resume

The Interactive Orchestrator now persists validated model Tool proposals before
presenting Tool approval. It reuses `SQLiteHarnessStateStore`, typed session
snapshots, audit transactions, the existing registry and `IntegrationApproval`.
No new Tool executor or Runtime authority is introduced.

## Contract and transaction boundaries

`DurableToolIntent` stores Session ID, Function Call ID, allowlisted Tool name,
normalized Arguments/hash, schema/source/hardware/policy hashes, provider/model,
response evidence hash, creation/expiry, status and reservation flag. Current
registry tools require exactly `{}`; any nonempty Arguments reject the entire
batch before persistence. Raw responses, conversation text, credentials and
approval objects are not stored in the Intent.

All calls in a response are validated together. Their snapshot and DURABLE_TOOL
audit rows commit atomically. Failure leaves the old confirmed snapshot and
closes the Session to further writes or execution. Legacy session decoding uses
an empty Intent tuple; historical call IDs are never invented or backfilled.

Statuses are PENDING, REVIEWED, EXECUTED, DENIED, EXPIRED, plus UNKNOWN for an
irrevocably reserved execution whose successful completion is not durable.
Before dispatch, the reservation commits. A crash after reservation, a dispatch
error, invalid result, or failed completion commit leaves UNKNOWN/reserved and
blocks replay. Successful result validation/audit is followed by EXECUTED.
This conservative ordering may require manual investigation even when a Tool
actually completed; it never assumes that missing completion means no execution.

## CLI and approval

- `/intents` lists stored, non-sensitive Intent metadata.
- `/resume-tool CALL_ID` validates the exact stored Intent and requests fresh
  scoped approval. It never requests another model response.
- Existing `aah chat --resume` session configuration/context checks remain.
- `/resume` still means Guided Preparation resume, without command collision.

Resume checks SQLite/audit integrity, Session/Call ID, arguments/schema, current
source/hardware/policy, provider/model, expiry and reservation state. Hardware
binding uses stable OS/architecture/CPU/RAM/GPU observations, not timestamps;
Core verification rechecks current source and hardware before approval/dispatch.
A model proposal does not establish that UNKNOWN hardware capabilities work.

Approval includes an immutable Intent hash in the existing Tool review. The
Core verifies that the review is fresh and the approval covers its full digest.
Previously consumed approval IDs are rejected. Pending proposals cannot be
bypassed through an unbound `/tool NAME` request. After resume, Tool results stay
local: follow-up transmission requires a separately approved CONNECT operation.
PACKAGE remains required for publication. No prior approval object is restored.

## Compatibility and historical evidence

R1 remains BLOCKED because its Function Call ID was never stored. R1/R2 receipts,
SQLite files and markers are unchanged. New code changes the policy hash, so old
Live approvals cannot authorize the new implementation. This is intentional.

## Verification level

Only offline tests with scripted providers and Mock dispatch validate the new
lifecycle. Tests cover restart, binding/argument changes, denial/expiry, reservation
crash, duplicate call/approval, missing Call ID, audit mismatch and failed writes.
Existing SQLite, Provider, Preparation and interactive regressions are included.
No live API, actual Tool, Docker, Agent or SOC run was performed for this phase.

Next Live work needs a new exact request/implementation review and CONNECT
approval, then a fresh scoped TOOL approval. It must create a new proposal;
R1's historical proposal cannot be repaired. Phase 6A stays BLOCKED/INCONCLUSIVE.
