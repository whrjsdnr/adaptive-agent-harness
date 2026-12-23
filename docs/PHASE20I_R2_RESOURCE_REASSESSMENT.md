# Phase 20-I R2 — PSI hypotheses and bounded startup readiness

The latest actual failure is `PAYLOAD_RESOURCE_PREFLIGHT_NOT_HEALTHY` at full
memory PSI 2.68%, before any payload file was opened. The 2% startup/recovery
criterion failed at 9.534 seconds; the 10% hard cap did not trip. OOM counters
remained zero. Preserve its HALTED ledger and empty payload output as evidence.
Do not label this failure with the older 20-H 12.08% hard-cap cause.

## Selected execution candidate

Keep the approved hard protection defaults: full memory PSI >10% HALT, warning
at5%, mandatory OOM/Audit/owner/timeout/cleanup protection, CPU2/AS3GiB/NPROC128,
one fresh attempt, network none and a30-minute deadline.

An explicit `--readiness-wait-seconds 60` contract permits startup to wait for a
new continuous10-second healthy interval instead of failing on the first sample
outside full PSI2%/some5%/I/O full2%. A nonhealthy sample resets only the healthy
window. It never resets the60-second readiness bound or the session deadline.
The independent hard watcher continues while waiting. No payload file is written
until readiness passes. The default0 preserves immediate startup rejection.
The supervisor and worker each perform this check within the same outer deadline.

This is not permission to reactivate a HALTED session or to approve a changed
revision. Source archives remain immutable and reuse requires new source/Checkpoint
bindings and an exact approved review. Runtime import/loader/inference is excluded.

## Offline hypotheses

`ResourcePolicyCandidate` describes environment- and optional Hardware Profile-bound
replay hypotheses, not executable policy. A/B/C compare an immediate10% cap,
5% warning/10% pause/20% cap, and10% pause with15 seconds sustained pressure and
20% emergency cap. All retain non-PSI safety checks and bounded pauses. B/C are
deliberately rejected by the active `PayloadResourcePolicy` contract. They require
separate exact policy approval before any future runtime integration.

A replay counts only decisions within an observed prefix. The older12.08% trace
ends when protection stopped it; it cannot establish recovery duration or eventual
success under a hypothetical pause. Pausing would change subsequent I/O and
pressure. Do not fill the missing tail with normal samples or label zero observed
halts under20% as safety verification. Current2.68% startup failure is a distinct
readiness decision, not evidence that the10% hard cap is too conservative.

## Attribution

New snapshots record host memory/I/O PSI avg10 and total microsecond counters,
local process RSS, cgroup memory.current/max and optional memory.events. Missing
optional event data is null. A change in cgroup OOM-kill counters is terminal.
The existing init.scope is shared and is not an owned project cgroup. Its memory
usage/events cannot be attributed solely to AAH. Role RSS sums can double-count
shared pages. Host available RAM/OOM and PSI provide different observations;
neither high available RAM nor zero OOM proves that stalls are harmless.

Historical traces lack synchronized PSI-total and memory.events baselines. Their
deltas remain UNKNOWN. Only a newly approved execution can measure the added
fields over the actual workload. Do not collect live raw process workloads or
change host cgroups to fill this gap during offline analysis.
