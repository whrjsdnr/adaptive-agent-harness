# Phase 16-D — Data compatibility and read-only sensor adapter

AAH compares an existing Agent's data needs to source-bound hardware/data facts
before preparing a Harness. It does not create a sensor, image, map or Agent.
`CompatibilityEngine.assess_data` extends the existing Compatibility Engine;
`SimulatorAdapter.sensor_adapter` exposes the read-only conversion port. Existing
onboarding, Generator, PortingManager, SQLite and CLI/TUI remain the workflow.

## Evidence and decisions

`SensorRequirement`, `SensorProvision` and `DroneDataProfile` use existing `Fact`
provenance. Sensor and driver declarations do not populate availability, Topic,
rate, encoding or timestamps. CLI entries always remain DECLARED. A supplied
observation run reference is not by itself proof of current device availability.
The profile records its hardware hash; comparisons bind Agent source, requirements
and profile hashes. Explicit requirement-to-source bindings avoid guessing sensors.

DIRECT means the compared contract fields match. ADAPTABLE means only the listed
conversion is supported offline, not that an Adapter ran in ROS or fed an Agent.
INCOMPATIBLE preserves a known missing input or unsupported mismatch. UNKNOWN
preserves missing evidence. An incomplete inventory cannot prove sensor absence;
a complete inventory with no required binding is INCOMPATIBLE. Optional inputs do
not override failure of required inputs. No requirements yields UNKNOWN.

Checks include transport/type, image encoding/dimensions/minimum rate, requested
vs offered reliability/durability, frame ID, coordinates, units, timestamp source
and synchronization. QoS coverage is reliability/durability; other DDS policies and
actual negotiation are not verified by this comparison. Clock conversion and
synchronization are not inferred from matching strings. Minimum FPS UNKNOWN stays
UNKNOWN; a configurable camera fallback of 30 FPS is not a measured minimum.

## Supported offline conversion scope

- Raw `sensor_msgs/msg/Image`: rgb8/bgr8 channel permutation; mono8 identity;
  padded row layout validation; explicit nearest-neighbor resize for consumers
  which permit it and do not require calibrated geometry.
- `sensor_msgs/msg/CompressedImage`: bounded opaque forwarding/remapping only.
  Its dimensions are out-of-band contract facts, not decoded pixel verification.
  No codec, compressed color conversion or compressed resize is claimed verified.
- `sensor_msgs/msg/CameraInfo`: validate finite positive intrinsics and preserve
  the ROS-shaped message, including projection, distortion, ROI and other fields.
  Raw-image calibration is checked for matching frame, dimensions and timestamp.
  Calibrated resize is blocked until intrinsic/projection/ROI transforms exist.
- Vector3Stamped only: explicitly permitted NED/ENU basis change `(x,y,z)->(y,x,-z)`;
  units must match. This is not a quaternion, PX4-message or geodetic conversion.
- PX4 telemetry continues through the existing validated `porting.px4` adapter.
  The sensor port refuses arbitrary dictionaries instead of fabricating telemetry.

One adapter instance owns one stream. Header timestamps must increase. FPS
throttling preserves emitted timestamps and counts intentional skips separately;
it does not estimate packet loss or absolute latency. Image buffers are bounded
at 16 MiB and dimensions at 8192. Invalid input emits no output. The synchronous
port has no unbounded queue. Runtime subscription/backpressure still needs a
verified Reader binding. `adapt_ros_message` accepts ROS2 message-shaped objects
without importing rclpy or starting a subscriber; actual generated-message ABI and
ROS transport remain NOT_TESTED here.

## Existing CLI/TUI workflow

After Agent and hardware registration, before Harness generation:

```bash
./aah onboarding --state PATH/state.sqlite data require --help
./aah onboarding --state PATH/state.sqlite data provide --help
./aah chat --incubation-state PATH/state.sqlite
```

Inside the same TUI use `/agent data require --help` and
`/hardware data provide --help`. Existing `/agent`, `/hardware`, `/harness`,
`/simulation`, `/porting-status` and `/history` show requirements, provisions,
DATA_FIT, missing evidence, transforms and recorded receipts. No JSON editing is
required. For example, a declared camera input can be entered with:

```text
/agent data require --name camera --kind IMAGE --transport ROS2_READ_ONLY --message-type sensor_msgs/msg/Image --topic /camera/image --encoding bgr8 --width 640 --height 480 --rate-hz 15 --reliability BEST_EFFORT --durability VOLATILE --frame-id camera_optical --timestamp-source ROS_HEADER --synchronized no
/hardware data provide --name front-camera --kind IMAGE --sensor camera --driver unknown --for-input camera
```

The second command deliberately leaves Topic, availability and other provision
facts UNKNOWN. It does not claim the sensor actually publishes anything. Supply
known facts explicitly; do not replace unknown rates or clocks with invented values.
Use `--allow-resize`, `--allow-throttle` or `--allow-ned-enu` only where the consumer
semantics permit those transformations. These flags confer no execution authority.

Versioned sensor contract artifacts preserve each preparation revision. Contracts
are frozen after Harness generation; create a new project for changed inputs.
RESOURCE_FIT, DATA_FIT, RUNTIME_FIT and SIMULATION_FIT remain separate. Known required
input incompatibility blocks generation, including Standalone preparation. UNKNOWN
allows a static package for inspection while overall execution feasibility remains
UNKNOWN. Runtime/Porting artifacts carry the comparison and blockers. A DIRECT
image contract still cannot pass through the telemetry-only simulation launcher:
`SENSOR_RUNTIME_BINDING_NOT_VERIFIED` requires a real sensor/Reader/Agent binding.

## Current actual Agent and Live boundary

The real CPU vision source remains read-only at
`<workspace>/team_project/team_project`. Its selected Harness entrypoint
uses native video-file input; numeric camera input is another native mode. The
preprocessing contract is HxWx3 uint8 BGR. Video dimensions/FPS must be valid and
media timestamps increasing. Default CFR, optional PTS and camera-local monotonic
time differ from ROS header time. Required minimum FPS/resolution, processing
deadline and ROS synchronization remain UNKNOWN. Zone JSON is pixel geometry,
not a Gazebo map; analysis_resolution 640x360 is internal configuration.

`artifacts/phase16-d-data-compatibility-20261027/edge-project-final` contains a fresh
static workspace using a current synthetic hardware profile. No physical data
profile, input video or observed image/CameraInfo Topic was supplied. DATA_FIT is
UNKNOWN; no sensor stream or Agent Live has run. The first preparation's different-
host synthetic-profile failure is preserved in `edge-project` and preparation logs.

Prior Phase13 four-topic telemetry and Phase14/15 Fixture results remain historical
scoped evidence. They do not prove a camera exists in the default or user world.
`maps/` is not generated or edited. A usable input/runtime contract and a valid
new DEV_TEST scope are required before ROS sensor/Agent Live. Research HALTED
sessions, records, images and original sources are preserved. Phase6A remains
BLOCKED / INCONCLUSIVE.
