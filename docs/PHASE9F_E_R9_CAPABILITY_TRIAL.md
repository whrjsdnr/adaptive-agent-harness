# Phase 9F-E-R9 — Synthetic capability trial readiness

R8-R5 proved one synthetic greeting response, not Structured Output or Function Calling. Its receipt is preserved. R9 performs no live API request. The new review is at `artifacts/phase9f-e-r9-capabilities-20261019/execution-approval-request.json`.

## Scope and reuse

The original PersonalLLMTrial contract stays fixed to the 283-byte greeting and 128 output tokens. It is not weakened or reused as a grant for new input. CapabilityTrialPlan binds two fixed synthetic requests to one new outer CONNECT approval, implementation hash, expiry, request hashes and private output directory. Per-case request grants are derived only after the exact outer approval passes, using separate deterministic approval IDs.

Both paths reuse the existing RESTProvider, OpenAI Responses serializer/decoder, Privacy Gate, PaidModelReview, IntegrationApproval and private-output helpers. Managed policies and the old Personal Trial implementation remain unchanged. No new Harness engine or Tool dispatcher exists.

Structured request uses the unchanged NaturalPreparationParser SCHEMA and NaturalPreparationResponse validation. It accepts exactly cpu `2`, ram `2GiB`, LLM_PROPOSED values, without duplicates or additional properties. Unexpected permission proposals fail. It has no PreparationAssistant instance or mutation route; a separate existing-parser Mock test proves real Draft preservation until confirmation.

Function request uses CoreTools.schemas() metadata for inspect_hardware without constructing CoreTools, probing hardware or dispatching a Tool. The existing ModelToolCall contract validates the opaque ID. Exactly one named call with empty object arguments is accepted. Function choice remains the existing adapter's auto mode; a textual response or missing call is a validation failure, never a reason for automatic retry. No function_call_output or follow-up request is sent.

## Budgets and evidence

- Structured: output 512 tokens for two proposals and JSON envelope; request body 916 bytes.
- Function: output 256 tokens for one call and empty arguments; request body 506 bytes.
- Each: one request, 30 seconds, response cap 64 KiB, request cap 4 KiB, no streaming/retry/fallback.
- Sequence: structured then function; first failure stops; at most two requests.
- Token pricing estimate uses the conservative 400,000-token context bound, not measured prompt tokens. Standard-token upper estimates are $0.302304 and $0.301152; sum $0.603456. Planning budgets are $0.31 each. These are not invoice guarantees. Unknown usage is not zero.

Official documentation reviewed:
- https://developers.openai.com/api/docs/models/gpt-5.4-mini
- https://developers.openai.com/api/docs/guides/structured-outputs
- https://developers.openai.com/api/docs/guides/function-calling

## Authorization and outputs

The REQUESTED approval template is not executable. A new explicit approval of the exact review SHA is required, including personal cost liability and the two synthetic payloads. No prior user cost consent becomes execution authority. Account balance and final invoice remain UNKNOWN under the narrowly reviewed Personal policy.

After approval, the reviewed module invocation uses `--plan`, `--approval`, and `--approval-sha256`. It validates input hashes and expiry before reserving a new private output directory. Existing output blocks replay. Each request gets an exclusive attempt marker and bounded receipt; errors preserve records and stop the second request. Storage failures propagate, retaining the directory/markers and preventing retry. Source/hash/path changes require renewed review.

Only validation summaries, usage/cost estimates and transport observations are retained; raw response text, API keys, headers and private request IDs are not stored. No Harness artifacts, Agent execution, Docker or installation is performed. The live-results directory is not created during preparation.

## Offline validation

19 new cases cover both successful synthetic requests, no Tool dispatch, exact Schema use, unconfirmed Draft preservation, additional fields/permissions, wrong resources, bad function ID/name/arguments, first-error stop, duplicate guard, approval/expiry/hash/output changes and transport failures. Related Provider, Personal Trial, diagnostic and preparation regressions total 225 passed. Ruff lint/format and git diff checks pass.

Actual schema acceptance, function-call behavior, token usage and costs remain NOT_TESTED/UNKNOWN until separately approved live execution. Phase 6A remains BLOCKED / INCONCLUSIVE.
