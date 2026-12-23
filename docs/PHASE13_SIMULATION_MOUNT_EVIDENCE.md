# Phase 13 Simulation tmpfs evidence repair

## Confirmed failure and preserved evidence

The resource-aware run `7fea240d-e703-4c23-9a3b-0e4e4037084e` created and started one
container. It failed after 2.509 seconds with `POLICY_MISMATCH`. The immutable Receipt is
`artifacts/phase13-resource-aware-simulation-20261022/review-final-v3/execution-99924d01-894d-4dc4-882b-e643806a143a/receipt.json`.
Its SHA-256 is `2da19b780b82715f09ed6df4c4456dd7723601f2aeb2ada103892a42b2c9054c`.

The saved running inspect response contains the expected 64MiB `/work` entry in
HostConfig.Tmpfs but no tmpfs entry in Mounts. Removing the independently verified
support bind leaves an empty Mounts list. Replaying the unchanged generic Docker
verifier reproduces the failure. Adding only a hypothetical tmpfs record makes the
replay pass, identifying the failing predicate; that hypothetical record is diagnostic
only and is never accepted as real kernel evidence.

Watchdog observations were healthy (5 samples, maximum gap 0.5002 seconds), Audit
committed 5/5 and drained. Docker events record start, stop, die with exit 143 and
destroy. The executor exit was 1. Its old running-state inspect ExitCode=0 is not a
final exit code. No component envelope was received: individual Gazebo/PX4/DDS
startup, topic reception and component-level reaping remain UNVERIFIED. Container
removal, init-PID absence and attached-stream completion were verified independently.
The first scope is exhausted at 1/1; its BLOCKED SQLite checkpoint and historical
approval/Receipt/Audit are preserved.

## Alternatives and choice

| Option | Evidence / safety | Decision |
|---|---|---|
| Trust HostConfig.Tmpfs when Mounts is empty | Configuration alone does not establish a mounted filesystem | Rejected |
| Read actual namespace mountinfo with a fixed nonroot probe | Verifies tmpfs, size, protections and ownership while retaining every other policy check | Selected |
| Change Docker version/daemon configuration | Alters shared infrastructure and is outside this task | Rejected |

Only the Simulation Adapter changes. Generic Docker and Managed verification are
unchanged. The Adapter still rejects unexpected binds/mounts, namespaces, image,
CPU/RAM/PID/security configuration and container ownership changes.

## Probe contract

The exact command is included in the new review. It is one `docker exec --user
65532:65532 <owned-name> /usr/bin/python3 -I -B -c <fixed-source>` call. No shell,
network connection, file write, installation or download is performed. Maximum:
one call, 2 seconds, 64KiB output, within the same container and overall resource
deadlines. Arbitrary exec commands and foreign container names are rejected.

The probe reads `/proc/self/mountinfo`, `/proc/self/ns/mnt` and `/work` stat. It must
establish exactly one `/work` mount, tmpfs, rw/noexec/nosuid/nodev, the approved
64MiB size, owner/group 65532 and mode 0700. Missing, malformed, truncated or incorrect
evidence blocks acceptance. The container ID, init PID and StartedAt must remain
unchanged around the probe.

The actual inspect response is never rewritten. An evidence-derived view represents
the verified kernel mount for the existing generic verifier. Raw proof and stdout
SHA-256 are retained in the new Receipt. A proof is cached only for its exact
container/init identity, with nonroot, CAP_DROP ALL, no-new-privileges and private
namespace requirements checked on every subsequent pass. Identity change blocks;
it does not trigger another probe. Final telemetry also requires the existing guest
kernel resource probes.

## Retry authority and verification

The operator subsequently instructed “원인 해결해고 다시 돌려”. That is recorded as
one additional fixed-goal DEV_TEST attempt under the same CPU 2 / affinity 0,1 /
RAM 3GiB / PID128 / network-none / 150s container / 5s cleanup / 215s total limits.
The previous approval and counter are not reused or reset. The new derived review
and separate IntegrationApproval receipts disclose this instruction as their authority;
they do not claim the operator separately supplied the new derived SHA in advance.

All preflight checks and offline regression must pass before dispatch. The new run
has zero automatic retries. A subsequent unexpected failure is recorded and cleaned
up, not silently retried. The Runtime image, Agent, maps, Core, resource thresholds,
APT environment and generated ROS 2 typesupport are unchanged.

Phase 6A remains BLOCKED / INCONCLUSIVE.
