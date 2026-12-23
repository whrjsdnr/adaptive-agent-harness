# Phase 17-R19: RootFS construction-only approval

R19 reuses the R18 projected plan and existing Authority, Audit Writer, archive
reader and materializer. It prepares an image-free local construction request,
separate from R20 guest execution. REQUESTED is not permission to execute.

`scripts.prepare_arm64_materialization_review` only reads pinned evidence and
writes review JSON. It never extracts the ARM64 archives. After a new exact-SHA
approval, `scripts.run_arm64_materialization` can reserve one construction attempt
for at most 1,800 seconds. Five exact IntegrationApproval grants and the separate
Pydantic content approval are required. No approved grants are generated during
preparation. Environment, command, mount definition, package inputs and tool
hashes are bound to this review; changes require another review.

Pre-bootstrap validation also belongs to the three-second observation boundary.
Observe before and after each review/implementation/manifest hash and throughout
plan traversal, including approval-subject hashing. Do not wait until the first
artifact pin to sample the host. These checks preserve the original monotonic
baseline and propagate protection failures. A single operation exceeding three
seconds still fails closed; cached-file timings are not an exemption.
An approved command that exits before Session creation still spends its one
dispatch attempt. Preserve its stderr and record that no Ledger or RootFS was
created; do not turn an absent internal counter into permission to retry.

The approved tool would construct a host-owned staging tree and an inert tar
layer recording the guest's numeric ownership. It compares every expected path,
kind, size, file SHA, mode, owner and link target, then reads the generated layer
back without extraction. The twelve permission changes remove only setuid/setgid
bits in the derived tree/layer. Original archive bytes and permissions remain
unchanged. Neither archive metadata nor a staging tree proves mounted ownership.

The local helper uses two logical CPU affinities, a 3 GiB per-process address
space limit, real-UID task limit 128, CPU-time limit and 2 GiB output budget.
These are **not aggregate cgroup RAM/PID quotas**. Runtime network operations are
absent; this is **not a verified network namespace**. Existing host PSI/OOM,
observation-gap and Audit protections remain enabled. The helper fails closed
and preserves the failed session and output. It cannot reserve ABI or Agent runs.

Receipt, Audit COMMIT/checkpoint and actual manifests are restored read-only in
a separate process before COMPLETE. The restoration command never resumes an
Authority. Owned helpers must be reaped and residual processes cause
HALT. RootFS and evidence are retained as intended outputs, not deleted by cleanup.

## Process-limit recovery

The original R4 attempt exhausted its one reservation and HALTED: Linux NPROC
counts real-UID threads, including other user applications. Approximately 290
threads already exceeded the reviewed 128 worker limit. Nothing in that session
is resumed, deleted or rewritten. Its partial tree keeps temporary directory
modes and is not a verified RootFS.

The current host has no writable delegated cgroup. Recovery therefore uses
in-process ar/tar/XZ/gzip decoding over the existing bounded parser; there is no
dpkg subprocess or automatic fallback. Unsupported compression fails closed.
All 41 existing system DEBs were read offline without extracting files: all use
XZ, and 419 selected files match their pinned hashes. Envelope size remains
bounded to 32 MiB and expanded streams to 512 MiB. Maintainer scripts are never run.

Simply removing dpkg is insufficient because a post-placement restore fork would
fail too. The new fixed command starts one read-only restorer before worker limits
are lowered. It acknowledges its exact CPU/AS/NPROC limits and waits for one
bounded trigger. The parent then applies the same limits before opening a new
session or placing files. There are two fixed worker processes and no forks after
limit acknowledgement. Inherited UID/cgroup PID headroom is checked before this
single bootstrap fork; failure creates no session. This does not raise a host
limit, stop another user's task, or claim delegated cgroup enforcement.

The restorer exits on trigger failure, parent loss, timeout or SIGTERM. The parent
uses the existing owned-process observer to reap it. The helper keeps the existing
global host pressure protections, per-worker limits and output budget. Host and
helper resource observations are persisted on success or failure; lifetime RSS
is not an aggregate cgroup peak. Failure Audit events and checkpoint status are
recorded explicitly without changing the old failed Audit.

A new exact-SHA request binds this bootstrap sequence, in-process decoder,
previous HALTED evidence, fixed limits and new output path. Code/fixture success
does not authorize another ARM64 construction attempt.

Pydantic's eleven exact file findings are requested only for static placement in
this environment. OpenCV/Pillow/LLVM RPATH evidence is reused without authorizing
dynamic loading. Debian snapshot acceptance is limited to reproducing the exact
signed bytes; missing Valid-Until remains freshness UNKNOWN. Managed policy is
unchanged. R20 needs new content, runtime RPATH, RootFS/loader, mount, image,
cgroup and QEMU execution bindings. No Docker, QEMU, installation, download or
Agent execution is included in R19.

Offline synthetic fixtures verify implementation and failure boundaries. They
do not verify ARM64 RootFS integrity, actual mounts, native ABI or MOG2 runtime.
Historical X86_CORE_ACCEPTED remains tied to its original revision. Phase 6A
BLOCKED/INCONCLUSIVE and OPTIMIZATION_VERIFIED HOLD are preserved.

The process-recovery dispatch reached both NPROC=128 acknowledgements but halted
on an observation gap before the tool reservation or file placement. Its session
is preserved as HALTED even though its internal tool counter is zero. The dispatch
consumes its approved attempt; that zero does not authorize a retry. No tool
receipt or tool Audit exists for a tool that never started. The session Ledger
records OPEN/HALT and is restored separately in read-only mode.

The observation recovery samples between plan persistence, scope validation and
content binding. The content gate hashes the immutable plan once per construction
instead of twice. Every binding comparison remains enforced, and the three-second
observation-gap limit remains unchanged. An individual operation exceeding that
limit still halts; the clock is never reset to hide missing observations. These
changes require a new implementation-bound exact-SHA approval before another
ARM64 materialization dispatch.

## Observation Recovery R4 (offline implementation; new approval required)

R3 reached actual file placement but halted at the next TAR callback after writing
35,012,296 bytes of libgallium. Its last sample-to-failure interval was about4.66s;
76 saved samples showed full PSI up to7.87%. The archive's separate read-only check
completed in0.41s. File sync/I/O wait is a plausible explanation, not an established
syscall cause: that run did not record operation start/end times. Its6,013-entry
partial RootFS and failure Receipt/Audit/Ledger remain immutable and unreused.

R4 starts two fixed children before the parent lowers limits: the existing
read-only restorer and a separate host observer. All three role PIDs/starttimes,
UIDs and limit ACKs are recorded. CPU affinity stays on the same two cores;
AS3GiB and NPROC128 apply per process, not as aggregate cgroup quotas. The new
three-process budget and command/FD protocol require their own exact-SHA approval.
No parent or child forks after limit acknowledgement. Writable delegated cgroups
are not assumed, host limits are not raised, and no user process is stopped.

The observer samples existing LinuxBuildHostSampler/BuildPressureGuard every0.5s.
It preserves the3s gap, full PSI10%, OOM, Swap, RAM, disk and time guards. Preflight
OOM/Swap counters survive the observer-identity handoff. It records host PSI/OOM,
process RSS/HWM/Swap/I/O and state on the host monotonic clock. Evidence crosses
bounded inherited anonymous file descriptors with sequence/hash-chain and
PID/starttime checks. An unsafe or missing sample is terminal, never a warning.
The observer has a pidfd for only its bootstrap parent and can SIGTERM that owned
writer on protection failure. SIGCHLD also interrupts the parent on observer death.
Kernel-uninterruptible I/O can delay signal handling until the syscall returns;
no claimed Python guarantee supersedes that kernel limitation.

An independently healthy heartbeat may cover a writer fsync or a stopped writer;
it proves observation continuity, not progress. Completion still requires every
expected byte, mode, owner, link, guest metadata, Audit checkpoint and independent
SQLite restoration. The observer remains active during restoration and preserves
restorer statistics until acknowledged exit. It is itself reaped and its evidence
stored before Session completion. Large sample snapshots are persisted while the
observer is alive; the final exit record contains a hash-bound tail. Local final
checks resume from the last actual external sample time, never from a reset clock.

Optional monotonic I/O spans cover archive reads/decompression, file writes/flush,
fsync, directory sync, SHA, manifest updates, Audit calls and checkpoints. Events
are hash-chained and bounded to1,000,000 events/256MiB; observer evidence is bounded
to4,000 records/32MiB. Both fit inside the unchanged2GiB output budget with the
fixed RootFS/layer. Durations are inclusive (e.g. a tar member append includes its
source read/digest); no raw disk throughput is inferred. P95 uses nearest rank,
unmeasured latency is null, interrupted spans remain incomplete/error. The
read-only correlate_io analyzer joins spans and independent samples by monotonic
time. It explicitly cannot award a RootFS success verdict.

Synthetic host-process regressions require --run-rootfs-observer-fixture; that
opt-in covers inert fixture bytes only, never real ARM64 data, Docker or QEMU.
Fixtures inject fsync/Audit initialization delay, SIGSTOP/SIGCONT of the writer,
observer death, stale samples, pressure/OOM and handoff counter changes, malformed
identity/hash chains, and cleanup failure. They must retain strict Audit failure
classification and independently restore SQLite. Real ARM64 construction remains
0 for R4 until the new exact request is approved. Partial RootFS resume is excluded.

Observer failure notifications are idempotent once the writer is already
unwinding: a following SIGTERM/SIGCHLD cannot interrupt the failure Audit commit
or checkpoint. This never permits materialization to continue. An injected
observer control-channel failure proves the autonomous pidfd SIGTERM path leaves
a failed Receipt, durable Audit and HALTED Ledger rather than a false Audit-loss
classification. The Audit delay fixture deliberately exceeds its separate5s
initialization deadline; independent observation stays healthy while Audit still
fails and the session halts. Observer liveness does not override Audit policy.

On a protection failure only, a parent attested as stopped (T/t) receives pending
SIGTERM followed by pidfd SIGCONT so its termination handler can unwind. A healthy
paused writer is not resumed by the observer. This explicit signal contract is
bound into the new review and tested; it does not wake another PID or extend time.
