# Phase 16-G: camera selection and native video input

This extends existing SimulationAdapter, PX4SimulationSession, SensorAdapter,
CompatibilityEngine and onboarding SQLite/TUI. It never generates a model/map or
modifies an Agent. Phase 6A remains BLOCKED / INCONCLUSIVE.

## Selected camera runtime

`SimulatorAdapter.camera_runtime_plan(root, manifest_records, model)` inspects
existing declarations, joins bare/model:// includes and checks the selected
model subtree, world, server config and matching PX4 airframe against the pinned
Runtime inventory. Symlinks/hardlinks, missing includes, changed bytes and unknown
camera/airframe selections fail or remain blocked. It does not validate arbitrary
SDF semantics, render an image or establish a minimum CPU/RAM requirement.

An optional `CameraRuntimeBinding` adds selected model/resource hashes and a
pinned helper binary SHA to a **new** PX4SimulationSession. Legacy serialization
and x500 behavior omit the new field. Camera sessions require Balanced protection,
fresh hash-bound camera-runtime.json and a selected compiled gz helper; the old
helper cannot silently accept a new model. `simulation_environment` changes only
PX4_SIM_MODEL to gz_<selected model>. Resource hashes are checked before create.
The selection also pins the Runtime manifest used by the image acceptance record;
each selected file must be a matching regular-file record in that manifest. A
different host model cannot masquerade as a file already present in the image.
Models outside that image require a separately reviewed mount/runtime change.

`camera_helper_source(original_bytes, selected_model)` generates a fresh C++
overlay. It accepts only the selected instance and exact include XML emitted by
the pinned px4-rc.gzsim with no pose override. Other protobuf fields are rejected.
This source is **not compiled or ABI verified**. The existing supervisor stops
after helper compilation when given source; therefore a future camera run needs
the separately compiled and reviewed binary, not that source in its support tree.
No original image, launcher, SDF, map or approved helper is overwritten.

## Actual Agent input

The registered CPU MOG2 Agent's CLI accepts a video file or numeric camera index.
Its FrameSource requires positive dimensions/FPS and decodes BGR frames. A public
ROS subscription or externally supplied Python frame input is not established.
The source also contains frame-processing functions, but those are not treated
as a supported external execution contract. Still-image ingestion is unverified.
The Agent's fixed-camera zone semantics are not qualified for moving drones.

`VisionFileInputAdapter` implements capture-then-run for the native file contract:

1. Inject `adapter.offer_ros` as the optional existing SensorDiscovery image sink,
   or call `offer(ImageFrame)` with a received message. Importing creates no ROS
   node or process. Runtime packaging/subscriber creation still needs review.
2. Existing SensorAdapter validates/remaps/converts to BGR8. Its resize, throttle,
   calibration and timestamp guards remain unchanged. An explicit intermediate
   ROS/BGR requirement is separate from the Agent's FILE_VIDEO requirement.
3. A bounded caller-driven queue accepts frames; `drain_one()` writes them.
   FAIL overflow stops capture; optional DROP_NEWEST counts each rejected frame.
   A dropped-frame timing gap can still invalidate CFR publication. There is no
   hidden background thread, interpolated frame or repeated last image.
4. `seal()` drains, checks CFR timing, fsyncs video/metadata, and exclusively
   publishes input.avi with an input.json sidecar. Output is uncompressed 24-bit
   BGR AVI; no package or encoding subprocess is needed. Original timestamps,
   frame ID and frame hashes are retained in the sidecar. The Agent sees index/FPS
   media time, not ROS clock time. Absolute latency/synchronization remain UNKNOWN.
5. `native_file_provision()` rechecks the sealed file hash and exposes a FILE_VIDEO
   provision to the **existing** CompatibilityEngine. It does not claim a camera,
   an installed OpenCV decoder, Agent input acceptance or Agent output success.
6. `cleanup()` closes files and deletes only owned unchanged inode identities.
   A replaced file, changed directory or foreign file blocks cleanup; it is never
   recursively removed. Failed captures cannot be sealed or handed off as success.

Default bounds: 30 FPS, 120 frames, 20-second capture deadline, two queued frames,
16 MiB queued payload and 64 MiB total file budget. Input/output image allocation
also has the existing 16 MiB per-frame bound; queue bytes are not an RSS cap.
The caller must drive drain/deadline checks and Stop. Kernel CPU/RAM/PID limits
come from the approved container, not the Python configuration. Queue, capture
timeout, storage limits and fsync failures propagate as failures.

Raw storage must be planned from padded row bytes × height × frame count plus
headers/index/sidecar. A 1280x960 camera at 30 FPS consumes about 105 MiB/s;
the default 64 MiB budget cannot hold 120 native-resolution frames. Use an
explicit bounded short capture, or separately validate resize/zone geometry or
a codec. Do not silently increase /work tmpfs, retime or discard frames.

## Harness, evidence and persistence

`prepare_vision_input(state_path, policy, evidence)` reuses immutable artifact
publication and the existing SQLite audit/checkpoint store. It verifies Agent
source identity and FILE_CLI/--source contract, then saves a proposed Harness argv
with `/work/input/video.avi` and a read-only mount whose source/hash remain unbound
until capture. It does not mutate the existing Harness argv or source and does
not bypass prepare_simulation's file-output and sensor-runtime guards.

`VisionInputEvidence` keeps six separate hash references: sensor declaration,
Gazebo topic, ROS topic, image reception, Agent input and Agent output. References
are evidence indexes, not trusted assertions or grants; a future executor must
validate their underlying receipts. Offline preparation cannot supply Live Agent
acceptance/output. `/simulation` shows the saved plan and NOT_VERIFIED status;
`/history` retains the artifacts/audit. Read-only reload verifies hashes.

## Runtime and next execution boundary

The qualified image remains 070ca77a...d8a8b. Prior E found no bridge at its two
checked standard paths and observed no sensor_msgs topics. Image/CameraInfo
imports were conditional, so that run does not establish their type-support ABI.
Gazebo transport13/msgs10 belong to the qualified helper path; they do not prove
the missing bridge's linkage. ros-jazzy-ros-gz-bridge is a package candidate, not
a completed lock. Its signed Debian version, SHA, transitive closure and loaded
libraries require verification before an installation/image change review.

No Phase 16-G Live authority exists. Bridge installation, selected-helper build,
OCI packaging/imports, renderer, actual image reception, native decoder and
Agent result collector are outstanding gates. Host FFmpeg fixture decoding is
separate offline format evidence, not OCI OpenCV/Agent Live proof. Existing E and
Research sessions remain exhausted/halted and cannot authorize this path.

Only the input adapter's offline behavior can be verified now. Camera runtime,
bridge runtime, DATA_FIT and Vision Agent Simulation E2E remain unverified until
their actual evidence is collected under a new exact valid DEV_TEST scope.

References: [official Jazzy bridge build dependencies](https://github.com/gazebosim/ros_gz/blob/jazzy/ros_gz_bridge/CMakeLists.txt),
[package dependencies](https://github.com/gazebosim/ros_gz/blob/jazzy/ros_gz_bridge/package.xml),
[AVI RIFF specification](https://learn.microsoft.com/en-us/windows/win32/directshow/avi-riff-file-reference).
