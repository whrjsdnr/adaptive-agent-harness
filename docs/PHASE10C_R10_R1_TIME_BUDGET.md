# Phase 10C-R10-R1 — Personal initialization time budget V2

This phase implements contracts, mock verification and a fresh initialization-only review.
No actual model load/inference, download, API call or administrator operation is performed.
Phase 6A stays BLOCKED / INCONCLUSIVE. Earlier R6/R9/R10/R11 records are immutable.

## Evidence and policy choice

R9 measured Torch import2.687s, Laya import0.071s and tokenizer13.104s. Model construction
started but did not finish before initialization20s; weights/Ready timings remain UNKNOWN.
R10 repaired an offline-reproduced exit observation race; its identity-checked pidfd logic,
fail-closed live-memory observations, 3GiB startup headroom, 2GiB RSS+Swap observational
threshold and50ms sampling remain unchanged. Sixty seconds is a candidate budget, not
verified sufficient initialization time or a performance promise.

## Explicit opt-in contract

PersonalLayaInitializationPlan.time_budget=PersonalInitializationBudget opts in to
PERSONAL_INITIALIZATION_V2. V2 requires initialization60s and Host90s together. Omission
keeps legacy initialization20s / Host30s and serializes without the new field. Partial
mixtures and arbitrary values are rejected. Reasoning inference10s is unchanged;
initialization-only inference remains forbidden0s. Personal reasoning, PERSONAL_ENFORCED
and Managed plans cannot opt in through a caller flag. Request digests bind every budget;
old R11 reviews and approvals do not authorize V2. Schema/implementation/policy hashes
change, and a fresh explicit TOOL approval is mandatory.

| Scope | Legacy | V2 | Start / contents |
|---|---:|---:|---|
| Reviewed command overall | not separately capped |165s| before command preflight; all work/receipts, nested scopes |
| Preflight | outside Host |30s| reviewed preflight, runtime validation, paths/model checks |
| Model verification | outside Host before staging |20s| nested preflight hash loop; also verified model copy in staging |
| Staging | outside Host |30s| admission/output creation overhead remains under total; copy model+engine inside staging scope |
| Runtime revalidation | consumes Host30 |20s| backend environment hashes, nested Host90 |
| Worker spawn | consumes Host30 |5s| Popen, memory guard attachment, gate release, nested Host90 |
| Child validation | consumes Host30 |5s| child environment/implementation/model checks, nested Host90 |
| Imports + initialization |20s|60s| child before Torch import through Laya/tokenizer/construction/weights; Ready afterward |
| Host / watchdog |30s|90s| Host wraps backend including revalidation/spawn/child; watchdog starts after gate |
| Inference |10s reasoning /0 initialization|unchanged| no inference in the reviewed operation |
| Cleanup |5s|5s| shared monotonic cleanup deadline; process identities/descendants verified |

Total165s provides a finite end-to-end budget: preflight30 + staging30 + Host90 + cleanup5
plus10s bookkeeping margin. Sub-budgets overlap and are NOT added twice. Executor also
nests a165s bound, which shortens to remaining command time instead of resetting the clock.
Its repeated runtime preflight still consumes total time; no claim that all nominal inner
budgets will always be available. Host overhead or slow native code may end a run earlier.
Stage input copying verifies original hashes while copying; this is real I/O, not artificial
time subtraction. The model file set/hashes are unchanged.

All deadlines use existing monotonic accounting and ITIMER_REAL; nested scopes restore only
remaining outer time. Signals can be delayed in native code, so these are finite software
deadlines, not hard real-time isolation. RSS sampling remains observational, not kernel RAM
isolation. A child CPU-time limit must not silently retain30 CPU seconds while allowing60s
initialization: bootstrap soft CPU limit30s is retained, with hard ceiling90s; after validated
V2 parsing both are90 CPU seconds (one CPU thread, Host90 wall seconds). Legacy typed plans
restore both30. No Managed Runtime CPU policy changes.

## Observation and failure behavior

Optional WorkerReceipt.preparation_events contains typed START/END/TIMEOUT events, UTC event
creation times and monotonic elapsed values relative to executor preparation origin.
It records PREFLIGHT, STAGING and MODEL_VERIFICATION, including staged pre-launch failure.
Existing diagnostics preserve a separate shared backend/child monotonic origin for spawn,
Torch/Laya imports, tokenizer, construction, safetensors, Ready and cleanup. Do not subtract
elapsed values across the two origins. No missing END is synthesized on failure.

If preflight fails before SQLite admission, no worker starts and no reservation is fabricated;
the reviewed command saves a private safe failure receipt/journal instead of an executor
receipt. If staging fails after admission, the existing consumed-request ledger and timeout
receipt remain, and new staging is removed only after confirmed cleanup. An overall deadline
can fail after a phase receipt was persisted; command failure must not be reported as overall
success, and the existing receipt is never rewritten. Receipt persistence failure is still a
failure; no retry, approval reuse, resource increase or model replacement is authorized.

## Offline verification / next live step

Tests use fake ML functions/processes and synthetic delays only. They cover13s tokenizer,
construction over20s, safetensors delay,60s exhaustion, preflight/staging/model verification
failure, Host/total deadlines, missing/expired/mismatched approval, duplicate execution,
watchdog loss, descendant cleanup, SQLite and legacy JSON round trips. The exact check counts
and integrity results are in artifacts/phase10c-r10-r1-time-budget-20261020/completion-report.json.

A separate new review binds exact model/environment/locks, request/schema, source/policy,
argv, paths, expiry and max1 initialization /0 inference. It creates REQUESTED only, never
APPROVED. Live execution requires user confirmation of its exact review SHA and a fresh
read-only preflight. Preserve consumed marker/audit/receipt on failure. No choice/scoring
permission is implied. Actual Ready latency, CPU time, peak RSS and post-repair live watchdog
reliability remain UNKNOWN until an approved initialization run.
