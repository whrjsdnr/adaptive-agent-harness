# Phase 13 — Read-only PX4 SITL telemetry

Implementation and synthetic evidence are separate from Live verification. No PX4,
Gazebo, XRCE Agent or ROS node is started during preparation or pytest. The original
preparation acquired no images, packages or source checkout. A later explicitly
approved image acquisition passed integrity checks, then stopped at the static
version gate; its own image reference was removed. No SITL execution followed.
Phase 6A remains **BLOCKED / INCONCLUSIVE**.

## Compile-only output and runtime bundle boundary

The subsequent v1.17.0 compile-only run passed its CMake, C++ link, PX4 and
Gazebo plugin targets. It exported only `build-artifacts/px4`; the owned build
container was removed. Successful compilation does not establish that plugin
libraries, generated ROMFS, a matching XRCE Agent, or ROS type support are
available as a runnable bundle. The retained installation image predates that
compilation. Do not repeat APT or the full PX4 build to fill this gap implicitly.

`inspect_runtime_bundle` reuses bounded regular-file validation and hashes the
available executable, startup, model and world inputs. Missing plugin binaries
or unverified image/DDS/type-support evidence keep the inventory BLOCKED. Source
message definitions do not establish installed generated ROS types. Static
files and supplied declarations never grant runtime authority or a Live verdict.
Existing user-world inspection, Core, telemetry validation and SQLite checkpoint
paths remain authoritative. No map is synthesized, changed or selected silently.
Runtime assembly and PX4/Gazebo/DDS execution require a fresh combined review;
unknown component paths or hashes keep that review non-executable.

Plugin recovery uses the same immutable installation image, original source
fingerprints, local OpticalFlow/KLT overlays, exact approval gate and Docker
adapter. A fresh CMake File API v2 query is created before Configure. Only the six
named plugin roots, `px4_gz_msgs`, `OpticalFlow` and `OpticalFlow-build` may appear
in their dependency closure. A missing, cyclic or unexpected dependency blocks
the build. An unrelated `px4` target may exist in the codemodel but is never a
build root; neither the default target nor `px4` is invoked.

Before cleanup, recovery exports all six plugins **and** `libOpticalFlow.so`,
checks their ELF shared-object architecture and host/guest SHA-256 agreement,
writes a new runtime manifest and durable export receipt, and records Audit.
Missing ROS type support or unknown Agent version keeps the full bundle blocked
even if plugin export succeeds. Failed build/export/evidence paths preserve only
an ownership-verified stopped container under a separately approved bounded
retention scope. Its expiry is recorded for operator cleanup; no scheduler,
automatic restart, image Commit, permission widening or silent deletion is added.

## Version and supply-chain findings

The preferred stable source track is PX4 `v1.17.0` at
`d6f12ad1c4f70ad3230afd7d86e971421e02fef4`, with px4_msgs release/1.17 at
`86d8239e962f6939e05c3737784f60c02fa884db`. VehicleStatus, VehicleLocalPosition,
VehicleAttitude and BatteryStatus definitions match exactly after stripping
comments/blank lines while preserving field/constant types, values and ordering.
Original byte hashes and normalized definition hashes are both retained. These
four types contain primitive fields, so no omitted nested type graph is inferred.
A Translation Node is unnecessary for this exact matched set, not for arbitrary
PX4/px4_msgs revisions. It is not a cross-version compatibility guarantee.

Micro XRCE-DDS Agent `v2.4.3` source revision is
`73622810d984349b80bbac0ef55fc0b694d62222`. Official PX4 guidance pairs ROS Jazzy,
Ubuntu 24.04 and Gazebo Harmonic, and documents Agent 2.4.3 for the Jazzy DDS 2.x
path. PX4/px4_msgs BSD-3-Clause and XRCE Agent Apache-2.0 license texts/hashes are
recorded from pinned sources. Gazebo and the complete OS image have separately
licensed components; a complete component/security inventory is not claimed.

The official `px4io/px4-sitl-gazebo-ros2:v1.17.0` manifest returned **404**.
The registry currently provides only latest and a development tag. Latest is not
used as execution authority. An **optional experimental candidate**, not the stable
source track, is pinned as:

- Tag metadata: `v1.18.0-beta1-660-g61907962c9`.
- Firmware source: `61907962c9220437ec01a98fa26bfbf5cbb254b5`.
- amd64 manifest: `sha256:f16b9968853ecf37a93301c54fbaaa7363b4d0c50fd7c8a4d8077a8c93f683b1`.
- Published compressed config/layer size: **1,015,034,008 bytes**.

This candidate's VehicleStatus and BatteryStatus differ from release/1.17.
Reusing stable px4_msgs with it is blocked. Its installed generated messages,
compiled type/version, exact software packages, launcher and writable paths must
be inspected after separately authorized acquisition. Metadata does not prove
local presence, compiled ABI, usable rendering or runtime compatibility. If the
candidate does not satisfy those checks, do not replace models/messages, insert
a translator, fetch more packages or relax policies automatically. A stable-source
build remains an alternative with an unresolved dependency/submodule lock and a
separate acquisition/build review, not an automatic fallback.

Primary references:

- [PX4 ROS guide](https://docs.px4.io/main/en/ros2/user_guide)
- [PX4 packaged SITL/ROS images](https://docs.px4.io/main/en/simulation/px4_sitl_prebuilt_packages)
- [Jazzy/XRCE version mapping](https://docs.px4.io/main/en/middleware/uxrce_dds)
- [Headless/default-world source workflow](https://docs.px4.io/v1.16/en/sim_gazebo_gz/)
- [Pinned stable firmware](https://github.com/PX4/PX4-Autopilot/tree/d6f12ad1c4f70ad3230afd7d86e971421e02fef4)
- [Pinned stable message package](https://github.com/PX4/px4_msgs/tree/86d8239e962f6939e05c3737784f60c02fa884db)
- [Pinned XRCE Agent](https://github.com/eProsima/Micro-XRCE-DDS-Agent/tree/73622810d984349b80bbac0ef55fc0b694d62222)

## Core reuse and network boundary

`PortingManager.plan_px4_telemetry_harness` uses AgentAnalyzer, CompatibilityEngine,
resource-target checks, HarnessSpecificationGenerator and ContainerHarnessBuilder.
It emits COPY-only preview packages. The read-only test Agent is new synthetic
fixture source; user Agents are not patched or generated. Default Managed policies
and the existing Phase 12 ROS fixture are unchanged.

PX4, Gazebo, MicroXRCEAgent and the telemetry reader share **one container**. Network
mode is none, with only container loopback, XRCE UDP8888, ROS domain42, Gazebo
partition bound to the workload UUID, no exposed host port, no host network and
no host bind/device. Image EXPOSE metadata does not publish a port. Two containers
or remote DDS require a separately reviewed network contract; this preparation
does not enable bridge/firewall rules. `HEADLESS=1`, software rendering and the
packaged default gz_x500 world are proposed; model/Fuel network fetching is denied.

Proposed trial: CPU2/affinity0,1, RAM3GiB/no swap, PID128, UID/GID65532, cap-dropALL,
no-new-privileges, read-only root and Agent, private noexec/nosuid/nodev `/work`
**64MiB**, preserving the existing Core scratch ceiling. Start only with at least
4GiB MemAvailable and no concurrent model/large benchmark. The 3GiB limit is a
trial budget, not a proven sufficient model/simulator requirement. No host cgroup,
systemd, sudo or GPU setup is performed.

## Agent, clocks and metrics

The Agent creates subscriptions only, with sensor-data QoS. It does not publish
commands, run ROS services, arm, fly, switch modes or control motors. The supervisor
starts the fixed `MicroXRCEAgent udp4 -p 8888`, `px4-gazebo`, and one fixed reader
argv with DEVNULL stdin. The audited image ROS launcher supplies the environment.
No arbitrary shell command or host program is accepted as input.

Only topics present in the pinned dds_topics.yaml publication set are planned.
MESSAGE_VERSION determines `_vN` suffixes (version0 has no suffix). The reader
checks installed message definitions and generated MESSAGE_VERSION, and discovery
requires actual publishers: own subscriptions appearing in the graph are not proof
of PX4 connectivity. Unexpected types block reception. A different definition must
not be ignored or automatically repaired.

Messages record topic/type, local unique receive ID, PX4 timestamp, local monotonic
receive timestamp, schema/finite-value validity, payload hash and state hash. Raw
positions/credentials/source are not sent to external services. Validity describes
message structure/numerics, not flight readiness or navigation estimator quality.
State-change counts are based on allowlisted state fields, not arbitrary raw logs.

PX4 timestamps are not subtracted from host monotonic clocks. Absolute latency is
**null / UNKNOWN_UNSYNCHRONIZED**. Receive interarrival P50/P95 and throughput over
the recorded receive window are descriptive observations. Publisher sequence/loss
counts remain null when the message has no sequence. Local receive IDs never prove
zero upstream loss. Duplicate payload/timestamp pairs, timestamp regressions,
invalid records, missing topics and capture overflow block acceptance. A five-second
observation window and 2048-event/1MiB bound preserve existing Runner output limits;
overflow is retained as a failed bounded trial, not silently discarded.

## Execution, acceptance and recovery

`PX4DockerCLI` reuses EngineBuildKitDockerCLI and its Managed image/source/resource
gates. It maps exactly one BaselineRunner UUID tag to the existing bounded BuildKit
tag format, rejects foreign tags, and verifies owned image ID/label before cleanup.
BaselineRunner owns build/create/start/wait/inspect/remove and generic result
storage. A shared five-second cleanup deadline bounds attach draining, stop and
removal. No legacy fallback, retry or host privilege change is introduced.

Raw synthetic JSON is retained by the PX4 adapter before the legacy generic log
redactor processes public environment values; redacted logs are never reparsed as
telemetry. Schema-checked event evidence is saved privately, with original stream
hash and acceptance state. Unsafe results remain BLOCKED/QUARANTINED. Exit0 alone
is insufficient. Exact fresh BUILD/EXECUTE/TERMINATE approvals, profile/source/
implementation bindings, valid limits, no timeout/OOM/observation error, terminal
state and container cleanup must all agree. Input/report data cannot self-attest
runtime safety. No grant is issued by the service.

`PX4_TELEMETRY_V1` uses the existing SQLiteHarnessStateStore discriminator and Audit
chain with no legacy migration. REQUEST is saved before dispatch; terminal results
or failures append RESPONSE. Failure while saving a receipt propagates; an unfinished
checkpoint is not silently promoted. Exclusive run directories/markers and consumed
session states block duplicates. Resume is read-only and does not restart PX4,
restore an approval or reuse an unsafe result. `/px4-status ABSOLUTE_DB_PATH` displays
recorded metrics/Audit, while current PX4/Gazebo/DDS/node liveness stays UNKNOWN.
It is a checkpoint view, not an asynchronous live-process monitor.

## Scope and remaining approval

Phase 12's ROS image/containers budget is consumed and does not permit PX4 images,
new 3GiB/PID128 resources or simulator processes. The Phase 13 review is a proposal,
not an APPROVED grant. It explicitly separates stable source evidence and the
optional beta image, and lists qualification gates before any build or process.

Requested integrated experimental scope: one immutable image acquisition (300s),
one COPY-only build (60s), one normal disarmed read-only SITL/telemetry run (150s,
including startup90s and observation5s), cleanup5s, Runner total215s; preflight30s
and overall545s. No automatic retries. All existing ledger counts and old approvals
remain preserved. The operator must bind the acquisition proof and any explicitly
approved evidence-only canonical package materialization before creating exact
per-action grants. If that derivation is not authorized, a fresh exact package
review is required. Nothing in the proposal approves its own execution.

Mock tests cover PX4 exit, Agent failure, ROS crash, missing/type-mismatched topics,
container timeout/resource violation, cleanup/receipt failures, disconnect/reconnect,
SQLite restore and approval replay. These are **not Live fault injection**. No actual
SITL, DDS connection, Gazebo rendering, Edge device or flight is verified here.

The supervisor and reader import only the existing `probe` function from a
Builder-hashed copy of the unchanged Phase 12 ROS fixture, staged as
`/opt/harness/ros2_policy_probe.py`. Before any simulator process starts, its 15
checks validate the actual cgroup CPU/RAM/swap/PID settings, effective UID/caps/NNP,
affinity, read-only paths, loopback-only interfaces and tmpfs. Measured reports
missing or failing any check are blocked independently of Exit0 and parent-side
Docker inspection. The copy is imported inertly; its ROS publisher/subscriber
entrypoints are never invoked. `memory.peak` is separately labelled kernel charged
memory, never RSS. No existing fixture or Managed policy was rewritten.

Pinned candidate `rcS` source explicitly maps ROS_DOMAIN_ID to UXRCE_DDS_DOM_ID and
starts the UDP client on port8888. This verifies the proposed domain42 mapping at
source level, not an Agent session or a packaged-launcher override. The exact
script/hash is preserved in `pinned-client-startup-evidence.json` for qualification.

Final preparation evidence lives under
`artifacts/phase13-px4-readiness-20261021/review-final/`. Earlier proposal/preview
files in its parent remain historical drafts, never reusable execution approvals.

## Version alignment and trusted ROS installation links

The subsequent alignment work selects the **stable source track**, not the beta
image with edited messages: PX4 v1.17.0 at `d6f12ad1c4f70ad3230afd7d86e971421e02fef4`,
px4_msgs at `86d8239e962f6939e05c3737784f60c02fa884db`, Jazzy/Noble, Harmonic,
and XRCE Agent 2.4.3 at `73622810d984349b80bbac0ef55fc0b694d62222`.
All four stable message definitions match. This establishes source/schema alignment,
not tested binary ABI, DDS discovery or simulator compatibility. Existing immutable
beta image bytes are evidence only and are never patched or retagged as stable.

An official registry recheck returned 404 for both `v1.17.0` and `v1.16.0` under
`px4io/px4-sitl-gazebo-ros2`; the listed version tags are beta tags. The stable
v1.17.0 GitHub release has no SITL/Noble/ROS/Gazebo binary assets in its recorded
asset list. These observations are narrower than a claim that no stable build
exists anywhere. The new review remains **BLOCKED_NOT_EXECUTABLE**: no stable image
digest, complete source-build dependency/submodule lock, stable launcher package
or source-build time budget has been verified. A custom-built stable base also
needs an explicitly reviewed image identity admitted by the PX4 profile; the
current profile's official-repository allowlist is not widened automatically.
Approval alone cannot resolve these supply-chain gaps. No old or consumed scope
is reused; there are no new acquisition/build/run grants.

The telemetry fixture now accepts normal ROS installation symlinks **only within
the fixed trusted workspace `/opt/px4_ros2`** (including its install and src trees).
An external ament prefix is rejected. Root ancestry must contain no symlinks;
root/directories/final file must have the expected root owner and no group/other
write permission. The root mount must be read-only. Links may be relative or
absolute within that workspace, with at most 32 distinct links; escape, cycles,
missing targets, non-regular final files, hardlinked files and files over 64KiB
are blocked. Symlink permission bits have no Linux access-control meaning, so
ownership and target/directory permissions are checked instead.

Resolution uses directory descriptors, `O_NOFOLLOW`, bounded reads, inode/stat
identity comparison before/after reading, and a second traversal of the entire
link/directory chain. Normalized message content still must match the pinned
firmware definition hash. The immutable container root and absence of writable
mounts in the trusted workspace are necessary runtime preconditions, not a claim
that stat checks alone defeat a concurrent privileged writer. No general Managed
`read_regular` or Runtime symlink policy changes. Existing profile JSON and SQLite
state schemas remain compatible, while the changed fixture source requires a new
exact source/package approval before any actual execution.

New evidence is isolated under `artifacts/phase13-version-alignment-20261021/`.
Its mock preview uses an explicitly synthetic all-zero image digest and cannot be
used as an executable image manifest. Its source profile remains
`EXPECTED_FROM_FIRMWARE`, never promoted to `IMAGE_DEFINITIONS_VERIFIED` by a Mock.
The proposed integrated acquisition/build/run/cleanup scope is a non-authoritative
review with unresolved fields, not an issued approval or executable command.
