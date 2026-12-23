# Phase 11-R1/R2 — ABBA reliability and parallel CPU readiness

Historical readiness: offline implementation and injected-data validation. The initial
Live R1/R2 preparation was BLOCKED by the earlier finite DEV_TEST scope: the original fixture-only baseline 4 and
adapted 4 reservations are consumed. That scope also binds CPU affinity to one
logical CPU. A new fixture, altered runtime arguments, multicore affinity and at
least 22 executions per paired experiment cannot inherit that authorization.
That historical preparation issued no scope or APPROVED record. The subsequent
explicit user instruction separately authorizes the pinned parallel fixture and
two ABBA plans (44 total executions). A new bounded scope and durable ledger carry
forward old spending without resetting the parent ledger or reusing old grants.
The resulting actual experiment is recorded below; prior evidence remains unchanged.
Phase 6A stays BLOCKED / INCONCLUSIVE.

## Measurement service

`PairedBenchmarkPlan` binds both exact configurations, source/runtime/implementation
hashes, Host/Target/Agent, ordered schedule, private output path, expiry and a
preregistered statistical policy. `PairedBenchmarkRunner` requires a new exact
EXECUTE_AGENT IntegrationApproval for the complete plan. Old four-run plan grants
cannot match its digest. Earlier DEV_TEST scopes still do not grant this operation. A new optional
DevPairedPolicy checks the pinned fixture, binaries, four eligible CPUs, 1GiB
threshold and exactly five ABBA blocks. It reserves each worker-2/worker-4 pair
once, durably, with a combined maximum of 44. Execution requires that explicit
scope and cumulative quota;
calling the runner does not create such permission.

The serial schedule is warmup A, warmup B, followed by at least five ABBA blocks.
Thus each arm has one retained warmup and ten measured executions. No simultaneous
Laya/Agent dispatch is introduced. Each run is reserved in SQLite before backend
entry; interrupted pending work is UNKNOWN and cannot be replayed. Existing private
SQLite, typed BenchmarkResult, audit chaining, exclusive marker/file creation,
LocalCPUBackend, sampled tree memory watchdog and identity-checked cleanup are
reused. Errors stop the batch and preserve the attempted run or pending reservation.
No failed observation or outlier is silently removed. A sidecar receipt write
failure leaves the observed receipt in SQLite and marks the trial failed.

Record UTC start/end, monotonic start/end, arm, block, warmup, run/approval/plan
hashes and environment fingerprints. Compare only the same source, input, Python,
GNU time, physical target, evaluator and measurement method. Deliberate candidate
runtime/resource changes are bound in their separate Harness hashes. Preserve all
unknown CPU/memory observations; do not replace them with zero.

## Statistics

Summarize mean, median, nearest-rank P95, sample standard deviation, coefficient
of variation, aggregate validated hashes/total wall time, CPU time, sampled peak
tree RSS+Swap, success and timeout counts. Batch process latency is not per-job
latency. Lifetime child RSS and sampled process-tree RSS+Swap remain distinct.
Failures contribute their measured durations and zero validated hashes; a failure
also makes the comparison INCONCLUSIVE.

Bootstrap 95% percentile intervals resample entire ABBA blocks, preserving each
block's two baseline/two candidate measurements. Use a fixed seed and at least
1,000 replicates; default 2,000. Paired effects use block-level A-minus-B means;
standardized effect is paired dz, UNKNOWN for zero difference variance. The
improvement interval uses 1 - sum(B block means)/sum(A block means). An interval
including zero is INCONCLUSIVE. This is a bootstrap estimate, not an exact p-value
or proof of independence. Only five independent block clusters remain a small
sample; temporal drift and host load must still be reported.

Operational improvement additionally requires at least 5% median reduction and
CV <= 0.10, successful equivalent outputs, complete MEASURED evidence and no
resource/safety failures. This statistical result confers no adoption permission.
Existing Evaluator, Compatibility and runtime policies are unchanged. Injected
backends are explicitly SIMULATED and cannot earn Live verification.

## Parallel CPU configuration

New isolated fixture `tests/fixtures/parallel_cpu_agent` uses ProcessPoolExecutor
with the spawn context, 32 deterministic jobs and the same 32,000 hash work/output
oracle for worker counts 1/2/4. Each count, including worker 1, uses the process
pool to keep the mechanism comparable. Old incubation_agent is unchanged and
continues using threads; its large hashlib payload may release the GIL, so this
change is not justified by a false assertion that every old hash operation was
serialized by the GIL.

`Parallelism` is bounded data, not a shell command. `ParallelCPUPlan` binds that
configuration to an exact fixture, fixed argv, 1GiB sampled memory ceiling, one
shared eligible CPU set (up to four), 30s wall timeout and 5s cleanup. Worker count
and available/eligible CPU count are independent. With a one-core affinity, a
four-process result is oversubscription, never a multicore scaling result. A fair
worker scaling trial uses the same four eligible CPUs for all arms; CPU affinity
is not a CPU-time quota or Managed sandbox. All spawned children inherit affinity
and the credential-free environment. Tree RSS includes children; per-worker peak
memory remains UNKNOWN unless separately measured, and GNU time child RSS is not
a simultaneous sum of process peaks.

OpenAI's default resource-only schema is unchanged. An explicit opt-in schema adds
only process workers 1/2/4 with fixed seed/mechanism/work amount. Core still checks
resource FIT/PASS before scoring. Candidate identity/set hashes include parallelism;
Laya State and Criteria include the exact worker count. Equal CPU/RAM candidates
are distinct only when their explicit parallel configuration differs. ReasoningSupport
retains this runtime data without execution authority. Generic CPU/RAM confirmation refuses an unknown parallel runtime. For the single
pinned parallel fixture only, the workflow validates the complete fixed argv and
rewrites only workers 1/2/4, preserving rounds and input. The paired scope checks
that same delta before confirmation. Actual execution still needs an exact
ParallelCPUPlan/ABBA grant; arbitrary user Agent commands are never edited.

## Presentation and execution boundary

`aah benchmark paired --db /absolute/private/benchmark.sqlite [--json]` reads only
an existing verified checkpoint. It displays progress, arm, counts, wall/CPU/RAM and
comparison; current liveness is UNKNOWN. The Runner's progress callback can feed
the existing terminal renderer. Presentation issues no TOOL/CONNECT/PACKAGE grants.
At initial readiness the new OpenAI/Laya recommendations and scores were UNKNOWN.
The separately authorized Live outcome below supplies new evidence; old scores
are never reused for a different candidate set.

A complete worker-1-vs-2 plus worker-1-vs-4 comparison needs two 22-run plans
(44 Agent executions, including four warmups), with sequential execution. An
additional initial-baseline collection, if required before candidate generation,
needs its own explicit count/plan and cannot be hidden in that quota. OpenAI
requests must bind new synthetic summaries and parallel schema; current unused API
budget alone is not permission to transmit a new fixture/prompt. Laya needs a fresh
input/candidate-set grant. Test-only Artifact PACKAGE scope is separate. All of
these initially unresolved conditions remain BLOCKED_NOT_EXECUTABLE in the preserved
readiness review; a later explicit instruction is recorded in a separate scope below.


## Authorized Live outcome

The new scope `artifacts/phase11-parallel-dev-test-20261020/approved-dev-test-scope.json`
is bound to the explicit follow-up user instruction. It inherits six previous API
calls/$0.01678950 and previous Laya attempt IDs, and retains the older eight Agent
reservations as history. Two new exact subjects reserve 22 runs each; no parent
approval or exhausted marker is reused. The new paired quota is now fully spent.

Both trials completed: 44 actual Agent executions, four warmups and 40 measured
runs, exact identical outputs, all exits zero, no timeout, sampled memory or
observation failure, and identity-checked cleanup. Each worker reported per-job PID,
processor ID, inherited affinity and memory snapshots to a bounded hash-checked
sidecar. Observations prove distinct process workers and execution within CPUs
0/1/2/3. Per-worker RSS high-water marks remain distinct from simultaneous tree
RSS+Swap; sums of individual peaks are not reported as a joint peak.

| Comparison | Baseline mean / median / P95 (s) | Candidate mean / median / P95 (s) | Mean improvement 95% block-bootstrap interval |
|---|---|---|---|
| Worker 1 vs 2 | 1.297762 / 1.284892 / 1.341411 | 0.787548 / 0.781555 / 0.867858 | 36.97%–41.03% |
| Worker 1 vs 4 | 1.310375 / 1.310461 / 1.340367 | 0.539782 / 0.538072 / 0.584080 | 58.22%–59.37% |

Both met the preregistered 5% median and CV<=0.10 operational-improvement criterion.
These are local synthetic-workload findings, not general application speedups or
Managed/Container adoption authorization. Only five block clusters per trial were
sampled; confidence intervals are exploratory percentile estimates. Worker2 vs4
was not a direct paired experiment, and each comparison keeps its own control arm.

Twenty real baseline records feed the model path. When the legacy 32-metric input
bound would be exceeded, exact median/min/max/count summaries replace repeated
metrics and reference the full baseline evidence hash. Original measurements remain
in SQLite and receipts. Parallel State is compacted losslessly by sharing fixed
mechanism/seed/work fields; all three worker counts remain exact. Tokenizer-only
coverage verified 983 tokens, three distinct markers and zero truncation, without
raising the 1024-token model limit.

Two new gpt-5.4-mini Responses requests succeeded (HTTP200), with 6,982 tokens and
estimated $0.00691275. The cumulative ledger is eight calls/$0.02370225, within its
unchanged ten-call/$1 cap. Standard reviewed prices are $0.75 input/$4.50 output
per million tokens ([official model documentation](https://developers.openai.com/api/docs/models/gpt-5.4-mini)).
Actual account billing remains UNKNOWN.

One real Laya initialization and one Choice inference completed. Initialization was
24.627s, inference 5.095s, sampled tree RSS+Swap peak 2,471,268,352 bytes, CPU time
28.402s, exit0 and cleanup confirmed. Its relative signals for Worker1/2/4 were
0.3335/0.3306/0.3358 (rounded, uncalibrated). Accepted ReasoningSupport was joined
with typed, source/Core-bound actual ABBA comparisons for the final separately
CONNECT-approved request. OpenAI recommended Worker4. The exact worker argv was
confirmed only for the test fixture and saved through PACKAGE gates. Baseline and
selected test Artifacts contain 30 files total; no Docker image was built or run.

All 44 measurements precede the final model recommendation; the selected Artifact
matches an already-measured runtime configuration. No extra post-recommendation
Agent run was authorized or executed. Separate-process restoration checks session
state, exact workflow-bound Choice Advice, all 44 receipts, Artifact hashes and
duplicate-save rejection. The first restore checker assumed one advice record;
a final additive verification instead matches the selected digest, preserving the
unrelated ADVISOR_UNAVAILABLE record and the original checker output.

The verdicts BENCHMARK_RELIABILITY_VERIFIED, PARALLEL_AGENT_VERIFIED,
ADAPTATION_E2E_VERIFIED and OPTIMIZATION_VERIFIED apply to this constrained local
trial. Operational deployment remains unchanged. Phase6A remains
BLOCKED / INCONCLUSIVE. Full regression and preservation results are in the
new completion report; earlier readiness and failure records remain immutable.


Strict Evaluator adoption remains HOLD: sampled RSS+Swap and individual process
RSS high-water marks do not establish the exact lifetime joint process-tree RAM
peak. OPTIMIZATION_VERIFIED here denotes the preregistered local fixed-work latency
criterion, not strict production acceptance. The generated Docker Artifact retains
unverified declared image metadata (Python3.12.15), whereas the actual local CPU
trial used Python3.12.14; no claim of tested Docker-image equivalence is made.
