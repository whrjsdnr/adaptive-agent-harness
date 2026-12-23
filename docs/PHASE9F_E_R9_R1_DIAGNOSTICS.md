# Phase 9F-E-R9-R1 — Structured validation diagnostics

## Historical evidence

R9's structured receipt records HTTP 200, input/output/total tokens 118/53/171 and CAPABILITY_VALIDATION_FAILED. Its original SHA-256 is `cc52c43bf43591cb38d391ff2410429795227bb0711273ee0188ae6106e3aaae`. The original receipt and approval/markers are preserved.

| Stage | Historical conclusion |
|---|---|
| HTTP response | PASSED, 200 recorded |
| Responses completed | PASSED, required by decoder before returning token usage |
| JSON Schema | PASSED at Provider boundary before returning token usage |
| Structured extraction | PASSED at Provider boundary (JSON parse for schema); subsequent trial parse not separately observed |
| Field allowlist | Existing Schema enum passed; exact CPU/RAM-only set UNKNOWN |
| CPU value/unit | UNKNOWN |
| RAM value/unit | UNKNOWN |
| Extra permissions/fields | JSON additionalProperties check passed; extra schema-allowed proposals UNKNOWN |
| Preparation contract | UNKNOWN, includes unique-field check |
| Draft unchanged | PASSED by execution boundary: no draft instance or mutation route |

The trial-level result check failed after Provider return. The exact failing rule and field/value are unrecoverable because the response was not retained. No Mock reproduction identifies the historical cause.

## Change

Only the R9 capability trial validator is extended. Existing OpenAI Responses Adapter, NaturalPreparationParser, Preparation Schema, Preparation contracts, Function Calling acceptance and Personal/Managed policies remain unchanged.

A fixed-rule diagnostic reports failure stage, rule ID, allowed field ID (or null), category, expected/actual JSON type and match boolean. Unknown field names are never echoed. No proposed value, entire JSON, response body, exception repr or Pydantic error body is persisted. Success summaries now contain cpu_matches/ram_matches rather than candidate strings.

Checks distinguish JSON extraction, shape/type/additional fields, enum allowlist, extra permission proposals, existing Preparation uniqueness/contract, CPU format/exact value and RAM format/exact value. Expected strings remain exactly `2` and `2GiB`. `2.0`, `2 cores`, `2GB` and `2048MiB` are not normalized or silently accepted. Semantic comparisons are unchanged; new format rules classify failures without expanding acceptance.

Provider-side schema rejection occurs before trial extraction, so the receipt reports the schema stage with UNKNOWN actual field/type instead of guessing. If custom/mock transport has no HTTP observation, HTTP remains UNKNOWN. Draft preservation is a no-mutation boundary, not an inference from model output.

## Offline evidence

25 new cases cover valid values, CPU/RAM units, exact mismatches, additional fields/permissions, missing fields, wrong types, enum and duplicate rejection, schema-valid semantic failures, redacted diagnostics, persisted failure receipts and old/new acceptance parity. Existing capability, Preparation, Responses, Personal Trial and HTTP diagnostics regressions are included: 144 passed. Ruff lint/format and git diff --check pass.

No API call or real API key access, Tool dispatch, Docker, Agent or installation occurred. No new live approval was generated. A future live review needs the changed implementation hash, fresh approval/expiry/output/markers and explicit user approval; it must not reuse R9's consumed approval. Final live failure cause and future Function Calling behavior remain UNKNOWN. Phase 6A stays BLOCKED / INCONCLUSIVE.
