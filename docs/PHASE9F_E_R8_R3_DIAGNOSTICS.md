# Phase 9F-E-R8-R3 — Offline Live Failure Diagnostics

## Evidence boundary

R2 returned `TRIAL_REQUEST_OR_VALIDATION_FAILED` with one Provider invocation and no HTTP observations. Its receipt SHA-256 remains `f6dd23e971cc39a0cb530d339bb419a849c46195008a4499925c35b37503599b`. No R2 approval, marker, receipt, or source snapshot is rewritten.

| Stage | What R2 proves |
|---|---|
| Approval/input validation | Exact outer scope, hashes, expiry and request passed before exclusive output creation |
| Credential load | Preflight presence confirmed; actual Provider key-read completion not recorded |
| HTTP attempt | UNKNOWN; `provider_attempts=1` records entry into Provider, not a socket operation |
| HTTP response | UNKNOWN, including HTTP status and size |
| JSON/Responses validation | UNKNOWN |
| Token/cost validation | UNKNOWN; missing measurements are not zero |
| Output validation | UNKNOWN; Korean output not verified |
| Receipt storage | Failure receipt and attempt marker exist and agree on approval ID/plan digest |

The generic catch covers unlisted ProviderError codes, non-Provider exceptions, and trial validation errors. Thus historical attribution to authentication, quota, model availability, or transport is unsupported.

## Reproduced defect and minimal repair

An offline fixture uses the real Python `http.client.HTTPResponse` over an in-memory stream, including a Content-Length header. Reading the last body line exhausts Content-Length and closes `response.fp`. The old next iteration dereferenced `response.fp.raw._sock` and raised AttributeError. The fixture failed before repair and passes after checking `HTTPResponse.isclosed()` before accessing its socket again.

This is a confirmed transport bug and a plausible R2 cause, not proof of the historical live cause. No live response or exception details survived in the old receipt.

## Bounded diagnostics

`HTTPTransport` keeps local numeric/boolean observation fields: transmission_attempted, response_received, http_status, response_bytes, elapsed_seconds, error_category and fixed stage. Attempt means entry to opener.open; it does not prove server receipt. Size is bytes read, not assumed complete Content-Length. Missing transport observations (custom/mock adapters) remain UNKNOWN.

HTTP status maps 400/401/403/429 to request validation/authentication/permission/rate-limit categories. An exact bounded error code `insufficient_quota` on 429 or `model_not_found` on 404 refines the category. A bare 404 is UNKNOWN. These are provider-reported errors, not proof of account balance or general model access. Error bodies are parsed transiently up to 64 KiB plus one overflow byte, never stored. Diagnostic reads use remaining request timeout; an unsupported stream layout leaves the status-only category intact.

TLS and timeout errors are distinguished by exception types, never message parsing. DNS/other transport failures remain UNKNOWN_FAILURE. Malformed JSON/schema, incomplete response, token overflow, missing usage and output validation are distinguished by stage and allowlisted category. No response headers, request IDs, credential material, raw bodies, arbitrary exception messages or tracebacks enter receipts.

The public ProviderError codes remain compatible; incomplete/token-overflow distinctions use an additive category. Existing TLS, no-proxy, no-redirect, no-retry, Privacy and Approval checks are retained.

## Receipt compatibility and recovery

Existing fields are retained. Additive fields bind request and implementation hashes, failure stage/category, HTTP observations, retries=0, and execution_marker_present. HTTP status is populated only from an observed response. Tokens/cost remain null if unavailable. Measured token cost remains an estimate, not a final invoice.

Unauthorized/invalid preflight still fails before creating output. It does not create an unauthorized receipt directory. Receipt I/O failure propagates; it cannot reliably record itself in the failed storage. The existing attempt marker and directory remain and prohibit retry. Caller/process exit evidence is required in that case. Audit entries are local records, not cryptographic server attestations.

## Verification and next live boundary

Offline tests cover 200, 400, 401, 403, 404, 429 rate/quota, 500, TLS, DNS, timeout, malformed JSON/schema, incomplete output, missing/over-budget usage, output validation, credential absence, approval mismatch, duplicate invocation, receipt I/O failure and the stdlib EOF regression. Existing Provider, Personal Trial, Privacy/Approval and natural Preparation regressions are run without external API calls.

No live approval is generated in this phase. A future review must bind the modified implementation hash, exact body/model/budgets, new approval ID/expiry/output and exclusive attempt marker, followed by new explicit user approval. Old R2 approval/marker cannot be reused. Historical HTTP status, tokens, cost and exact failure cause remain UNKNOWN. Phase 6A remains BLOCKED / INCONCLUSIVE.
