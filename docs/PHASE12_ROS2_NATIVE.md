# Phase 12 — ROS 2 native Agent harness

This integration is **ROS2_OFFLINE_VERIFIED**. No ROS image layer was acquired,
no ROS node or container was executed, and no DDS performance was observed in
this phase. Docker/Topic/ARM64/PX4/Gazebo Live verdicts remain BLOCKED. Earlier
Docker normal/timeout/OOM results are preserved, not relabelled as ROS validation.
Phase 6A remains BLOCKED / INCONCLUSIVE.

## Reuse and execution boundary

The ROS fixture is new test source explicitly requested for this phase, not a
product Agent generator. AgentAnalyzer reads it without importing rclpy.
`PortingManager.plan_ros2_harness` translates explicit profiles through the existing
CompatibilityEngine and HarnessSpecificationGenerator. Candidate CPU/RAM is
checked separately using Core resource-simulation checks, so physical host capacity
alone cannot make an undersized candidate fit. UNKNOWN is not execution permission.

ContainerHarnessBuilder produces the existing Dockerfile, Compose, harness and
manifest preview. Source, support XML, public environment reference names and
profile bytes are fingerprinted. The image is immutable, provisioning is NONE,
and the Dockerfile is COPY-only. No pip/apt/colcon runs at build time.
`EngineBuildKitDockerCLI` now serializes explicit amd64 and arm64 requests.
ManagedDockerCLI still rejects missing/different local base digests, wrong
architecture, inherited ONBUILD/volumes and noncanonical build content before
transport. Serializing an ARM64 request is not an ARM build.

The existing `run_container` lifecycle handles create/start/timeout/attach EOF,
terminal inspection, owned-name cleanup, receipts and audit. Its ROS branch checks
an exact RuntimeProfile and environment, validates topic output, then accepts only
Exit 0, no OOM/timeout, successful topic validation and confirmed cleanup. Unknown
trial modes are rejected rather than falling through to success. Existing CPU
trial behavior and Managed defaults remain unchanged.

`ROS2ApprovedTrial` consumes externally supplied exact IntegrationApproval objects;
it does not mint grants. EXECUTE and TERMINATE approvals must both exist before
dispatch. BUILD and PACKAGE/acquisition authority are separate. Requests are
persisted before dispatch and an exclusive run directory/marker blocks replay.
Receipt persistence failure retains reservations and an unfinished checkpoint;
it cannot become COMPLETED. This is not a replacement for a host FIFO reservation
or a global DEV_TEST budget authority. Live dispatch must be wrapped by a newly
approved ROS-specific scoped policy; the old parallel-hash scope cannot authorize
this source, image, PID ceiling or download.

## Official image selection and evidence scope

Use `docker.io/library/ros:jazzy-ros-core-noble`, pinned by each platform manifest.
The lighter core variant suffices for this Python pub/sub fixture; ros-base adds
build/development tools that this test does not require. Remote metadata was read
for both variants and both architectures. No layer was pulled.

| Variant | Platform | Manifest digest | Compressed config + layer bytes |
|---|---|---|---:|
| ros-core | amd64 | `sha256:edf1e8faadbcceb6473eb45a9b7765443f9bb13de2af1847ffcc9d4b1868c372` | 157872490 |
| ros-core | arm64/v8 | `sha256:7ebff333371416040751b15978a89f7d4348090c88f6f798feecf961567e2210` | 151912349 |
| ros-base | amd64 | `sha256:5d90c49a855d75d2a5de6b8836ca49ac2248746b0748d66da79dcaf006225d63` | 296640816 |
| ros-base | arm64/v8 | `sha256:d02ae40522e8eb671547efef8ab97c326a62c9efd3a25e48ff3cbe506972edd2` | 285222298 |

These are registry manifest digests, not local image config IDs. Descriptor hashes,
sizes and config metadata are in `ros-image-metadata.json`. Compressed totals do
not establish unpacked image-store space. Tag observation is separate from the
immutable pull reference. The official image recipe revision reviewed is
`58af41813ba67f611943c35c551387d652fcdbde` for ros-core; no signed build attestation
linking that recipe commit to the observed manifest is claimed.

Noble uses Python 3.12; exact guest patch and installed ROS/DDS Debian versions are
UNKNOWN until local acquisition/inspection and execution. Static ros_core metadata
includes rclpy and common_interfaces. This integration explicitly selects
`rmw_fastrtps_cpp`; node roles check its actual RMW identifier after ROS loading.
No host rclpy or new Python dependency is installed. The immutable image is the
runtime dependency boundary; empty pip requirements do not mean ROS has no
Debian/native dependencies. OSRF Docker recipes, ros_core and Fast DDS have Apache
2 licensing, while the complete image contains independently licensed components.
An exact component inventory/security scan remains unverified.

Primary sources:

- [Official image mapping](https://github.com/docker-library/official-images/blob/master/library/ros)
- [Pinned ros-core recipe](https://github.com/osrf/docker_images/tree/58af41813ba67f611943c35c551387d652fcdbde/ros/jazzy/ubuntu/noble/ros-core)
- [Jazzy ros_core package composition](https://github.com/ros2/variants/blob/jazzy/ros_core/package.xml)
- [OSRF recipe license](https://github.com/osrf/docker_images/blob/master/LICENSE)
- [Jazzy RMW implementations](https://github.com/ros2/ros2_documentation/blob/jazzy/source/Concepts/Intermediate/About-Different-Middleware-Vendors.rst)

## DDS policy without host networking

Two independent rclpy child processes run in one private container network/PID/IPC
namespace. Sensor data uses `/aah/synthetic_sensor`, health uses `/aah/health`,
both std_msgs/String with bounded JSON payloads. Reliable/volatile KEEP_LAST depth
64 is fixed. Discovery waits at most 5 seconds for both subscriptions.

Network mode remains **none**, with no host network, published ports, bridge
network creation, Docker socket or host bind mount. ROS discovery is LOCALHOST,
domain 42. A hashed Fast DDS XML profile selects UDPv4 loopback 127.0.0.1 and
disables builtin transports (including automatic shared-memory selection).
ROS's fixed `/ros_entrypoint.sh` sources the image's own Jazzy environment and
execs a fixed Python argv. It is a reviewed image launcher, not a generic shell
Tool. Image setup-script/local-file checks remain a pre-execution requirement.

Default RTPS domain arithmetic suggests discovery ports 17900/17901 and unicast
ports 17910/17911, 17912/17913 for the first two participants. Actual participant
assignment/socket ports are not assumed: the fixture observes `/proc/net/udp*`
and the parent requires bounded nonempty socket evidence. Those ports are
container-internal observations, not host firewall grants. Cross-container DDS,
remote discovery and physical Edge networking need separate policy and approval.
The XML and environment have not yet been tested against an acquired ROS image.

- [Jazzy discovery scope](https://github.com/ros2/ros2_documentation/blob/jazzy/source/Tutorials/Advanced/Improved-Dynamic-Discovery.rst)
- [Fast DDS interface allowlist](https://fast-dds.docs.eprosima.com/en/2.14.x/fastdds/transport/whitelist.html)
- [ROS domain/port constraints](https://github.com/ros2/ros2_documentation/blob/jazzy/source/Concepts/Intermediate/About-Domain-ID.rst)

## Fixture, measurements and failure handling

Default test: 100 synthetic sensor events at 100Hz, two CPUs, 512MiB RAM,
no swap, PID 64, UID/GID 65532, cap-drop ALL, no-new-privileges, read-only root,
16MiB private noexec/nosuid/nodev `/work`. PID 64 is a new review request, not an
extension silently inherited from the old PID16 CPU fixture.

The timer publisher assigns a workload UUID, sequence, message ID and monotonic
send timestamp. Subscriber callbacks capture receive time, validate identities
and count invalid data. Parent validation rejects duplicate JSON fields, NaN/Inf,
wrong IDs/profile hashes, invalid clock windows, same-process pub/sub, missing
policy probes and unconfirmed shutdown/reaping. Loss, duplicates and reordering
are recorded rather than discarded; any of them fails topic acceptance. Partial
metrics can accompany a BLOCKED receipt, never an accepted result.

Latency is application publish-to-subscriber-callback time on the same kernel
monotonic clock, not a sensor-hardware latency. P50 is the median and P95 uses
nearest rank; throughput is unique messages divided by first-send to last-receive
elapsed time. Empty observations produce null latency/throughput, not zero.
Node startup includes ROS import/init, discovery begins after publisher creation.
CPU is a pre-final-report rusage SELF+CHILDREN observation, not a guaranteed final
lifetime total. Sampled tree RSS+Swap is descriptive and may double-count shared
pages; cgroup charged-memory peak is separately named and is not RSS.
Strict Evaluator/HOLD and automatic Harness adoption policy are unchanged.

Child communication shares one monotonic supervisor deadline; normal wait reaps
both direct children. Failure sends SIGTERM then SIGKILL within bounded cleanup.
Engine timeout/cleanup remains 30s + existing 5s cleanup budget. No retries,
resource expansion, model execution or external API calls occur here.

## Natural preparation, persistence and presentation

The existing NaturalPreparationParser/Guided Preparation continues to propose
CPU/RAM/entrypoint/image values without changing a Draft before confirmation.
It does not invent ROS image access, middleware, network or runtime authority.
Explicit ROS2RuntimeProfile inputs then go through PortingManager/Core/Builder.
No new OpenAI call is required or authorized by this integration. Mock tests cover
ROS-worded preparation and unchanged Draft, separately from the typed ROS plan.
A complete natural-language-to-ROS **Live** loop is still unverified.

`ROS2_TOPIC_SESSION_V1` adds a distinct SQLite payload discriminator without
migrating legacy DBs. Profile/source/specification/receipt hashes and SessionAudit
are persisted; resumed checkpoints do not restore permissions or imply liveness.
`/ros2-status ABSOLUTE_DB_PATH` reads the DB with `read_only=True` and displays
recorded build/stage, pub/sub validation, platform and topic metrics. It exposes no
execution action. The UI is a checkpoint display, not asynchronous live polling.

## ARM64 and PX4/Gazebo readiness

amd64 and ARM64 COPY-only preview contexts are verified with the existing Builder.
ARM64's declared target/requirements are newly analyzed and fingerprinted for the
same source. Native package ABI and device performance remain UNKNOWN, even when
Core finds the declared constraints FIT. No ARM64 build or runtime occurred; no
QEMU/binfmt changes are requested.

`ROS2BridgePlan`/`bridge_readiness` prepare telemetry-only VehicleStatus,
SensorCombined and Gazebo Harmonic `/clock` mappings. Exact PX4 firmware and
px4_msgs revisions/message hashes are required. Differing definitions stay BLOCKED
pending a reviewed translation-node strategy. uXRCE client/agent compatibility and
installed bridge versions are UNKNOWN. Topic names may be versioned by firmware;
these are proposed mappings until dds_topics.yaml and message versions are pinned.
No bridge, simulator, offboard, motor or flight control is implemented/executed.

PX4's current Jazzy/Harmonic guidance and message matching/translation rules are
[documented upstream](https://docs.px4.io/main/en/ros2/user_guide);
[Gazebo bridge type mapping](https://gazebosim.org/docs/harmonic/ros2_integration/)
is reviewed as a future adapter boundary, not a verified integration.

## Single next Live review

`artifacts/phase12-ros2-native-20261021/review-final/execution-readiness-review.json`
is REQUESTED_NOT_EXECUTABLE. It pins implementation, fixture, profile, preview
contexts, remote platform manifests and the preserved previous Ledger hash.
Proposed bundle: two immutable pulls, two COPY-only builds, four sequential amd64
runs (one warm-up + three measurements), owned-resource cleanup only. No ARM64
runtime, host network/admin/binfmt, package installation, model or API authority.
Formal scoped acquisition/build/run permissions must be activated only after user
approval. The existing parallel-fixture Scope and consumed grants remain unusable
for ROS. Native Debian versions, image entrypoint and storage headroom must be
rechecked after approval/acquisition. Existing Ledger usage is not reset.

## Approved ROS Docker Live validation — 2026-10-21

The offline account above remains the record of the preparation phase. A later
explicit user approval of review SHA-256
`84e9bec5bfe69eb3f3051be330edb965b66e215612e7a656ccd583b522324672`
was materialized in a separate, finite ROS-specific DEV_TEST ledger. The original
review, previous ledgers, approvals and failed receipts were not updated.

The approved execution achieved **ROS2_DOCKER_LIVE_VERIFIED**,
**ROS2_TOPIC_BENCHMARK_VERIFIED** and **ARM64_EDGE_BUILD_VERIFIED**. Exactly two
immutable official images were acquired, two COPY-only images built through
Engine BuildKit v2, and four amd64 containers run (one warm-up, three measured).
There were no repeated pulls, repeated builds, container retries or ARM64 runs.
The Core implementation, approved contexts and resource policy were unchanged.

An operator validation initially compared Docker inspect `Id` to the registry
config digest. This daemon's containerd image store returns the platform manifest
digest instead. Download itself succeeded. Local image exports independently
verified the bytes, sizes and SHA-256 of both platform manifests, configs and all
six layers per platform. The interpretation error and its consumed reservation
remain in the ledger; a separate correction event records the verified evidence.
Only the unconsumed approved work continued. No digest check was removed, no
additional acquisition was used, and no production policy was changed.

All four ROS runs received 100/100 valid messages, with zero loss, duplicate,
reordered or invalid messages. Timer, health, actual RMW identity, separate
publisher/subscriber processes, graceful shutdown and child reaping passed.
Measured runs, excluding warm-up:

| Measurement | Messages/s | P50 latency (ms) | P95 latency (ms) | Discovery (s) |
|---|---:|---:|---:|---:|
| 1 | 101.072 | 0.583 | 1.167 | 0.011 |
| 2 | 101.009 | 0.740 | 1.524 | 0.136 |
| 3 | 100.804 | 0.710 | 1.460 | 0.216 |

The pooled 300-message application latency is mean 0.773ms, P50 0.658ms and P95
1.495ms. This fixed-rate synthetic experiment is not maximum sustained throughput,
a real sensor measurement, an optimization claim or a physical Edge benchmark.
The largest measured sampled tree RSS+Swap is 153.699MiB (shared pages may be
counted multiple times); largest measured cgroup charged-memory peak is 84.121MiB.
These distinct quantities are not relabelled as final joint lifetime RSS.

Inside each container all 15 probes passed: CPU affinity 0,1, CPU quota 2,
512MiB RAM/no swap, PID64, network none/loopback only, nonroot UID65532, no
capabilities, no-new-privileges, read-only root and Agent, and private 16MiB
noexec/nosuid/nodev `/work` tmpfs. Observed UDP ports include participant and
additional local ports; no exact port-set assertion or host firewall grant is
inferred. Four Exit0/attach-EOF/terminal states, child reaping and removal of all
four containers were recorded. Both temporary build tags were removed. The two
verified official base images remain as a local cache; no pre-existing image or
container was removed and no global cache prune was used.

Each run's SQLite checkpoint resumes read-only as COMPLETED/TOPIC_VALIDATED with
MEASURED evidence and four Audit events. `/ros2-status DB_PATH` uses the same
read-only progress service and does not restore execution authority or assert
current liveness. Integration evidence tests replay captures, schemas, hashes,
receipts, scope counts, audit chains and checkpoints without launching Docker.

Evidence roots:

- `artifacts/phase12-ros2-live-20261021/` — operator evidence, content verification,
  static package/launcher inspection, preservation checks and completion report.
- `artifacts/phase12-ros2-native-20261021/review-final/live-not-approved/` — the
  originally approved output path (literal historical name retained), exclusive
  markers, scoped ledger, build/run receipts, bounded captures and SQLite sessions.

**ARM64_EDGE_RUNTIME_VERIFIED** and **PX4_GAZEBO_INTEGRATION_VERIFIED** remain
BLOCKED. No ARM64 emulator/device, cross-container DDS, physical sensor, PX4,
Gazebo, ROS-specific failure injection, full component vulnerability scan or
natural-language/OpenAI Live loop was exercised by these four runs. Strict
Evaluator/HOLD and Phase 6A **BLOCKED / INCONCLUSIVE** remain unchanged.

Phase 13 continues this boundary with a separate
[read-only PX4 SITL telemetry preparation](PHASE13_PX4_TELEMETRY.md).
Its image/source/version qualification and approval scope are independent. The
Phase 12 ROS Live receipt and its consumed ledger remain unchanged; they do not
authorize or prove a PX4/Gazebo run.
