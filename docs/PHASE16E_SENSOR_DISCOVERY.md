# Phase16-E — Sensor discovery and observation-based DATA_FIT

The Phase16-D Engine and adapters remain the data boundary. Sensor definitions,
Gazebo topic names, ROS graph publishers, received messages and Agent input success
are separate evidence stages. No map/model, bridge, sensor or user Agent is created
or modified. Research sessions are stopped/HALTED and confer no Edge authority.

`inspect_sensor_definitions` extends the existing world inspection module to read
only manifest-bound SDF definitions. Its declaration inventory is not map acceptance:
it does not resolve meshes, fetch resources or relax `inspect_world_resources`.
The selected model/world include closure is separate from other installed variants.
Stdlib XML parsing limitations are recorded and never imply actual SDF runtime failure.

`runtime.sensor_discovery` is a stdlib-only observation hook embedded in a copy of
the exact existing Fixture Reader. Original Fixture bytes and the Runtime image
remain unchanged. Exact hook anchors and the prior Reader hash must match. Existing
Supervisor, Docker isolation, Balanced watchdog, FIFO/approval and SQLite flow are
reused. No user vision Agent runs in this discovery scope.

The hook records bounded graph names/types and actual publisher QoS. It subscribes
only to advertised Image/CompressedImage/CameraInfo types with actual publishers.
It never adds an output publisher or invents a message when a Topic is silent.
At most four streams are subscribed with depth1, best effort, volatile QoS. There
are at most 128 samples per stream, 16 MiB per payload and 128 graph topics. Payload
bytes are hashed, not retained in the JSON report. Header time, frame IDs, image
layout/encoding/dimensions and local receive interarrival rate are recorded. CameraInfo
intrinsics are validated; compressed image codecs/dimensions are not inferred.
Absolute latency and packet loss remain null without synchronization/sequence proof.
Capture-limit skips and queue policy are recorded separately from unknown DDS loss.

Subscriptions are explicitly destroyed before the existing Node cleanup. CLI/API,
format, cleanup and observation failures stop the attempt; no unsupported command
is retried. The verified Gazebo helper supports `topic -l`, not `topic -i`. Thus the
one bounded Gazebo query records names, while Gazebo types/publisher details remain
UNKNOWN until a separately verified query capability exists. No compiler, package
install or external query is invoked to fill the gap.

`observed_data_profile` creates MEASURED facts only for sensor messages actually
received in the run. Graph-only sensors are not marked available. Availability means
the captured time window, not current liveness. Source names, run ID and receipt
hash identify provenance. Publisher QoS policies and missing clocks remain explicit.
An observed receive mean is not a guaranteed minimum sensor FPS. These facts can be
passed to the existing `CompatibilityEngine.assess_data`; no automatic Agent binding
or execution authority follows. Native FILE_VIDEO input cannot directly consume
ROS Image even if image encoding itself is convertible.

The existing default x500's selected declaration closure has air pressure,
magnetometer, IMU and NavSat. Other installed models include RGB/depth/lidar variants;
those sensors are not thereby spawned. PX4 BatteryStatus telemetry is a different
source than an SDF battery sensor. PX4 uORB/DDS and Gazebo Transport have separate
namespaces and type systems. A bridge binary or package in an inactive image path
would not prove a running bridge; a bridge absent from the copied runtime bundle
does not establish absence from inherited base layers. The guest hook records
standard ros_gz_bridge locations and leaves current bridge process identity UNKNOWN.

A fresh exact-SHA review is prepared for one existing-world discovery run, with
CPU2/RAM3GiB/PID128/network none, 150-second container and 215-second total envelope,
existing watchdog thresholds and required cleanup. New IDs/output/PREPARED SQLite
are used. No Approval Manager approval is fabricated, no old Ledger reset, and no
Gazebo/PX4/ROS command runs until SESSION_OPEN/EXECUTE/TERMINATE grants match the
review. The postprocessor seals a new discovery Receipt/Audit in the new session;
Telemetry validation alone is not sensor Adapter Live or user Agent E2E success.

Current evidence and the frozen review are under
`artifacts/phase16-e-sensor-discovery-20261027`. Live remains NOT_RUN pending exact
valid session approval. Phase6A remains BLOCKED / INCONCLUSIVE.

## Permission recovery

The first discovery attempt used 0700 on the copied support root, blocking guest
UID65532 before the Supervisor could read its 0444 file. Its consumed one-run scope,
BLOCKED SQLite, Receipt, Audit and directory metadata are preserved unchanged.

New recovery scopes bind `support_access_sha256` and a same-image successful UID
access receipt. `prepare_support_copy` creates a fresh flat tree, preserves owner,
sets the execution directory0555, files0444 and the existing `gz` helper0555. It
never recursively changes original sources, ancestors or a failed support tree.

Pre-create checks independently verify guest UID/GID DAC traversal/read/execute,
no symlink/hardlink escape, exact hashes, ownership/mode/inode/device/link count,
the `/opt/harness` read-only mount and read-only RootFS contract. Both session
preflight and create-argument preparation run the check. Metadata changes after
review fail closed. Optional fields preserve historical serialization; the new
permission-recovery review requires all permission bindings.

Host ancestors are not guest ancestors. The Docker daemon accesses the private
host path; guest UID65532 sees only the bound support root. Host ancestors remain
private and are checked for symlinks. Immutable guest `/` and `/opt` traversal is
supported by a hash-verified prior successful read on the exact same image and
UID/GID, not fabricated directory modes. New bind-root access is checked directly.
This is static DAC plus historical image evidence; fresh guest mount/kernel checks
remain mandatory after approved creation. No assumption of ACL/root bypass or
supplementary group access is used. The fresh directory and files grant only the
needed traversal/read/execute through ordinary mode bits.
