# Phase 20-I — Resource-aware inert payload placement

This is an opt-in extension of the existing Wheel materializer, append-only
Authority, checkpoint journal, Audit writer, independent observer and supervisor.
It does not install packages, mount a runtime, import payload code or infer with a model.
Historical HALTED outputs remain read-only evidence and are never reopened as sessions.

The exact `PayloadResourcePolicy` is part of the environment fingerprint, recovery
binding and approval subjects. A changed implementation, policy, source manifest,
command, output or expiration needs a new exact approval. No approval is minted here.

## Readiness and hard protection

Preparation, supervised startup and the worker perform sustained readiness checks.
The preparation check is not execution authority. Startup requires ten seconds of
healthy samples at 0.5-second intervals: full memory PSI at most 2%, some at most
5%, and full I/O PSI at most 2%. A healthy interval does not promise future stability.
RAM, disk reserve, swap growth, OOM counters, RSS and cgroup observations are recorded.
Missing or failed observations fail closed. CPU affinity and RLIMITs remain distinct
from aggregate cgroup enforcement; cgroup observations never claim delegated limits.

The independent supervisor and observer continue running while the worker waits.
The existing hard memory full PSI limit remains **10%**, some PSI 20%, observation
gap 3 seconds, with unchanged OOM, Audit, ownership, cleanup and time protections.
The worker also checks that its parent still matches the attested supervisor identity.

## File-boundary pause

Warnings begin at full memory PSI 5%, some PSI 10%, or full I/O PSI 10%.
The current file may finish through existing hash/content/fsync/atomic publication.
If hard protection trips, its unpublished temporary file remains isolated instead.
Before opening the next file, the worker syncs the checkpoint and commits
`PAYLOAD_PAUSED` with its checkpoint reference and completed-file count.

Resume requires three continuous seconds below the recovery thresholds, followed
by a committed `PAYLOAD_RESUMED`. Repeated warnings reset the healthy window, never
the session deadline or cumulative pause budget. A single pause is at most 60 seconds;
all pauses total at most 120 seconds. Any failure is terminal, including checkpoint
or Audit failure, supervisor loss, timeout or hard pressure. HALTED is not resumable.

I/O remains sequential with a single file open for publication. The existing 1MiB
stream/hash buffer and content inspection caps are retained. The opt-in policy
adds a 50ms protected yield after each eight file starts. Durable checkpoints remain
every 64 published files, plus a checkpoint on pause. Neither throughput nor PSI
improvement is claimed without a new measured comparison. Final read-only payload
verification retains hard protection; the soft pause gate applies to placement.

## Reuse and restoration

New sessions revalidate source bytes, sizes, modes, UID/GID, identities and manifest.
HALTED source evidence also pins its session, plan, completion journal and durable
checkpoint files. Checkpoints are hints, not a replacement for reading actual files.
Reuse copies into a distinct private output, never hardlinks into historical evidence.
Incomplete files are rebuilt from the original Wheel and never repaired in place.

Audit restoration verifies the exact count and sequence: START, resource PREFLIGHT,
zero or more PAUSED/RESUMED pairs, VERIFIED. Legacy two-event runs remain compatible.
SQLite restoration and payload verification remain independent of runtime success.

## Offline verification and live boundary

Synthetic tests cover warning/hard pressure, normalization/repeated warnings,
stalls, bounded waits, parent loss, a stopped synthetic worker, persistence failure,
atomic publication, source corruption, checkpoint bindings and independent SQLite
restore. They are not evidence of full real-agent payload completion or performance.

Prepare a new contract with the existing preparation tool's `--resource-aware`,
`--supervised`, `--checkpoint-every 64` and an exact read-only resume source.
Actual placement remains prohibited until the resulting exact SHA has valid human
approval. One fresh session, one materialization attempt, 30 minutes, CPU2/AS3GiB/
NPROC128, network none and the existing 8GiB storage contract remain unchanged.

Preserve historical X86_CORE_ACCEPTED at its approved revision, ARM64 DEFERRED,
Phase6A BLOCKED/INCONCLUSIVE and optimization HOLD.

Phase 23-R1 adds an explicitly reviewed 4MiB/s cooperative pacing alternative.
The existing preparation tool accepts `--maximum-stream-bytes-per-second 4194304`
only with cooperative I/O and the exact scoped C20 contract. The default remains
8MiB/s; LEGACY10, PSI warning/resume/hard-stop thresholds, OOM, deadlines and pause
budgets are unchanged. This contract option is inactive until a new exact SHA is
approved. Trace replay cannot predict that reducing this rate lowers Host PSI:
the existing Planner/Evaluator must retain UNKNOWN effectiveness and reject a
candidate whose required host-readiness or approval gates fail.

## Phase 23-R2: independent I/O observation (pending exact approval)

`--independent-io-observation` requires both `--resource-aware` and `--supervised`.
It adds an explicit environment/recovery/approval binding; it is disabled by
default. The default Worker observation gap remains three seconds. The Observer's
three-second sampling requirement is unchanged in either mode.

In the opt-in mode, reviewed instrumentation records actual operation START/END
events, monotonic times, paths and a chained sequence. Worker self-sampling can
bridge a blocking I/O operation only when the independent Observer proves real
coverage over the entire gap. No missing sample is replaced or synthesized.
The outermost I/O lease is limited to 30 seconds, including nested operations.
Both independent Observer and Supervisor validate the journal and enforce this
deadline while the Worker is blocked. This new lease is a review candidate, not
authority to execute or a change to Host PSI thresholds.

Observable states are RUNNING, IO_IN_PROGRESS, CHECKPOINTING, PAUSED,
UNRESPONSIVE and HALTED. Repeated Worker RUNNING events do not renew an idle
deadline. A stopped/reparented/reused process, stale or corrupt independent
observations, an invalid journal, missing Supervisor, OOM, hard PSI violation,
timeout, failed checkpoint/Audit or cleanup failure remains terminal. The
existing single-pause and total-pause budgets are retained.

The journal remains open through payload verification, Audit drain and the
prestarted independent restorer. After the Observer is intentionally closed,
Worker coverage is detached; the Supervisor still bounds final metadata I/O.
A separate final-stage evidence record pins the closed databases after COMPLETE
so a later read-only restore does not rely on a pre-COMPLETE database hash.
The Supervisor checks the Observer's PID/start identity and process state without
waiting for Worker I/O to return. Intentional Observer shutdown requires an exact
review-bound marker referencing the successful independent restorer and its
verified cleanup. The marker starts a non-renewable 30-second final metadata
handoff. Supervisor Host/OOM/RSS/time checks and journal integrity checks continue;
the Worker cannot select this state by sending a heartbeat. Missing proof, changed
proof, a future marker or an expired handoff is a terminal protection failure.

The journal's hash chain establishes local consistency, not authentication
against an attacker that can rewrite every same-UID file. Instrumentation is
trusted reviewed Backend code; Agent code is never loaded in this placement
path. A heartbeat or valid I/O event is not proof of file publication, a durable
checkpoint, payload integrity, Runtime readiness or successful Agent inference.
Only actual bytes and the full independent verification establish those claims.

Regression evidence distinguishes synthetic clocks, tiny inert Wheel fixtures
and real local helper-process lifecycle tests from real-agent payload execution.
Existing partial payloads and HALTED authorities remain read-only sources. A
new exact SHA approval is required before exercising this implementation on the
real 48-Wheel payload; no automatic retry or authority renewal is introduced.
