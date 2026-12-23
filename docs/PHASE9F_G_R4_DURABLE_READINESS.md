# Phase 9F-G-R4 — Live Durable Tool Intent readiness

## Scope and level

This phase prepares one paid OpenAI Responses request and verifies the path with
Mock transport. It does not execute a live request, Core Tool, Docker, Agent or
SOC. R1/R2/R3 evidence and the installed Personal CLI remain unchanged.

## Review without denying or executing

R3 records a real approval denial as DENIED, which cannot be resumed. Denying a
Tool prompt is therefore unsuitable for a Live persistence test that must retain
PENDING. The source CLI adds:

- `--review-tools-only`: produce the existing scoped review before approval, with
  no approval callback, reservation or dispatch. The conversational turn stops
  here, without sending the Tool result to a model. The intent stays PENDING.
- `--tool-scope inspect_hardware`: offer just the existing registry schema and
  reject local requests outside that scope. This is a restriction, not a grant.

Both options remain in force when the CLI rebuilds its orchestrator.
Intent metadata also binds the exact Core context (including Preparation). Legacy
missing context is not inferred and blocks resume. A completed old Intent remains
non-replayable. If the user explicitly changes context, a new local Tool review
can request a fresh approval; the old Intent grants no authority. Unresolved
reserved/UNKNOWN Intents keep blocking unbound calls across context changes. Existing
commands without the options retain their normal fresh approval behavior.
`/intents` and `/resume-tool CALL_ID` in review-only mode can inspect the same
validated Intent after restart. They grant no TOOL, CONNECT or PACKAGE authority.
A resumed session is a writer and adds a RESUME audit row; inspecting historical
R1 databases remains read-only. No R1 Call ID is synthesized.

## Proposed Live sequence

Use the exact argv, configuration, input and hashes in
`artifacts/phase9f-g-r4-durable-readiness-20261019/review-final/execution-approval-request.json`
only after explicit approval of that file, paid cost and synthetic-data transfer.

1. Check review/implementation/request/config/source/runtime hashes, expiration,
   output path safety and absence of a session/attempt. Load the trusted local
   credential only at execution; do not log it or hash it.
2. Create only the approved new private session output. Approve the exact OPEN
   initialization and one CONNECT request. These setup grants are not permission
   to dispatch inspect_hardware.
3. Enter the fixed Korean synthetic hardware request once. The model sees only
   the system prompt, synthetic request and one registry schema, no source files
   or hardware observations. Timeout is 30 seconds, output 256 tokens, response
   64 KiB, retries zero, fallback absent, stream enabled.
4. Validate exactly one inspect_hardware call with empty Arguments. Confirm the
   PENDING Intent, Call ID, argument/schema/source/hardware/policy/response hashes,
   expiry and audit transaction. Stop on any unexpected outcome; never retry.
5. `/intents`, then `/quit`. Restart the same source CLI argv plus `--resume`.
   `/intents`, then `/resume-tool CALL_ID`, substituting only the actual saved ID.
   Check matching bindings and generate the pending TOOL review. Do not approve
   or dispatch the Tool. Quit before Intent/session expiry.
6. Record only safe receipt metadata, Intent/review references and hashes. Do not
   capture the whole model response or raw terminal transcript. Keep partial
   SQLite, budget ledger and audit on failure. Never delete or reuse old outputs.

The exclusive new output and durable REQUEST audit/budget ledger protect the
single-attempt scope. Creation consumes this trial output; do not recreate it
if a crash occurs before REQUEST. On resume the request budget is already used;
no additional prompt or API request is permitted.

## Cost and remaining conditions

Official model documentation reviewed on 2026-10-19 lists standard text input
$0.75 / 1M and output $4.50 / 1M, Responses, Function Calling and Streaming:
https://developers.openai.com/api/docs/models/gpt-5.4-mini

The existing conservative 400,000-input-token estimate plus 256 output tokens is
$0.301152, under the proposed $0.31 planning budget. This is an estimate at the
reviewed standard token prices, not an account balance or invoice guarantee.
The Personal user must explicitly accept actual cost for this exact single
request. Account credit and credential availability are UNKNOWN until execution
preflight; no account API request is included. Expired reviews require new
materials, not edits to the existing file.

## Mock evidence

The source CLI test uses the real Responses decoder, Core registry/static
analysis, SQLite session and restart with an injected transport. Core dispatch
raises immediately if reached. It confirms a single wire call, PENDING before
review, identical Intent after restart, zero dispatch/reservation and no Tool
approval callback or follow-up request. R3 tests cover tamper/expiry/storage and
replay boundaries. Mock completion is not live Intent verification.

Phase 6A remains BLOCKED / INCONCLUSIVE.
