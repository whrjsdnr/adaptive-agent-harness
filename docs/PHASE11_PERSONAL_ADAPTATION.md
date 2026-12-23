# Phase 11 — Personal measured adaptation

Current verdict: ADAPTATION_E2E_VERIFIED under the explicit Phase 11 DEV_TEST
policy. Baseline and adapted batches, OpenAI proposals/recommendation, actual Laya
Choice, test Artifact saving and separate-process SQLite restoration succeeded.
Performance improvement was not established; OPTIMIZATION_VERIFIED is not granted.
Phase 10D evidence remains separate. Phase 6A stays BLOCKED / INCONCLUSIVE.

## Permission boundary

The original readiness review remains an immutable historical BLOCKED record.
The subsequent explicit user instruction authorizes a new, finite Phase 11 scope:
EXECUTE_AGENT for the pinned incubation fixture, CONNECT for synthetic OpenAI
requests, TOOL for local Laya scoring and PACKAGE for private test Artifacts.
Production and earlier DEV_TEST scopes still reject Agent execution. Every action
receives an exact existing IntegrationApproval bound to its current subject digest;
REQUESTED templates and model output never grant permission.

The new durable ledger carries forward previous API/Laya spending without importing
old approvals. Parent-ledger integrity, expiration, fixture/source/runtime hashes,
CPU affinity, resource ceilings and output paths are checked before issuing each
grant. Baseline and adapted groups each reserve at most four executions, including
warmup. Adaptation execution requires the real completed baseline SQLite receipts.
API limits are ten cumulative calls and $1 estimated usage, including the carried
spending; unknown usage retains the conservative reservation. No budget is reset.

## Agent and local runtime

Reuse `tests/fixtures/incubation_agent/app.py` and `workload.json` unchanged.
The Agent hashes a fixed 64KiB synthetic payload 1,000 times per job for 32 jobs.
The expected digest and total 32,000 completed hashes form the exact-output
functional oracle. All runs use four worker threads and identical input/argv;
adaptation changes CPU/RAM constraints only, not Agent code or work volume.

Baseline: CPU affinity to one approved logical CPU, RAM watchdog threshold 1GiB.
Legacy plans still parse their original resource values. The Phase 11 DEV_TEST
scope clamps CPU affinity to one core and RAM to at most 1GiB. Its three candidate
RAM thresholds are 256/512/768MiB; each execution still requires an exact plan grant.
CPU affinity limits the eligible CPUs; it is not a cgroup time quota. Memory
protection reuses RssMemoryWatchdog (50ms) and existing identity-checked cleanup.
It is sampled protection, not a kernel RAM limit or network/security sandbox.
The source is a pinned, statically reviewed offline repository fixture, not an
arbitrary user/external Agent. Credentials are absent from the subprocess env.
No Docker, sudo, cgroup, package installation or download is used.

The approved local Python starts with -I -S -B through pinned `/usr/bin/time`.
A small fixed entry applies CPU affinity and CPU/output/core-dump limits before
running the exact fixture. Model loading and networking are absent. The entry,
adapter, source files, Python binary, time binary, host/target, Harness and input
are hash-bound. Each batch has a new private output root/marker; an existing root
cannot be reused. GNU time and the exact local Python path were exercised in all eight live runs.

## Measurements and evidence

`PersonalRunObservation` distinguishes MEASURED from SIMULATED. Injected backend
fixtures produce SIMULATED BenchmarkResults and cannot establish live optimization.
The default backend records observed process-batch wall time, GNU time user+system
CPU (0.01s reporting resolution), child-lifetime Peak RSS and the separately
sampled process-tree Peak RSS+Swap. These are different measurements; the adapter
does not invent a joint lifetime RSS+Swap maximum or attribute host swap to itself.

Latency mean/P50/P95 are across end-to-end fixed-work batch repetitions, not
per-job latency. P95 uses nearest rank and with three samples is the maximum;
the small sample size and variability must be reported. Throughput is completed
validated hashes divided by wall time. Failed/missing-output runs do not invent
completed work or disappear from success/error statistics. Warmups are retained
but excluded from measured distributions. The first unexpected failure stops
the batch and retains Receipt, Audit and consumed marker.

The runner persists reservations and typed observations through the existing
private SQLiteHarnessStateStore and SessionAudit. A sidecar write failure retains
the observed receipt in SQLite and marks the batch FAILED. Interrupted RUNNING
state is unknown/non-replayable; restarting does not execute it again. Restore is
read-only and verifies the existing audit chain. No old data migration is needed.

## Adaptation continuation

Existing PersonalHarnessWorkflow.propose(purpose="ADAPTATION") accepts the real,
non-warmup BenchmarkResults and their exact baseline HarnessSpecification. Existing
HarnessScoringAdvisor verifies source/target/Harness bindings and Core FIT/PASS
before the actual Laya comparison. OpenAI receives only allowlisted numeric
baseline summaries, not Agent source/logs. Current-candidate confirmation,
ReasoningSupport, separate CONNECT continuation and Builder PACKAGE gates remain.

After candidate confirmation, the isolated adapted Harness and exact execution
plan receive new PACKAGE and EXECUTE_AGENT grants. The actual authorized schedule
is baseline warmup plus three measured runs, followed by adapted warmup plus three
measured runs. Extra paired controls would exceed the eight-run scope and were not
executed; sequential measurement introduces host-load/time confounding.

The first proposal's model wire exceeded the fixed Laya sequence capacity. The
workflow stopped before model loading. A deterministic ADAPTATION projection now
provides exact numeric min/median/max and observation counts, while retaining full
raw Benchmark evidence and hashes in typed context/receipts. Redundant repeated
Core constraints and opaque digests are omitted only from model-facing text.
Candidate resource values are unchanged. Tokenizer-only preflight verifies zero
truncation; no sequence, time or resource limit was increased. The continuation
checks and imports baseline measurements read-only, never its approvals.
Measurement comparability binds the unchanged benchmark adapter/entry rather than
unrelated planner source; each execution plan still binds the entire current code.

Existing BenchmarkComparisonEngine supplies comparable-evidence checks, statistics,
minimum repetitions, measured improvement and variation gates. The preregistered
goal is at least 5% median wall-time reduction with coefficient of variation at
most 0.10, exact output equivalence and full resource evidence. The existing
strict Evaluator/acceptance policy is unchanged; no fabricated Docker RuntimeRecord
is made for local execution. An incomplete resource/evaluator bridge keeps adoption
HOLD. A successful measurement E2E without improvement may be
ADAPTATION_E2E_VERIFIED, never OPTIMIZATION_VERIFIED. No Harness replacement occurs.

## Validation

Tests use injected observations and existing OpenAI/Laya Mock paths, never the
real CPU Agent or model. They cover action separation, altered/expired grants,
source/runtime/implementation hashes, warmups, failure retention, SQLite restart,
duplicate execution, write errors, host pressure and a regressed candidate.
Existing Provider, Scoring, Approval, SQLite, Runtime and full unit regressions
are run with source frozen. The historical readiness evidence remains under
`artifacts/phase11-adaptation-readiness-20261020`; current execution and preservation
evidence is under `artifacts/phase11-dev-test-20261020`.

## Measured outcome

All eight Agent runs exited zero with exact output, valid observations and cleanup.
Warmups are excluded below; each distribution has only three measured samples.

| Metric | Baseline | Adapted (512MiB) |
|---|---:|---:|
| Mean batch latency (s) | 1.218830 | 1.246312 |
| P50 (s) | 1.222608 | 1.221867 |
| P95 nearest rank (s) | 1.223298 | 1.301561 |
| Aggregate hashes/s | 26254.68 | 25675.75 |
| Sampled peak RSS+Swap (MiB) | 19.793 | 19.879 |
| Mean CPU time (s) | 1.19 | 1.19 |
| Success / timeout | 100% / 0 | 100% / 0 |

All three proposed candidates passed Core FIT/PASS. Laya returned relative signals
0.3346 / 0.3364 / 0.3290 for RAM 256/512/768MiB; OpenAI recommended the middle
candidate using baseline evidence and explicitly uncalibrated signals. The single
model execution initialized in 22.106s and inferred in 4.801s, with sampled peak
RSS+Swap 2,493,751,296 bytes and CPU time 28.071s. ReasoningSupport accepted the
validated result. Three new OpenAI calls consumed 9,356 tokens, estimated $0.00953325.
Including prior spending, the ledger records six calls and $0.01678950.

Mean latency worsened 2.25%, P95 worsened 6.40%, and throughput decreased 2.21%.
Median improvement was only 0.0606%, below the preregistered 5% minimum. Existing
comparison policy REJECTED the candidate; strict adoption remains HOLD. Lowering a
configured RAM ceiling is not evidence of actual performance improvement. No
operational Harness was replaced. Separate-process restart verified 30 test Artifact
files, all eight Agent receipts, session advice and duplicate-save rejection.

The 256MiB requirement floor is a declared trial assumption, not a proven minimum.
Neither sampled memory monitoring nor a venv provides kernel/security isolation.
Docker execution, external Agents and Managed deployment remain unverified here.


## R1/R2 follow-up

[ABBA reliability and parallel CPU readiness](PHASE11_R1_R2_BENCHMARK.md) introduces
separate exact paired plans and explicit process-worker data. The original Phase
11 grants and eight measured executions remain immutable and cannot authorize
the new fixture or longer schedule. This follow-up does not upgrade the historical
optimization verdict or reinterpret the sequential measurements as ABBA evidence.
