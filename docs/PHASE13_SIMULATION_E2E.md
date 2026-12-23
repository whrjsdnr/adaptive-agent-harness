# Phase 13 — verified-image simulation execution

This step prepares one new DEV_TEST simulation session. No simulator execution
is authorized by preparation or by the earlier build session. The old session
remains HALTED at 1/5 and is never resumed or reset.

## Inputs and reuse

The accepted image is
`sha256:68b5446cd0650554d091753d80c901bbd003212ae545846c2d9f4bebb8017da4`.
Its image ID and manifest digest are equal in the current Engine store; its
config digest is distinct. The previous read-only acceptance verifies the 5,895
payload files, 89 links, six execution helper files and eight inherited layers.
The image contains PX4 v1.17.0, Gazebo Harmonic, Micro XRCE-DDS Agent 2.4.3,
and generated ROS 2 Jazzy type support for the four pinned message definitions.
These static facts do not establish simulator startup or DDS interoperability.

The image's staged Agent is the reviewed runtime-finalization variant, not the
unmodified repository Fixture. It already starts Gazebo, PX4, DDS and the Reader.
Preparation copies that exact staged source into the new review inputs and
checks its SHA-256 against the accepted image inventory. Neither source is
edited. The first preparation attempt correctly refused a repository-Fixture
hash mismatch; that diagnostic did not create a container or consume a run.

The existing Porting Manager's specification function, Compatibility Engine,
Docker policy validator, ROS Reader, telemetry validator, SimulatorAdapter and
SQLite state/Audit are reused. Managed runtime policies are unchanged.

## Session overlay and execution

The generic BaselineRunner path builds a Harness image. This path deliberately
uses `PX4SimulationDockerCLI` without any build/image-removal capability.
Docker create uses the accepted immutable local image ID with `--pull never`.
A single exact read-only `/opt/harness` bind supplies the new profile, unchanged
policy probe and reviewed session Supervisor. Source and profile hashes are
bound to the session and execution review. Other binds and writable support
mounts are rejected before the unchanged generic Docker policy checks run.

The overlay Supervisor adds bounded Gazebo graph readiness, per-component
start/completion/error records, bounded logs and independent wait/process-group
cleanup records. It invokes the image's existing Reader and PX4 launcher.
It does not patch the Agent, image, world, model or startup scripts.

The sequence is server-only Gazebo, local world graph discovery, PX4, DDS Agent,
ROS Reader, four-topic validation, drain and cleanup. The fixed environment
selects x500 autostart 4001, standalone Gazebo, domain 42 and local resource
paths. Gazebo's server-only mode and PX4's standalone startup follow the
[Gazebo Harmonic documentation](https://gazebosim.org/docs/harmonic/) and
[PX4 v1.17 documentation](https://docs.px4.io/v1.17/en/sim_gazebo_gz/index).
No Arming, Offboard, motor or external-hardware command is provided.

## Proposed exact resource scope

- One fresh container, zero retries, zero image builds or downloads.
- CPU quota 2 cores, affinity 0 and 1; RAM 3 GiB, swap disabled, PID limit 128.
- RootFS read-only; UID/GID 65532; all capabilities dropped; no-new-privileges.
- Private IPC/cgroup/PID isolation; `network none`, no published ports.
- DDS UDP 8888 and ROS domain 42 communicate inside the same container only.
- `/work` tmpfs 64 MiB; no user project or map mount in the first Live.
- Container 150 s; Gazebo readiness 30 s; ROS discovery 90 s; capture 5 s.
- Owned stop/drain/removal deadline 5 s; full session maximum 215 s.
- At dispatch, affinity and MemAvailable >= 4 GiB must be rechecked.

These are proposed settings. Enforcement and actual CPU/memory consumption
remain unverified until the approved Live. Docker stats and the existing guest
kernel probes distinguish observed use from configured limits. ARM64, GPU/NPU,
thermal/power behavior and physical sensor equivalence remain UNKNOWN.

## Approval, acceptance and recovery

`PX4SimulationSession` is separate from DEV_TEST build sessions. The first Live
is one attempt. SESSION_OPEN, EXECUTE_AGENT and TERMINATE_AGENT approvals must
all be APPROVED, unexpired and bound to the same exact review. REQUESTED records
grant no authority. The driver verifies every bound review file before dispatch.
The fresh PREPARED SQLite checkpoint is preparation data, not an active session.

Before create, the session validates accepted-image evidence, implementation,
source/support files, image metadata, resource availability and name collision.
Before dispatch it durably records RUNNING and an exclusive execution marker.
Failure remains BLOCKED, cannot automatically resume, and preserves the first
error separately from collection and cleanup errors. Cleanup checks exact owned
labels, image and returned container ID; foreign resources are protected.
No image, cache or user volume is deleted.

Only after component cleanup and container removal does the approved read-only
SimulatorAdapter accept the report through the existing telemetry validator.
It exposes observation/status only, with no control or execution authority.
SQLite restoration reads the completed or blocked checkpoint and never reruns
an action. A Receipt/Audit failure cannot produce an accepted E2E result.

The four topics retain type/version, timestamp, local receive-ID, duplicate,
timestamp-order, interval and throughput metrics. A local receive-ID is not a
publisher sequence. Absolute latency and source loss remain UNKNOWN without
independent clock synchronization and source-sequence evidence.

## Maps and evidence boundary

The existing user-world Adapter remains unchanged. This review selects only
the already verified default world. User-provided SDF loading is deferred to a
separate validation; no map/model generation or editing is performed.

Review materials are under
`artifacts/phase13-simulation-e2e-readiness-20261022/review-final-v2/`.
The review is BLOCKED_NOT_EXECUTABLE, and all approval proposals are REQUESTED.
Actual PX4/Gazebo startup, DDS communication, telemetry E2E and process cleanup
remain BLOCKED pending explicit approval and fresh resource checks.
Phase 6A remains BLOCKED / INCONCLUSIVE.

An explicit DEV_TEST-only resource-aware successor is described in
[Resource-Aware Simulation](PHASE13_RESOURCE_AWARE_SIMULATION.md). Its independent
host watchdog and staged admission require a fresh review and approval; the
original 4GiB review and its preflight failure remain unchanged.

The subsequent exhausted Live and its offline-only Fuel/plugin/discovery recovery
are recorded in [Gazebo Runtime Failure Recovery](PHASE13_GAZEBO_RUNTIME_RECOVERY.md).
The required GstCameraSystem binary is missing. The new review remains blocked
pending separate image repair and fresh exact approval; no previous grant is reused.
