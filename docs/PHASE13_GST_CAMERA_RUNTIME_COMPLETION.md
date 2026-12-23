# Phase 13 — GstCamera plugin and Runtime image completion

The unchanged 25-package closure from the separately approved Ubuntu 404 recovery
is the only installation input. The new integrated review is
`artifacts/phase13-gst-camera-runtime-completion-20261022-caea4cb2/execution-approval-request.json`,
SHA-256 `331438941352091f0e6a34092f58dcd1cf8a05e1b3cf6d5f163d6873b2ff78ab`.
Its run ID is `45372f4a-0cd7-4588-be9a-b8fd0a1b77d2`; expiry is
2026-10-22 22:22:29 UTC. Preparation is REQUESTED and grants no execution authority.
The old CONNECT approval and exhausted simulation approval cannot authorize it.

## Prepared implementation and evidence

`scripts/prepare_phase13_gst_camera_review.py` rechecks all package hashes and DEB
control fields against the original Lock, verifies saved official Ubuntu signatures
and their uncompressed Packages index hashes, and matches each package against those
authenticated indexes. It creates a signed local file repository using the existing
APT repository module. That local signature authenticates the derived repository;
the separate Ubuntu signature chain supplies upstream provenance. No network access,
installation or Docker workload occurs during preparation.

The preparer checks the original PX4 commit and source hashes, all original Runtime
context inventory records, and preserves 167 historical files by hash. Its SQLite
preparation Audit contains one verified event. `validate_review(path, sha256)` is a
read-only guard for the exact review, expiry, implementation, bound files, source,
repository, original context and unused execution marker. Successful validation
still requires explicit approvals through the existing IntegrationApproval contract.

`scripts/phase13_gst_camera_guest.py` is copied into the bound prepared directory.
It requires isolated container execution, Network none, no Docker socket, CPU 2
with affinity 0,1, RAM 3 GiB without swap, and PID 128. APT uses a private configuration,
empty hook directory and only the signed local file repository. The simulation must
propose exactly the locked 25 additions; before/after dpkg state must preserve every
installed base package. Host APT and host administrative settings are untouched.

The wrapper includes the original `gz_msgs` and `gstreamer` CMake subdirectories
only. The existing CMake File API guard now has an explicit camera scope: its root
is `GstCameraSystem`, and the only permitted built dependency is `px4_gz_msgs`.
The existing six-plugin scope retains its previous behavior. The guest checks ELF64
AMD64 shared-object identity, dynamic dependencies, Harmonic library majors, defined
`GzPluginHook`, the registered alias, absence of build RPATH/RUNPATH, `ldd -r`, and
an RTLD_NOW load. Loading the library does not run Gazebo, PX4 or DDS.

## Execution boundary after approval

The integrated review requests SESSION_OPEN, INSTALL_ENVIRONMENT, BUILD_IMAGE and
TERMINATE_AGENT for this scope. It permits at most two compile containers and two
COPY-only image attempts within a 3,600-second session. Each install/compile and image
attempt has a 600-second budget; export has 120 seconds and owned cleanup 5 seconds.
There are no automatic retries. Only the listed packaging/configuration failures
may receive a manually selected repair, with recorded diff, hash, tests and Audit.
Resource, integrity, scope or cleanup failures halt the session. Changes to package
versions, original PX4 sources, base image, targets or resources require new review.

Use the existing DEV_TEST Balanced watchdog and owned-container cleanup. The Docker
daemon's COPY-only builder has no hard per-build CPU/RAM cgroup limits; its independent
host watchdog provides pressure protection. This is explicitly different from the
compile container's enforced cgroup limits. Managed defaults remain unchanged.

Stop and inspect the owned container, then copy plugin, guest Receipt and evidence
to a fresh host output. Verify exported bytes against the in-container hash, write
the new Runtime Manifest and durable host Receipt/Audit, and only then delete the
exact stopped owned container. On export failure the review permits stopped retention
for explicit recovery for at most 24 hours; it never permits automatic resume.

Clone the original verified context into the new output. All original file/link/mode
records and the Dockerfile must remain unchanged; the only new payload file is
`runtime/lib/libGstCameraSystem.so`. Resolve its dependency closure against the
original base and Bundle. Additional Runtime libraries require an exact new review
if any are missing; an installed development container alone is not Runtime proof.

The derived child BuildSessionAuthority scope must bind the exported plugin hash,
new Bundle/context inventory hashes and parent review SHA. Existing BuildxSessionClient
and RuntimeBuildSessionExecutor provide local OCI source policy, COPY-only assembly,
base lineage, independent observation, image export and full archive qualification.
Pin image ID and Manifest Descriptor digest separately after success. Preserve both
the installed base and the accepted `sha256:68b5446cd0650554d091753d80c901bbd003212ae545846c2d9f4bebb8017da4` image.

## Preparation result before approval

316 relevant tests pass. Ruff check, Ruff format check and `git diff --check` pass.
The package inputs and original Runtime context were reverified offline. Installation,
plugin build, host export, new image and image qualification are NOT_RUN pending
the new exact approval. No plugin SHA or new image digest exists yet; CPU/RAM are
null and no new container requires cleanup.

GST_CAMERA_PLUGIN_VERIFIED and RUNTIME_OCI_IMAGE_VERIFIED have not been reached.
GAZEBO_LIVE_REVIEW_READY remains false until image qualification succeeds. Gazebo,
PX4 SITL and DDS execution is forbidden in this review. A later Live review must bind
the newly qualified image and the existing Fuel/Discovery recovery implementation.
Phase 6A remains BLOCKED / INCONCLUSIVE; unknown final CPU/lifetime RAM keeps HOLD.

## Approved execution on 2026-10-22

The operator explicitly approved the exact review SHA above. Preflight passed and
four new IntegrationApproval grants were recorded. The first isolated container
installed exactly 25 packages with zero upgrades/removals and built only
`px4_gz_msgs` and `GstCameraSystem`. ELF, Harmonic ABI, registration, alias, relocation
and RTLD_NOW checks passed. The 421,896-byte plugin was exported with matching SHA-256
`90a2e1014f4b8b16b9fcb3dd4de63a8febcb551806f76e131bba04d00d368e74`.
The host Receipt and plugin Manifest were saved before the owned container was removed.
GST_CAMERA_PLUGIN_VERIFIED was reached.

The copied context initially retained a mode0555 library directory, preventing the
new file from being added. This LOCAL_PATH_ERROR was recorded before any image build.
A manually selected packaging repair added owner-write permission to that new copy
only, copied the plugin, and restored the original directory mode in a finally block.
All 6,109 original inventory records remained identical; the plugin was the sole new
file. All 99 libraries reported by the successful loader check were found in the
unchanged installed base. No additional Runtime libraries or downloads were needed.
The related 150 tests passed after repair; Ruff check/format and diff checks passed.

One COPY-only build created image ID and observed Manifest Descriptor digest
`sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b`.
This image is **unqualified and quarantined**: during `docker image save`, one SQLite
Audit write took 8.495 seconds, exceeding the approved five-second writer-stall limit.
The independent observer reported AUDIT_WRITER_STALLED. Export cancellation then
raised TimeoutExpired during a 0.25-second child wait and the budgeted export cleanup
could not be verified. The Receipt's exception field contains that secondary timeout;
`execution/failure-sequence.json` preserves the observer's primary failure separately.
Queued image Audit events have a valid chain, but one observation was rejected and
the observation stream is incomplete. Full image archive qualification did not run.

The image authority halted with SAFETY_OR_CLEANUP_OR_EVIDENCE_FAILED. There was no
retry after that safety halt. A new SQLite archive copy initially had mode0644 and
was rejected by the read-only store. That copy remains preserved. The original new
Ledger and a separate byte-identical mode0600 archive were then verified read-only,
including snapshot/Audit chains, with no resume. The later absence of owned processes
does not retroactively pass the original cleanup budget.

The compile guest recorded CPU usage 30.901903 seconds, memory.peak 1,068,556,288
bytes and pids.peak 11 before guest exit; OOM/OOM-kill counters were zero. Final CPU
after container exit and full lifetime RAM remain unknown. Host samples did not show
the configured RAM/PSI/swap limits being exceeded; the exact cause of the Audit I/O
latency remains UNKNOWN. Image-stage CPU/RAM are host observations, not attributed
per-build measurements.

The authoritative execution report is
`artifacts/phase13-gst-camera-runtime-completion-20261022-caea4cb2/execution/final-report.json`.
RUNTIME_OCI_IMAGE_VERIFIED and GAZEBO_LIVE_REVIEW_READY are **not reached**. No Gazebo,
PX4 SITL or DDS execution occurred. Diagnose Audit backpressure and preserve primary
errors during bounded export cancellation before preparing a fresh exact review;
the halted session cannot supply another attempt. Phase 6A BLOCKED / INCONCLUSIVE
and strict HOLD remain unchanged.
