# Phase 16-H: runtime closure, native input and output validation

This phase reuses the qualified 070ca77a...d8a8b image, existing camera models,
SensorAdapter, AVI adapter, CompatibilityEngine, onboarding SQLite and TUI. No
Agent, model or map is generated or modified. Phase 6A remains BLOCKED / INCONCLUSIVE.

## Runtime evidence boundary

Previous E observed telemetry but no images; its two standard ros_gz_bridge paths
were absent. Conditional Image/CameraInfo imports never ran, so their installed
type-support ABI is still unknown. The upstream Jazzy ros_gz_bridge version is
1.0.25 ([ROS index](https://index.ros.org/p/ros_gz_bridge/)); this is not an exact
signed Debian binary lock. No binary package SHA, repository signature or resolved
transitive closure can be inferred from that source version.

The new standalone `runtime/camera_inventory.py` is a diagnostic payload with no
action on import. Under exact approval it queries package versions/architectures,
lists bridge package files, checks ELF/DT_NEEDED/shared library resolution, imports
Image/CameraInfo type support and tests OCI OpenCV decoding of a tiny **synthetic**
AVI. It starts no ROS node, Gazebo, PX4, DDS or user Agent. Imports and dynamic
library loading are actual execution and require the reviewed DEV_TEST scope.

It can compile one selected-model helper from the reviewed single C++ source,
using the established standalone g++ command and transport13/msgs10/protobuf.
There is no new CMake project or PX4/plugin rebuild. The helper is a scoped CLI
adapter, distinct from the existing camera/GStreamer sensor plugins. Compilation
and ELF inspection do not prove Gazebo service operation. The noexec scratch mount
may limit ldd's executable mapping; record that outcome instead of attributing it
to a missing library without evidence. Export the helper before container removal.

`scripts/prepare_camera_closure_probe.py` prepares an inactive exact review with
IntegrationApproval REQUESTED objects, one container, one helper compile, no retry,
CPU2/RAM3GiB/PID128/network none and the existing Balanced policy. It verifies
support UID65532 read/traverse using the same-image prior ancestor receipt. It
does not start a container, compile, install, download, activate a session or grant
approval. Before execution recheck SHA/expiry/implementation/image/resource
policy/support inode and hashes, host pressure, ownership, and fresh output. Use
the existing Audit Writer/observer and approval.require gates; a request is not a
grant. Stop on Audit/resource/integrity/Cleanup failure. Keep failed records.

This first scope is diagnostic/limited compile only. It does not authorize a
package install, derived image build or Camera/Agent Live. Those scopes need exact
resolved package/image/command inputs; they cannot be fabricated before inventory.

## Camera rendering contract

The existing server-only telemetry command does not establish camera rendering.
`camera_supervisor_overlay` prepares a new hash-bound support copy with
`--headless-rendering`, retaining the original model/map/world. Gazebo 8's
[official EGL contract](https://gazebosim.org/api/sim/8/headless_rendering.html)
requires Ogre2; software rendering is possible, but this image's EGL/rendering
success remains unverified. Never promote process survival to image readiness.

## Native file dimensions and storage

The original Agent's data/zones.json declares **384x288**. Its load_zones rejects
a different native file size. `native_zone_input_plan` hash-binds that input and
proposes an explicitly reviewed nearest-neighbor resize from 1280x960 (same 4:3
aspect) to 384x288. The Agent, zones, SDF and models are not edited. The function
checks the frame declaration, not polygon validity or physical geofence meaning;
the original Agent validates polygons during actual execution. Image quality and
physical zone suitability remain unknown.

With BGR24, 30 FPS and 120 frames (4 seconds), reserve raw AVI plus conservative
header/index/sidecar space, 8MiB output and 8MiB Runtime workspace. This fits 64MiB
at 384x288. Native 1280x960 x120 frames exceeds it. A short native capture also
fits, but cannot satisfy the unchanged zone size. Do not silently enlarge tmpfs,
change zones, stretch aspect ratio, duplicate frames or increase resource limits.
CameraInfo retains its native dimensions separately; unchanged calibration is
not relabeled for a resized stream. Calibration-required resize remains blocked.

Both simulation-header time and host receipt intervals must be recorded; they
are not interchangeable FPS measurements. The AVI keeps CFR media time while the
sidecar preserves source stamps. Unknown clocks/sequences mean unknown absolute
latency and source packet loss. Queue rejection/throttling remains explicitly
counted. Existing strict layout/time/CFR/backpressure and Cleanup guards remain.

## Output and persistence

`vision_output_columns` reads only literal EVENT_FIELDS/CLIP_FIELDS from pinned
src/pipeline.py, never imports the original Agent. `collect_vision_result` bounds
all files/bytes/entries in an owned run directory, rejects links/path escapes,
checks completed/non-Mock status, exact input-video SHA, frame/drop counts and CSV
schemas. Empty event tables are valid output, not detection success. Clip payloads
are bounded and hashed; codec/content validation remains separate.

`collect_vision_output` joins this collector with the existing source-verified
onboarding state and immutable artifact/Audit/SQLite paths. Outputs must be under
the project's execution workspace. `/simulation` displays the validation reference
and `/history` shows the artifacts. Validation is always labeled schema-only;
it cannot infer that a process ran. A trusted executor must join actual Runner
receipt, source/argv, resource evidence, input acceptance, output and Cleanup
before a Live VERIFIED decision. Fixture validation/resume is not Agent E2E.

The existing DATA_FIT engine now treats synchronization explicitly declared
unnecessary as optional even when source synchronization is unknown. Required or
unknown synchronization still preserves UNKNOWN. This is a contract comparison,
not proof of synchronization, decoder availability or Live input success.

No valid Phase 16-H execution session currently exists. Runtime/Helper/Image/
Agent Live verdicts stay unverified. Preserve the old successful Runtime and all
halted/exhausted sessions; only the reviewed diagnostic scope may be activated
after exact approval.

## Strict Audit completion repair

The first approved diagnostic session HALTED before creating a container: its
host wrapper waited on `durable_at`, which is populated only with the separate
Research durability policy. The strict simulation Writer had committed all
23 events, with a 19.33ms maximum COMMIT. Preserve that failed claim and its
Receipt/Ledger; do not relabel it as an SQLite stall or reuse it.

`QueuedBuildAudit.commit_barrier` now provides the strict-policy dispatch gate.
Queue registration alone is insufficient. It waits for the successful FIFO
COMMIT prefix and checks the transaction's exact event ID, completion flag and
deadline evidence. It neither writes `durable_at` nor changes the existing
5-second limit. Writer failure, duplicate events, late acknowledgement and
missing transaction proof fail closed. This API is separate from the existing
Research Critical/Operational policy; Managed Runtime deadlines are unchanged.

`scripts/run_camera_closure_probe.py` is an inert-on-import executor bound into
the new review. It accepts an external approval-grants file with exactly the
three approved IntegrationApproval actions and matching review/scope SHA. It
never issues its own grants. SESSION_OPEN and INVOKE_TOOL must COMMIT before
Docker create/start. TERMINATE_AGENT is also audited; Cleanup still proceeds
if this audit fails. The existing single-Writer observer, WAL/FULL storage and
ownership guards are reused. No automatic retry is added.

Dispatch acknowledgement is not final success. Fresh immutable Receipt and JSON
Ledger remain `PENDING_DURABILITY` until `verify_camera_completion` restores them
in a separate read-only process: all required Critical events and bindings,
Writer/SQLite count equality, no pending/rejected/failed events, hash chain and
event keys, checkpoint, Receipt/Ledger hashes and Cleanup must match. Only the
separate final report with that proof can say COMPLETED. A HALTED record can
never pass this gate. Operational observations still use the bounded strict
queue; no Research 15-second recovery allowance is imported.

Prepare a fresh review with the existing preparer and a new artifact directory.
After exact user approval, supply the external grants to:

```bash
PYTHONPATH=.:src .venv/bin/python scripts/run_camera_closure_probe.py \
  <review.json> --review-sha256 <approved-sha256> --approvals <grants.json>
```

This command is not authorization. The request remains inactive until the exact
new SHA is approved. Limits stay one OCI probe and one selected Helper compile,
zero retry, CPU2/RAM3GiB/PID128/network none, 150s container/215s total. No sensor
Live, Vision Agent, package installation or image build is included.

## Helper export and Bridge dependency closure recovery

The repaired Audit session did execute its inventory and selected g++ build once.
It then HALTED because `docker cp` ran after the guest exited: `/work` was tmpfs.
The guest ELF hash is historical evidence, not a host artifact. Preserve that
Receipt, Ledger and successful Audit; never reset or reuse the claim.

| Method | Lifetime and exposure | Decision |
| --- | --- | --- |
| A: live `docker cp` | Docker archive/cp cannot access this tmpfs even while the guest is alive | Rejected after Live failure |
| B: persistent container output | Read-only rootfs cannot provide this; requires a new writable volume/output design | Deferred |
| C: dedicated output bind mount | Host persistence with a narrow reviewed UID/permission/mount contract | Selected by PERSISTENT_BIND_V1 below |

The superseded `LIVE_CP_V1` kept the original C++ source and compile argv. The guest registered
graceful SIGTERM handling, flushes the completed inventory JSON, then waits up to
90 seconds for the reviewed owner to export and stop it. There is no ROS node,
Gazebo service, Agent or network work in this wait. The existing 150s container
and 215s overall ceilings still apply; timeout, writer and ownership failures
still stop the session. The support mount remains read-only and the rootfs,
CPU2/RAM3GiB/PID128/network-none configuration is unchanged.

The host waits for a complete JSON report, verifies the immutable running
container identity, then copies only `/work/gz-camera` into its private 0700
execution root. `validate_helper_export` rejects links, owner/permission drift,
file replacement, wrong ELF64/x86-64 headers, more than 4MiB and unequal hashes.
It fsyncs the file and directory before acknowledgement. After Cleanup it checks
the artifact hash and inode again. The final independent read-only completion
gate also verifies the host artifact against the export Receipt. Artifact and
Cleanup failures retain separate evidence. This is an offline-tested lifetime
contract until a newly approved real cp succeeds, not HELPER_ARTIFACT_VERIFIED.
ELF/DT_NEEDED are diagnostic evidence; noexec ldd failure cannot establish
runtime shared-library resolution or HELPER_RUNTIME_VERIFIED.

The official upstream Jazzy source lists `gz_msgs_vendor`, `gz_transport_vendor`,
`sensor_msgs`, `rclcpp`, `rclcpp_components`, `ros_gz_interfaces` and other message
packages. Source version 1.0.25 is **not** a Debian binary version, package hash
or dependency closure. Native OSRF and ROS vendor packages must not be treated
as interchangeable merely because SONAME majors look alike. The inventory now
also queries vendor/RMW package status and the loaded rclpy RMW identifier,
without creating a node.

`apt_repository.lock_upstream_packages` reuses the existing Deb822 parser and
DebianPackageLock for supplied signed metadata. It pins the reviewed keyring
digest/signing fingerprint, authenticates InRelease with gpgv, checks Noble/
amd64/expiry, the Packages size and SHA, exact binary version/architecture,
safe pool path and DEB SHA. It fetches and installs nothing. Its result is an
authenticated index-row lock only: full closure still requires the exact OCI
dpkg status, the existing signed local repository and `validate_install_plan`.
New metadata without those proofs cannot authorize installation or declare
ROS_GZ_BRIDGE_DEPENDENCIES_LOCKED. Derived runtime installation/build is a
separate reviewed scope; preserve the original qualified image and do not
recompile all PX4/Gazebo. Bridge ABI, image delivery and camera/Agent E2E remain
blocked until actual evidence exists.

## Persistent Helper artifact contract (current)

Both recent approved attempts compiled the same selected Helper successfully and
recorded the same guest hash, but neither exported it. The second attempt did
confirm a running guest before cp. Docker's documented tmpfs cp limitation means
keeping the process alive is insufficient. All old HALTED sessions, failed
Receipts/Ledgers and logs remain immutable. New commands do not include cp or a
hold-for-cp protocol.

`PERSISTENT_BIND_V1` preserves `/work/gz-camera`, the selected C++ source and its
exact g++ compile/link command. The sole new RW bind is a dedicated `output`
directory mapped to `/artifacts`; support remains RO, RootFS remains RO, and no
project-wide write mount or Docker socket is exposed. No image rebuild, package
installation or PX4/Gazebo recompilation is included.

Preparation creates only a fresh sticky 01777 output leaf under an owned 0700
review directory. This gives UID/GID 65532 the read/write/traverse needed for
creation and directory fsync without chown/admin changes; the host's private
parent prevents other host users reaching the leaf. The parent itself is never
mounted. Owner/group/mode/device/inode, run ID, fixed final/temporary basenames,
4MiB maximum and guest UID/GID are frozen in the reviewed output contract and RO
support copy. Before container creation the host rechecks the identity and empty
output. Source and output mount identities/modes are also inspected after create.

After compilation, `publish_helper_artifact` uses no-follow descriptors, requires
regular single-link source files and the reviewed guest identity, checks disk
space, creates the run-specific `.part` file exclusively, copies in 64KiB chunks,
detects source replacement, sets 0555, fsyncs and reads the file back to verify
size/ELF/hash. Linux `renameat2(RENAME_NOREPLACE)` atomically publishes
`gz-camera`; there is no overwrite fallback. Held-fd and pathname identities are
checked again before acknowledgement, and the parent directory is fsynced. Any
uncertain partial/final file is retained rather than automatically deleted or
accepted. Fixed dirfd-relative names prevent path escape. None of these checks
rely on cp or tmpfs visibility through Docker's archive API.

The guest then inspects the persistent ELF/DT_NEEDED and shared-library resolution
and invokes `/artifacts/gz-camera` with **no arguments**. The unchanged main exits
64 before constructing a Transport Node. This tests the dynamic loader and
guarded entrypoint, not a Gazebo service, camera, ROS node or user Agent. Failure
is preserved even when the file was durably published. The host independently
checks file owner/group/mode, link count, size, identity and SHA, and rechecks it
after owned Cleanup. Receipt and Ledger bind the output contract; independent
read-only restoration verifies that same persistent file and all Audit evidence.

Artifact failure and Cleanup failure are separate. Final success still requires
strict 5s Critical Audit, WAL/FULL, no Queue residue, successful checkpoint/hash
chain and separate-process Receipt/Ledger restoration. CPU2/RAM3GiB/PID128,
network none, 150s container/215s overall and zero automatic retries are unchanged.
Old approvals cannot authorize the new RW bind or Helper entrypoint probe. Only
the new exact SHA approval and fresh DEV_TEST session can do so. Offline POSIX
copy/rename and mocked Docker tests are not an actual bind-mount export.
