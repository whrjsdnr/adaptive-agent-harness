# Phase 9F-G-R2: offline session and Tool review

## Finding

R1's `STATE_DB_PATH_INVALID` was the store's explicit rejection of a relative
path in `SQLiteHarnessStateStore._open_path`. The absolute session path loads
with `read_only=True` and passes the existing snapshot/audit validation. No DB
repair or permission change is necessary. Session and request-budget databases
are `LLM_SESSION_V1` and `LLM_BUDGET_V1`, not Runtime execution checkpoints.

`Session(..., resume=True)` is a writer and records a RESUME event. This phase
uses only read-only store loads on original databases, never that constructor.

## Evidence and limitation

The durable RESPONSE audit contains a response hash, token usage and subsequent
DENIED Tool subject. The pending review specifies `inspect_hardware` with `{}`.
Its digest matches the DENIED audit event, and the Tool arguments schema matches
the original API request. The receipt says the Call ID was valid, but neither
the complete original response nor that ID was persisted. A hash cannot recover
it. A newly invented ID or newly requested model proposal is not the old call.

The historical policy hash remains unchanged. Fresh hardware/planning identity
is UNKNOWN; no actual Tool was invoked. Stored elapsed session time and one
request are evidence about the old session, not a renewed time or request grant.

## Offline reviewer

`orchestration/conversation_recovery.py::review_pending_tool` validates a
read-only snapshot against supplied references and a hash-bound original
response, if available. It detects mismatches, expiration, prior Tool intent,
and budget exhaustion. It never grants authority, dispatches a Tool, opens a
provider, or changes a DB. Boolean fingerprint checks are caller evidence, not
an approval. Missing response evidence blocks the historical proposal.

Mock fixtures cover recovery, relative paths/corruption, changed session/source/
context/Call ID/schema/hardware/policy, expiry, duplicate intent, missing original
response and exhausted budgets. An evidence-matched review still authorizes
neither TOOL nor CONNECT nor PACKAGE.

## Outcome

`artifacts/phase9f-g-r2-recovery-20261019/tool-approval-review.json` is
**BLOCKED_NOT_EXECUTABLE**, not an execution approval. Exact historical call
recovery requires missing original evidence; absent that evidence, any fresh
local hardware inspection needs a separate, explicitly reviewed operation and
cannot be represented as recovery of the original call. Follow-up model calls
require new CONNECT approval and budget checks; publication requires PACKAGE.

API, Tool, Docker, Agent and SOC executions are zero. Phase 6A remains
BLOCKED / INCONCLUSIVE. No runtime or managed installation policy was changed.
