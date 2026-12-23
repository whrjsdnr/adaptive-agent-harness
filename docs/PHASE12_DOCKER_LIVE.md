# Phase 12: bounded Docker live validation

## Actual scope and result

The current user's explicit Docker DEV_TEST instruction is represented by a new
`DevDockerScope`, separate from legacy OpenAI/Laya permissions. It permits only
predeclared operation hashes over the pinned parallel CPU fixture and private
Phase12 paths. Production defaults and the old Phase11 Ledger are unchanged.

Finite ceilings: three builds, forty container attempts, thirty-six native
attempts; four eligible CPUs, 1GiB maximum RAM, PID 16, run timeout 30s,
cleanup 5s and 8MiB `/work`. The OOM proposal uses a lower 64MiB container cap.
No download, installation, API, model, sudo, host configuration, user image/volume
removal or Git publication authority is included. Expiry, source/tool/implementation
hashes and previous Ledger hash are checked before granting. Reservations are
written before dispatch and cannot be refunded after failure.

A formal revision path allows code and unconsumed-plan correction while retaining
all consumed reservations and audit events, the same expiry, identities and resource
ceilings. It cannot extend quotas or change approved source paths. Revisions are
new files; historical scopes/receipts are preserved. Scope-file hashes are local
integrity checks, not remote authentication.

## BuildKit without installation

Docker client/server 29.1.3 responds on the explicit local Unix socket. Cgroup v2
uses systemd; twelve logical CPUs and 8192147456 daemon RAM bytes were reported.
Buildx is absent. Docker CLI's default build advertises the deprecated legacy
builder, which was not used as an automatic fallback.

The official source for the installed Moby release exposes Builder v2 and accepts
a tar context in the build request body. A small `ManagedDockerCLI` subclass
retains existing package/source/image/approval checks and replaces only the build
transport with local `POST /v1.52/build?version=2`, `pull=0`, network none and an
explicit amd64 platform. The archive is an explicit Builder manifest allowlist;
no recursive project copy, `.env`, remote frontend, install layer or registry auth
is supplied. A bounded socket and absolute cancellation timer limit the request.

Sources: [installed-release build route](https://github.com/moby/moby/blob/docker-v29.1.3/daemon/server/router/build/build_routes.go),
[installed-release BuildKit backend](https://github.com/moby/moby/blob/docker-v29.1.3/daemon/internal/builder-next/builder.go),
[Docker CLI Buildx/legacy behavior](https://docs.docker.com/engine/deprecated/#legacy-builder-fallback).
The live evidence establishes Engine BuildKit v2 operation, not an installed
Buildx or separately identified BuildKit library version.

All three reserved builds returned HTTP 200 and produced the same image config ID:
`sha256:0fbd620978bff68c57dd11a0a135f20c779278ad1cace7e69037ef6b55a08ce5`.
This is a local image config digest, not a pushed registry manifest digest or a
standalone OCI archive. No arm64 image was acquired or built.

## Errors, correction and evidence retention

1. The first image build succeeded, but native preflight rejected a plan that used
   the Managed runtime hash algorithm instead of the existing native benchmark
   algorithm. No Agent executed in that attempt. Plans were corrected; neither
   hash verification was removed.
2. A later native warm-up passed. Container configuration validation then rejected
   a legitimate pre-start state: Engine reports requested tmpfs in HostConfig but
   an empty Mounts array while Status is created. A no-start inspection-only trial
   confirmed this. The policy now allows precisely that created/non-running state;
   unexpected mounts remain forbidden, and the real guest verifies the actual mount.
3. The final ABBA workload passed all 66 normal runs and the crash probe. The timeout
   probe terminated and was deleted but its receipt remains FAILED/LOGS_UNAVAILABLE.
   Source review identified that the control deadline also killed the attach CLI
   at 30s while container termination took approximately 32s including cleanup.
   Exact historical capture-thread exception details were not retained, so that
   particular exception is UNKNOWN. The verified code defect and observed timing
   are consistent with the failure. The attach reader now has only the existing
   five-second cleanup grace, and EOF collection joins once within the remaining
   deadline. Missing/failed output is still rejected. Lightweight thread fixtures
   pass; this last correction has NOT been retested with Docker.

No historical failed receipt was changed to PASS. All three image tags were removed.
The image build ceiling is now 3/3; do not manufacture another build or reset the
Ledger. No OOM trial ran after the timeout failure. A new explicit additional-build
approval is required for post-fix live validation.

## Measurements and limits of comparison

Final registered design: for each Worker 1/2/4, one native and one container warm-up,
then five ABBA blocks, ten measured runs per arm. All 66 normal runs passed.
Earlier diagnostic/aborted-attempt runs remain recorded separately.

The table reports separate observations, not an attributable Docker penalty.

| Workers | Environment | Mean s | Median s | P95 s | Hashes/s | Sampled tree peak MiB |
|---|---|---:|---:|---:|---:|---:|
| 1 | Native | 1.31938 | 1.33126 | 1.34860 | 24254 | 54.71 |
| 1 | Docker | 1.73282 | 1.72801 | 1.78137 | 18467 | 89.00 |
| 2 | Native | 0.77460 | 0.78772 | 0.80320 | 41312 | 74.15 |
| 2 | Docker | 1.21796 | 1.23236 | 1.27349 | 26273 | 114.24 |
| 4 | Native | 0.54423 | 0.52837 | 0.62301 | 58799 | 113.39 |
| 4 | Docker | 1.08086 | 1.07875 | 1.21508 | 29606 | 165.41 |

Reasons direct comparison is not valid: native Python is 3.12.14, guest Python
3.12.15; native memory protection is observational while Docker RAM/swap is
kernel-enforced; measurement wrappers and observed process-tree boundaries differ.
Both use the same original Agent/workload/digest, worker count and eligible CPUs
0–3, but equal requested budgets alone do not establish equivalent environments.
No cross-environment improvement ratio, paired effect size or improvement CI is
reported. No candidate was adopted or user Harness changed.

`benchmark-summary.json` contains CPU times, standard deviations, coefficients of
variation and separate mean-latency 95% intervals from 2000 bootstrap samples of
whole ABBA blocks (seed 0). Five clusters and ten observations per arm are limited
evidence. Nearest-rank P95 with ten samples is the maximum observed value. Failures
were not filtered from the historical attempt reports.

Kernel cgroup memory.peak is charged memory, not RSS. The guest's sampled tree
RSS+Swap includes its driver; native's includes its wrapper. Neither sampled tree
measurement is presented as a guaranteed joint lifetime RSS peak. Strict Evaluator
HOLD and Phase6A BLOCKED / INCONCLUSIVE remain unchanged.

Engine create/start events were recovered for all 33 normal containers. Mean
create-to-start pipeline latency was about 0.2163s. It includes AAH pre-start
policy checks and CLI time. Pure OCI startup overhead is UNKNOWN; do not subtract
child workload time and call the remainder pure startup cost.

## Guest isolation and cleanup

All 33 normal containers verified actual guest CPU quota/cpuset, RAM max and
swap max, PID max, nonroot UID/GID 65532, zero capabilities, no-new-privileges,
read-only root and Agent paths, only loopback, denied network connection, and
private bounded noexec/nosuid/nodev tmpfs. Worker telemetry matched fixed work,
output digest, observed worker counts and allowed CPUs.

RAM OOM kill and PID exhaustion are not live verified. Reading guest controller
values is distinct from stress-testing each limit. Docker was not attested rootless
or in a separate user namespace. The existing explicit TRUSTED_LOCAL_TRIAL shared
user-namespace exception was bound to development permits; Managed policy was
not relaxed or turned into Production authority.

The crash probe exited 7 and was removed. The timeout probe exceeded its run
budget, exited 137 with OOMKilled false, reached terminal state and was removed;
137 alone is not OOM evidence. A separate no-start inspection container was also
removed. All test names/labels were checked before cleanup. No prune or user
resource deletion occurred. Engine termination/removal was confirmed; an independent
host PID/starttime descendant scan was not performed and is not claimed.

## Persistence and interface

Each operation has an exact subject reservation, unique ID, marker, receipt and
SQLite audit. New payload discriminator DEV_DOCKER_LEDGER_V1 does not migrate old
DBs. A fresh-process read-only restore verified the audit chain, actual run receipt
hashes and eighteen package directories; the database bytes were unchanged.
The diagnostic container and earlier failures remain in the cumulative Ledger.

Interactive CLI `/porting-status ABSOLUTE_DB_PATH` displays recorded stage, worker,
CPU/RAM and receipt progress. Metric-worker identity is separate from the latest operation; older checkpoints without that identity retain UNKNOWN. It is a read-only checkpoint view. It conveys no
execution authority, cannot claim current liveness, and its stage describes the
last operation rather than overall success. A writer BUSY is retained. Full async
live progress polling/cooperative checkpoint publication remains future work; the
live driver emitted per-run progress during execution.

## Next approval

A new review must pin the corrected implementation and exact request/context,
commands, output paths, expiry and fresh IDs. Propose one additional image build
and three container tests: Worker4 normal result, timeout/drain cleanup, and the
64MiB OOM probe. These fit the three remaining container slots, but the fourth
build is outside the consumed 3/3 scope and must be explicitly approved with a
formal budget extension (build 3→4 and cleanup-operation ceiling 43→44). Do not reactivate any old marker or broaden quotas
implicitly. Current correction is offline verified only.

ARM64 needs an independently verified local ARM base, architecture-aware build
review and eventual target execution. No QEMU/binfmt or host change was performed.
Absent actual device evidence, EDGE_RUNTIME_VERIFIED remains false.

## Recovery validation — 2026-10-21

The subsequent explicit failure-recovery instruction authorizes a separate bounded
recovery scope. `DevDockerRecoveryBudget` is optional and omitted from legacy JSON.
The recovery authority reads the pinned Phase12 parent DB without modifying it,
carries every consumed reservation and audit event into a fresh private child DB,
and appends new events. Historical grants stay consumed. Recovery cannot grant
further native benchmarks. Production and the legacy three-build policy remain
unchanged. New cumulative ceilings are BUILD 6, CONTAINER 46, CLEANUP 52 and PACKAGE
12; operation hashes, expiry and all existing resource/security pins still apply.
The exact issued plan lists one build and four runs, not arbitrary use of those
ceilings. Unlisted actions and downloads remain forbidden.

New evidence: `artifacts/phase12-docker-live-recovery-20261021/`. One Engine BuildKit
v2 build and four sequential container starts succeeded without retries:

- Worker4 normal fixed-work regression: Exit 0, guest isolation checks passed.
- Timeout: run limit 30s, terminal observation after 32.367s including bounded
  stop/drain cleanup; Engine recorded SIGTERM 15 then SIGKILL 9, Exit 137,
  OOMKilled false, attached EOF collected, container destroyed.
- Child OOM: verified guest memory.max 64MiB and swap.max 0; bounded allocation
  child exited -9, memory.events oom=1 and oom_kill=1; driver exited 0.
  Docker reported OOMKilled true on this daemon. The field is recorded separately
  from the child's exit and kernel event evidence, never inferred from Exit 137.
- Init OOM: the same checked 64MiB limit, at most 96MiB requested allocation in
  container init; Engine emitted an oom event, OOMKilled true, Exit 137.

Both OOM cases preserve pre-allocation policy logs. The parent driver is not
assumed to survive an init OOM. `validate_oom_guest` rejects missing/invalid kernel
events, wrong child exits, timeout, failed limits and a nonzero surviving driver.
Timeout/normal/OOM logs are accepted only after the attach stream ends within the
remaining cleanup deadline. Every container has terminal/destroy evidence and
exact-name absence; only the owned temporary image tag was removed. There was no
prune. Independent host PID/starttime descendant census was not collected and is
UNKNOWN; container namespace termination/removal is the verified cleanup boundary.

The new child Ledger preserves 117 historical reservations and 237 historical
scope audit events, then adds 11 reservations. Cumulative usage is BUILD 4,
CONTAINER 41, NATIVE 34, CLEANUP 45 and PACKAGE 4. Read-only fresh-process restore
checks receipt hashes and the local SQLite audit chain. No reservations are
refunded after an expected timeout/OOM.

ARM64 remains BLOCKED, not EDGE_BUILD_VERIFIED or EDGE_RUNTIME_VERIFIED. No local
ARM64 Python base is available, and the recovery scope forbids downloads. Official
registry metadata pins Python 3.12.15-slim linux/arm64/v8 to manifest
`sha256:16bf2b5c59a08523519d3c8589deca849285dee1d62a3653e124c3dba340f15e`;
config and compressed layers total 43,539,039 bytes. Only manifest metadata was read;
no config/layer blobs were acquired. `arm64-acquisition-review.json` is REQUESTED,
not an issued acquisition grant. Before a build, acquisition needs explicit scope,
local architecture/config/digest checks, an arm64-enabled exact Engine BuildKit
transport plan (currently amd64-only), and a new unused build/cleanup subject.
The existing Managed local-base architecture checks must remain mandatory.
A COPY-only derivative needs no foreign instruction execution; target execution
still needs a genuine ARM64 executor. No QEMU/binfmt or host configuration changed.
See [official multi-platform guidance](https://docs.docker.com/build/building/multi-platform/)
and [memory/swap semantics](https://docs.docker.com/engine/containers/resource_constraints/).

Replay integration tests explicitly select both old and new evidence. They do not
launch containers: the separate scoped live driver supplied the four new actual
runs. Default-skipped legacy Docker/sandbox tests are not counted as live passes.
Historical LOGS_UNAVAILABLE receipts remain unchanged. Phase6A stays
BLOCKED / INCONCLUSIVE.
