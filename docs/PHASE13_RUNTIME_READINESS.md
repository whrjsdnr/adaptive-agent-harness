# Phase 13 Runtime Bundle completion and Live readiness

The plugin recovery run succeeded and preserved six amd64 plugins plus
`libOpticalFlow.so`. The subsequent preparation reuses these bytes, the existing
PX4 binary and the immutable installed image. It performs no APT installation,
PX4/plugin compilation, simulator/Agent/ROS execution or download. Docker image
save is a read-only archive snapshot of that existing image, not a new image.

Evidence is isolated under `artifacts/phase13-runtime-completion-20261021/`.
The new `runtime-manifest.json` describes 365 copied regular files, with
source/destination hashes in `assembly-provenance.json`. This is a partial static
assembly, not an executable or self-contained runtime archive. The image remains
the source of OS/ROS/Gazebo shared libraries. Old manifests, receipts, approval
requests and Audit databases remain unchanged.

## Loader and file integrity

`parse_runtime_dynamic` interprets static readelf output, rejecting ambiguous
SONAME/search tags, empty or relative search paths and invalid NEEDED names.
No host ldd is run on copied executables. Seven objects retain deleted build
directories in DT_RUNPATH; no binary is patched. A proposed fixed
`LD_LIBRARY_PATH` starts with `/opt/aah-runtime/lib`, containing the matching
OpticalFlow dependency. `GZ_SIM_SYSTEM_PLUGIN_PATH` points to that same directory;
resource/model/server-config variables use fixed runtime paths, never inherited
empty/current-directory search elements. Actual plugin loading remains NOT_RUN.

The existing installed image's OCI manifest/config and eight compressed layers
are SHA-256 checked in a data-only archive inspection. Effective file metadata
accounts for layer whiteouts. Image symlinks and hardlinks are resolved within
the image namespace, including directory links; no archive link is followed on
the host. Missing paths, cycles, lexical escape and nonregular final targets
block resolution. Previous guest ldd evidence has 110 paths: 109 system-library
hashes match this image; the remaining dependency is the exported OpticalFlow
library relocated to the proposed runtime path. This establishes matching bytes
and prior link evidence, not execution in the new layout or complete ABI testing.

The optional `required_startup_files` argument to `inspect_runtime_bundle`
checks exact startup paths in addition to roles. Its default is empty, preserving
existing public calls and serialized contracts/approval fingerprints. The new
startup-aware report explicitly blocks on missing `bin/px4-alias.sh`. Source
`rcS` sources this generated alias script. Original ROMFS files alone cannot
establish that generated ROMFS, module command links or launcher are usable.

## ROS and DDS evidence

The image has Jazzy, colcon and rosidl generation tools, but no installed
`px4_msgs` files. Four pinned source definitions match PX4 v1.17.0, yet generated
C/C++/Python type support and runtime ROS type hashes remain absent/UNKNOWN.
Normalized source-definition hashes are never labelled ROS runtime type hashes.

Micro XRCE-DDS Agent installation metadata is 2.4.3. Its binary matches the
previous exported SHA and its prior guest ldd passed in the same immutable image.
Static direct-library resolution also passes. The Agent entrypoint has not run;
protocol connection, DDS discovery and message reception remain UNKNOWN.

## Proposed integration and approval boundary

One container, network none and internal loopback are retained. The proposed
Agent argv is `/opt/aah-runtime/bin/MicroXRCEAgent udp4 -p 8888`; ROS domain42
and an empty PX4 namespace map the four versioned `/fmu/out` subscriptions.
PX4/Gazebo, Agent and reader must share this namespace. No host networking,
published ports, Arming, Offboard or motor commands are allowed.

The runtime candidate keeps CPU2/affinity0,1, RAM3GiB/no swap, PID128,
UID/GID65532, read-only rootfs, cap-dropALL, no-new-privileges, private /work
64MiB noexec/nosuid/nodev, startup90s, observation5s, runtime150s and cleanup5s.
These are proposed limits, not observations or proven sufficient budgets.

Existing SimulationAdapter/user_world owns user maps. No project/world was
selected or modified here. An upstream default world can be an explicitly
approved synthetic fixture; it is not a user-created map or a tested sensor
connection. A user-selected SDF must pass the existing resource, link, plugin and
sensor/topic checks before approval binding.

`review/integrated-execution-readiness.json` is BLOCKED_NOT_EXECUTABLE and issues
no grants. It proposes one bounded preparation for px4_msgs-only generation and
generated runtime data export, one runtime-image assembly and one disarmed
telemetry run. Exact finite preparation budgets, generated output hashes,
startup/bootstrap/launcher commands, dependency-graph guards and derived image
admission must be fixed before that proposal can become an executable approval
request. Neither approval alone nor an invented runtime image digest supplies
missing files. Old markers/grants cannot authorize these actions.

Phase 6A remains **BLOCKED / INCONCLUSIVE**.
