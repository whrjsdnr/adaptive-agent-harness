# Phase 13: runtime data and ROS 2 type-support finalization

This preparation reuses the verified PX4 v1.17.0 executable, six Gazebo plugins,
OpticalFlow support library, the 365-file static payload and immutable installed
image. No APT, PX4/plugin recompilation, Docker container execution, image
creation, Gazebo/PX4/DDS/ROS run or download is performed during preparation.
Phase 6A remains **BLOCKED / INCONCLUSIVE**.

Evidence and executable preparation candidates are isolated under
`artifacts/phase13-runtime-finalization-20261021/`. Existing evidence is immutable.

## Preparation contract

The new generation runner reuses PX4CompilePaths, original source fingerprints,
local OpticalFlow/KLT overlays, PX4CheckpointDocker, immutable image provenance,
IntegrationApproval, SQLite hash-chain Audit, exclusive marker and bounded
cleanup. It issues no grant during `--validate-only`. A trusted operator's new
exact SHA consent is required before one generation attempt. Old scopes are not
read or reused. Preparation is CPU2/affinity0,1, RAM3GiB/no swap, PID128,
network none, preflight180s, guest1200s, host total1800s, cleanup5s and retries0.
MemAvailable must be at least4GiB before dispatch.

The guest runs root only inside the existing resource-limited build container;
the host remains an ordinary user. The future runtime remains UID/GID65532,
read-only rootfs, cap-dropALL and no-new-privileges. No Managed default changes.

## Official PX4 startup generation

Fresh Configure uses the same px4_sitl_default and local overlays. It emits
`bin/px4-alias.sh` and `platforms/posix/apps.cpp` using official CMake functions.
The aliases must match the original alias template byte-for-byte and the exact
generated module block in the original apps.cpp template. Fixed template
commands are distinguished even when a configured module shares their name.
All generated module links use the official POST_BUILD rule: `px4-MAIN -> px4`.
No module subset, replacement executable or fabricated startup file is allowed.

The umbrella `romfs_gen_files_target` can include metadata dependencies through
`prebuild_targets`, which links native libraries. It is **never invoked**.
Only the official custom-command output `ROMFS/romfs_copy.stamp` is proposed.
Ninja's target list and complete command listing must first confirm the exact
output and a data-only allowlist: fixed cmake -E copy/tar/touch operations and
the three pinned airframe/serial/filepath Python generators. Compiler commands,
cmake --build/env wrappers, arbitrary scripts, pipelines and substitutions block
execution. No default, PX4 or plugin target is requested.

This output provides startup ROMFS, not a claim that optional compressed metadata
extras were regenerated. Those extras remain explicitly NOT_GENERATED. Runtime
qualification must determine whether anything else is required; no omission is
silently promoted to full-bundle or Live success.

## ROS 2 generation and verification

Pinned px4_msgs release/1.17 at `86d8239e962f6939e05c3737784f60c02fa884db`
retains its upstream package.xml version2.0.1; that package number is not the PX4
firmware version. Colcon builds only px4_msgs with Jazzy's installed rosidl tools,
Release mode, Ninja, tests disabled and parallelism2. No symlink-install or online
resolver is used. All upstream message interfaces are generated, with four
telemetry types explicitly checked.

A native C/C++ probe uses the installed Jazzy type-support handle API and its
`get_type_hash_func`, not a guessed Python method or a source hash. Each message
must have identical nonzero RIHS01 C/C++ hashes. Python checks import and C type
support, MESSAGE_VERSION, exact installed/source message bytes, synthetic
serialize/deserialize roundtrip and ament package location. FastRTPS C/C++
libraries must load. These probes create no ROS Node or DDS participant and
cannot establish discovery, transport or telemetry success. Native compilation,
linking and imports remain UNKNOWN until the new generation scope runs.

## Export, evidence and recovery

Before removing the owned container, export the generated runtime tree and
px4_msgs install tree, rehash every file, resolve only safe internal relative
links, check critical products and amd64 ELF, persist the output manifest and
actual type hashes, then append Audit. Limits remain128MiB/file,
512MiB total and20,000 entries. Empty ament index files are represented faithfully.
Hardlinks, special files, absolute/escaping/cyclic links, missing products,
extra/mutated output and Audit failures block acceptance.

Failure preserves the first error separately from cleanup failure. Only an
identity/ownership-verified stopped owned container may be retained until the
new review expiry. TERM then KILL shares one five-second cleanup budget. No
automatic retry, restart, Commit or deletion of unrelated resources occurs.

## Runtime image and launchers

`prepare_runtime_context.py` is a data-only subsequent packaging candidate. It
requires a successful generated receipt and unchanged export manifest, creates
a fresh context, and normalizes image-input modes to read/traverse-only data
and executable bin/launcher files. It invokes no Docker command.

The fixed Dockerfile is FROM the immutable installed image and COPY-only.
It stages the runtime, px4_msgs, policy probe and launchers; it has no APT,
download or compilation RUN. Image assembly is **not performed or authorized**
by the preparation-only scope. BuildKit daemon overhead is not falsely claimed
to be constrained by the preparation container's memory cgroup.

The derivative synthetic supervisor changes only process lifecycle: Gazebo
headless, PX4, DDS Agent, then reader as independently tracked siblings. All
other original fixture functions (message/path validation, resource probe,
reader, result serialization and cleanup) retain identical ASTs. Source lineage
is recorded. The fixed PX4 launcher uses the existing executable, disarmed
`-d`, official rcS, read-only etc and fresh /work/px4. No Arming/Offboard/motor
command is supplied. Gazebo is standalone; PX4 does not launch another server.

The ROS bootstrap accepts only the fixed existing AAH Python/Agent/profile argv
shape and a64-hex profile fingerprint. After sourced ROS setup it resets the
reviewed PATH, LD_LIBRARY_PATH, PYTHONPATH, AMENT_PREFIX_PATH, RMW implementation,
domain42 and empty PX4 namespace. No user directory or inherited search path is
admitted. The future request must also bind its workload-specific Gazebo partition.

## Remaining Live gates

Generation, COPY-only image assembly and simulator execution are separate actions
in one integrated review packet. Only the exact generation command is currently
reviewable/executable after fresh consent. Derived artifact/type hashes, image
identity, profile, Core/Managed approvals and launcher must be fixed before
later stages. The existing PX4 profile still admits only official repository
references; a local image must not be retagged as official or silently admitted.
That exact-image qualification/admission remains a blocker. No approval record
or new REQUESTED object is itself authority.

The existing SimulationAdapter/maps contract is unchanged. No user map was
provided, generated or modified. A pinned upstream default world is merely the
proposed synthetic fixture. User maps require read-only resource/plugin/sensor
validation and a new request fingerprint. Actual DDS connection, four-topic
reception, CPU/RAM sufficiency, software rendering, clocks and cleanup remain
unverified until an approved Live run. Absolute latency stays UNKNOWN without
clock synchronization.
