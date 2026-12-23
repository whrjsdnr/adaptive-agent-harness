# Phase17-R2/R3 — Scheduler Stop and ARM64 readiness

This phase preserves the completed R1 benchmark and OPTIMIZATION_VERIFIED HOLD.
It reuses HostHarnessManager, the reviewed Vision dispatcher, append-only session
authority, DockerCLI, durable Audit/Receipt and SQLite restoration. No second
execution framework or Agent implementation is introduced.

## Actual Stop contract

The proposed fresh DEV_TEST session allows at most ten Scheduler attempts and one
x86 ABI context Probe, serially, for eight hours. The ABI context check is not an
ARM64 Probe. CPU2, RAM3GiB, PID128, network none, immutable original Agent/image,
read-only mounts/rootfs and noexec work tmpfs retain the existing boundaries.
No download, installation, image operation, QEMU or device execution is included.

The generated support wrapper launches the original Agent argv without patching,
inserting work or extending the AVI. It emits its observed exec PID/start ticks.
The host schedules the owned container with the existing priority/FIFO manager.
After observing the readiness marker it persists the RUNNING/reserved checkpoint
and Audit event, then calls HostHarnessManager.stop. The Handle sends explicit
Docker `kill --signal SIGTERM` and waits at most three seconds for stopped state;
it never inherits the old image's unaccepted StopSignal Config. The guest forwards SIGTERM to the original
Agent process group. Only a matching live PID/start identity, successful signal
syscall, wait4 exit -15 and empty group establish an active Stop. A normally
completed Agent, SIGKILL, lost signal window or absent evidence is not success.

The contract verifies a Stop during the actual Agent process's startup. It does
not establish frames processed before Stop, frame-processing cancellation, or
universal graceful shutdown of all Agent implementations. The original MOG2 run
is short; missing that window remains a charged failed attempt. There is no
automatic blind retry. Source/command changes require a new exact review SHA.

The Handle confirms stopped Docker state, guest cleanup and empty/removed sampled
cgroups before reporting termination to the Manager. Failed confirmation leaves
UNKNOWN and the reservation held. Resource/Audit/cleanup/ownership failures HALT.
The normal dispatcher still checks final exit, OOM, logs, Audit Drain/Checkpoint,
Receipt and separate-process SQLite restoration. A stopped Agent is not sent to
the normal 120-frame E2E Collector and cannot create an E2E success claim.

The Receipt binds the Stop proof and before/after checkpoints. Read-only restore
checks the journal/Stop hashes, live signal identity and reservation snapshots.
An interrupted RUNNING checkpoint restores UNKNOWN with its reservation; it never
restarts. The final checkpoint has no reservation. Successful restored Stop closes
the new authority; prior COMPLETE/HALTED histories are untouched.

Timeout/SIGKILL/failure behavior is covered with offline boundary fixtures. The
proposed live scenario is active SIGTERM Stop; it does not claim live timeout
escalation, multi-host scheduling or multiple distinct Harnesses validated.

## ARM64 audit

PortingManager.review_arm64_readiness revalidates the existing static Lock and
binds the representative ARM64 profile. It compares installed WHEEL tags and
ELF machine evidence, local Wheel filenames, Python constraints and native library
requirements. x86_64 tags or ELF62 are incompatible with ARM64, even if another
field says pure Python. Pure Python is only a context-reuse candidate. ARM64 ELF183
alone does not prove GLIBC/GLIBCXX, loader or dependency closure compatibility.

The report records unknown ROS2/sensor/runtime/ABI conditions, extra native support,
deployment and rollback prerequisites. No pinned ARM image/device is available.
QEMU presence is a read-only local path observation; no binary is executed. Static
audit completion is distinct from ARM64_STATIC_COMPATIBILITY_VERIFIED, emulated
runtime and real-device verification. Missing target bytes keep these blocked.

## Offline and Live evidence

Unit tests use injected ports and immutable proof fixtures. The separate
validate_scheduler_offline.py fixture launches only an owned inert Python child,
sends SIGTERM, reaps it and restores the existing SQLite checkpoint in a separate
read-only process. This is neither Docker, MOG2 nor ARM execution evidence.

prepare_edge_validation_review.py --lifecycle prepares the exact new contract;
run_scheduler_lifecycle_review.py requires its exact SHA and externally supplied
four grants plus environment-bound payload/content approval before execution.
Preparation creates no execution ledger, marker or authorization file.

Phase6A BLOCKED / INCONCLUSIVE remains unchanged.

The independently reviewed [R4 contract](PHASE17_R4_MID_PROCESSING.md) adds active
frame-loop observations and interrupted result handling. R2 startup Stop remains
valid within its original scope and is not relabeled as mid-processing evidence.
