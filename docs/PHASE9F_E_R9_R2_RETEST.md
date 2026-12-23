# Phase 9F-E-R9-R2 — Structured-only retest preparation

The original R9 Structured Output body (916 bytes) and Preparation Schema are byte-for-byte unchanged. Expected candidates remain exactly CPU `2` and RAM `2GiB`; output 512 tokens, timeout 30 seconds, no retries, model fallback, Tool execution or Draft mutation.

CapabilityTrialPlan now permits only `(structured,)` with one request hash and max_requests=1, or the original default `(structured,function)` with two hashes and max_requests=2. A validator rejects mismatched counts, reordered/duplicate cases, empty cases and function-only scope. The executor iterates the approved plan's cases. A successful structured-only request cannot trigger a second request. Changed scope invalidates the approval digest. Historical records are not migrated or edited.

R9-R1 value-free stage/rule/allowlisted-field/type/match diagnostics are retained. No actual candidate values or raw JSON are persisted. HTTP/Responses/JSON Schema and semantic checks remain separately observable; unavailable evidence stays UNKNOWN.

New review: `artifacts/phase9f-e-r9-r2-structured-retest-20261019/execution-approval-request.json`. It is AWAITING_EXPLICIT_EXECUTION_APPROVAL, not permission to execute. Only a REQUESTED approval template exists. The live-results directory and markers are absent. Credential presence is not tested; trusted local .env is loaded only at approved execution time, without logging key contents, lengths or hashes.

Existing price evidence is reused within its original validity window, not refreshed online or extended. Conservative full-context token estimate is $0.302304, planning budget $0.31; neither is a final invoice guarantee. Personal cost-liability approval must be explicit and specific to this new review. Account balance and final invoice UNKNOWN are not Personal Trial gates.

Eight new scope tests plus existing diagnostic, CapabilityTrial, Preparation, Responses and Personal Trial regressions: 152 passed. Ruff lint/format and git diff --check pass. No actual API request, installation, Docker, Agent or SOC run. Before a live attempt, recheck all input/implementation/policy/schema hashes, expiry, new output/marker absence and key presence after approval. R9's consumed grant/markers cannot be reused.

Historical failed field/value, live retest outcome, token usage and final billing remain UNKNOWN. Phase 6A remains BLOCKED / INCONCLUSIVE.
