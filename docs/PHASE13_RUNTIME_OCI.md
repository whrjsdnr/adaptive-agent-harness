# Phase 13 Runtime OCI image and telemetry readiness

The verified runtime export is reused without APT, PX4 or plugin compilation,
type-support generation, downloads, or changes to user maps. The original
generation evidence remains authoritative for its 5,895 regular files and 89
links. A new isolated COPY context adds the existing telemetry fixture and
launchers. Its inventory also binds file permissions and symlink targets.

## Explicit local image qualification

`PX4LocalRuntimeImage` binds the actual image ID and manifest digest, installed
base image and upstream lineage, base diff IDs, bundle/context/recipe hashes,
PX4/px4_msgs revisions, four message definitions and generated RIHS type hashes,
Gazebo Harmonic package version, Jazzy, DDS Agent 2.4.3, environment, and runtime
policy. It conveys no execution authority.

Only `aah-px4-runtime@sha256:…` with matching qualification is admitted by the
Personal simulation profile. Official image profiles retain their serialized
shape. The existing Managed adapter remains unchanged: actual local RepoDigest,
immutable image ID, exact approval, source/package hashes, and runtime policy
are still required. No official repository is impersonated or retagged.

The derived COPY-only recipe uses the installed image's actual local
`aah-px4-installed@sha256:…` RepoDigest, not a raw image ID in FROM. Preflight
rechecks that local descriptor, RepoDigest and base metadata. The reviewed
Engine BuildKit v2 request has `pull=0`, network mode `none`, no RUN instructions,
no package installation, and no legacy-builder fallback.

After creation, readonly image inspect and archive verification check manifest
and blob hashes, uncompressed diff IDs, base-layer lineage, each copied byte,
link, mode and owner. Verification reads archives without extracting them.
Unexpected paths, whiteouts, hardlinks, altered files, missing copies and
deadline overruns block qualification. An unqualified newly created image is
quarantined; it cannot dispatch telemetry. No global Docker prune is used.

## Approval and execution stages

The new packet is under
`artifacts/phase13-runtime-oci-readiness-20261022/review-sealed/`.
It is `BLOCKED_NOT_EXECUTABLE` until exact user approval. It does not issue a
grant, reset a Ledger, or reuse the consumed Runtime generation approval.

Stage A permits at most one COPY-only image assembly, with build 300 seconds,
archive save 120 seconds, archive verification 180 seconds and overall 900
seconds. `prepared/assemble_runtime_image.py --validate-only` verifies inputs
without contacting Docker or creating grants, run markers or an execution DB.
The actual path requires the new exact review SHA, a unique output/marker,
local base verification, one-attempt Ledger/Audit, and no retries. Image
qualification is written only after archive validation. A qualified image is
retained for the separately approved execution stage.

Stage B depends on Stage A's actual image ID and digest. They are deliberately
absent from the current Live template. `prepared/prepare_live_review.py` can
then prepare an exact Core FIT/Builder preview and pending Live request using
the qualified image; it does not issue approvals or run a container. It refuses
missing or changed assembly evidence. A new exact Live approval is required
before dispatch through the existing `run_approved_telemetry` path.

The proposed runtime uses CPU 2, explicit two-CPU affinity, RAM 3 GiB, swap 0,
PID 128, readonly root, 64 MiB /work tmpfs, UID/GID 65532, all capabilities
dropped and no-new-privileges. A single network-none container shares loopback
for DDS UDP 8888/domain 42, Gazebo and ROS. Startup is 90 seconds, observation
5 seconds, execution timeout 150 seconds, cleanup 5 seconds. Proposed Harness
assembly is 60 seconds. These are plans until actual policy probes succeed.

The existing telemetry supervisor and generated startup artifacts are reused.
PX4 `-d` is noninteractive mode, not evidence that a vehicle is disarmed.
No arming, offboard, motor or hardware commands are authorized. Four topics
must actually be observed; source/type-support agreement alone is not DDS
success. Absolute latency remains UNKNOWN without clock synchronization.
User-provided maps remain readonly through the existing maps Adapter.

## Limits and evidence

The existing installed base retains compiler/development packages. This COPY
recipe does not meet a minimal-runtime dependency goal; removal needs a
separate dependency-closure and base-image review. BuildKit daemon CPU/RAM/PID
hard caps are not enforced by this COPY-only transport, and overhead remains
UNKNOWN. Runtime container caps do not constrain the daemon build process.

Offline tests cover local-image provenance, unchanged official/Managed trust,
Core/Builder/SQLite/readonly adapter integration, exact approval, context
tampering and OCI archive failure boundaries. No offline result grants
RUNTIME_OCI_IMAGE_VERIFIED, SITL, DDS or telemetry Live success.

Existing Receipt/Audit/markers, source export, model/environment/locks, Git
index/refs and protected records are preserved. Phase 6A remains
BLOCKED / INCONCLUSIVE.
