# Phase17-R1 — bounded real Vision benchmark preparation

Phase17-R1 reuses the original MOG2 Agent, Generated Harness, sealed 2599-file
Vision payload, 14-package lock and existing Vision dispatcher. Preparing this
review is offline work. Docker queries, Probe, Agent and Scheduler execution need
the new exact review SHA and external SESSION_OPEN/INVOKE_TOOL/EXECUTE_AGENT/
TERMINATE_AGENT grants. Old Phase16 grants and COMPLETE/HALTED ledgers are not
execution authority. Managed policies are unchanged.

## Input and hardware scope

The retained Phase16-K synthetic AVI has SHA-256
`e9fa7ef1a4c79fc54e2ebdcbf060961898e40fefd0b9d63eadebb7689a4d6234`,
39,816,232 bytes, 384×288, 30 FPS and 120 frames. It is not a retained Gazebo
camera capture. No Camera/DDS/physical-device quality or latency is inferred.
Existing six compatibility dimensions remain UNKNOWN where source requirements
are unknown. Any explicit INCOMPATIBLE dimension blocks execution. The reviewed
x86 experiment tests resource limits, not deployment acceptance or minimum RAM.

## Preparation and execution

`scripts/prepare_edge_validation_review.py OUTPUT` reuses the existing sealed
Vision preparer and exclusively writes a new review and small support tree. It
does not copy OCI layers or extract/reinstall the payload. The original source,
image, input and payload are verified and preserved. The new Pydantic11 content
and pandas396 reuse approvals must match the new environment digest.

After exact approval, `scripts/run_edge_validation.py --review PATH --sha256 SHA
--authorization PATH` delegates each operation to
`scripts/run_vision_integrated_review.py`. Its R1 context requires explicit
external grants; it does not mint approvals from the historical Phase16 grant.
The existing host sampler, DockerCLI, reservation chain, durable Audit writer,
Collector, output restoration, SQLite checkpoint, separate-process restoration
and cleanup remain in use. R1 does not complete the authority after its first
successful operation.

Budgets are separate and mutually exclusive: 22 Benchmark operations, up to5
Harness operations, up to5 ABI Probes and up to5 Scheduler operations (at most37
containers). Normal success needs25 containers. Session lifetime is at most8h,
concurrency1, CPU2, PID128 and network none. Baseline/Probe/Scheduler use3GiB;
the reviewed resource-only candidate uses2GiB. Swap is disabled by matching
memory/memory-swap limits. Both use private cgroup namespaces and read-only
rootfs/mounts, UID/GID65532, dropped capabilities, no-new-privileges and a bounded
16MiB noexec /work. Input plus work stays below64MiB. Downloads, installation,
image operations and ARM64 emulation are excluded.

The existing strict Bridge watchdog and DEV_TEST Audit5/15/30s policies are
serialized in the review. A memory-pressure policy is not weakened by this work.
Protection failures HALT; pending, failed and expired reservations survive
restart. No budget or old ledger is reset. Implementation changes invalidate the
frozen review until a reviewed revision is available; no unimplemented automatic
revision authorization is claimed.

An ownership-checked Docker inspect may report a running PID that exits before
procfs/cgroup sampling. If that read reports FileNotFoundError, the dispatcher
performs another ownership-checked inspect. Only a stopped container with PID0
continues to final exit/journal/output validation; a missing cgroup for a still
running container is RESOURCE_CGROUP_OBSERVATION_MISSING. This does not fabricate
a resource sample or accept a nonzero exit. Permission and ownership errors
propagate. The prior failed operation remains charged to its original ledger.

## Candidate and measurements

A fresh accepted Baseline must prove both process lifetime RSS and the kernel
cgroup memory peak through Agent reap are at most1GiB, with swap disabled.
Only then does the existing CandidatePlanner create a 3GiB→2GiB RAM experiment.
This headroom rule is not a minimum-memory measurement or a speedup claim.
Candidate bytes are anchored in the existing append-only ledger.

Phase14 schedule/block_bootstrap are reused: two warmups followed by five ABBA
blocks (10A/10B measured runs). The trial has22 operations total; a failed
Benchmark operation remains in the budget and holds the trial. It cannot be
dropped, replaced as an outlier or produce optimization acceptance. An additional
full trial would require additional reviewed budget. This first contract does not
implement selection among multiple trials.

The new wait4 helper records final Agent CPU and kernel lifetime RSS. This is
single-process RSS, not aggregate process-tree peak. Lifetime RSS+Swap is usable
only when kernel swap is disabled. A separate cgroup peak through reap includes
container memory; host samples remain separate. Launch-to-reap latency includes
startup and up to50ms poll observation delay. Throughput is120 frames divided by
that interval. P50/P95 across runs are not per-frame camera latency. The Agent's
actual non-warmup90 per-frame total_ms values additionally provide per-run frame
latency percentiles. Storage is a final writable snapshot plus retained input,
not a lifetime storage peak. Unmeasured values stay null.

Only the ABI Probe performs full loader/Schema/decoder checks. Each Agent
operation rechecks bytes, mounts, versions and actual imports, and reuses the
accepted same-revision session Probe for full loader/Schema/decoder evidence.
The original Agent still decodes and processes all120 frames; the Collector
checks its actual results. Reuse markers explicitly say the full Probe was not
repeated inside that operation.

The reviewed functional projection retains complete status/configuration,
frame identity/state/drop/warmup fields and events/clips CSV hashes. Only the
explicit header-listed timing metrics/run IDs and the validated per-run clip
directory prefix are normalized. Raw files and hashes remain preserved. Changed
headers or meaningful output differences hold the comparison. This establishes
equivalence only on the fixed fixture. Optimization additionally requires whole
block bootstrap lower95% improvement at least5%, median improvement at least5%
and both run-level CVs at most0.10. No speedup is assumed from a lower RAM ceiling.

## Scheduler, ARM64 and persistence

The actual runner Handle passes through HostHarnessManager with explicit local
priority opt-in, concurrency1, reservation/finish and queued cancellation. A
completed Handle's idempotent stop and checkpoint restoration are tested. This
does not establish active-process cancellation/preemption or multi-host safety;
active Stop remains a separate live coverage item. Default FIFO and Managed
semantics are unchanged.

The ARM64 representative manifest lists8 x86-native incompatibilities and6 pure
Python context-reuse candidates from the lock, plus additional native support
requirements. That is not a count of required ARM downloads. ARM artifacts,
GLIBC/libstdc++, ROS/sensors, image/loader and device performance remain UNKNOWN.
No ARM64_STATIC_COMPATIBILITY_VERIFIED or REAL_DEVICE_VERIFIED is granted.

An aggregate IncubationProject/SessionAudit/SQLite checkpoint references all
operation Receipts and the Host checkpoint. A separate process revalidates the
ledger, payloads, authenticated outputs, candidate, statistics and read-only SQLite
before the authority can complete. Inert offline wait4/ledger fixtures are clearly
separate from Live runs and do not establish runtime Audit or performance.

Phase6A BLOCKED / INCONCLUSIVE is preserved.

The follow-up [R2/R3 lifecycle and ARM64 contract](PHASE17_R2_R3_LIFECYCLE_PORTING.md)
adds an independently approved active-Stop path. Completed R1 benchmark histories
are preserved; the follow-up does not rerun or reclassify their results.
