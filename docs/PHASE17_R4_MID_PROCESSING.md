# Phase17-R4 — active frame-loop Stop and ARM64 dependency plan

R4 preserves R1 Benchmark/Adaptation and R2 startup-Stop evidence. It reuses the
HostHarnessManager, Vision dispatcher, durable Audit, Receipt and SQLite restore.
Offline preparation is not execution authority. Fresh exact SHA, four grants,
payload reuse and environment-bound Pydantic11 approval are required for Live.

## Frame-progress contract

The retained 384×288/30FPS/120-frame AVI and original MOG2 source remain immutable.
The Harness adds the Agent's already-supported `--experiment-kind realtime` CLI
option. It does not add Sleep to the Agent, duplicate frames or rewrite timestamps.
This is a bounded replay/Stop diagnostic, not a repetition of the R1 performance
comparison. It is not a new Camera Live run.

A reviewed bootstrap uses runpy to enter the unchanged src/main.py with its
original arguments plus the explicit realtime flag. Python safe-path and strict
dependency checks remain active. A read-only sys.settrace observer is restricted
to the pinned run_pipeline code and AST-derived frame-loop lines. It observes the
Agent's processed_frames counter and RealBackend instance; it does not inject a
backend, mutate frame locals or change the source. Profiling overhead is present
and must not be treated as an optimization measurement.

The parent reports readiness only after at least two observed processed frames.
The existing Scheduler sends explicit SIGTERM. The bootstrap records the actual
interrupted stack, then restores the default signal and terminates with SIGTERM.
Success requires the same PID/start ticks, two through119 processed frames,
RealBackend, active source frame-loop stack at signal time, chronological and
nondecreasing progress, kernel exit -15 and empty group/cgroup. Finalization, EOF,
startup, stale progress and missing data are not mid-processing success.

This establishes interruption during the ongoing frame-processing loop. It does
not identify the exact native MOG2.apply instruction. The signal can arrive during
the original realtime input wait while the frame loop remains active; that scope
is explicit. Source-frame code SHA and loop bounds are fixed in the guest plan.

## Partial results

SIGTERM does not promise the Agent's Python finally block ran. Its files may lack
status/CSV outputs. The guest inventories bounded original files before cleanup
and exports them under `agent_partial/`; the raw Harness observer transcript is
separate under `harness_observer/`. It never creates fake completed Agent files.

The partial Collector independently records process disposition and payload state:
COMPLETED requires exit0 and the existing full Collector; SIGTERM is INTERRUPTED;
incomplete files are PARTIAL; malformed JSON/known CSV schemas are INVALID. Invalid
or partial output is never accepted as completed. Source-stack processed frames
and stop cause are preserved even if final Agent status is missing. Unknown frame
counts remain null. Symlinks, hardlinks, traversal and size overruns are rejected.

The existing Receipt binds partial/result and output hashes. Independent SQLite
restore verifies raw artifacts, partial classification, frame count joined to Stop
proof, source SHA, Scheduler before/after reservations, Audit and ledger. No full
120-frame E2E acceptance gate is invoked for an intentionally interrupted result.

## Native evidence reuse and budgets

Pinned R2 x86 Probe evidence is reused only after its Receipt/Audit/journal/complete
ledger and image/lock/payload/source/input/library context are revalidated. It is
not a reuse of its execution grant. Each new run still verifies bytes, mounts,
actual imports and strict Agent versions. No unnecessary native ABI Probe or
Benchmark is scheduled again.

The proposed fresh session is8h with up to10 Scheduler attempts, concurrency1,
CPU2/RAM3GiB/PID128/network none, fixed read-only mounts, noexec work tmpfs and
existing watchdog policy. x86/ARM64 Probe counters are0. Downloads, installs,
image operations, Camera, QEMU and device execution are excluded. No pinned ARM
runtime/emulator exists to exercise an ARM Probe safely in this contract.

Failures remain charged. Source/command revision changes need a new exact SHA.
Resource/Audit/cleanup/ownership/integrity failures HALT; no old ledger is reset.
The controller never blindly repeats a failed Stop window.

## ARM64 plan

PortingManager.plan_arm64_dependencies validates the pinned x86 Lock and its eight
native packages. It records exact versions, source hashes, direct dependencies,
source transitive selections, future official metadata query URLs and candidate
tag/ABI requirements. ARM filename/download URL/size/SHA and distribution
availability remain UNKNOWN until official target metadata and bytes exist. DEB
substitution cannot silently violate pandas/matplotlib or other strict pins.

Content scans and GLIBC/GLIBCXX/ELF183/loader/ROS/sensor checks remain required for
actual ARM bytes. X86 native files and old environment approvals are not reused
as ARM runtime evidence. Plan verification is scoped to the exact existing Lock
and explicit gaps, not package availability or successful porting.

QEMU PATH and binfmt_misc/proc-filesystems observations are read-only. They do not
load a module, register an interpreter, execute an emulator or grant permission.
Emulation cannot establish device performance. ARM64 static compatibility,
emulated runtime and real-device verification remain blocked without evidence.

## Offline checks

Unit fixtures cover startup/EOF/stale progress, signal ordering, malformed/missing
partial files, source constraints, version reuse, resource boundaries and unsafe
paths. validate_mid_processing_offline.py exercises an owned inert frame loop,
SIGTERM/reap, interrupted files and independent SQLite restore. It never runs the
original Agent, Docker or QEMU and is never promoted to Live verification.

Phase6A BLOCKED / INCONCLUSIVE and OPTIMIZATION_VERIFIED HOLD are preserved.
