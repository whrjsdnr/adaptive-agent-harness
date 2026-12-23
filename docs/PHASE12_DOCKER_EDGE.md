# Phase 12: Docker and Edge porting

## Decision and evidence boundary

Select Moby/Docker with BuildKit. Reuse `DockerCLI`, `ManagedDockerCLI`,
`BaselineRunner`, `ManagedBaselineHandle`, Host FIFO/resource reservation,
`prepare_execution_review`, `ContainerHarnessBuilder`, PortingManager,
SQLite checkpoints/audit and the ABBA analyzer. Do not implement containerd
simultaneously or introduce a runtime plugin framework.

Existing DEV_TEST approvals prohibit Docker. REQUESTED review files are not
execution authority. No Docker build, container creation/start, native Agent,
model or API execution occurred in this preparation. Existing Phase 6A remains
BLOCKED / INCONCLUSIVE. Previous native measurements are historical evidence,
not a new native-versus-container comparison.

## Official research

Official latest-release links resolved during this review to Moby docker-v29.9.1,
BuildKit v0.34.0, containerd v2.4.2 and nerdctl v2.4.1. These are web observations,
not installed versions or an upgrade recommendation. Release URLs remain
mutable; any later acquisition must pin a specific release and checksum.

- [Moby release](https://github.com/moby/moby/releases/tag/docker-v29.9.1)
- [BuildKit release](https://github.com/moby/buildkit/releases/tag/v0.34.0)
- [containerd release](https://github.com/containerd/containerd/releases/tag/v2.4.2)
- [nerdctl release](https://github.com/containerd/nerdctl/releases/tag/v2.4.1)

BuildKit supports multiple platforms, OCI/image exports and build cache.
Foreign-architecture binaries executed during builds need an appropriate native
builder or emulator. Pure COPY contexts avoid executing target binaries during
assembly; that alone establishes neither target Python compatibility nor runtime
success. See [BuildKit](https://github.com/moby/buildkit) and its
[multi-platform guidance](https://github.com/moby/buildkit/blob/master/docs/multi-platform.md).

Docker exposes quota/cpuset, RAM/swap and PID controls, read-only filesystem,
network selection, non-root user, capability dropping, lifecycle and inspection.
Flags request policy; runtime inspect plus in-container probes must establish
actual enforcement. `--network none` for a build step is not a daemon-wide
network sandbox, and `--pull=false` alone does not prove zero registry access.
The eventual live plan must use the already-local digest, no remote frontend,
no RUN/install layers and fail if acquisition would be needed.
See [resource constraints](https://docs.docker.com/engine/containers/resource_constraints/)
and [container run reference](https://docs.docker.com/reference/cli/docker/container/run/).

Rootless Docker runs daemon and containers in user namespaces; it requires
subordinate IDs and supporting tools. Rootless CPU/RAM/PID limits require
systemd/cgroup v2 and appropriate controller delegation. Non-root container UID
is not evidence of a rootless daemon or separate user namespace. This task does
not change host configuration. See [rootless design](https://docs.docker.com/engine/security/rootless/)
and [resource-limit prerequisites](https://docs.docker.com/engine/security/rootless/tips/).

nerdctl offers Docker-like lifecycle, Compose, image management and BuildKit
builds over containerd. Its installation includes separate CNI requirements;
BuildKit must be available for builds. RootlessKit and rootless controller
prerequisites add host setup. Docker CLI resemblance does not make Engine
inspect/HTTP stats, namespace behavior, logs or receipt semantics interchangeable.
See [official nerdctl](https://github.com/containerd/nerdctl) and
[rootless guide](https://github.com/containerd/nerdctl/blob/main/docs/rootless.md).
Both choices consume OCI images. Edge Linux suitability depends on actual
kernel, architecture, cgroup and filesystem features, not an engine name.

## Architecture comparison

Engineering fit scores, 1–5 (higher is preferable), equally weighted. These
are design judgments for this repository, not measured engine benchmarks.

| Criterion | Docker/BuildKit | containerd/nerdctl | Reason |
|---|---:|---:|---|
| Existing AAH reuse | 5 | 2 | Engine-specific adapter and recovery already implemented |
| Initial implementation simplicity | 5 | 2 | Existing lifecycle and inspect validation |
| CPU/RAM/PID isolation | 4 | 4 | Both need supported kernel/controllers |
| Network denial | 4 | 4 | Both need enforcement probes |
| Image integrity | 4 | 4 | Immutable manifests/config IDs need distinct validation |
| amd64/arm64 | 4 | 4 | BuildKit/native-or-emulated execution conditions |
| Rootless | 3 | 3 | Delegation and user namespaces remain conditional |
| Current WSL2 fit | 5 | 3 | Local Docker responds; no new daemon setup |
| Edge Linux applicability | 4 | 5 | containerd attractive for a future lightweight device fleet |
| Maintenance cost | 5 | 3 | Existing Docker tests/receipts reduce integration surface |
| Recovery/rollback | 5 | 3 | Existing exact ownership and recovery path |
| Future multiple Edge devices | 3 | 4 | Neither supplies AAH fleet orchestration |
| Total / 60 | 51 | 41 | Select Docker; revisit on measured device constraints |

If an engine cannot satisfy policy, implement only a replacement runtime adapter,
image manifest, resource translation and lifecycle/receipt integration. Do not
implement OCI runtime, namespaces or cgroups from scratch. A containerd adapter
would require dedicated inspect/stats/log/cleanup tests and separate exact
approvals; no automatic fallback is permitted.

## Implemented offline path

`ContainerPlacement` is optional and omitted from legacy JSON when absent.
It binds a sorted unique CPU list and a maximum 64MiB scratch tmpfs to the
existing specification and hence its approval hash. Scratch is limited to
`/work`, requires read-only rootfs and explicit resources, and cannot exceed
one quarter of RAM. It cannot overlay the Agent or expose host paths.

Generator carries the contract; Builder renders Compose cpuset/tmpfs;
DockerCLI renders equivalent argv and verifies inspect output against them.
Unexpected mounts/tmpfs/cpus remain blocked. Managed preflight, namespace
requirements, host reservations and execution approvals remain in force.
This is an explicit opt-in policy extension, not an implicit Managed default.

The fixed parallel fixture reads workload beside `__file__` but writes
`worker-observations.json` to cwd. An explicit `/work` tmpfs provides an ephemeral
write destination while preserving original Agent bytes. Observations must be
collected before container deletion under a separately reviewed result protocol;
this collection is not yet live verified. Process-pool shared-memory and temporary
file requirements also require actual constrained execution validation.

`PortingManager.review_edge_porting` checks supplied local image digest,
architecture, inherited ONBUILD/volumes, Core uncertainty, resource capacity,
network policy, installation and BuildKit availability. A static pass is still
REVIEW_REQUIRED, never executable authority. Registry manifest digest and local
image config ID are separate fields. ARM64 target records have null digests and
false build/runtime flags until actual evidence exists.

Read-only TUI/CLI display:

```
aah porting inspect --specification worker-4-specification.json \
  --image-evidence image-evidence.json --daemon-evidence daemon-evidence.json
```

Inputs are bounded regular files. This command does not query Docker, mutate
SQLite, issue approvals or execute anything. It displays supplied offline
observations; current liveness is UNKNOWN. Full live build/rollback progress
continues to belong to the existing service/receipt path.

## Current host and blockers

Read-only observations: Docker client/server 29.1.3, containerd 2.2.1,
Linux amd64 WSL2, cgroup v2, daemon 12 CPUs and 8192147456 bytes RAM.
Buildx command is unavailable; BuildKit execution/version unverified.
Local Python image config ID and listed RepoDigest:
`sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1`.
No inherited volumes/ONBUILD. No ARM64 base is established.
Security options do not attest rootless/separate user namespaces.
Host RAM available was about 4.3GiB with about 1.4GiB swap used, PSI averages zero.
Observations are time-specific; repeat before authorized execution.

The old Harness retains unknown requirements and target execution information.
It declares image Python 3.12.15 while native evidence used 3.12.14; a container
import/version probe has not run. Do not call these environments identical.

## Live experiment and approval plan

Propose Worker 1/2/4, with the same four eligible CPUs and CPU quota 4 for both
native/container arms. Worker count is separate from available CPU count.
Use identical source/workload/result hash, RAM budget 1GiB, PID cap 16,
run timeout 30s, cleanup 5s, private 8MiB scratch. Non-root 65532:65532,
network none, drop all capabilities, no-new-privileges, read-only root.
Confirm these exact limits in final executable specifications.

For each worker configuration: native and Docker warm-up once each, then ABBA
five blocks: 22 runs, 66 total (33 native + 33 containers). Serial only.
Reuse block bootstrap 95% CI, retain failures/timeouts/outliers, separate startup
wall time from internal workload time and CPU time. Native memory protection is
observational whereas container limits are kernel-enforced; report that difference.
Do not label Docker stats samples a joint lifetime RAM peak. Unknown CPU totals
or joint peak keep strict Evaluator HOLD.

Build one fixed COPY-only amd64 image, keep runtime worker arguments explicit.
No pull, remote cache/export, installation or base-image deletion. A future exact
review must bind build context and Dockerfile bytes, commands, image/config IDs,
all variants, runtime tool hash, implementation, paths, expiration, unique markers
and bounded ledger. Cleanup only resources with matching exact run ID and label;
never prune, remove user images/volumes or release reservations before confirmed
termination. Preserve receipts on failure; no retries under consumed approval.

Live crash/timeout/OOM/network/resource probes require their own fixed inputs
and counts within that same approval bundle before execution. They are currently
Mock regressions only. Missing Buildx, policy uncertainty and output collection
are not cured by a broad approval. No executable approval file is issued now.

ARM64 needs an independently verified ARM base digest, compatible Python/lock,
BuildKit multi-platform capability, OCI manifest verification and a target device
for runtime evidence. No QEMU/binfmt installation or privileged setup is authorized.
Build-only and runtime evidence remain separate. Later real Edge testing should
repeat resource/namespace/network probes, fixed Agent equivalence and recovery
on the actual device, without SOC/ROS2/PX4/drone operation.

## Subsequent ROS 2 readiness extension

The [ROS 2 native Harness specification](PHASE12_ROS2_NATIVE.md) adds an explicit
Jazzy synthetic topic profile, separate-process pub/sub fixture, topic validation,
read-only SQLite status and amd64/arm64 preview contexts. This is a new offline
scope; the earlier CPU fixture approval does not authorize ROS images, downloads,
PID64 or nodes. Engine BuildKit request serialization now permits explicit arm64,
while Managed local-image/architecture checks remain mandatory. No ROS or ARM64
Live verification is inherited from the earlier normal/timeout/OOM CPU fixtures.
